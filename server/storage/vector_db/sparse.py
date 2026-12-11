"""Conversion of BGE-M3 sparse weights to Qdrant sparse vectors."""
from qdrant_client.models import SparseVector


def to_qdrant_sparse(sparse_data: dict) -> SparseVector:
    """Convert BGE-M3 lexical weights ({token id: weight}) to a Qdrant sparse vector.

    Keeps only positive weights; token ids may be ints or digit strings, other
    keys are skipped.
    """
    indices = []
    values = []
    for key, value in sparse_data.items():
        if float(value) <= 0:
            continue
        if isinstance(key, str):
            if not key.isdigit():
                continue
            key = int(key)
        indices.append(key)
        values.append(float(value))
    return SparseVector(indices=indices, values=values)
