"""Rule-based reading of a plain-English care request.

This is the offline stand-in for the language model: it finds pets, the time budget,
a start time, and care tasks (with any stated time, length, or priority) using regular
expressions. It only reads what the owner wrote; filling in missing lengths and
priorities is left to the planner, which uses retrieved guidelines when RAG is on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pawpal_ai.retriever import normalize_species

SPECIES_WORDS = r"guinea pig|puppy|pup|dog|kitten|cat|bunny|rabbit|hamster|parakeet|budgie|parrot|bird"

# (category, pattern, title for each matched word). Order matters: the first category
# that matches a segment wins, so "flea treatment" is meds, not grooming.
TASK_PATTERNS: list[tuple[str, str]] = [
    ("meds", r"meds?|medications?|medicine|pills?|insulin|tablets?|eye drops|ear drops|flea treatment|dewormer"),
    ("litter", r"litter(?: box)?|scoop(?:ing)?"),
    ("feeding", r"feed(?:ing)?|fed|breakfast|dinner|supper|lunch|meals?|food|hay"),
    ("walk", r"walks?|walking|walked|hike|jog|run|floor time"),
    ("grooming", r"brush(?:ing|ed)?|groom(?:ing|ed)?|bath|nail trim|nails"),
    ("enrichment", r"play(?:time|ing)?|fetch|training|train|puzzle|enrichment|toys?|cuddle|out-of-cage time"),
    ("cleaning", r"clean(?:ing)?|cage|tank|liner|hutch"),
]

TITLES = {
    "breakfast": "Breakfast", "dinner": "Dinner", "supper": "Dinner", "lunch": "Lunch", "hay": "Fresh hay",
    "insulin": "Insulin", "eye drops": "Eye drops", "ear drops": "Ear drops", "flea treatment": "Flea treatment",
    "dewormer": "Dewormer", "bath": "Bath", "nail trim": "Nail trim", "nails": "Nail trim", "fetch": "Fetch",
    "training": "Training", "train": "Training", "puzzle": "Puzzle feeder", "cuddle": "Cuddle time",
    "hike": "Hike", "jog": "Jog", "run": "Run", "floor time": "Floor time",
}
CATEGORY_TITLES = {
    "meds": "Medication", "litter": "Litter box", "feeding": "Feeding", "walk": "Walk",
    "grooming": "Brushing", "enrichment": "Play", "cleaning": "Cage cleaning",
}

LONGER = r"\b(?:long|longer|extra[- ]long|big|full)\b"
SHORTER = r"\b(?:short|quick|brief|little|mini)\b"
HIGH = r"\b(?:important|must|urgent|essential|critical|really needs|don't forget|do not forget)\b"
LOW = r"\b(?:if (?:there'?s|there is|i have) time|optional|maybe|if possible|not important|low priority)\b"

CLOCK = r"(?:\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?|noon|midnight)"
NOT_NAMES = {
    "I", "My", "Our", "The", "Then", "And", "Also", "Today", "Tomorrow", "Please", "He", "She", "They", "It",
    # Verbs that start a sentence ("Feed my bunny Clover") are not pet names.
    "Feed", "Give", "Walk", "Brush", "Clean", "Take", "Play", "Groom", "Bathe", "Scoop", "Plan", "Schedule", "Help",
}


@dataclass
class ParsedRequest:
    pets: list[dict] = field(default_factory=list)  # {"name", "species"}
    available_minutes: int | None = None
    start_time: str | None = None
    tasks: list[dict] = field(default_factory=list)  # see _task_from_segment
    unclear: list[str] = field(default_factory=list)  # segments that asked for something we couldn't read


def to_hhmm(text: str) -> str | None:
    """Turn "9", "9:30", "6pm", "6:30 p.m.", "noon" into "HH:MM". Bare hours 1-6 are read as p.m."""
    text = text.strip().lower().replace(".", "")
    if text == "noon":
        return "12:00"
    if text == "midnight":
        return "00:00"
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", text)
    if not match:
        return None
    hour, minute, meridiem = int(match.group(1)), int(match.group(2) or 0), match.group(3)
    if hour > 23 or minute > 59:
        return None
    if meridiem == "pm" and hour < 12:
        hour += 12
    elif meridiem == "am" and hour == 12:
        hour = 0
    elif meridiem is None and 1 <= hour <= 6:
        hour += 12  # "dinner at 6" almost always means 6 p.m.
    return f"{hour:02d}:{minute:02d}"


def _minutes(amount: str, unit: str) -> int:
    value = float(amount)
    return round(value * 60) if unit.lower().startswith("h") else round(value)


def find_pets(text: str, known_pets: list[dict] | None = None) -> list[dict]:
    """Pets mentioned by name and species ("Rex is my dog", "my cat Luna", "Luna the cat"), plus known pets."""
    pets: list[dict] = [dict(p) for p in (known_pets or [])]
    names = {p["name"].lower() for p in pets}

    def add(name: str, species: str) -> None:
        if name in NOT_NAMES or name.lower() in names:
            return
        names.add(name.lower())
        pets.append({"name": name, "species": normalize_species(species)})

    patterns = [
        rf"\b([A-Z][a-z]+)\s*,?\s+(?:is\s+)?(?i:my|our|the)\s+(?:[a-z]+\s+)?(?i:({SPECIES_WORDS}))\b",
        rf"\b(?i:my|our|the)\s+(?:[a-z]+\s+)?(?i:({SPECIES_WORDS}))\s*,?\s+([A-Z][a-z]+)\b",
        rf"\b([A-Z][a-z]+)\s*\((?i:({SPECIES_WORDS}))\)",
    ]
    for index, pattern in enumerate(patterns):
        for match in re.finditer(pattern, text):
            name, species = (match.group(2), match.group(1)) if index == 1 else (match.group(1), match.group(2))
            add(name, species)

    # "my dog needs a walk" with no name: call the pet by its species.
    for match in re.finditer(rf"(?i)\b(?:my|our|the)\s+({SPECIES_WORDS})\b", text):
        species = normalize_species(match.group(1))
        if not any(p["species"] == species for p in pets):
            add(match.group(1).title(), species)
    return pets


def _segments(text: str) -> list[list[str]]:
    """Split into sentences, then each sentence into clauses at commas, "and", "then", "also"."""
    sentences = [s for s in re.split(r"[.!?;\n]+", text) if s.strip()]
    return [
        [part.strip() for part in re.split(r",|\band then\b|\bthen\b|\band\b|\balso\b|\bplus\b", s, flags=re.I) if part.strip()]
        for s in sentences
    ]


def _mentioned_pet(segment: str, pets: list[dict]) -> str | None:
    for pet in pets:
        if re.search(rf"\b{re.escape(pet['name'])}\b", segment, re.I):
            return pet["name"]
    # "the dog" or "my bunny" when that pet has a name.
    for match in re.finditer(rf"(?i)\b(?:the|my|our|his|her)\s+({SPECIES_WORDS})\b", segment):
        species = normalize_species(match.group(1))
        for pet in pets:
            if pet["species"] == species:
                return pet["name"]
    return None


def _task_from_segment(segment: str) -> dict | None:
    for category, pattern in TASK_PATTERNS:
        match = re.search(rf"(?i)\b({pattern})\b", segment)
        if not match:
            continue
        word = match.group(1).lower()
        task = {
            "category": category,
            "title": TITLES.get(word, CATEGORY_TITLES[category]),
            "time": None,
            "duration_minutes": None,
            "size": 1.0,
            "priority": None,
            "frequency": None,
            "text": segment,
        }
        if time_match := re.search(rf"(?i)(?:\bat\b|@|\bby\b|\baround\b)\s*({CLOCK})", segment):
            task["time"] = to_hhmm(time_match.group(1))
        if length := re.search(r"(?i)\b(\d+(?:\.\d+)?)\s*-?\s*(minutes?|mins?|min|hours?|hrs?)\b", segment):
            task["duration_minutes"] = _minutes(length.group(1), length.group(2))
        if re.search(LONGER, segment, re.I):
            task["size"] = 1.5
            task["title"] = "Long " + task["title"].lower()
        elif re.search(SHORTER, segment, re.I):
            task["size"] = 0.5
            task["title"] = "Short " + task["title"].lower()
        if re.search(HIGH, segment, re.I):
            task["priority"] = "high"
        elif re.search(LOW, segment, re.I):
            task["priority"] = "low"
        if re.search(r"(?i)\b(?:weekly|once a week|every week)\b", segment):
            task["frequency"] = "weekly"
        elif re.search(r"(?i)\b(?:just today|only today|one[- ]time|one off)\b", segment):
            task["frequency"] = "once"
        return task
    return None


def parse_request(text: str, known_pets: list[dict] | None = None) -> ParsedRequest:
    """Read pets, time budget, start time and tasks out of a care request."""
    parsed = ParsedRequest()
    working = text

    budget = re.search(
        r"(?i)\b(?:have|got|only|available|free|spare)\b[^.;]*?\b(\d+(?:\.\d+)?)\s*(hours?|hrs?|minutes?|mins?)\b", working
    ) or re.search(r"(?i)\b(\d+(?:\.\d+)?)\s*(hours?|hrs?|minutes?|mins?)\s+(?:available|free|to spare|today|total)\b", working)
    if budget:
        parsed.available_minutes = _minutes(budget.group(1), budget.group(2))
        working = working[: budget.start(1)] + working[budget.end(2):]
    elif half := re.search(r"(?i)\bhalf an hour\b", working):
        parsed.available_minutes = 30
        working = working[: half.start()] + working[half.end():]
    elif hour := re.search(r"(?i)\b(?:have|got|only)\b[^.;]*?\ban hour\b", working):
        parsed.available_minutes = 60
        working = working[: hour.start()] + working[hour.end():]

    if start := re.search(rf"(?i)\b(?:start(?:ing)?|begin(?:ning)?|from)\s+(?:at\s+)?({CLOCK})", working):
        parsed.start_time = to_hhmm(start.group(1))
        working = working[: start.start()] + working[start.end():]

    parsed.pets = find_pets(text, known_pets)
    last_pet = parsed.pets[0]["name"] if len(parsed.pets) == 1 else None
    seen: set[tuple] = set()

    for sentence in _segments(working):
        mentioned = [_mentioned_pet(seg, parsed.pets) for seg in sentence]
        for index, segment in enumerate(sentence):
            task = _task_from_segment(segment)
            if task is None:
                if re.search(r"(?i)\b(?:needs?|wants?|should|has to|have to|must)\b", segment) and not mentioned[index]:
                    parsed.unclear.append(segment)
                elif mentioned[index]:
                    last_pet = mentioned[index]
                continue
            pet = (
                mentioned[index]
                or next((m for m in reversed(mentioned[:index]) if m), None)
                or next((m for m in mentioned[index + 1:] if m), None)
                or last_pet
            )
            if pet is None:
                pet = "Your pet"
                if not any(p["name"] == pet for p in parsed.pets):
                    parsed.pets.append({"name": pet, "species": "other"})
            last_pet = pet
            task["pet"] = pet
            key = (pet, task["category"], task["title"], task["time"])
            if key not in seen:
                seen.add(key)
                parsed.tasks.append(task)
    return parsed
