"""The metric agent: a Gemini function-calling loop over the tools in agent/tools.py.

    python -m agent.agent                          # audits audit_clean
    python -m agent.agent --schema audit_test --max-calls 10

The model plans and explains; the tools compute every number. The loop:
1. send the conversation to Gemini;
0. code runs the full-window compare for every metric and puts the results in the first message (prompt v2);
2. run every tool call in its reply (it may ask for several at once) and send the results back;
3. repeat until it calls submit_report, or the model-call budget runs out.

Every model turn and tool call goes to agent/logs/run_<time>.jsonl. The Markdown report (agent/reports/) is written by
code from that log: each metric's status comes from the logged compare results, the numbers shown for a finding are
copied from the tool results it cites, and any number in the model's text that no tool returned is flagged.

Free-tier Gemini allows about 5 calls a minute and 20 a day per model (D22), so calls are spaced 13 seconds apart, a
run is capped at --max-calls model calls (default 6), and the prompt asks for parallel tool calls.
"""
import argparse
import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from agent import metrics, prompts
from agent.config import LOGS, REPORTS

MODEL = os.environ.get("AGENT_MODEL", "gemini-3.6-flash")   # the adopted model for the patch classifier (D22)
MAX_MODEL_CALLS = 6      # v2: a clean run needs 1, a run with a few problems about 3
MAX_TOOL_CALLS = 80
RPM = 5
RETRYABLE = {429, 500, 503, 504}   # 504: Google's deadline expired (first v3 run, 12-17)
CAUSES = ["extra_rows", "missing_rows", "wrong_date", "wrong_value", "coverage", "other"]

_METRIC_PROP = {"type": "string", "enum": list(metrics.METRICS), "description": "Metric name from list_metrics."}
_WINDOW_PROPS = {
    "start": {"type": "string", "description": "First UTC day, YYYY-MM-DD. Default: the audit window's start."},
    "end": {"type": "string", "description": "Day after the last UTC day, YYYY-MM-DD (half-open). Default: the "
                                             "audit window's end; never later."},
    "appid": {"type": "integer", "description": "One game only."},
    "by_day": {"type": "boolean", "description": "One row per game-day instead of per game. Default false."},
}
TOOL_DECLARATIONS = [
    {"name": "list_metrics", "description": "The metrics to audit, their definitions and levels, and the audit window.",
     "parameters_json_schema": {"type": "object", "properties": {}}},
    {"name": "get_schema", "description": "Columns and types of a table in the audit copy; omit table to list tables.",
     "parameters_json_schema": {"type": "object", "properties": {"table": {"type": "string"}}}},
    {"name": "run_sql", "description": "One read-only SELECT on the audit copy (tables unqualified). At most 200 "
                                       "rows, 10-second timeout. Returns columns and rows, or an error to fix.",
     "parameters_json_schema": {"type": "object", "properties": {"query": {"type": "string"}},
                                "required": ["query"]}},
    {"name": "recompute_from_raw", "description": "The metric recounted from the raw files only (upstream side).",
     "parameters_json_schema": {"type": "object", "properties": {"metric": _METRIC_PROP, **_WINDOW_PROPS},
                                "required": ["metric"]}},
    {"name": "compare", "description": "The metric from the database and from the raw files, joined key by key. "
                                       "Returns counts of match / mismatch / only_in_db / only_in_raw and the largest "
                                       "differences (diff = db - raw).",
     "parameters_json_schema": {"type": "object", "properties": {"metric": _METRIC_PROP, **_WINDOW_PROPS},
                                "required": ["metric"]}},
    {"name": "submit_report", "description": "Your final answer. Call exactly once, at the end.",
     "parameters_json_schema": {
         "type": "object",
         "properties": {
             "summary": {"type": "string", "description": "Two or three sentences: what matched, what didn't."},
             "findings": {"type": "array", "description": "One per underlying problem (game, day, cause). Empty if "
                                                          "everything matches.",
                          "items": {"type": "object", "properties": {
                              "appid": {"type": "integer"},
                              "day": {"type": "string", "description": "UTC day, YYYY-MM-DD, where the raw files "
                                                                       "have the affected rows."},
                              "cause": {"type": "string", "enum": CAUSES},
                              "metrics_affected": {"type": "array", "items": _METRIC_PROP},
                              "explanation": {"type": "string", "description": "What the tools showed. Numbers only "
                                                                               "as tools returned them."},
                              "evidence": {"type": "array", "items": {"type": "string"},
                                           "description": "call_id of each tool result relied on."}},
                              "required": ["appid", "day", "cause", "metrics_affected", "explanation", "evidence"]}},
             "unresolved": {"type": "array", "items": {"type": "string"},
                            "description": "Differences you saw but could not locate or explain."}},
         "required": ["summary", "findings"]}},
]


