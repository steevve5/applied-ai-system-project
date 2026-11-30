"""Model clients the agent can plan with. All of them return plan dicts in the same shape.

- GeminiClient: Google Gemini through the google-genai SDK (free API key from
  https://aistudio.google.com). Uses JSON output mode and retries once on bad JSON.
- OfflineClient: no network. Reads the request with offline_parser and fills missing
  lengths and priorities from the retrieved guidelines. Used when there's no API key,
  in the tests, and as a fallback if a Gemini call fails.
- ScriptedClient: replays fixed plans, for testing the agent's check-and-revise loop.
"""

from __future__ import annotations

import json
import logging
import os
import re

from pawpal_ai.offline_parser import parse_request
from pawpal_ai.prompts import SYSTEM_PROMPT, build_draft_prompt, build_revise_prompt

log = logging.getLogger("pawpal_ai")

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
# Used when RAG is off or the guideline table has no row for this species and task.
GENERIC_DEFAULT = {"minutes": 15, "priority": "medium", "frequency": "daily"}


class LLMError(RuntimeError):
    """A model call failed or returned something unusable."""


class OfflineClient:
    """Rule-based planner that stands in for the model."""

    name = "offline"

    def draft_plan(self, request: str, context: dict) -> dict:
        parsed = parse_request(request, context.get("known_pets"))
        guidelines = {(g["species"], g["category"]): g for g in context.get("guidelines", [])} if context.get("use_rag") else {}
        species_of = {p["name"]: p["species"] for p in parsed.pets}
        tasks = []
        for task in parsed.tasks:
            row = guidelines.get((species_of.get(task["pet"], "other"), task["category"]))
            base = row or GENERIC_DEFAULT
            minutes = task["duration_minutes"] or max(5, round(base["minutes"] * task["size"] / 5) * 5)
            priority = task["priority"] or base["priority"]
            if row and task["priority"] is None:
                reason = f"Guideline for a {row['species']}'s {row['category']}: about {row['minutes']} min, {row['priority']} priority."
            elif task["priority"]:
                reason = f"You marked this as {task['priority']} priority."
            else:
                reason = "No guideline available, so a generic default was used."
            if task["size"] != 1.0 and not task["duration_minutes"]:
                reason += f" Adjusted for '{task['title'].split()[0].lower()}'."
            tasks.append({
                "pet": task["pet"], "title": task["title"], "category": task["category"],
                "duration_minutes": minutes, "priority": priority,
                "frequency": task["frequency"] or base["frequency"], "time": task["time"],
                "source": row["source"] if row else None, "reason": reason,
            })
        notes = [f"I couldn't tell what to schedule for: \"{text}\". Try naming the task, like 'walk' or 'feed'."
                 for text in parsed.unclear]
        # Parse quality: how much of what the owner asked for we could read.
        asked = len(parsed.tasks) + len(parsed.unclear)
        confidence = 0.9 * (len(parsed.tasks) / asked) if asked else 0.0
        return {
            "pets": parsed.pets,
            "available_minutes": parsed.available_minutes or context.get("available_minutes"),
            "start_time": parsed.start_time or context.get("start_time"),
            "tasks": tasks, "notes": notes, "confidence": round(confidence, 2),
        }

    def revise_plan(self, request: str, context: dict, plan: dict, issues: list[dict]) -> dict:
        plan = json.loads(json.dumps(plan))  # deep copy
        tasks = plan["tasks"]
        for issue in issues:
            if issue["code"] == "essential_low_priority":
                tasks[issue["task"]]["priority"] = "high"
                tasks[issue["task"]]["reason"] += " Raised to high: medication and feeding can't be skipped."
            elif issue["code"] == "conflict":
                first, second = tasks[issue["tasks"][0]], tasks[issue["tasks"][1]]
                # Move whichever matters less; on a tie, move the later one.
                rank = {"low": 1, "medium": 2, "high": 3}
                mover, anchor = (first, second) if rank[first["priority"]] < rank[second["priority"]] else (second, first)
                hours, minutes = map(int, anchor["time"].split(":"))
                end = hours * 60 + minutes + anchor["duration_minutes"]
                old = mover["time"]
                mover["time"] = f"{(end // 60) % 24:02d}:{end % 60:02d}"
                mover["reason"] += f" Moved from {old} to {mover['time']} to avoid overlapping {anchor['title']}."
            elif issue["code"] == "skipped_high":
                # Shorten the skipped task to what's left after the other high-priority tasks.
                task = tasks[issue["task"]]
                others = sum(t["duration_minutes"] for t in tasks if t is not task and t["priority"] == "high")
                room = (plan["available_minutes"] - others) // 5 * 5
                if 10 <= room < task["duration_minutes"]:
                    old = task["duration_minutes"]
                    task["duration_minutes"] = room
                    task["title"] = re.sub(r"^Long (\w)", lambda m: m.group(1).upper(), task["title"])
                    task["reason"] += f" Shortened from {old} to {room} min so it fits before lower-priority tasks."
            elif issue["code"] == "skipped_essential":
                # Make room: halve the longest flexible task that isn't essential (not below 5 minutes).
                flexible = [t for t in tasks if t["category"] not in ("meds", "feeding") and t["duration_minutes"] > 5]
                if flexible:
                    longest = max(flexible, key=lambda t: t["duration_minutes"])
                    old = longest["duration_minutes"]
                    longest["duration_minutes"] = max(5, round(old / 2 / 5) * 5)
                    if longest["priority"] == "high":
                        longest["priority"] = "medium"
                    longest["reason"] += f" Shortened from {old} to {longest['duration_minutes']} min to make room for essential care."
        return plan


