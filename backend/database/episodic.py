"""
episodic.py — Episodic memory with embeddings + memory decay (single file).

WHAT THIS FILE DOES
--------------------
Episodic memory stores *records of things that happened* — a task the
agent (or user) did, a summary of it, tools used, and the result. This
version goes further than a plain list:

1. EMBEDDING — every episode's summary is turned into a vector so we can
   later find episodes that are *semantically* similar to a new query,
   not just ones that share exact keywords.

2. DECAY — every episode has a "strength" that fades over time, like
   human memory. Strength is computed fresh whenever needed (never
   stored as a stale number), using an exponential decay curve. Recently
   created or recently *recalled* episodes stay strong; old, never-used
   ones fade.

3. FORGETTING — once an episode's strength drops below a threshold, it
   is dropped from the store entirely. This keeps the store from growing
   forever with things nobody cares about anymore.

4. RETRIEVAL — search blends semantic similarity (does this episode
   relate to the query?) with decayed strength (is this episode still
   "fresh" in memory?), so a highly relevant but ancient memory can still
   surface, while two equally relevant memories favor the more recent /
   more-often-recalled one.

CONCEPTS EXPLAINED
-------------------
Exponential decay with a half-life:
    strength(t) = importance * e^(-decay_rate * t)
    decay_rate  = ln(2) / half_life
This is the same math radioactive decay uses: after one half-life,
strength drops to 50%; after two half-lives, 25%; and so on. `t` here is
seconds since the memory was last *accessed* (not just created), so
recalling a memory resets its clock.

Reinforcement (spaced repetition idea):
    Each time a memory is retrieved, its access_count goes up, and that
    slows its future decay rate — memories you keep "using" fade slower,
    same as how repeatedly recalling a fact helps you remember it longer.

Forgetting threshold:
    Any episode whose decayed strength falls below `forget_threshold` is
    removed the next time decay_and_forget() runs. This models the idea
    that some memories are eventually let go rather than kept forever.

Blended ranking (alpha):
    final_score = alpha * semantic_similarity + (1 - alpha) * strength
    alpha close to 1.0  → relevance matters most (find the right memory)
    alpha close to 0.0  → recency/reinforcement matters most (find the
                          freshest memory)
    Tune alpha to taste; 0.7 (relevance-leaning) is a reasonable default.

PERSISTENCE (save / load)
---------------------------
By default everything here lives only in RAM and is lost when the
process restarts. EpisodicMemoryStore.save(path) writes a single JSON
file containing every episode's data, its embedding vector, AND its
decay bookkeeping (created_at, last_accessed, access_count, importance)
— restoring those exactly (not resetting them) is what makes decay
continue seamlessly across a restart instead of every memory coming
back artificially "fresh".

DATA FLOW
----------
    add_episode(task, summary, tools_used, result)
        ↓
    EpisodicMemory (validated Pydantic record: what happened)
        ↓
    create_embedding(summary)   → 384-dim vector
        ↓
    wrapped in EpisodeRecord (adds timestamp, access_count, importance)
        ↓
    stored in EpisodicMemoryStore.records

    search(query, k)
        ↓
    decay_and_forget()          — prune anything too weak first
        ↓
    create_embedding(query)     → 384-dim vector
        ↓
    for each record: score = alpha * cosine_similarity + (1-alpha) * strength
        ↓
    sort by score, take top k, "touch" each (reinforce + reset decay clock)
        ↓
    return [(EpisodicMemory, score), ...]

USAGE
------
    store = EpisodicMemoryStore()

    store.add_episode(
        task="Research Tesla AI strategy",
        summary="Tesla focuses on autonomous driving and AI-based vehicle technology.",
        tools_used=["web_search"],
        result="Research completed successfully.",
    )

    results = store.search("What is Tesla doing with self-driving cars?", k=3)
    for memory, score in results:
        print(score, memory.summary)

No other project files are required — the embedding model is loaded
lazily inside this file. If you already have a shared `embedding_model.py`
elsewhere in the project, you can instead pass `embed_fn=create_embedding`
from that file into `EpisodicMemoryStore(embed_fn=...)` to reuse the same
loaded model instead of loading a second copy.
"""

import json
import math
import time
from typing import List, Tuple

import numpy as np
from pydantic import BaseModel


