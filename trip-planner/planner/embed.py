"""The embedding model, loaded once on first use.

Same all-MiniLM-L6-v2 model as the weather app, run with ONNX Runtime instead of
sentence-transformers, because PyTorch makes the app install very slow.
"""

import logging
import os
from functools import lru_cache

import numpy as np

from planner.store import EMBEDDING_MODEL

log = logging.getLogger("trip-planner")

# A fixed version of the model files, so a later change to them cannot reach the app.
REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
MAX_TOKENS = 256      # the model's own limit
BATCH = 32


class EmbeddingError(RuntimeError):
    """The model could not be downloaded. The message is safe to show."""


def _model_file(name):
    folder = os.environ.get("EMBEDDING_MODEL_DIR")     # a local copy, for offline use
    if folder:
        return os.path.join(folder, os.path.basename(name))
    from huggingface_hub import hf_hub_download
    try:
        return hf_hub_download(EMBEDDING_MODEL, name, revision=REVISION)
    except Exception as err:      # many network and Hugging Face errors mean the same here
        log.exception("Model download failed")
        raise EmbeddingError("The place search model could not be downloaded from Hugging Face.") from err


@lru_cache(maxsize=1)
def _load():
    import onnxruntime
    from tokenizers import Tokenizer
    tokenizer = Tokenizer.from_file(_model_file("tokenizer.json"))
    tokenizer.enable_truncation(MAX_TOKENS)
    tokenizer.enable_padding()
    session = onnxruntime.InferenceSession(_model_file("onnx/model.onnx"),
                                           providers=["CPUExecutionProvider"])
    return tokenizer, session


def _encode_batch(texts):
    tokenizer, session = _load()
    encoded = tokenizer.encode_batch(texts)
    ids = np.array([e.ids for e in encoded], dtype=np.int64)
    mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
    tokens = session.run(None, {"input_ids": ids, "attention_mask": mask,
                                "token_type_ids": np.zeros_like(ids)})[0]
    # The model's documented recipe: average the real tokens, then scale to length 1.
    weights = mask[..., None].astype(np.float32)
    vectors = (tokens * weights).sum(axis=1) / weights.sum(axis=1)
    return (vectors / np.linalg.norm(vectors, axis=1, keepdims=True)).tolist()


def encode(texts):
    texts = list(texts)
    return [v for i in range(0, len(texts), BATCH) for v in _encode_batch(texts[i:i + BATCH])]
