"""Pairwise cosine candidate scan with a Cython fast path and Python fallback."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

try:
    from . import _pairwise_c as _accelerator
except (ImportError, OSError):
    _accelerator = None

ACCELERATOR_BACKEND = "cython" if _accelerator is not None else "python"


def _prepare(
    vectors: Sequence[Sequence[float]],
    groups: Sequence[int],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = len(vectors)
    if len(groups) != n:
        raise ValueError("vectors and groups must have the same length")
    if n == 0:
        return (
            np.zeros((0, 0), dtype=np.float64),
            np.zeros(0, dtype=np.int64),
            np.zeros(0, dtype=np.uint8),
        )

    lengths = np.fromiter((len(vector) for vector in vectors), dtype=np.int64, count=n)
    max_length = 0
    for vector in vectors:
        max_length = max(max_length, len(vector))
    matrix = np.zeros((n, max_length), dtype=np.float64)
    for index, vector in enumerate(vectors):
        if len(vector):
            matrix[index, : len(vector)] = vector

    group_array = np.asarray(groups, dtype=np.uint8)
    return matrix, lengths, group_array


def _candidate_pairs_python(
    vectors: Sequence[Sequence[float]],
    groups: Sequence[int],
    threshold: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = len(vectors)
    if len(groups) != n:
        raise ValueError("vectors and groups must have the same length")
    max_pairs = n * (n - 1) // 2
    left = np.empty(max_pairs, dtype=np.int32)
    right = np.empty(max_pairs, dtype=np.int32)
    similarities = np.empty(max_pairs, dtype=np.float64)
    count = 0

    for i in range(n - 1):
        length = len(vectors[i])
        if length <= 0:
            continue
        for j in range(i + 1, n):
            if groups[i] != groups[j] or len(vectors[j]) != length:
                continue
            similarity = sum(a * b for a, b in zip(vectors[i], vectors[j]))
            if similarity >= threshold:
                left[count] = i
                right[count] = j
                similarities[count] = similarity
                count += 1

    return left[:count], right[:count], similarities[:count]


def candidate_pairs(
    vectors: Sequence[Sequence[float]],
    groups: Sequence[int],
    *,
    threshold: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return ``(left_indices, right_indices, similarities)`` for candidate pairs."""
    n = len(vectors)
    if n < 2:
        empty_indices = np.zeros(0, dtype=np.int32)
        return empty_indices, empty_indices.copy(), np.zeros(0, dtype=np.float64)
    if _accelerator is None:
        return _candidate_pairs_python(vectors, groups, threshold)

    matrix, lengths, group_array = _prepare(vectors, groups)
    max_pairs = n * (n - 1) // 2
    left = np.empty((max_pairs, 1), dtype=np.int32)
    right = np.empty((max_pairs, 1), dtype=np.int32)
    similarities = np.empty((max_pairs, 1), dtype=np.float64)

    count = int(
        _accelerator.candidate_pairs_into(
            matrix,
            lengths,
            group_array,
            left,
            right,
            similarities,
            threshold,
        )
    )
    return left[:count, 0], right[:count, 0], similarities[:count, 0]
