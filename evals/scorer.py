"""Result-set comparison for execution accuracy.

A prediction is correct when, for every EXPECTED column, there is a distinct
PREDICTED column holding the same values, row for row (column names and column
order are ignored; extra predicted columns are allowed). Rows are compared as a
multiset unless the question is `ordered`. Numbers match within a relative
tolerance; dates/timestamps compare by ISO string.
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
        return v.isoformat(sep=" ")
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
