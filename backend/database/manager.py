"""
manager.py — MemoryManager: single entry point to all memory types.

Wires together the three memory layers that live alongside this file in
backend/database/, so the rest of the agent doesn't need to import or
juggle short_term / episodic / semantic separately:

    MemoryManager
        ├── short-term memory   (short_term.py)   — current run's
        │                        messages, task, status
        ├── episodic memory     (episodic.py)     — decaying record of
        │                        completed tasks, with embedding-based
        │                        recall
        └── semantic memory     (semantic.py)     — free-text recall by
                                 meaning, via embeddings + FAISS

This file contains no memory logic of its own — it only delegates to the
three sibling modules. Keeping the coordination separate from the memory
implementations means short_term.py, episodic.py, and semantic.py stay
simple, single-purpose, and independently usable without this file.
"""

import os
from typing import List, Tuple

from . import short_term
from .episodic import EpisodicMemory, EpisodicMemoryStore
from .semantic import SemanticMemory


class MemoryManager:
    """Coordinates short-term, episodic, and semantic memory for one agent."""

    def __init__(
        self,
        embedding_dimension: int = 384,
        episodic_half_life_seconds: float = 7 * 24 * 3600,
        episodic_embed_fn=None,
        semantic_embed_fn=None,
    ):
        """
        episodic_embed_fn / semantic_embed_fn — optional overrides, mainly
        for injecting a fake embedder in tests so this can run without
        downloading the real sentence-transformers model.
        """
        self.state = short_term.create_initial_state()

        self.episodic_memory = EpisodicMemoryStore(
            half_life_seconds=episodic_half_life_seconds,
            embed_fn=episodic_embed_fn,
        )

        self.semantic_memory = SemanticMemory(
            dimension=embedding_dimension,
            embed_fn=semantic_embed_fn,
        )

    # ------------------------------------------------------------------
    # Short-term memory
    # ------------------------------------------------------------------

    def add_message(self, message: str):
        """Record a message in short-term memory."""
        self.state = short_term.add_message(self.state, message)

    def get_messages(self) -> List[str]:
        """Return all messages recorded so far in this run."""
        return short_term.get_messages(self.state)

    def update_task(self, task: str):
        """Set the task the agent is currently working on."""
        self.state = short_term.update_task(self.state, task)

    def update_status(self, status: str):
        """Set the agent's current status (e.g. 'idle', 'planning')."""
        self.state = short_term.update_status(self.state, status)

    # ------------------------------------------------------------------
    # Episodic memory
    # ------------------------------------------------------------------

    def add_episode(
        self, task: str, summary: str, tools_used: List[str], result: str, importance: float = 1.0
    ) -> EpisodicMemory:
        """Record a completed task as an episode, and return it."""
        return self.episodic_memory.add_episode(
            task=task, summary=summary, tools_used=tools_used, result=result, importance=importance
        )

    def recall_episodes(self, query: str, k: int = 3, alpha: float = 0.7) -> List[Tuple[EpisodicMemory, float]]:
        """Retrieve the k episodes most relevant to `query`, blending
        semantic similarity with decayed memory strength."""
        return self.episodic_memory.search(query, k=k, alpha=alpha)

    def get_episodes(self) -> List[EpisodicMemory]:
        """Return all episodes still remembered (after decay/forgetting)."""
        return self.episodic_memory.all_episodes()

    # ------------------------------------------------------------------
    # Semantic memory
    # ------------------------------------------------------------------

    def remember(self, text: str):
        """Store `text` in semantic memory for later retrieval by meaning."""
        self.semantic_memory.add_memory(text)

    def recall(self, query: str, k: int = 3):
        """Retrieve the k memories most semantically similar to `query`."""
        return self.semantic_memory.search_memory(query, k)

    # ------------------------------------------------------------------
    # Persistence — save/load everything at once
    # ------------------------------------------------------------------

    def save_all(self, directory: str):
        """
        Persist episodic and semantic memory to `directory` (short-term
        memory is intentionally NOT saved — it's meant to reset each run).
        Creates <directory>/episodic.json and <directory>/semantic.{faiss,json}.
        """
        os.makedirs(directory, exist_ok=True)

        self.episodic_memory.save(os.path.join(directory, "episodic.json"))
        self.semantic_memory.save(os.path.join(directory, "semantic"))

    @classmethod
    def load_all(
        cls,
        directory: str,
        embedding_dimension: int = 384,
        episodic_embed_fn=None,
        semantic_embed_fn=None,
    ) -> "MemoryManager":
        """
        Reconstruct a MemoryManager from a directory previously written by
        save_all(). Short-term memory always starts fresh (create_initial_state),
        matching that it's meant to reset each run.
        """
        manager = cls(
            embedding_dimension=embedding_dimension,
            episodic_embed_fn=episodic_embed_fn,
            semantic_embed_fn=semantic_embed_fn,
        )

        episodic_path = os.path.join(directory, "episodic.json")
        semantic_path = os.path.join(directory, "semantic")

        if os.path.exists(episodic_path):
            manager.episodic_memory = EpisodicMemoryStore.load(episodic_path, embed_fn=episodic_embed_fn)

        if os.path.exists(f"{semantic_path}.faiss"):
            manager.semantic_memory = SemanticMemory.load(semantic_path, embed_fn=semantic_embed_fn)

        return manager