# ---------------------------------------------------------------------------
# Embedding — self-contained, lazy-loaded so importing this file is cheap
# and doesn't require network access until an embedding is actually needed.
# ---------------------------------------------------------------------------

_MODEL_NAME = "all-MiniLM-L6-v2"   # produces 384-dimensional vectors
_model = None


def _get_model():
    """Load the SentenceTransformer model once, and reuse it afterwards."""
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer(_MODEL_NAME)
    return _model


def create_embedding(text: str):
    """Encode text into a 384-dimensional embedding vector."""
    model = _get_model()
    return model.encode(text)


# ---------------------------------------------------------------------------
# The episode itself — validated data, no storage/embedding logic here.
# ---------------------------------------------------------------------------

class EpisodicMemory(BaseModel):
    """A single recorded episode of agent/conversation activity."""

    task: str
    summary: str
    tools_used: List[str]
    result: str


# ---------------------------------------------------------------------------
# Internal wrapper: adds embedding + decay bookkeeping around an episode.
# ---------------------------------------------------------------------------

class EpisodeRecord:
    """
    Wraps an EpisodicMemory with everything needed for embedding-based
    search and time-based decay: its vector, timestamps, and how often
    it's been recalled.
    """

    def __init__(self, memory: EpisodicMemory, vector, importance: float = 1.0):
        self.memory = memory
        self.vector = np.array(vector, dtype="float32")
        self.created_at = time.time()
        self.last_accessed = self.created_at
        self.access_count = 0
        # importance is a base multiplier — e.g. mark critical episodes
        # with importance=2.0 so they decay slower / rank higher, and
        # trivial ones with importance=0.5.
        self.importance = importance

    def strength(self, now: float, half_life_seconds: float) -> float:
        """
        Return this episode's current decayed strength (0.0–~importance).

        Uses exponential decay based on time since last access. Each past
        access slows the decay rate a bit (reinforcement), so frequently
        recalled memories stay strong longer than one-off memories of the
        same age.
        """
        elapsed = max(0.0, now - self.last_accessed)
        base_decay_rate = math.log(2) / half_life_seconds

        # log1p keeps reinforcement from growing without bound after many
        # accesses — each additional access helps, but with diminishing
        # returns.
        reinforcement = 1.0 + math.log1p(self.access_count)
        effective_decay_rate = base_decay_rate / reinforcement

        return self.importance * math.exp(-effective_decay_rate * elapsed)

    def touch(self):
        """
        Call when this memory is retrieved. Resets the decay clock and
        increments access_count, mimicking how recalling something makes
        it stick better (retrieval practice / the "testing effect").
        """
        self.last_accessed = time.time()
        self.access_count += 1


# ---------------------------------------------------------------------------
# The store: add, decay/forget, and search episodes.
# ---------------------------------------------------------------------------