class DailyQuotaError(RuntimeError):
    pass


@dataclass
class Run:
    schema: str
    model: str
    started: datetime
    log_path: Path
    model_calls: int = 0
    tool_calls: int = 0
    status: str = "running"            # done, incomplete (no report), quota, error
    report: dict | None = None
    tool_results: dict = field(default_factory=dict)   # call_id -> {"name", "args", "result"}
    seconds: float = 0.0
    tokens: int = 0

    def log(self, event: str, **data):
        rec = {"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": event, **data}
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")


def _clean_args(args) -> dict:
    """Gemini sends JSON numbers; integers can arrive as floats (730.0)."""
    out = {}
    for k, v in dict(args or {}).items():
        if k == "appid" and v is not None:
            v = int(v)
        out[k] = v
    return out


def dispatch(audit, name: str, args: dict) -> dict:
    tools = {"list_metrics": audit.list_metrics, "get_schema": audit.get_schema, "run_sql": audit.run_sql,
             "recompute_from_raw": audit.recompute_from_raw, "compare": audit.compare}
    if name not in tools:
        return {"error": f"unknown tool {name!r}"}
    try:
        return tools[name](**args)
    except TypeError as e:
        return {"error": f"bad arguments for {name}: {e}"}
    except Exception as e:   # a tool bug must not end the run; the model sees the error and the log keeps it
        return {"error": f"{type(e).__name__}: {e}"}


class Limiter:
    """Spaces model calls at least `gap` seconds apart (free tier: 5 a minute)."""

    def __init__(self, rpm: int, sleep=time.sleep, clock=time.monotonic):
        self.gap = 60 / rpm * 1.1 if rpm else 0
        self.sleep, self.clock, self.last = sleep, clock, None

    def wait(self):
        if self.last is not None:
            left = self.gap - (self.clock() - self.last)
            if left > 0:
                self.sleep(left)
        self.last = self.clock()


def call_model(client, model, contents, config, limiter: Limiter, sleep=time.sleep, attempts=5):
    """One generate_content call with spacing and retries for overload (503) and per-minute limits (429)."""
    import httpx
    from google.genai import errors
    for attempt in range(attempts):
        limiter.wait()
        try:
            return client.models.generate_content(model=model, contents=contents, config=config)
        except (errors.APIError, httpx.TimeoutException) as e:
            code = getattr(e, "code", "timeout")   # httpx timeouts: our own 180-second limit ran out
            if code == 429 and "PerDay" in str(e):
                raise DailyQuotaError(f"daily quota for {model} reached; rerun after midnight Pacific") from e
            if (code != "timeout" and code not in RETRYABLE) or attempt == attempts - 1:
                raise
            wait = min(60, 5 * 2 ** attempt)
            print(f"  Gemini {code}; retrying in {wait} s (attempt {attempt + 2}/{attempts})", flush=True)
            sleep(wait)


def _config():
    from google.genai import types
    return types.GenerateContentConfig(
        system_instruction=prompts.SYSTEM,
        tools=[types.Tool(function_declarations=[types.FunctionDeclaration(**d) for d in TOOL_DECLARATIONS])],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )


