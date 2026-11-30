"""Command-line PawPal+ AI planner.

    python ask.py "I have 60 minutes. Rex is my dog, he needs meds at 9 and a walk."
    python ask.py --offline --trace "..."      # no API key needed; print every agent step
    python ask.py --no-rag "..."               # plan without the knowledge base, to compare
"""

from __future__ import annotations

import argparse
import json
import sys

from pawpal_ai import CareAgent, make_client


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plan a day of pet care from a plain-English request.")
    parser.add_argument("request", nargs="?", help="Your request (or pipe it in on stdin).")
    parser.add_argument("--offline", action="store_true", help="Use the offline planner even if a Gemini key is set.")
    parser.add_argument("--no-rag", action="store_true", help="Don't look up care guidelines or notes.")
    parser.add_argument("--minutes", type=int, default=60, help="Time budget if the request doesn't give one (default 60).")
    parser.add_argument("--start", default="08:00", help="Start time if the request doesn't give one (default 08:00).")
    parser.add_argument("--trace", action="store_true", help="Print the agent's step-by-step trace.")
    parser.add_argument("--json", action="store_true", help="Print the whole result as JSON.")
    args = parser.parse_args(argv)

    request = args.request if args.request is not None else sys.stdin.read()
    agent = CareAgent(client=make_client("offline" if args.offline else "auto"), use_rag=not args.no_rag)
    result = agent.run(request, available_minutes=args.minutes, start_time=args.start)

    if args.json:
        print(json.dumps(result.to_dict(), indent=2, default=str))
        return 0

    print(f"Planner: {result.mode} | RAG: {'on' if result.use_rag else 'off'} | Status: {result.status}")
    print("-" * 72)
    print(result.explanation or result.message)
    for note in result.notes:
        print(f"Note: {note}")
    if result.citations:
        print("\nSources:")
        for citation in result.citations:
            print(f"  [{citation['source']}] {citation['excerpt'][:110]}...")
    if args.trace:
        print("\nAgent trace:")
        for step in result.trace:
            print(f"  {step['step']:>2}. {step['stage']:<9} {step['summary']}")
            for key, value in step.get("details", {}).items():
                if value and key != "plan":
                    print(f"      {key}: {value}")
    if result.trace_file:
        print(f"\nTrace saved to {result.trace_file}")
    return 0 if result.status in ("ok", "needs_vet") else 1


if __name__ == "__main__":
    sys.exit(main())
