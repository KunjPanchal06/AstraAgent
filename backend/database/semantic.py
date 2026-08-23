"""
semantic.py — Semantic memory: embedding model + vector store + retrieval,
all in one self-contained file.

WHAT THIS FILE DOES
--------------------
Semantic memory lets the agent recall things by *meaning* rather than
exact keywords. This single file contains everything needed for that:

1. EMBEDDING — turns text into a 384-dimensional vector using the
   SentenceTransformer model "all-MiniLM-L6-v2" (loaded lazily, so just
   importing this file doesn't trigger a slow model load or need network
   access until you actually embed something).

2. VECTOR STORE — a thin wrapper (_VectorStore) around a FAISS
   IndexFlatL2 index, which does exact nearest-neighbor search using L2
   / Euclidean distance. It also keeps a parallel Python list so each
   vector's index position maps back to the original text.

3. SEMANTIC MEMORY — the public class (SemanticMemory) that ties the two
   together: add_memory(text) embeds and stores text, search_memory(query)
   embeds a query and returns the most similar stored memories.

DATA FLOW
----------
    User text
        ↓
    SemanticMemory.add_memory(text)
        ↓
    create_embedding(text)         → 384-dim vector
        ↓
    _VectorStore.add_vector(vector, text)

    User query
        ↓
    SemanticMemory.search_memory(query)
        ↓
    create_embedding(query)        → 384-dim vector
        ↓
    _VectorStore.search(vector, k)
        ↓
    Return most semantically similar memories

EDGE CASES HANDLED (in _VectorStore.search)
---------------------------------------------
- Empty index (nothing stored yet): returns ([], []) instead of raising.
- k larger than the number of stored vectors: silently clamped to the
  number actually stored.
- Invalid indices: FAISS returns -1 for "no match" slots when there
  aren't enough real matches; these are filtered out rather than being
  misread as memories[-1] (the last stored memory).

TESTING WITHOUT NETWORK ACCESS
--------------------------------
The real embedding model needs to download weights the first time it's
used. To keep this file testable offline, `SemanticMemory` accepts an
`embed_fn` override — pass in a fake embedder for tests, and it defaults
to the real `create_embedding` for normal use.

Fully self-contained — independent of episodic.py. The embedding model
is loaded lazily inside this file; if both this file and episodic.py are
used in the same process, the model ends up loaded twice in memory. This
is the accepted trade-off for keeping the two files fully independent.
"""

import faiss
import numpy as np


# ---------------------------------------------------------------------------
# 1. Embedding — lazy-loaded so importing this module is cheap.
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


def create_embedding(text):
    """Encode text into a 384-dimensional embedding vector."""
    model = _get_model()
    return model.encode(text)


# ---------------------------------------------------------------------------
# 2. Vector store — FAISS index + the memories it maps back to.
# ---------------------------------------------------------------------------

class _VectorStore:
    """
    Internal helper: stores embedding vectors and their associated
    memories, and supports nearest-neighbor search over them using L2
    distance. Not intended to be used directly — SemanticMemory below
    is the public interface.
    """

    def __init__(self, dimension):
        self.index = faiss.IndexFlatL2(dimension)
        self.memories = []

    def add_vector(self, vector, memory):
        """Add an embedding vector and its associated memory to the store."""

        vector = np.array(vector, dtype="float32")
        vector = vector.reshape(1, -1)

        self.index.add(vector)
        self.memories.append(memory)

    def search(self, vector, k=1):
        """
        Find the k memories whose vectors are closest to `vector`.

        Returns (distances, results):
            distances — numpy array of L2 distances for each match found
            results   — list of the corresponding stored memories
        """

        if self.index.ntotal == 0:
            return np.array([]), []

        # Never ask FAISS for more neighbors than are actually stored.
        k = min(k, self.index.ntotal)

        vector = np.array(vector, dtype="float32")
        vector = vector.reshape(1, -1)

        distances, indices = self.index.search(vector, k)

        results = []
        valid_distances = []

        for distance, index in zip(distances[0], indices[0]):
            # FAISS uses -1 to mark "no result" for a slot; skip those
            # instead of treating -1 as a real (last-element) index.
            if index == -1:
                continue

            results.append(self.memories[index])
            valid_distances.append(distance)

        return np.array(valid_distances), results


# ---------------------------------------------------------------------------
# 3. Public interface — SemanticMemory
# ---------------------------------------------------------------------------

class SemanticMemory:
    """Stores free-text memories and retrieves them by semantic similarity."""

    def __init__(self, dimension=384, embed_fn=None):
        self.embed_fn = embed_fn or create_embedding
        self.store = _VectorStore(dimension)

    def add_memory(self, text):
        """Embed `text` and store it in the vector index."""

        vector = self.embed_fn(text)
        self.store.add_vector(vector, text)

    def search_memory(self, query, k=3):
        """
        Return the k memories most semantically similar to `query`.

        Returns (distances, memories). See _VectorStore.search for the
        edge cases handled (empty index, k larger than stored count,
        invalid indices).
        """

        vector = self.embed_fn(query)

        return self.store.search(vector, k)