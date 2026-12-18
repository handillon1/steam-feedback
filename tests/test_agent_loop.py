"""Tests for the agent loop and report, with a scripted fake Gemini client (no API calls, no database)."""
from datetime import datetime, timezone

import pytest

# google-genai is a laptop-only dependency (requirements-dev.txt). The collection workflows run this suite with
# requirements.txt only, before collecting, so these tests must skip there, not fail and stop a collection run.
pytest.importorskip("google.genai")

from google.genai import errors, types  # noqa: E402

from agent import agent as ag  # noqa: E402


def fc(name, **args):
    return types.Part(function_call=types.FunctionCall(name=name, args=args, id=f"id-{name}"))


def reply(*parts):
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model",
                                                                                            parts=list(parts)))])


class FakeClient:
    """Returns scripted responses in order; records every request."""

    def __init__(self, responses):
        self.responses, self.requests = list(responses), []
        self.models = self

    def generate_content(self, model, contents, config):
        self.requests.append(list(contents))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class FakeAudit:
    schema = "audit_fake"

    def __init__(self):
        self.calls = []

    def list_metrics(self):
        return {"metrics": []}

    def get_schema(self, table=None):
        return {"tables": ["reviews"]}

    def run_sql(self, query):
        self.calls.append(("run_sql", query))
        return {"columns": ["n"], "rows": [[3]], "row_count": 1, "truncated": False}

    def recompute_from_raw(self, metric, **kw):
        return {"metric": metric, "rows": []}

    def compare(self, metric, start=None, end=None, appid=None, by_day=False):
        self.calls.append(("compare", metric, appid, by_day))
        if metric == "reviews_per_day" and appid is None:
            return {"metric": metric, "keys_compared": 300, "match": 299, "mismatch": 1, "only_in_db": 0,
                    "only_in_raw": 0, "differences": [{"appid": 730, "db": 512.5, "raw": 506.2, "diff": 6.3}]}
        if appid == 730 and by_day:
            return {"metric": metric, "keys_compared": 70, "match": 69, "mismatch": 1, "only_in_db": 0,
                    "only_in_raw": 0, "differences": [{"appid": 730, "day": "2026-11-10", "db": 450.0,
                                                       "raw": 6.0, "diff": 444.0}]}
        return {"metric": metric, "keys_compared": 300, "match": 300, "mismatch": 0, "only_in_db": 0,
                "only_in_raw": 0, "differences": []}


REPORT = dict(summary="One problem.", findings=[dict(
    appid=730, day="2026-11-10", cause="extra_rows", metrics_affected=["reviews_per_day"],
    explanation="The database has 444 more reviews on that day; 3 rows share an ID.", evidence=["t13", "t14"])])


def script():
    # The overview (list_metrics + 11 compares, t1..t12) is run by code before the first model call.
    return [reply(fc("compare", metric="reviews_per_day", appid=730.0, by_day=True),
                  fc("run_sql", query="SELECT count(*) FROM reviews")),
            reply(fc("submit_report", **REPORT))]


def run(client, tmp_path, **kw):
    return ag.run_agent(FakeAudit(), client, model="fake", rpm=0, log_dir=tmp_path, sleep=lambda s: None, **kw)


def test_loop_runs_tools_and_stops_at_report(tmp_path):
    client = FakeClient(script())
    r = run(client, tmp_path)
    assert r.status == "done" and r.model_calls == 2 and r.tool_calls == 14
    assert r.tool_results["t13"]["args"]["appid"] == 730          # 730.0 from the model becomes an int
    assert r.report["findings"][0]["cause"] == "extra_rows"
    # The first request already holds the overview: list_metrics, 6 game-level and 5 game_day-level compares.
    first = client.requests[0][0].parts[0].text
    assert first.count('"call_id": "t') == 12 and '"mismatch": 1' in first
    by_day = [r["args"]["metric"] for r in r.tool_results.values() if r["args"].get("by_day") and "appid" not in r["args"]]
    assert by_day == [m for m in ag.metrics.METRICS if m != "duplicate_review_ids"]
    # The second request carries the drill-down answers, paired with the model's call ids.
    answers = client.requests[1][-1].parts
    assert len(answers) == 2 and answers[0].function_response.id == "id-compare"
    lines = r.log_path.read_text().splitlines()
    assert len(lines) == 1 + 12 + 2 + 2 + 1   # start, 12 overview tools, 2 model turns, 2 tools, end


def test_budget_ends_run_without_report(tmp_path):
    client = FakeClient([reply(fc("list_metrics")) for _ in range(3)])
    r = run(client, tmp_path, max_calls=3)
    assert r.status == "incomplete" and r.model_calls == 3
    # The last request tells the model it is its last turn.
    assert "last turn" in client.requests[-1][-1].parts[0].text