def run_agent(audit, client, model: str = MODEL, max_calls: int = MAX_MODEL_CALLS, rpm: int = RPM,
              log_dir: Path = LOGS, sleep=time.sleep) -> Run:
    from google.genai import types
    log_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc)
    run = Run(audit.schema, model, started, log_dir / f"run_{started:%Y%m%dT%H%M%SZ}_{audit.schema}.jsonl")
    run.log("start", schema=audit.schema, model=model, prompt_version=prompts.PROMPT_VERSION, max_calls=max_calls)
    t0 = time.monotonic()
    config, limiter = _config(), Limiter(rpm, sleep)
    print(f"auditing {audit.schema} with {model}; up to {max_calls} model calls, spaced "
          f"{limiter.gap:.0f} s apart. Each line below is one model reply.", flush=True)
    # The overview pass is mechanical, so code runs it (prompts v2, v3): list_metrics, then each metric's full-window
    # compare at game level and, where it has one, game_day level (a row moved between days leaves game totals
    # unchanged). Logged like any tool call. The model starts from these results and spends its turns investigating.
    overview = []
    planned = [("list_metrics", {})] + [("compare", {"metric": m, **({"by_day": True} if level == "game_day" else {})})
                                        for m, spec in metrics.METRICS.items() for level in spec["levels"]]
    for name, args in planned:
        run.tool_calls += 1
        call_id = f"t{run.tool_calls}"
        result = {"call_id": call_id, **dispatch(audit, name, args)}
        run.tool_results[call_id] = {"name": name, "args": args, "result": result}
        run.log("tool", call_id=call_id, name=name, args=args, result=result, by="code")
        overview.append(result)
    compares = [r for r in overview if "keys_compared" in r]
    different = sum(1 for r in compares if r.get("mismatch") or r.get("only_in_db") or r.get("only_in_raw"))
    print(f"[{time.monotonic() - t0:5.0f}s] overview: {len(compares)} compares (6 metrics, game and game_day level), "
          f"{different} with differences", flush=True)
    contents = [types.Content(role="user", parts=[types.Part(text=prompts.TASK + json.dumps(overview, indent=1))])]
    try:
        while run.model_calls < max_calls and run.report is None:
            if run.model_calls == max_calls - 1:
                contents.append(types.Content(role="user", parts=[types.Part(text=prompts.LAST_TURN)]))
            resp = call_model(client, model, contents, config, limiter, sleep)
            run.model_calls += 1
            usage = getattr(resp, "usage_metadata", None)
            run.tokens += getattr(usage, "total_token_count", 0) or 0
            content = resp.candidates[0].content if resp.candidates else None
            parts = (content.parts or []) if content else []
            calls = [p.function_call for p in parts if p.function_call]
            text = "".join(p.text for p in parts if getattr(p, "text", None) and not getattr(p, "thought", False))
            run.log("model", turn=run.model_calls, text=text,
                    calls=[{"name": c.name, "args": dict(c.args or {})} for c in calls],
                    tokens=getattr(usage, "total_token_count", None))
            print(f"[{time.monotonic() - t0:5.0f}s] model call {run.model_calls}/{max_calls}: "
                  + (", ".join(c.name for c in calls) or "text only"), flush=True)
            if content is not None:
                contents.append(content)   # unchanged, so thought signatures go back to the model
            if not calls:
                contents.append(types.Content(role="user", parts=[types.Part(text=prompts.NUDGE)]))
                continue
            replies = []
            for c in calls:
                args = _clean_args(c.args)
                if c.name == "submit_report":
                    run.report = args
                    result = {"ok": True}
                elif run.tool_calls >= MAX_TOOL_CALLS:
                    result = {"error": f"tool-call budget ({MAX_TOOL_CALLS}) used up; call submit_report"}
                else:
                    run.tool_calls += 1
                    call_id = f"t{run.tool_calls}"
                    result = {"call_id": call_id, **dispatch(audit, c.name, args)}
                    run.tool_results[call_id] = {"name": c.name, "args": args, "result": result}
                    run.log("tool", call_id=call_id, name=c.name, args=args, result=result)
                # Echo the call's id when Gemini sends one, so parallel calls and their answers pair up.
                replies.append(types.Part(function_response=types.FunctionResponse(
                    name=c.name, response=result, id=getattr(c, "id", None))))
            contents.append(types.Content(role="user", parts=replies))
        run.status = "done" if run.report is not None else "incomplete"
    except DailyQuotaError as e:
        run.status = "quota"
        run.log("error", error=str(e))
    except Exception as e:
        run.status = "error"
        run.log("error", error=f"{type(e).__name__}: {e}")
    run.seconds = round(time.monotonic() - t0, 1)
    run.log("end", status=run.status, model_calls=run.model_calls, tool_calls=run.tool_calls, seconds=run.seconds,
            tokens=run.tokens, report=run.report)
    return run


