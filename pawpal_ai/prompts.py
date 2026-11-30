"""Prompts for the Gemini planner.

The system prompt pins the model to one narrow job (turn a pet-care request into a JSON
plan) and to the retrieved knowledge. FEW_SHOT_EXAMPLES specialize it further: they show
the exact JSON shape, the house style for titles and reasons, and how to cite sources.
The evaluation harness can turn them off to measure the difference (--no-few-shot).
"""

from __future__ import annotations

import json

SYSTEM_PROMPT = """You are PawPal+, a pet-care planning assistant. Your only job is to turn an owner's
plain-English request into a JSON care plan that a scheduler will lay out on a timeline.

Rules:
1. Only include tasks the owner asked for. Never invent extra tasks or pets. If something is unclear, say so in "notes".
2. Use the owner's own numbers (times, lengths, priorities) when given.
3. When the owner didn't give a length, priority, or frequency, use the CARE GUIDELINES provided and copy that
   row's "source" string into the task's "source" field exactly. "Long" means about 1.5x the guideline; "quick" or
   "short" means about half.
4. Medication and feeding are always priority "high".
5. Never give medical advice, medication names the owner didn't mention, or any dose. Medical questions belong to a vet.
6. "time" is a set clock time in 24-hour "HH:MM", or null if the task can happen any time.
7. "reason" is one short sentence explaining the length and priority, based on the CARE NOTES when possible.
8. "confidence" is your 0-1 rating of how well you understood the request.
9. Reply with JSON only, matching this shape:
{"pets":[{"name":str,"species":str}],"available_minutes":int|null,"start_time":"HH:MM"|null,
 "tasks":[{"pet":str,"title":str,"category":"walk|feeding|meds|grooming|enrichment|litter|cleaning|general",
           "duration_minutes":int,"priority":"low|medium|high","frequency":"daily|weekly|once",
           "time":"HH:MM"|null,"source":str|null,"reason":str}],
 "notes":[str],"confidence":float}"""

NO_RAG_NOTE = "No care guidelines or notes are available. Use your own judgment for missing values and set source to null."

FEW_SHOT_EXAMPLES = [
    {
        "request": "I've got 45 minutes. Biscuit is my dog, he needs breakfast at 7:30 and a quick walk.",
        "plan": {
            "pets": [{"name": "Biscuit", "species": "dog"}],
            "available_minutes": 45,
            "start_time": None,
            "tasks": [
                {"pet": "Biscuit", "title": "Breakfast", "category": "feeding", "duration_minutes": 10,
                 "priority": "high", "frequency": "daily", "time": "07:30", "source": "dogs.md > Feeding",
                 "reason": "Feeding takes about 10 minutes and is never skipped."},
                {"pet": "Biscuit", "title": "Short walk", "category": "walk", "duration_minutes": 15,
                 "priority": "high", "frequency": "daily", "time": None, "source": "dogs.md > Exercise and walks",
                 "reason": "A quick walk is about half the usual 30 minutes; walks are high priority."},
            ],
            "notes": [],
            "confidence": 0.95,
        },
    },
    {
        "request": "Pepper (cat) gets her thyroid pill at 8 and I want to brush her if there's time. Also do something for the fish.",
        "plan": {
            "pets": [{"name": "Pepper", "species": "cat"}],
            "available_minutes": None,
            "start_time": None,
            "tasks": [
                {"pet": "Pepper", "title": "Thyroid pill", "category": "meds", "duration_minutes": 5,
                 "priority": "high", "frequency": "daily", "time": "08:00", "source": "cats.md > Medication routine",
                 "reason": "Medication is a fixed-time, high-priority task."},
                {"pet": "Pepper", "title": "Brushing", "category": "grooming", "duration_minutes": 10,
                 "priority": "low", "frequency": "weekly", "time": None, "source": "cats.md > Grooming",
                 "reason": "The owner said 'if there's time', so brushing is low priority."},
            ],
            "notes": ["I wasn't sure what the fish needs or what it's called, so I left it out. Tell me the task and I'll add it."],
            "confidence": 0.8,
        },
    },
]


def _context_block(context: dict) -> str:
    if not context.get("use_rag"):
        return NO_RAG_NOTE
    guidelines = [
        {k: g[k] for k in ("species", "category", "minutes", "priority", "frequency", "source")}
        for g in context.get("guidelines", [])
    ]
    notes = "\n".join(f"[{c['source']}] {c['text']}" for c in context.get("chunks", []))
    return f"CARE GUIDELINES (JSON):\n{json.dumps(guidelines)}\n\nCARE NOTES:\n{notes or '(none found)'}"


def build_draft_prompt(request: str, context: dict, few_shot: bool = True) -> str:
    parts = []
    if few_shot:
        for example in FEW_SHOT_EXAMPLES:
            parts.append(f"EXAMPLE REQUEST:\n{example['request']}\nEXAMPLE PLAN:\n{json.dumps(example['plan'])}")
    known = context.get("known_pets") or []
    parts.append(_context_block(context))
    if known:
        parts.append(f"PETS ALREADY ON FILE: {json.dumps(known)}")
    defaults = f"Defaults if the owner doesn't say: available_minutes={context.get('available_minutes')}, start_time={context.get('start_time')}."
    parts.append(defaults)
    parts.append(f"OWNER REQUEST:\n{request}\n\nReturn the JSON plan.")
    return "\n\n".join(parts)


def build_revise_prompt(request: str, context: dict, plan: dict, issues: list[dict]) -> str:
    problems = "\n".join(f"- {issue['message']}" for issue in issues)
    return "\n\n".join([
        _context_block(context),
        f"OWNER REQUEST:\n{request}",
        f"YOUR PREVIOUS PLAN:\n{json.dumps(plan)}",
        "THE SCHEDULER FOUND THESE PROBLEMS:\n" + problems,
        "Fix only these problems (for a time conflict, move the less important task's time so they don't overlap; "
        "for a skipped essential task, shorten or lower lower-priority tasks so it fits; for a skipped high-priority "
        "task, shorten it to fit the remaining time). Keep everything else the "
        "same and return the full corrected JSON plan.",
    ])
