"""Reference implementation of the JoinConf equations in the project LaTeX.

The implementation intentionally uses plain Python lists.  The Colab notebook
uses the same update order with PyTorch tensors, while this module serves as a
small, independently testable definition of the math.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


Matrix = list[list[float]]
SimilarityTensor = list[list[list[list[float]]]]


@dataclass(frozen=True)
class JoinConfidenceTrace:
    z: float
    L: int
    field_confidences: tuple[Matrix, ...]
    record_confidences: tuple[Matrix, ...]

    @property
    def join_confidence(self) -> Matrix:
        """JoinConf is FieldConf^(L), exactly as defined in the LaTeX."""

        return self.field_confidences[self.L]


def _shape(similarities: SimilarityTensor) -> tuple[int, int, int, int]:
    if not similarities or not similarities[0]:
        raise ValueError("similarities must contain at least one row and field")
    left_rows = len(similarities)
    left_fields = len(similarities[0])
    right_rows = len(similarities[0][0])
    right_fields = len(similarities[0][0][0])
    if min(left_rows, left_fields, right_rows, right_fields) < 1:
        raise ValueError("all similarity tensor dimensions must be positive")
    for left_row in similarities:
        if len(left_row) != left_fields:
            raise ValueError("ragged left-field dimension")
        for left_field in left_row:
            if len(left_field) != right_rows:
                raise ValueError("ragged right-row dimension")
            for right_row in left_field:
                if len(right_row) != right_fields:
                    raise ValueError("ragged right-field dimension")
                if any(not 0.0 <= float(value) <= 1.0 for value in right_row):
                    raise ValueError("similarities must be between zero and one")
    return left_rows, left_fields, right_rows, right_fields


def _matrix_shape(matrix: Sequence[Sequence[float]], rows: int, columns: int, name: str) -> None:
    if len(matrix) != rows or any(len(row) != columns for row in matrix):
        raise ValueError(f"{name} must have shape ({rows}, {columns})")
    if any(not 0.0 <= float(value) <= 1.0 for row in matrix for value in row):
        raise ValueError(f"{name} values must be between zero and one")


def compute_join_confidence(
    similarities: SimilarityTensor,
    field_name_similarities: Sequence[Sequence[float]],
    *,
    z: float,
    L: int = 2,
    record_name_similarities: Sequence[Sequence[float]] | None = None,
) -> JoinConfidenceTrace:
    """Apply FieldConf/RecordConf updates and return FieldConf^(L).

    Tensor indexing is ``[left_row][left_field][right_row][right_field]``.
    Every denominator and update dependency mirrors the source LaTeX.
    """

    if z < 1:
        raise ValueError("z must be greater than or equal to one")
    if L < 1:
        raise ValueError("L must be at least one")
    left_rows, left_fields, right_rows, right_fields = _shape(similarities)
    _matrix_shape(field_name_similarities, left_fields, right_fields, "field_name_similarities")
    if record_name_similarities is None:
        record_name_similarities = [
            [0.0 for _ in range(right_rows)] for _ in range(left_rows)
        ]
    _matrix_shape(record_name_similarities, left_rows, right_rows, "record_name_similarities")

    field_denominator = left_rows * right_rows + 1
    record_denominator = left_fields * right_fields + 1

    field_zero: Matrix = []
    for left_field in range(left_fields):
        output_row: list[float] = []
        for right_field in range(right_fields):
            total = float(field_name_similarities[left_field][right_field])
            total += sum(
                float(similarities[left_row][left_field][right_row][right_field])
                for left_row in range(left_rows)
                for right_row in range(right_rows)
            )
            output_row.append(total / field_denominator)
        field_zero.append(output_row)

    field_levels: list[Matrix] = [field_zero]
    record_levels: list[Matrix] = []
    for level in range(L):
        active_field = field_levels[level]
        record_level: Matrix = []
        for left_row in range(left_rows):
            output_row = []
            for right_row in range(right_rows):
                total = float(record_name_similarities[left_row][right_row])
                total += sum(
                    (
                        float(similarities[left_row][left_field][right_row][right_field])
                        * active_field[left_field][right_field]
                    )
                    ** z
                    for left_field in range(left_fields)
                    for right_field in range(right_fields)
                )
                output_row.append(total / record_denominator)
            record_level.append(output_row)
        record_levels.append(record_level)

        next_field: Matrix = []
        for left_field in range(left_fields):
            output_row = []
            for right_field in range(right_fields):
                total = float(field_name_similarities[left_field][right_field])
                total += sum(
                    (
                        float(similarities[left_row][left_field][right_row][right_field])
                        * record_level[left_row][right_row]
                    )
                    ** z
                    for left_row in range(left_rows)
                    for right_row in range(right_rows)
                )
                output_row.append(total / field_denominator)
            next_field.append(output_row)
        field_levels.append(next_field)

    return JoinConfidenceTrace(
        z=float(z),
        L=L,
        field_confidences=tuple(field_levels),
        record_confidences=tuple(record_levels),
    )