# ---- report ----------------------------------------------------------------------------------------------------

_NUM = re.compile(r"(?<![\w.-])-?\d+(?:\.\d+)?(?![\w.])")


def _numbers_in(obj) -> set[str]:
    """Every number in a tool result, in the forms a model might copy it (as given, and rounded)."""
    found = set()

    def walk(v):
        if isinstance(v, bool) or v is None:
            return
        if isinstance(v, (int, float)):
            f = float(v)
            found.add(str(v))
            if f.is_integer():
                found.add(str(int(f)))
            for dp in range(1, 5):
                found.add(f"{f:.{dp}f}")
                found.add(f"{abs(f):.{dp}f}")
            found.add(str(abs(int(f))) if f.is_integer() else str(abs(f)))
        elif isinstance(v, str):
            found.update(_NUM.findall(v))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)

    walk(obj)
    return found


def unverified_numbers(text: str, tool_results: dict, allowed: set[str] = frozenset()) -> list[str]:
    """Numbers in the model's text that no tool returned. Dates (2026-11-10) and the finding's own appid are skipped."""
    known = _numbers_in([r["result"] for r in tool_results.values()]) | set(allowed)
    text = re.sub(r"\d{4}-\d{2}-\d{2}", " ", text)
    return [n for n in _NUM.findall(text) if n not in known and n.lstrip("-") not in known]


def metric_status(run: Run) -> dict[str, dict]:
    """Per metric, from the logged full-window compares (no appid, default dates): games compared and games different
    come from the game level; the status is mismatch if the game or the game_day level shows any difference, and
    "couldn't check" until every level the metric has was compared."""
    found = {}
    for call_id, r in run.tool_results.items():
        a, res = r["args"], r["result"]
        if (r["name"] == "compare" and a.get("metric") in metrics.METRICS and not a.get("appid")
                and not a.get("start") and not a.get("end") and "error" not in res):
            level = "game_day" if a.get("by_day") else "game"
            found.setdefault(a["metric"], {}).setdefault(level, (call_id, res))
    out = {}
    for m, spec in metrics.METRICS.items():
        levels = found.get(m, {})
        if set(spec["levels"]) - set(levels):
            out[m] = {"status": "couldn't check", "call_id": None}
            continue
        bad = {lv: res["mismatch"] + res["only_in_db"] + res["only_in_raw"] for lv, (_, res) in levels.items()}
        out[m] = {"status": "mismatch" if any(bad.values()) else "match",
                  "call_id": ", ".join(levels[lv][0] for lv in spec["levels"]),
                  "keys": levels["game"][1]["keys_compared"], "different": bad["game"],
                  "days_different": bad.get("game_day", "")}
    return out


