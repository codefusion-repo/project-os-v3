"""Optional static embeddings. Only the pinned public vocabulary is cached."""
import hashlib
import math
import os
import struct
from functools import lru_cache
from threading import Lock

from .private_paths import private_directory, private_file

MODEL = "potion-multilingual-128M"
_VOCAB = "090a91cb4ec3969e9dd3bf9f0fb4bd88006a857737f4144c64acc03ed13db53b"
_WEIGHTS = "14b5eb39cb4ce5666da8ad1f3dc6be4346e9b2d601c073302fa0a31bf7943397"
_VOCAB_BYTES = 6355735
_WEIGHT_BYTES = 512361560
# This exact safetensors revision has one F32 matrix after its 8 + 80 byte header.
_ROW = struct.Struct("<256f")
_LOAD = Lock()


def file_identity(info):
    return info.st_dev, info.st_ino, info.st_ctime_ns


def open_model_file(path, expected):
    stream = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
    if file_identity(os.fstat(stream.fileno())) != expected:
        stream.close()
        raise ValueError("MODEL_CHANGED")
    return stream


@lru_cache(maxsize=1)
def _vocabulary(directory, identity):
    with open_model_file(directory / "model.safetensors", identity[1]) as weights:
        if hashlib.file_digest(weights, "sha256").hexdigest() != _WEIGHTS:
            raise ValueError("INVALID_MODEL_WEIGHTS")
    with open_model_file(directory / "vocab.txt", identity[0]) as source:
        data = source.read(_VOCAB_BYTES + 1)
    if hashlib.sha256(data).hexdigest() != _VOCAB:
        raise ValueError("INVALID_MODEL_VOCABULARY")
    return {word: 88 + i * _ROW.size for i, word in enumerate(data.decode().split("\n")[:-1])}


def _identity_pair(directory):
    private_directory(directory)
    vocab = private_file(directory / "vocab.txt")
    weights = private_file(directory / "model.safetensors")
    if vocab.st_size != _VOCAB_BYTES or weights.st_size != _WEIGHT_BYTES:
        raise ValueError("INVALID_MODEL_SIZE")
    return file_identity(vocab), file_identity(weights)


def _pieces(words, offsets):
    # Greedy approximation of Unigram. Preserve the word boundary marker.
    for word in words:
        rest = "▁" + word
        while rest:
            for end in range(min(len(rest), 32), 0, -1):
                offset = offsets.get(rest[:end])
                if offset is not None:
                    yield offset
                    rest = rest[end:]
                    break
            else:
                rest = rest[1:]


def _embed(words, offsets, stream):
    vectors = []
    for offset in _pieces(words, offsets):
        stream.seek(offset)
        vectors.append(_ROW.unpack(stream.read(_ROW.size)))
    total = list(map(sum, zip(*vectors)))
    norm = math.hypot(*total)
    return [value / norm for value in total] if norm else []


def similarities(directory, query, documents):
    """Return no semantic scores on missing, untrusted or replaced model data."""
    try:
        identity = _identity_pair(directory)
        # Concurrent cold reads must not each allocate a 500k-token vocabulary.
        with _LOAD:
            offsets = _vocabulary(directory, identity)
        with open_model_file(directory / "model.safetensors", identity[1]) as stream:
            target = _embed(query, offsets, stream)
            scores = []
            for words in documents:
                vector = _embed(words, offsets, stream)
                scores.append(math.sumprod(target, vector) if target and vector else 0.0)
        if _identity_pair(directory) != identity:
            raise ValueError("MODEL_CHANGED")
        return MODEL, scores
    except FileNotFoundError:
        return "missing", []
    except (ValueError, OSError, struct.error):
        return "invalid", []
