"""Runs the real embedding model. Skipped unless EMBEDDING_MODEL_DIR holds a copy of it."""
import os

import numpy as np
import pytest

from planner.embed import encode

pytestmark = pytest.mark.skipif(not os.environ.get("EMBEDDING_MODEL_DIR"), reason="no local model")


def test_vectors_fit_the_table_and_rank_by_meaning():
    query, ruins, park = np.array(encode([
        "ancient ruins with a view",
        "The Acropolis is an ancient citadel on a rocky outcrop above Athens.",
        "A shopping centre with a cinema and a car park."]))
    assert len(query) == 384 and np.linalg.norm(query) == pytest.approx(1, abs=1e-5)
    assert query @ ruins > query @ park + 0.1


def test_long_texts_and_batches():
    texts = [f"place {i} " * 400 for i in range(40)]
    vectors = np.array(encode(texts))
    assert vectors.shape == (40, 384)
    # Padding must not change a text's vector.
    alone, padded = encode(["a park"])[0], encode(["a park", "long " * 200])[0]
    assert np.allclose(alone, padded, atol=1e-4)
