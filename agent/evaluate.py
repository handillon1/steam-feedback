"""Step 4: score the agent's runs against the answer key. Reads the run logs; makes no model calls.

    python -m agent.evaluate

Scoring rules, fixed on 2026-12-17 before any planted-error run:
- Runs counted: every log in agent/logs for audit_test (planted) and audit_clean (clean) made with the current prompt
  version (prompts.PROMPT_VERSION).
- Infrastructure failures: a run that ended with status error or quota (Gemini or the network failed) is listed with
  its error and not scored. A run that used up its model-call budget without a report (status incomplete) IS scored,
  as a run that found nothing: that is the agent's failure, not the infrastructure's.
- Caught: a planted error is caught when a finding has its appid and its day. For a date shift, the next day also
  counts, because the problem shows on both days. Each error is caught at most once per run.
- Cause correct: of the caught errors, the matched finding names the answer key's cause.
- False alarm: a finding that matches no planted error. On the clean copy, every finding is a false alarm. A second
  finding for an error already caught is a repeat, counted separately (not a false alarm, not a catch).
- Unverified numbers: numbers in a finding's explanation that no tool returned (agent.unverified_numbers).
- Shown by the overview: planted errors whose game and day appear in the overview compares' difference lists (code,
  before the model's first turn). Separates what the tools surfaced from what the model reported.

Writes agent/eval/results.md and results.json, and copies the first scored clean and planted reports to
agent/eval/example_clean.md and example_planted.md (first by time, not the best).
"""
import json
import shutil
import statistics
from datetime import date, timedelta

from agent import prompts
from agent.agent import unverified_numbers
from agent.config import AGENT_DIR, LOGS, REPORTS

EVAL = AGENT_DIR / "eval"
KEY_PATH = EVAL / "answer_key.json"
INFRA = {"error", "quota"}


def load_runs(schema: str) -> list[dict]:
    runs = []
    for path in sorted(LOGS.glob(f"run_*_{schema}.jsonl")):
        recs = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        start, end = recs[0], recs[-1]
        if start.get("prompt_version") != prompts.PROMPT_VERSION or end.get("event") != "end":
            continue
        tools = {r["call_id"]: r for r in recs if r["event"] == "tool"}
        errors = [r["error"] for r in recs if r["event"] == "error"]
        runs.append({"log": path.name, "started": start["t"], "status": end["status"],
                     "model_calls": end["model_calls"], "tool_calls": end["tool_calls"], "seconds": end["seconds"],
                     "tokens": end.get("tokens"), "report": end.get("report") or {}, "tools": tools,
                     "errors": errors, "report_file": f"{schema}_{path.stem.split('_')[1]}.md"})
    return runs


def match_days(error: dict) -> set[str]:
    days = {error["day"]}
    if error["kind"] == "shift_reviews":
        days.add((date.fromisoformat(error["day"]) + timedelta(days=1)).isoformat())
    return days


def shown_by_overview(run: dict, errors: list[dict]) -> set[str]:
    """Error ids whose (appid, day) appear in a difference list of a code-run overview compare."""
    shown = set()
    for r in run["tools"].values():
        if r.get("by") != "code" or r["name"] != "compare":
            continue
        for d in r["result"].get("differences", []):
            for e in errors:
                if d.get("appid") == e["appid"] and (d.get("day") is None or d.get("day") in match_days(e)):
                    shown.add(e["id"])
    return shown


def score(run: dict, errors: list[dict]) -> dict:
    findings = run["report"].get("findings", []) if run["status"] == "done" else []
    caught, cause_ok, false_alarms, repeats = {}, 0, [], 0
    for f in findings:
        hit = next((e for e in errors if f.get("appid") == e["appid"] and f.get("day") in match_days(e)), None)
        if hit is None:
            false_alarms.append({"appid": f.get("appid"), "day": f.get("day"), "cause": f.get("cause")})
        elif hit["id"] in caught:
            repeats += 1
        else:
            caught[hit["id"]] = f.get("cause")
            cause_ok += f.get("cause") == hit["cause"]
    tool_results = {cid: {"result": r["result"]} for cid, r in run["tools"].items()}
    unverified = sum(len(unverified_numbers(f.get("explanation", ""), tool_results, {str(f.get("appid"))}))
                     for f in findings)
    return {"caught": sorted(caught), "cause_correct": cause_ok, "false_alarms": false_alarms, "repeats": repeats,
            "findings": len(findings), "unverified_numbers": unverified,
            "shown_by_overview": sorted(shown_by_overview(run, errors))}


def spread(values: list[float]) -> str:
    if not values:
        return "no runs"
    mean = statistics.mean(values)
    return f"{mean:.1f} (range {min(values):g}-{max(values):g})" if len(values) > 1 else f"{values[0]:g} (single run)"