def test_plain_text_reply_gets_a_nudge(tmp_path):
    client = FakeClient([reply(types.Part(text="All good!")), reply(fc("submit_report", summary="ok", findings=[]))])
    r = run(client, tmp_path)
    assert r.status == "done" and r.report["findings"] == []
    assert "submit_report" in client.requests[1][-1].parts[0].text


def test_unknown_tool_is_an_error_not_a_crash(tmp_path):
    client = FakeClient([reply(fc("drop_tables")), reply(fc("submit_report", summary="ok", findings=[]))])
    r = run(client, tmp_path)
    assert "unknown tool" in r.tool_results["t13"]["result"]["error"] and r.status == "done"


def test_daily_quota_stops_the_run(tmp_path):
    quota = errors.ClientError(429, {"error": {"code": 429, "message": "GenerateRequestsPerDayPerProjectPerModel",
                                               "status": "RESOURCE_EXHAUSTED"}})
    r = run(FakeClient([quota]), tmp_path)
    assert r.status == "quota"


def test_overload_is_retried(tmp_path):
    busy = errors.ServerError(503, {"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}})
    r = run(FakeClient([busy, reply(fc("submit_report", summary="ok", findings=[]))]), tmp_path)
    assert r.status == "done" and r.model_calls == 1


def test_limiter_spaces_calls():
    slept, now = [], [0.0]
    lim = ag.Limiter(5, sleep=lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)), clock=lambda: now[0])
    lim.wait()
    now[0] += 3
    lim.wait()
    assert slept == [pytest.approx(60 / 5 * 1.1 - 3)]


# ---- report ----------------------------------------------------------------------------------------------------

def test_number_check_flags_invented_numbers():
    results = {"t1": {"result": {"differences": [{"db": 450.0, "raw": 6.0, "diff": 444.0}]}}}
    assert ag.unverified_numbers("db 450 vs raw 6, a gap of 444 on 2026-11-10", results) == []
    assert ag.unverified_numbers("about 98.6% of the gap", results) == ["98.6"]


def test_report_status_comes_from_the_log(tmp_path):
    r = run(FakeClient(script()), tmp_path)
    s = ag.metric_status(r)
    assert s["reviews_per_day"] == {"status": "mismatch", "call_id": "t2, t3", "keys": 300, "different": 1,
                                    "days_different": 1}
    assert s["duplicate_review_ids"]["call_id"] == "t12"
    assert s["news_posts"]["status"] == "match"
    path = ag.write_report(r, {730: "Counter-Strike 2"}, tmp_path)
    md = path.read_text()
    assert "Counter-Strike 2 (730), 2026-11-10: extra_rows" in md
    assert "| t13 | compare reviews_per_day | 2026-11-10 | 450.0 | 6.0 | 444.0 |" in md
    assert "Number check" not in md        # 444 and 3 both came from tools


def test_report_without_submission(tmp_path):
    r = ag.Run("audit_x", "fake", datetime.now(timezone.utc), tmp_path / "x.jsonl", status="incomplete")
    md = ag.write_report(r, {}, tmp_path).read_text()
    assert "couldn't check" in md and "No report submitted" in md


def test_status_catches_a_date_shift_that_game_totals_hide(tmp_path):
    # A row moved from one day to the next: game totals match, only the game_day compare differs.
    r = ag.Run("audit_x", "fake", datetime.now(timezone.utc), tmp_path / "x.jsonl")
    same = {"keys_compared": 215, "match": 215, "mismatch": 0, "only_in_db": 0, "only_in_raw": 0}
    r.tool_results = {"t1": {"name": "compare", "args": {"metric": "news_posts"}, "result": same},
                      "t2": {"name": "compare", "args": {"metric": "news_posts", "by_day": True},
                             "result": {**same, "keys_compared": 1329, "match": 1327, "mismatch": 2}}}
    s = ag.metric_status(r)["news_posts"]
    assert s["status"] == "mismatch" and s["different"] == 0 and s["days_different"] == 2
    # A metric whose game_day level was never compared can't be called a match.
    del r.tool_results["t2"]
    assert ag.metric_status(r)["news_posts"]["status"] == "couldn't check"


def test_deadline_and_timeout_are_retried(tmp_path):
    import httpx
    deadline = errors.ServerError(504, {"error": {"code": 504, "message": "Deadline expired",
                                                  "status": "DEADLINE_EXCEEDED"}})
    r = run(FakeClient([deadline, httpx.ReadTimeout("timed out"), reply(fc("submit_report", summary="ok", findings=[]))]),
            tmp_path)
    assert r.status == "done" and r.model_calls == 1
