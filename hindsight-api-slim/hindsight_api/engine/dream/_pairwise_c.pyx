# cython: language_level=3, boundscheck=False, wraparound=False, initializedcheck=False, cdivision=True
"""No-GIL pairwise cosine candidate scan for Dream clustering."""

from libc.stdint cimport int32_t, int64_t


def candidate_pairs_into(
    const double[:, ::1] vectors,
    const int64_t[:] lengths,
    const unsigned char[:] groups,
    int32_t[:, ::1] out_left,
    int32_t[:, ::1] out_right,
    double[:, ::1] out_similarity,
    double threshold,
):
    """Fill pairwise candidate arrays and return the number of candidates written.

    Vectors of different dimensions are not comparable under the scanner's
    existing contract, so those pairs are skipped rather than partially dotted.
    """
    cdef Py_ssize_t n = vectors.shape[0]
    cdef Py_ssize_t dimension = vectors.shape[1]
    cdef Py_ssize_t i
    cdef Py_ssize_t j
    cdef Py_ssize_t k
    cdef int64_t length
    cdef int32_t count = 0
    cdef double similarity

    if lengths.shape[0] != n or groups.shape[0] != n:
        raise ValueError("vectors, lengths, and groups must have the same row count")
    if out_left.shape[0] != out_right.shape[0] or out_left.shape[0] != out_similarity.shape[0]:
        raise ValueError("candidate output arrays must have the same length")

    with nogil:
        for i in range(n - 1):
            length = lengths[i]
            if length <= 0 or length > dimension:
                continue
            for j in range(i + 1, n):
                if groups[i] != groups[j] or lengths[j] != length:
                    continue
                similarity = 0.0
                for k in range(length):
                    similarity += vectors[i, k] * vectors[j, k]
                if similarity >= threshold:
                    if count >= out_left.shape[0]:
                        with gil:
                            raise RuntimeError("candidate output capacity was exhausted")
                    out_left[count, 0] = <int32_t>i
                    out_right[count, 0] = <int32_t>j
                    out_similarity[count, 0] = similarity
                    count += 1

    return count
