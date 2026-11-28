"""Bounded exact-input CTC reuse. Original normalization/padding and decoder stay in place."""

import hashlib
import threading
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np


@dataclass
class CompactCTC:
    tokens: np.ndarray
    scores: np.ndarray

    def argmax(self, axis):
        if axis != 2:
            raise ValueError("Unsupported CTC axis")
        return self.tokens

    def max(self, axis):
        if axis != 2:
            raise ValueError("Unsupported CTC axis")
        return self.scores


class ExactCTCSession:
    def __init__(self, session, max_bytes=16 * 1024**2, max_rows=512):
        if max_bytes <= 0 or max_rows <= 0:
            raise ValueError("Bounded OCR cache required")
        self.session, self.max_bytes, self.max_rows = session, max_bytes, max_rows
        self.lock = threading.RLock()
        self.cache = OrderedDict()
        self.bytes = self.hits = self.misses = self.calls = self.peak_bytes = 0

    def __getattr__(self, name):
        return getattr(self.session, name)

    def clear(self):
        with self.lock:
            self.cache.clear()
            self.bytes = 0

    def stats(self):
        with self.lock:
            return dict(
                hits=self.hits,
                misses=self.misses,
                calls=self.calls,
                cached_bytes=self.bytes,
                peak_bytes=self.peak_bytes,
                cached_rows=len(self.cache),
            )

    def __call__(self, tensor):
        if tensor.ndim != 4 or tensor.dtype != np.float32 or len(tensor) == 0:
            return self.session(tensor)
        with self.lock:
            keys = [
                hashlib.sha256(str((row.dtype.str, row.shape)).encode() + row.tobytes()).digest()
                for row in tensor
            ]
            found, missing = {}, []
            for index, key in enumerate(keys):
                if key in self.cache:
                    self.hits += 1
                    self.cache.move_to_end(key)
                    found[index] = self.cache[key]
                else:
                    self.misses += 1
                    missing.append(index)
            if missing:
                # Every row keeps the original batch's padded width. Packing
                # misses changes N only; it does not rerun the upstream resizer.
                predictions = self.session(tensor[missing])
                self.calls += 1
                tokens, scores = predictions.argmax(axis=2), predictions.max(axis=2)
                for offset, index in enumerate(missing):
                    value = (tokens[offset].copy(), scores[offset].copy())
                    found[index] = value
                    size = sum(item.nbytes for item in value)
                    key = keys[index]
                    if size <= self.max_bytes:
                        if key in self.cache:
                            self.bytes -= sum(item.nbytes for item in self.cache.pop(key))
                        self.cache[key] = value
                        self.bytes += size
                        while len(self.cache) > self.max_rows or self.bytes > self.max_bytes:
                            _, removed = self.cache.popitem(last=False)
                            self.bytes -= sum(item.nbytes for item in removed)
                        self.peak_bytes = max(self.peak_bytes, self.bytes)
            return CompactCTC(
                np.stack([found[i][0] for i in range(len(tensor))]),
                np.stack([found[i][1] for i in range(len(tensor))]),
            )
