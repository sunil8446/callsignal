from datetime import date

from evals.scorer import results_match


def test_ignores_column_names_order_and_extra_columns():
    exp = [["Pharmacy", 0.8123], ["Billing", 0.75]]
    pred = [[0.75, "Billing", 99], [0.812300001, "Pharmacy", 98]]
    assert results_match(exp, pred, ordered=False)


def test_order_matters_when_ordered():
    exp = [["a", 1.0], ["b", 2.0]]
    assert not results_match(exp, [["b", 2.0], ["a", 1.0]], ordered=True)
    assert results_match(exp, [["b", 2.0], ["a", 1.0]], ordered=False)


def test_row_alignment_required():
    # Same column multisets, but values paired differently -> wrong.
    exp = [["a", 1.0], ["b", 2.0]]
    assert not results_match(exp, [["a", 2.0], ["b", 1.0]])


def test_numeric_tolerance_and_dates():
    assert results_match([[date(2026, 10, 1), 395.0]], [["2026-10-01", 395.00001]])
    assert not results_match([[0.80]], [[80.0]])  # ratio vs percent is a different answer
    assert not results_match([[1.0]], [[1.01]])


def test_row_count_and_missing_columns():
    assert not results_match([[1.0], [2.0]], [[1.0]])
    assert not results_match([["a", 1.0], ["b", 2.0]], [["a"], ["b"]])  # missing values on multi-row answers


def test_shape_equivalences():
    from datetime import datetime
    # long vs wide
    assert results_match([[0.775, 0.783]], [["September", 0.775], ["October", 0.783]])
    assert not results_match([[0.775, 0.783]], [["September", 0.783], ["October", 0.775]])
    # identifier-only for a single-row "which" answer
    assert results_match([["Technical Support", 0.0091]], [["Technical Support"]])
    assert not results_match([["Technical Support", 0.0091]], [["Billing"]])
    assert not results_match([["a", 1.0], ["b", 2.0]], [["a"], ["b"]])  # multi-row answers still need values
    # midnight timestamp == date
    assert results_match([[date(2026, 10, 11), 489.85]], [[datetime(2026, 10, 11), 489.85]])