def main():
    key = json.loads(KEY_PATH.read_text(encoding="utf-8"))
    errors = key["errors"]
    planted, clean = load_runs("audit_test"), load_runs("audit_clean")
    scored = {"planted": [], "clean": []}
    infra = []
    for kind, runs in (("planted", planted), ("clean", clean)):
        for r in runs:
            if r["status"] in INFRA:
                infra.append({"kind": kind, "log": r["log"], "status": r["status"], "model_calls": r["model_calls"],
                              "error": (r["errors"] or [""])[0][:200]})
                continue
            s = score(r, errors if kind == "planted" else [])
            scored[kind].append({**{k: r[k] for k in ("log", "started", "status", "model_calls", "tool_calls",
                                                      "seconds", "tokens", "report_file")}, **s})

    n = len(errors)
    P, C = scored["planted"], scored["clean"]
    summary = {
        "prompt_version": prompts.PROMPT_VERSION, "planted_errors": n, "planted_runs": len(P), "clean_runs": len(C),
        "infrastructure_failures": len(infra),
        "caught": spread([len(r["caught"]) for r in P]),
        "cause_correct": spread([r["cause_correct"] for r in P]),
        "false_alarms_planted": spread([len(r["false_alarms"]) for r in P]),
        "false_alarms_clean": spread([len(r["false_alarms"]) for r in C]),
        "shown_by_overview": spread([len(r["shown_by_overview"]) for r in P]),
        "minutes_per_run": spread([round(r["seconds"] / 60, 1) for r in P + C]),
        "model_calls_per_run": spread([r["model_calls"] for r in P + C]),
        "tool_calls_per_run": spread([r["tool_calls"] for r in P + C]),
        "unverified_numbers": sum(r["unverified_numbers"] for r in P + C),
    }

    lines = [f"# Metric agent evaluation (prompt {prompts.PROMPT_VERSION})", "",
             f"{n} planted errors in `audit_test` (seed {key['seed']}); clean copy `audit_clean`. Scoring rules: "
             "see the docstring of `agent/evaluate.py` (fixed before the planted runs).", "",
             "| Measure | Result |", "|---|---|",
             f"| Planted errors caught (of {n}) | {summary['caught']} |",
             f"| ...with the right cause | {summary['cause_correct']} |",
             f"| Shown by the code overview (of {n}) | {summary['shown_by_overview']} |",
             f"| False alarms, planted copy | {summary['false_alarms_planted']} |",
             f"| False alarms, clean copy | {summary['false_alarms_clean']} |",
             f"| Minutes per run | {summary['minutes_per_run']} |",
             f"| Model calls per run | {summary['model_calls_per_run']} |",
             f"| Tool calls per run | {summary['tool_calls_per_run']} |",
             f"| Numbers in explanations no tool returned | {summary['unverified_numbers']} |",
             f"| Scored runs | {len(P)} planted, {len(C)} clean |",
             f"| Infrastructure failures (not scored) | {len(infra)} |", "",
             "## Runs", "", "| Run | Copy | Status | Model calls | Tool calls | Seconds | Caught | Right cause | "
             "False alarms | Repeats |", "|---|---|---|---|---|---|---|---|---|---|"]
    for kind in ("planted", "clean"):
        for r in scored[kind]:
            lines.append(f"| {r['log']} | {kind} | {r['status']} | {r['model_calls']} | {r['tool_calls']} | "
                         f"{r['seconds']:.0f} | {len(r['caught']) if kind == 'planted' else ''} | "
                         f"{r['cause_correct'] if kind == 'planted' else ''} | {len(r['false_alarms'])} | "
                         f"{r['repeats']} |")
    for f in infra:
        lines.append(f"| {f['log']} | {f['kind']} | {f['status']} (not scored) | {f['model_calls']} | | | | | | |")
    if infra:
        lines += ["", "Infrastructure failures:", *[f"- `{f['log']}`: {f['error']}" for f in infra]]
    lines += ["", "## Planted errors", "", "| Id | Kind | Size | Game | Day | Rows | Expected cause | Visible in | "
              f"Caught in (of {len(P)} runs) |", "|---|---|---|---|---|---|---|---|---|"]
    for e in errors:
        hits = sum(e["id"] in r["caught"] for r in P)
        lines.append(f"| {e['id']} | {e['kind']} | {e['size']} | {e['appid']} | {e['day']} | {e['rows']} | "
                     f"{e['cause']} | {', '.join(e.get('visible_in', []))} | {hits} |")
    fa = [(r["log"], x) for r in P + C for x in r["false_alarms"]]
    if fa:
        lines += ["", "## False alarms", "", *[f"- `{log}`: game {x['appid']}, {x['day']}, {x['cause']}"
                                               for log, x in fa]]
    EVAL.mkdir(exist_ok=True)
    (EVAL / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (EVAL / "results.json").write_text(json.dumps({"summary": summary, "runs": scored, "infrastructure": infra},
                                                  indent=1, default=str) + "\n", encoding="utf-8")
    for kind, name in (("clean", "example_clean.md"), ("planted", "example_planted.md")):
        if scored[kind]:
            first = min(scored[kind], key=lambda r: r["started"])
            src = REPORTS / first["report_file"]
            if src.exists():
                shutil.copyfile(src, EVAL / name)
    print("\n".join(lines[:16]))
    print("\nfull results: agent/eval/results.md")


if __name__ == "__main__":
    main()
