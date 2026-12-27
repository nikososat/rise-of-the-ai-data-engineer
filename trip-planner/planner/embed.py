"""The embedding model, loaded once on first use. Same model as the weather app."""

from functools import lru_cache

from planner.store import EMBEDDING_MODEL


@lru_cache(maxsize=1)
def _model():
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(EMBEDDING_MODEL)


def encode(texts):
    return _model().encode(list(texts)).tolist()
