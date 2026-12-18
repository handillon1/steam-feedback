"""Tests for the evaluation scoring rules (agent/evaluate.py), on synthetic runs."""
from agent import evaluate as ev

ERRORS = [
    {"id": "E01", "kind": "duplicate_reviews", "appid": 1, "day": "2026-11-01", "cause": "extra_rows"},
    {"id": "E02", "kind": "shift_reviews", "appid": 2, "day": "2026-11-05", "cause": "wrong_date"},
    {"id": "E03", "kind": "flip_voted_up", "appid": 3, "day": "2026-11-09", "cause": "wrong_value"},
]


def run(findings, status="done", tools=None):
    return {"status": status, "report": {"findings": findings}, "tools": tools or {}}


def f(appid, day, cause, explanation=""):
    return {"appid": appid, "day": day, "cause": cause, "explanation": explanation}


def test_catches_causes_false_alarms_and_repeats():
    s = ev.score(run([f(1, "2026-11-01", "extra_rows"),
                      f(2, "2026-11-06", "missing_rows"),      # a shift found on the next day: caught, wrong cause
                      f(2, "2026-11-05", "wrong_date"),        # same error again: a repeat
                      f(4, "2026-11-01", "other")]), ERRORS)   # matches nothing: a false alarm
    assert s["caught"] == ["E01", "E02"] and s["cause_correct"] == 1
    assert s["repeats"] == 1 and s["false_alarms"] == [{"appid": 4, "day": "2026-11-01", "cause": "other"}]


def test_wrong_day_is_not_a_catch():
    s = ev.score(run([f(3, "2026-11-10", "wrong_value")]), ERRORS)   # only shifts accept the next day
    assert s["caught"] == [] and len(s["false_alarms"]) == 1


def test_incomplete_run_scores_as_finding_nothing():
    s = ev.score(run([f(1, "2026-11-01", "extra_rows")], status="incomplete"), ERRORS)
    assert s["caught"] == [] and s["findings"] == 0


def test_clean_copy_every_finding_is_a_false_alarm():
    assert len(ev.score(run([f(1, "2026-11-01", "extra_rows")]), [])["false_alarms"]) == 1


def test_unverified_numbers_and_overview():
    tools = {"t2": {"by": "code", "name": "compare", "result": {"differences": [
        {"appid": 2, "day": "2026-11-06", "db": 9.0, "raw": 8.0, "diff": 1.0}]}}}
    s = ev.score(run([f(2, "2026-11-05", "wrong_date", "db 9 vs raw 8, about 12.5% off")], tools=tools), ERRORS)
    assert s["unverified_numbers"] == 1          # 12.5 came from no tool
    assert s["shown_by_overview"] == ["E02"]     # the shift's next day counts


def test_spread():
    assert ev.spread([10, 12, 14]) == "12.0 (range 10-14)"
    assert ev.spread([7]) == "7 (single run)"