class EpisodicMemoryStore:
    """
    Stores episodes with embeddings, and retrieves them by a blend of
    semantic similarity and decaying memory strength. Automatically
    forgets episodes whose strength has decayed below a threshold.
    """

    def __init__(
        self,
        half_life_seconds: float = 7 * 24 * 3600,  # default: ~1 week half-life
        forget_threshold: float = 0.05,
        embed_fn=None,
    ):
        """
        half_life_seconds — time for an untouched memory's strength to
                             halve. Shorter = faster forgetting.
        forget_threshold  — strength below which a memory is dropped
                             entirely during decay_and_forget().
        embed_fn          — optional override for create_embedding, e.g.
                             to inject a fake embedder in tests.
        """
        self.half_life_seconds = half_life_seconds
        self.forget_threshold = forget_threshold
        self.embed_fn = embed_fn or create_embedding
        self.records: List[EpisodeRecord] = []

    # -- adding -------------------------------------------------------

    def add_episode(
        self,
        task: str,
        summary: str,
        tools_used: List[str],
        result: str,
        importance: float = 1.0,
    ) -> EpisodicMemory:
        """Validate, embed, and store a new episode. Returns the episode."""

        memory = EpisodicMemory(
            task=task, summary=summary, tools_used=tools_used, result=result
        )
        vector = self.embed_fn(summary)
        self.records.append(EpisodeRecord(memory, vector, importance=importance))

        return memory

    # -- decay / forgetting --------------------------------------------

    def decay_and_forget(self):
        """Drop any episode whose decayed strength is below the forget
        threshold. Call this before searching, or periodically."""

        now = time.time()
        self.records = [
            record
            for record in self.records
            if record.strength(now, self.half_life_seconds) >= self.forget_threshold
        ]

    # -- retrieval -------------------------------------------------------

    @staticmethod
    def _cosine_similarity(a, b) -> float:
        a = np.array(a, dtype="float32")
        b = np.array(b, dtype="float32")
        denom = np.linalg.norm(a) * np.linalg.norm(b)
        if denom == 0:
            return 0.0
        return float(np.dot(a, b) / denom)

    def search(
        self, query: str, k: int = 3, alpha: float = 0.7
    ) -> List[Tuple[EpisodicMemory, float]]:
        """
        Return up to k episodes ranked by:
            score = alpha * semantic_similarity + (1 - alpha) * strength

        alpha closer to 1.0 favors relevance; closer to 0.0 favors
        recency/reinforcement. Retrieved episodes are "touched" (reinforced)
        as a side effect, same as recalling something in real memory.

        Returns a list of (EpisodicMemory, score) tuples, most relevant
        first. Returns [] if the store is empty after decay.
        """

        self.decay_and_forget()

        if not self.records:
            return []

        k = min(k, len(self.records))
        query_vector = self.embed_fn(query)
        now = time.time()

        scored = []
        for record in self.records:
            similarity = self._cosine_similarity(query_vector, record.vector)
            strength = record.strength(now, self.half_life_seconds)
            score = alpha * similarity + (1 - alpha) * strength
            scored.append((score, record))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        top_records = scored[:k]

        results = []
        for score, record in top_records:
            record.touch()
            results.append((record.memory, score))

        return results

    # -- inspection -------------------------------------------------------

    def all_episodes(self) -> List[EpisodicMemory]:
        """Return all currently-remembered episodes (after decay/forgetting)."""
        self.decay_and_forget()
        return [record.memory for record in self.records]

    def __len__(self) -> int:
        return len(self.records)

    # -- persistence -------------------------------------------------------

    def save(self, path: str):
        """
        Persist every episode to a single JSON file at `path`, including
        each one's embedding vector and decay bookkeeping (created_at,
        last_accessed, access_count, importance). Restoring those exact
        values on load is what lets decay continue seamlessly across a
        restart instead of resetting every memory to "fresh".
        """

        data = {
            "half_life_seconds": self.half_life_seconds,
            "forget_threshold": self.forget_threshold,
            "records": [
                {
                    "task": record.memory.task,
                    "summary": record.memory.summary,
                    "tools_used": record.memory.tools_used,
                    "result": record.memory.result,
                    "vector": record.vector.tolist(),
                    "created_at": record.created_at,
                    "last_accessed": record.last_accessed,
                    "access_count": record.access_count,
                    "importance": record.importance,
                }
                for record in self.records
            ],
        }

        with open(path, "w") as f:
            json.dump(data, f)

    @classmethod
    def load(cls, path: str, embed_fn=None) -> "EpisodicMemoryStore":
        """
        Reconstruct an EpisodicMemoryStore previously saved with save(path).
        `half_life_seconds` / `forget_threshold` are restored from the
        saved file, not re-specified here. `embed_fn` should normally
        match whatever produced the original vectors (needed only for
        embedding *new* queries/episodes going forward — loaded vectors
        are used as-is).
        """

        with open(path) as f:
            data = json.load(f)

        store = cls(
            half_life_seconds=data["half_life_seconds"],
            forget_threshold=data["forget_threshold"],
            embed_fn=embed_fn,
        )

        for saved in data["records"]:
            memory = EpisodicMemory(
                task=saved["task"],
                summary=saved["summary"],
                tools_used=saved["tools_used"],
                result=saved["result"],
            )
            record = EpisodeRecord(memory, saved["vector"], importance=saved["importance"])
            # Overwrite the freshly-created timestamps/count with the
            # saved ones, so decay continues from where it left off.
            record.created_at = saved["created_at"]
            record.last_accessed = saved["last_accessed"]
            record.access_count = saved["access_count"]

            store.records.append(record)

        return storex