class GeminiClient:
    """Plans with Google Gemini."""

    name = "gemini"

    def __init__(self, api_key: str, model: str | None = None, few_shot: bool = True, temperature: float = 0.2) -> None:
        from google import genai  # imported here so offline use doesn't need the package

        self._client = genai.Client(api_key=api_key)
        self.model = model or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
        self.few_shot = few_shot
        self.temperature = temperature
        self.name = f"gemini ({self.model})"

    def _ask(self, prompt: str) -> dict:
        from google.genai import errors, types

        config = types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT, response_mime_type="application/json", temperature=self.temperature
        )
        last_error = None
        for attempt in (1, 2):
            try:
                response = self._client.models.generate_content(model=self.model, contents=prompt, config=config)
                text = (response.text or "").strip()
                text = re.sub(r"^```(?:json)?|```$", "", text).strip()  # in case the model fences its JSON
                return json.loads(text)
            except json.JSONDecodeError as exc:
                last_error = exc
                log.warning("Gemini returned invalid JSON (attempt %d): %s", attempt, exc)
            except errors.APIError as exc:
                raise LLMError(f"Gemini API error: {exc}") from exc
        raise LLMError(f"Gemini returned invalid JSON twice: {last_error}")

    def draft_plan(self, request: str, context: dict) -> dict:
        return self._ask(build_draft_prompt(request, context, few_shot=self.few_shot))

    def revise_plan(self, request: str, context: dict, plan: dict, issues: list[dict]) -> dict:
        return self._ask(build_revise_prompt(request, context, plan, issues))


class ScriptedClient:
    """Returns pre-written plans in order. For tests."""

    name = "scripted"

    def __init__(self, *plans: dict | Exception) -> None:
        self.plans = list(plans)
        self.calls: list[str] = []

    def _next(self, kind: str) -> dict:
        self.calls.append(kind)
        plan = self.plans.pop(0) if len(self.plans) > 1 else self.plans[0]
        if isinstance(plan, Exception):
            raise plan
        return json.loads(json.dumps(plan))

    def draft_plan(self, request: str, context: dict) -> dict:
        return self._next("draft")

    def revise_plan(self, request: str, context: dict, plan: dict, issues: list[dict]) -> dict:
        return self._next("revise")


def make_client(prefer: str = "auto", few_shot: bool = True):
    """Pick a client: Gemini if a key is set (or prefer="gemini"), otherwise offline.

    Reads GEMINI_API_KEY (or GOOGLE_API_KEY) from the environment or a .env file.
    """
    if prefer == "offline":
        return OfflineClient()
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass
    key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not key:
        if prefer == "gemini":
            raise LLMError("No GEMINI_API_KEY set. Copy .env.example to .env and add your free key.")
        log.info("No GEMINI_API_KEY found; using the offline planner.")
        return OfflineClient()
    try:
        return GeminiClient(key, few_shot=few_shot)
    except ImportError as exc:
        if prefer == "gemini":
            raise LLMError("The google-genai package isn't installed. Run: pip install -r requirements.txt") from exc
        log.warning("google-genai isn't installed; using the offline planner.")
        return OfflineClient()
