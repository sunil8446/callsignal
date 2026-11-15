"""Result-set comparison for execution accuracy.

A prediction is correct when, for every EXPECTED column, there is a distinct
PREDICTED column holding the same values, row for row (column names and column
order are ignored; extra predicted columns are allowed). Rows are compared as a
multiset unless the question is `ordered`. Numbers match within a relative
tolerance; dates/timestamps compare by ISO string (a midnight timestamp equals its date).

Two shape equivalences are accepted, both decided by rule rather than per question
(added after inspecting v1 outputs; every saved run is re-scored with them):
  * long vs wide: a 1-row expected answer with k values may come back as k rows
    with those values in one column, in order ("Compare X in Sept and Oct");
  * identifier-only: a 1-row expected answer whose first column identifies the
    answer ("Which queue ...?") may come back as that identifier alone.
"""

from __future__ import annotations

import itertools
import math
from datetime import date, datetime
from decimal import Decimal

REL_TOL = 1e-4
ABS_TOL = 1e-6


def _norm(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float, Decimal)):
        f = float(v)
        return round(f, 9) if math.isfinite(f) else None
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == datetime.min.time() else v.isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    s = str(v)
    # ISO-looking date strings and dates compare equal
    return s[:10] if len(s) >= 10 and s[4] == "-" and s[7] == "-" and s[10:].strip(" 0:") == "" else s


def _eq(a, b) -> bool:
    if a is None or b is None:
        return a is b
    if isinstance(a, float) or isinstance(b, float):
        try:
            return math.isclose(float(a), float(b), rel_tol=REL_TOL, abs_tol=ABS_TOL)
        except (TypeError, ValueError):
            return False
    return a == b


def _col_key(col: list) -> list:
    return sorted(col, key=lambda x: (x is None, str(type(x)), x if x is not None else 0))


def _cols_equal(a: list, b: list, ordered: bool) -> bool:
    if len(a) != len(b):
        return False
    if not ordered:
        a, b = _col_key(a), _col_key(b)
    return all(_eq(x, y) for x, y in zip(a, b))


def _rows_match(exp_rows: list[tuple], pred_rows: list[tuple], ordered: bool) -> bool:
    if ordered:
        return all(all(_eq(x, y) for x, y in zip(r1, r2)) for r1, r2 in zip(exp_rows, pred_rows))
    remaining = list(pred_rows)
    for r in exp_rows:
        for i, p in enumerate(remaining):
            if all(_eq(x, y) for x, y in zip(r, p)):
                del remaining[i]
                break
        else:
            return False
    return True


def results_match(expected: list[list], predicted: list[list], ordered: bool = False) -> bool:
    if expected and predicted and len(expected) == 1 and _shape_equivalent(expected[0], predicted):
        return True
    if len(expected) != len(predicted):
        return False
    if not expected:
        return True
    exp = [[_norm(v) for v in r] for r in expected]
    pred = [[_norm(v) for v in r] for r in predicted]
    n_exp, n_pred = len(exp[0]), len(pred[0])
    if n_pred < n_exp:
        return False
    exp_cols = [[r[i] for r in exp] for i in range(n_exp)]
    pred_cols = [[r[j] for r in pred] for j in range(n_pred)]
    candidates = [[j for j in range(n_pred) if _cols_equal(exp_cols[i], pred_cols[j], ordered)] for i in range(n_exp)]
    if any(not c for c in candidates):
        return False
    # Try column assignments (tiny search space in practice) and confirm rows align.
    for assign in itertools.product(*candidates):
        if len(set(assign)) != n_exp:
            continue
        exp_rows = [tuple(r) for r in exp]
        pred_rows = [tuple(r[j] for j in assign) for r in pred]
        if _rows_match(exp_rows, pred_rows, ordered):
            return True
    return False


def _shape_equivalent(exp_row: list, predicted: list[list]) -> bool:
    exp_row = [_norm(v) for v in exp_row]
    pred = [[_norm(v) for v in r] for r in predicted]
    # identifier-only: one row, one column, equal to the expected first column
    if len(pred) == 1 and len(pred[0]) == 1 and len(exp_row) > 1 and isinstance(exp_row[0], str):
        return _eq(exp_row[0], pred[0][0])
    # long vs wide: k expected values == one predicted column over k rows, in order
    if len(exp_row) > 1 and len(pred) == len(exp_row) and all(isinstance(v, float) for v in exp_row):
        for j in range(len(pred[0])):
            if all(_eq(exp_row[i], pred[i][j]) for i in range(len(pred))):
                return True
    return False
