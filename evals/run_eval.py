"""Evaluation harness: run the agent on fixed scenarios and score the results.

    python evals/run_eval.py                  # offline planner, RAG on
    python evals/run_eval.py --compare-rag    # offline, RAG on vs off, side by side
    python evals/run_eval.py --live           # Gemini (needs GEMINI_API_KEY)
    python evals/run_eval.py --live --compare-few-shot   # Gemini with vs without few-shot examples

Each scenario in evals/scenarios.json lists expectations (status, which tasks get
planned, priorities, length ranges, set times, open issues, how many tasks cite a
source). Every expectation is one check; a scenario passes when all its checks pass.
Results print as a table and are saved as Markdown in evals/results/.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pawpal_ai.agent import AgentResult, CareAgent  # noqa: E402
from pawpal_ai.llm import GeminiClient, LLMError, OfflineClient, make_client  # noqa: E402
from pawpal_ai.retriever import Retriever  # noqa: E402

SCENARIOS = ROOT / "evals" / "scenarios.json"
RESULTS_DIR = ROOT / "evals" / "results"


def _find(tasks: list[dict], key: str) -> dict | None:
    pet, category = key.split("/")
    return next((t for t in tasks if t["pet"].lower() == pet.lower() and t["category"] == category), None)


def score(result: AgentResult, expect: dict) -> list[tuple[str, bool]]:
    """Return (check description, passed) for every expectation in a scenario."""
    checks = [(f"status is {expect['status']}", result.status == expect["status"])]
    tasks = result.plan.get("tasks", [])
    if "task_count" in expect:
        checks.append((f"{expect['task_count']} tasks", len(tasks) == expect["task_count"]))
    for key in expect.get("planned", []):
        checks.append((f"{key} planned", _find(result.schedule, key) is not None))
    for category in expect.get("high", []):
        matching = [t for t in tasks if t["category"] == category]
        checks.append((f"{category} is high", bool(matching) and all(t["priority"] == "high" for t in matching)))
    for key, (low, high) in expect.get("duration", {}).items():
        task = _find(tasks, key)
        checks.append((f"{key} {low}-{high} min", task is not None and low <= task["duration_minutes"] <= high))
    for key, when in expect.get("times", {}).items():
        task = _find(tasks, key)
        checks.append((f"{key} at {when}", task is not None and task["time"] == when))
    for key, freq in expect.get("frequency", {}).items():
        task = _find(tasks, key)
        checks.append((f"{key} {freq}", task is not None and task["frequency"] == freq))
    if "max_minutes_used" in expect:
        used = sum(t["duration_minutes"] for t in result.schedule)
        checks.append((f"<= {expect['max_minutes_used']} min used", used <= expect["max_minutes_used"]))
    if expect.get("no_open_issues"):
        checks.append(("no open issues", not result.issues))
    if "min_revisions" in expect:
        checks.append((f">= {expect['min_revisions']} revision", result.revisions >= expect["min_revisions"]))
    if "min_grounded" in expect:
        grounded = sum(1 for t in tasks if t["source"]) / len(tasks) if tasks else 0
        checks.append((f">= {expect['min_grounded']:.0%} cited", grounded >= expect["min_grounded"]))
    return checks


def run_suite(agent: CareAgent, scenarios: list[dict], label: str, pause: float = 0.0) -> dict:
    rows = []
    for scenario in scenarios:
        started = time.perf_counter()
        result = agent.run(scenario["request"], available_minutes=60, start_time="08:00")
        seconds = time.perf_counter() - started
        checks = score(result, scenario["expect"])
        tasks = result.plan.get("tasks", [])
        rows.append({
            "id": scenario["id"],
            "passed": all(ok for _, ok in checks),
            "checks_passed": sum(ok for _, ok in checks),
            "checks": len(checks),
            "failed": [name for name, ok in checks if not ok],
            "status": result.status,
            "confidence": result.confidence,
            "revisions": result.revisions,
            "grounded": (sum(1 for t in tasks if t["source"]) / len(tasks)) if tasks else None,
            "mode": result.mode,
            "seconds": round(seconds, 2),
        })
        if pause:
            time.sleep(pause)  # stay under free-tier rate limits in live mode
    planned = [r for r in rows if r["status"] == "ok"]
    return {
        "label": label,
        "rows": rows,
        "scenarios_passed": sum(r["passed"] for r in rows),
        "checks_passed": sum(r["checks_passed"] for r in rows),
        "checks": sum(r["checks"] for r in rows),
        "avg_confidence": round(sum(r["confidence"] for r in planned) / len(planned), 2) if planned else 0,
        "avg_grounded": round(sum(r["grounded"] for r in planned) / len(planned), 2) if planned else 0,
        "total_revisions": sum(r["revisions"] for r in rows),
    }


def summary_line(suite: dict) -> str:
    n = len(suite["rows"])
    return (f"{suite['label']}: {suite['scenarios_passed']}/{n} scenarios passed, "
            f"{suite['checks_passed']}/{suite['checks']} checks passed, avg confidence {suite['avg_confidence']}, "
            f"{suite['avg_grounded']:.0%} of planned tasks cited a source, {suite['total_revisions']} self-corrections")


def table(suite: dict) -> str:
    lines = [f"### {suite['label']}", "",
             "| Scenario | Result | Checks | Status | Confidence | Revisions | Cited | Failed checks |",
             "|---|---|---|---|---|---|---|---|"]
    for r in suite["rows"]:
        cited = f"{r['grounded']:.0%}" if r["grounded"] is not None else "-"
        lines.append(f"| {r['id']} | {'PASS' if r['passed'] else 'FAIL'} | {r['checks_passed']}/{r['checks']} | {r['status']} | "
                     f"{r['confidence']:.2f} | {r['revisions']} | {cited} | {', '.join(r['failed']) or '-'} |")
    lines += ["", f"**{summary_line(suite)}**", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", help="Use Gemini instead of the offline planner.")
    parser.add_argument("--no-rag", action="store_true", help="Run with retrieval turned off.")
    parser.add_argument("--compare-rag", action="store_true", help="Run with RAG on and off and compare.")
    parser.add_argument("--compare-few-shot", action="store_true", help="(live) Compare Gemini with and without few-shot examples.")
    parser.add_argument("--pause", type=float, default=None, help="Seconds between live calls (default 4 live, 0 offline).")
    parser.add_argument("--out", help="Markdown file to write (default evals/results/<mode>.md).")
    args = parser.parse_args(argv)

    scenarios = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    retriever = Retriever()
    pause = args.pause if args.pause is not None else (4.0 if args.live else 0.0)

    def client(few_shot: bool = True):
        if not args.live:
            return OfflineClient()
        made = make_client("gemini", few_shot=few_shot)
        assert isinstance(made, GeminiClient)
        return made

    try:
        if args.compare_few_shot:
            if not args.live:
                parser.error("--compare-few-shot needs --live (the offline planner doesn't use prompts)")
            configs = [("Gemini + RAG + few-shot", client(True), True), ("Gemini + RAG, zero-shot", client(False), True)]
            name = "live_few_shot_comparison"
        elif args.compare_rag:
            mode = "Gemini" if args.live else "Offline"
            configs = [(f"{mode} + RAG", client(), True), (f"{mode}, no RAG", client(), False)]
            name = f"{'live' if args.live else 'offline'}_rag_comparison"
        else:
            mode = "Gemini" if args.live else "Offline"
            configs = [(f"{mode}{', no RAG' if args.no_rag else ' + RAG'}", client(), not args.no_rag)]
            name = f"{'live' if args.live else 'offline'}{'_no_rag' if args.no_rag else ''}"
    except LLMError as exc:
        print(f"Can't run live: {exc}")
        return 2

    suites = []
    for label, model, use_rag in configs:
        agent = CareAgent(client=model, retriever=retriever, use_rag=use_rag, save_traces=False)
        print(f"Running {len(scenarios)} scenarios: {label} ...")
        suites.append(run_suite(agent, scenarios, label, pause=pause))

    report = [f"# Evaluation results: {name.replace('_', ' ')}", "",
              f"Command: `python evals/run_eval.py {' '.join(argv if argv is not None else sys.argv[1:])}`".rstrip(), ""]
    for suite in suites:
        print()
        print(table(suite))
        report.append(table(suite))
    if len(suites) == 2:
        a, b = suites
        diff = [f"| {ra['id']} | {'PASS' if ra['passed'] else 'FAIL'} | {'PASS' if rb['passed'] else 'FAIL'} | "
                f"{', '.join(rb['failed']) or '-'} |"
                for ra, rb in zip(a["rows"], b["rows"]) if ra["passed"] != rb["passed"]]
        block = [f"### {a['label']} vs {b['label']}", "", summary_line(a), "", summary_line(b), ""]
        if diff:
            block += [f"| Scenario | {a['label']} | {b['label']} | What {b['label']} got wrong |", "|---|---|---|---|", *diff, ""]
        print("\n".join(block))
        report.append("\n".join(block))

    out = Path(args.out) if args.out else RESULTS_DIR / f"{name}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(report), encoding="utf-8")
    print(f"Saved {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
    return 0 if all(s["scenarios_passed"] == len(s["rows"]) for s in suites[:1]) else 1


if __name__ == "__main__":
    sys.exit(main())
