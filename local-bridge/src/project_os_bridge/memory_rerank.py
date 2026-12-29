"""Optional, local cross-encoder. Cache public model data only, never inputs or scores."""
import hashlib
import math
from functools import lru_cache
from threading import Lock

from .memory_embeddings import file_identity, open_model_file
from .private_paths import private_directory, private_file

MODEL = "multilingual-reranker-small"
# Horizon-Labs/multilingual-reranker-small at 71cee4be46041e0d204350b57189e5903fe735e1
_FILES = (
    ("tokenizer.json", 34363439, "7925f638b5444897efe3b4608eed56c1652f0ed39c2662c8302de1bc264c6088"),
    ("model.onnx", 268407694, "f913154682468bfe92d6a7e02ed4e994e548c112fddc74452b573b17c949046e"),
)
# Bound CPU, activation memory and simultaneous cold loads on the shared Job host.
_RUN = Lock()
MAX_PAIRS = 16
BATCH_SIZE = 4


def _identity(directory):
    private_directory(directory)
    identities = []
    for name, size, _ in _FILES:
        info = private_file(directory / name)
        if info.st_size != size:
            raise ValueError("INVALID_RERANKER_SIZE")
        identities.append(file_identity(info))
    return tuple(identities)


def _verified(directory, spec, identity):
    name, size, digest = spec
    with open_model_file(directory / name, identity) as source:
        data = source.read(size + 1)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("INVALID_RERANKER_DATA")
    return data


@lru_cache(maxsize=1)
def _load(directory, identities):
    # Pass only the verified bytes to the parsers. Never load model Python or sidecar paths.
    vocabulary, weights = (_verified(directory, spec, identity)
                           for spec, identity in zip(_FILES, identities, strict=True))
    import onnxruntime
    from tokenizers import Padding, Tokenizer, Truncation

    tokenizer = Tokenizer.from_str(vocabulary.decode())
    tokenizer.padding = Padding(pad_id=0, pad_token="<pad>")
    tokenizer.truncation = Truncation(max_length=384)
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = onnxruntime.InferenceSession(weights, options, providers=["CPUExecutionProvider"])
    return tokenizer.compile(), session


def _predict(directory, identity, query, passages):
    tokenizer, session = _load(directory, identity)
    import numpy

    batch = tokenizer.encode_batch([(query, passage) for passage in passages])
    if len(batch) != len(passages):
        raise ValueError("INVALID_RERANKER_BATCH")
    # Padding is on the right. Group by token count after truncation so one long
    # passage does not set the cost of the entire pool. Keep the original order.
    lengths = [sum(item.attention_mask) for item in batch]
    order = sorted(range(len(batch)), key=lengths.__getitem__)
    size = len(batch) if min(lengths) == max(lengths) else BATCH_SIZE
    scores = [0.0] * len(batch)
    for start in range(0, len(batch), size):
        indices = order[start:start + size]
        width = lengths[indices[-1]]
        inputs = {
            "input_ids": numpy.asarray([batch[i].ids[:width] for i in indices], dtype=numpy.int64),
            "attention_mask": numpy.asarray([batch[i].attention_mask[:width] for i in indices], dtype=numpy.int64),
        }
        values = session.run(None, inputs)[0].reshape(-1).tolist()
        if len(values) != len(indices) or not all(math.isfinite(v) for v in values):
            raise ValueError("INVALID_RERANKER_OUTPUT")
        for i, value in zip(indices, values, strict=True):
            scores[i] = value
    return scores


def scores(directory, query, passages):
    if not passages:
        return "unused", []
    if len(passages) > MAX_PAIRS:
        raise ValueError("TOO_MANY_RERANKER_PAIRS")
    try:
        with _RUN:
            identity = _identity(directory)
            values = _predict(directory, identity, query, passages)
            if _identity(directory) != identity:
                raise ValueError("RERANKER_CHANGED")
        return MODEL, values
    except FileNotFoundError:
        return "missing", []
    except (OSError, ValueError):
        return "invalid", []
    except Exception:
        # Native tokenizer and inference backends raise unrelated exception classes.
        # Do not expose untrusted passages in backend diagnostics.
        return "unavailable", []