def _evidence_rows(finding: dict, run: Run) -> list[str]:
    """Table rows copied from the cited tool results: compare differences for this game (and day)."""
    rows = []
    for cid in finding.get("evidence", []):
        r = run.tool_results.get(cid)
        if r is None:
            rows.append(f"| {cid} | (no such tool call) | | | | |")
            continue
        if r["name"] == "compare" and "differences" in r["result"]:
            for d in r["result"]["differences"]:
                if d.get("appid") == finding["appid"] and (d.get("day") in (None, finding["day"])
                                                            or r["args"].get("by_day")):
                    rows.append(f"| {cid} | compare {r['args'].get('metric')} | {d.get('day') or 'window'} | "
                                f"{d.get('db')} | {d.get('raw')} | {d.get('diff')} |")
        elif r["name"] == "run_sql":
            q = r["args"].get("query", "").replace("|", "\\|").replace("\n", " ")
            res = r["result"]
            shown = res.get("error") or f"{res.get('row_count')} rows: {json.dumps(res.get('rows', [])[:3])}"
            rows.append(f"| {cid} | run_sql `{q[:120]}` | | {shown[:120]} | | |")
    return rows


def write_report(run: Run, names: dict[int, str], out_dir: Path = REPORTS) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    rep = run.report or {}
    lines = [f"# Metric audit: `{run.schema}`", "",
             f"- Run: {run.started:%Y-%m-%d %H:%M} UTC, model `{run.model}`, prompt {prompts.PROMPT_VERSION}",
             f"- Status: **{run.status}**; {run.model_calls} model calls, {run.tool_calls} tool calls, "
             f"{run.seconds:.0f} s, {run.tokens:,} tokens",
             f"- Log: `{run.log_path.name}`", "",
             "## Metrics", "", "Status comes from the full-window compare call in the log, not from the model.", "",
             "| Metric | Status | Games compared | Games different | Game-days different | Evidence |",
             "|---|---|---|---|---|---|"]
    for m, s in metric_status(run).items():
        lines.append(f"| {m} | {s['status']} | {s.get('keys', '')} | {s.get('different', '')} | "
                     f"{s.get('days_different', '')} | {s['call_id'] or ''} |")
    lines += ["", "## Summary (model)", "", rep.get("summary", "_No report submitted._"), ""]
    findings = rep.get("findings", [])
    lines += [f"## Findings ({len(findings)})", ""]
    for i, f in enumerate(findings, 1):
        appid = f.get("appid")
        lines += [f"### {i}. {names.get(appid, 'unknown game')} ({appid}), {f.get('day')}: {f.get('cause')}", "",
                  f"Metrics affected: {', '.join(f.get('metrics_affected', []))}", "",
                  f"{f.get('explanation', '')}", ""]
        bad = unverified_numbers(f.get("explanation", ""), run.tool_results, {str(appid)})
        if bad:
            lines += [f"**Number check:** {', '.join(bad)} not found in any tool result.", ""]
        ev = _evidence_rows(f, run)
        if ev:
            lines += ["| Call | Tool | Day | Database | Raw | Diff |", "|---|---|---|---|---|---|", *ev, ""]
    if rep.get("unresolved"):
        lines += ["## Unresolved", "", *[f"- {u}" for u in rep["unresolved"]], ""]
    path = out_dir / f"{run.schema}_{run.started:%Y%m%dT%H%M%SZ}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main():
    ap = argparse.ArgumentParser(description="Run the metric agent on an audit copy.")
    ap.add_argument("--schema", default="audit_clean")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--max-calls", type=int, default=MAX_MODEL_CALLS)
    ap.add_argument("--rpm", type=int, default=RPM, help="model calls per minute allowed (free tier: 5)")
    args = ap.parse_args()

    from dotenv import load_dotenv
    from google import genai
    from google.genai import types

    from agent.tools import Audit
    load_dotenv()
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options=types.HttpOptions(timeout=180_000))
    audit = Audit(args.schema)
    try:
        run = run_agent(audit, client, args.model, args.max_calls, args.rpm)
        names = dict(audit.conn.execute("SELECT appid, name FROM games").fetchall())
    finally:
        audit.close()
    path = write_report(run, names)
    findings = len((run.report or {}).get("findings", []))
    print(f"{run.status}: {run.model_calls} model calls, {run.tool_calls} tool calls, {run.seconds:.0f} s, "
          f"{findings} findings")
    print(f"report: {path}\nlog:    {run.log_path}")


if __name__ == "__main__":
    main()
