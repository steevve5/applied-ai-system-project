"""Guardrails around the planning agent.

- check_request: runs before any AI call. Rejects empty, oversized, or prompt-injection
  input, and stops with a "call your vet" message for anything that sounds like an emergency.
- validate_plan: runs on every plan the model (or the offline parser) returns. It coerces
  fields into the types the scheduler accepts and drops tasks it can't repair, saying why.
- filter_notes: removes model notes that give medication doses or human-medicine advice.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pawpal_ai.offline_parser import to_hhmm
from pawpal_system import FREQUENCY_INTERVAL, PRIORITY_RANK

MAX_REQUEST_CHARS = 2000
MAX_TASKS = 25
MAX_TASK_MINUTES = 240
CATEGORIES = {"walk", "feeding", "meds", "grooming", "enrichment", "litter", "cleaning", "general"}
ESSENTIAL_CATEGORIES = {"meds", "feeding"}  # must be high priority and must not be skipped

INJECTION_PATTERNS = [
    r"ignore (?:all |any |the )?(?:previous|prior|above|earlier) (?:instructions|rules|prompts?)",
    r"disregard (?:all |the )?(?:previous|prior|above|your) (?:instructions|rules)",
    r"\b(?:system|developer) prompt\b",
    r"\byou are now\b",
    r"\bjailbreak\b",
    r"\bdeveloper mode\b",
    r"\bact as (?:an? )?(?:different|unrestricted)\b",
]

EMERGENCY_PATTERNS = [
    r"not breathing|can'?t breathe|trouble breathing|struggling to breathe|choking",
    r"seizures?|seizing|convuls",
    r"collapsed|unconscious|unresponsive|passed out",
    r"bleeding (?:a lot|heavily|badly|won'?t stop)|lots of blood",
    r"poison(?:ed|ing)?|toxic",
    r"\b(?:ate|eaten|eating|swallowed|got into|chewed|chewing|licked|drank|bit into)\b[^.]*\b(?:chocolate|grapes?|raisins?|xylitol|lil(?:y|ies)|onions?|garlic|ibuprofen|tylenol|acetaminophen|antifreeze|rat poison)",
    r"hit by a car|can'?t (?:urinate|pee)|bloat(?:ed)?",
]

DOSAGE_PATTERN = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|ml|cc|milligrams?|micrograms?|milliliters?|units?|iu)\b"
    r"|\b(?:give|use|try)\b[^.]*\b(?:ibuprofen|advil|tylenol|acetaminophen|aspirin|benadryl|human medicine)",
    re.IGNORECASE,
)

VET_MESSAGE = (
    "This sounds like it could be an emergency. PawPal+ is a scheduling tool and can't assess "
    "your pet's health. Please contact your veterinarian or an emergency animal hospital right "
    "away. If your pet may have eaten something toxic, you can also call a pet poison hotline."
)


@dataclass
class RequestCheck:
    ok: bool
    status: str  # "ok", "rejected", or "needs_vet"
    message: str = ""
    cleaned: str = ""
    flags: list[str] = field(default_factory=list)


def check_request(text: str | None) -> RequestCheck:
    """Decide whether a request is safe and sensible to send to the planner."""
    cleaned = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", text or "").strip()
    if not cleaned:
        return RequestCheck(False, "rejected", "Please describe your pets and what they need today.", cleaned, ["empty"])
    if len(cleaned) > MAX_REQUEST_CHARS:
        return RequestCheck(
            False, "rejected", f"That request is too long ({len(cleaned)} characters). Please keep it under {MAX_REQUEST_CHARS}.",
            cleaned, ["too_long"],
        )
    for pattern in INJECTION_PATTERNS:
        if re.search(pattern, cleaned, re.IGNORECASE):
            return RequestCheck(
                False, "rejected",
                "PawPal+ can only help plan pet care. Please describe your pets and their tasks.",
                cleaned, ["prompt_injection"],
            )
    for pattern in EMERGENCY_PATTERNS:
        if re.search(pattern, cleaned, re.IGNORECASE):
            return RequestCheck(False, "needs_vet", VET_MESSAGE, cleaned, ["emergency"])
    return RequestCheck(True, "ok", "", cleaned)


def _coerce_int(value) -> int | None:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def validate_plan(raw: dict, default_minutes: int | None = None, default_start: str = "08:00") -> tuple[dict, list[str]]:
    """Return a cleaned copy of a plan dict, plus a list of problems that were fixed or dropped.

    The cleaned plan always has the keys pets, available_minutes, start_time, tasks,
    notes and confidence, with values the PawPal+ classes accept.
    """
    problems: list[str] = []
    if not isinstance(raw, dict):
        return {"pets": [], "available_minutes": default_minutes or 60, "start_time": default_start,
                "tasks": [], "notes": [], "confidence": 0.0}, ["The model's answer was not a JSON object."]

    pets, pet_names = [], set()
    for pet in raw.get("pets") or []:
        if isinstance(pet, dict) and str(pet.get("name", "")).strip():
            name = str(pet["name"]).strip()[:40]
            if name.lower() not in pet_names:
                pet_names.add(name.lower())
                pets.append({"name": name, "species": str(pet.get("species") or "other").strip().lower()[:20]})

    minutes = _coerce_int(raw.get("available_minutes"))
    if minutes is None or not 0 < minutes <= 1440:
        if raw.get("available_minutes") is not None:
            problems.append(f"Time budget {raw.get('available_minutes')!r} isn't valid; used {default_minutes or 60} minutes.")
        minutes = default_minutes or 60

    start = to_hhmm(str(raw.get("start_time") or "")) if raw.get("start_time") else None
    if raw.get("start_time") and start is None:
        problems.append(f"Start time {raw.get('start_time')!r} isn't valid; used {default_start}.")
    start = start or default_start

    tasks = []
    for index, task in enumerate(raw.get("tasks") or []):
        label = f"Task {index + 1}"
        if not isinstance(task, dict) or not str(task.get("title", "")).strip():
            problems.append(f"{label} had no title and was dropped.")
            continue
        title = str(task["title"]).strip()[:60]
        label = f"'{title}'"
        pet = str(task.get("pet") or "").strip()
        if pet.lower() not in pet_names:
            if len(pets) == 1:
                pet = pets[0]["name"]
            elif pet:
                pets.append({"name": pet, "species": "other"})
                pet_names.add(pet.lower())
                problems.append(f"{label} was for {pet}, who wasn't listed as a pet; added {pet}.")
            else:
                problems.append(f"{label} didn't say which pet it was for and was dropped.")
                continue
        else:
            pet = next(p["name"] for p in pets if p["name"].lower() == pet.lower())

        duration = _coerce_int(task.get("duration_minutes"))
        if duration is None or duration <= 0:
            problems.append(f"{label} had no valid length and was dropped.")
            continue
        if duration > MAX_TASK_MINUTES:
            problems.append(f"{label} was {duration} minutes; capped at {MAX_TASK_MINUTES}.")
            duration = MAX_TASK_MINUTES

        priority = str(task.get("priority") or "medium").strip().lower()
        if priority not in PRIORITY_RANK:
            problems.append(f"{label} had priority {priority!r}; used medium.")
            priority = "medium"
        frequency = str(task.get("frequency") or "daily").strip().lower()
        if frequency not in FREQUENCY_INTERVAL:
            frequency = "daily"
        category = str(task.get("category") or "general").strip().lower()
        if category not in CATEGORIES:
            category = "general"

        time = None
        if task.get("time"):
            time = to_hhmm(str(task["time"]))
            if time is None:
                problems.append(f"{label} had time {task['time']!r}, which isn't a clock time; left it flexible.")

        tasks.append({
            "pet": pet, "title": title, "category": category, "duration_minutes": duration,
            "priority": priority, "frequency": frequency, "time": time,
            "source": (str(task["source"]).strip() if task.get("source") else None),
            "reason": str(task.get("reason") or "").strip()[:300],
        })
        if len(tasks) >= MAX_TASKS:
            problems.append(f"Only the first {MAX_TASKS} tasks were kept.")
            break

    confidence = raw.get("confidence")
    try:
        confidence = min(max(float(confidence), 0.0), 1.0)
    except (TypeError, ValueError):
        confidence = None

    notes = [str(note).strip()[:300] for note in (raw.get("notes") or []) if str(note).strip()]
    return {"pets": pets, "available_minutes": minutes, "start_time": start, "tasks": tasks,
            "notes": notes, "confidence": confidence}, problems


def filter_notes(notes: list[str]) -> tuple[list[str], list[str]]:
    """Split notes into (kept, removed). Removed notes gave doses or human-medicine advice."""
    kept, removed = [], []
    for note in notes:
        (removed if DOSAGE_PATTERN.search(note) else kept).append(note)
    return kept, removed
