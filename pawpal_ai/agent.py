"""The PawPal+ care agent: retrieve, plan, act, check, and revise.

    request
      -> guardrails.check_request        (reject, or stop with "call your vet")
      -> retrieve                        (guideline rows + care-note sections for these pets)
      -> draft plan                      (Gemini, or the offline planner)
      -> loop up to 1 + max_revisions times:
           validate the plan             (guardrails.validate_plan, citation check)
           act: build Owner/Pet/Task and run Scheduler.build_plan(respect_set_times=True)
           check: time conflicts, essential care not high priority, essential care skipped
           if problems: revise the plan  (model gets the problem list) and go again
      -> finalize                        (filter unsafe notes, confidence score, explanation, trace)

Every stage is appended to the result's trace, logged to logs/pawpal_ai.log, and the whole
trace is saved as JSON under logs/traces/.
"""

from __future__ import annotations

import logging
import time as clock
from dataclasses import asdict, dataclass, field
from datetime import date
from itertools import combinations

from pawpal_ai.guardrails import ESSENTIAL_CATEGORIES, check_request, filter_notes, validate_plan
from pawpal_ai.llm import LLMError, OfflineClient, make_client
from pawpal_ai.logging_utils import get_logger, save_trace
from pawpal_ai.offline_parser import find_pets
from pawpal_ai.retriever import Retriever, normalize_species
from pawpal_system import Owner, Pet, Scheduler, Task

log = logging.getLogger("pawpal_ai")


def _minutes(hhmm: str) -> int:
    hours, minutes = map(int, hhmm.split(":"))
    return hours * 60 + minutes


@dataclass
class AgentResult:
    request: str
    status: str  # "ok", "no_tasks", "rejected", "needs_vet"
    message: str
    mode: str
    use_rag: bool
    plan: dict = field(default_factory=dict)  # final validated plan
    schedule: list[dict] = field(default_factory=list)  # planned tasks with scheduled_time
    skipped: list[dict] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)  # problems still open after the last revision
    notes: list[str] = field(default_factory=list)
    citations: list[dict] = field(default_factory=list)  # {"source", "excerpt"}
    confidence: float = 0.0
    confidence_label: str = "low"
    revisions: int = 0
    explanation: str = ""
    trace: list[dict] = field(default_factory=list)
    trace_file: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    def apply_to_owner(self, owner: Owner, plan_date: date | None = None) -> int:
        """Add the plan's pets (if new) and tasks to an existing Owner. Returns tasks added.

        This is the human-in-the-loop step: the app only calls it after the owner reviews
        the plan and clicks to accept it.
        """
        added = 0
        for pet_info in self.plan.get("pets", []):
            if not any(p.name.lower() == pet_info["name"].lower() for p in owner.pets):
                owner.add_pet(Pet(pet_info["name"], pet_info["species"]))
        for task in self.plan.get("tasks", []):
            pet = next(p for p in owner.pets if p.name.lower() == task["pet"].lower())
            pet.add_task(Task(task["title"], task["duration_minutes"], task["priority"], task["category"],
                              task["frequency"], time=task["time"], due_date=plan_date or date.today()))
            added += 1
        return added


class CareAgent:
    """Turns a plain-English request into a checked, explained daily care plan."""

    def __init__(self, client=None, retriever: Retriever | None = None, use_rag: bool = True,
                 max_revisions: int = 2, save_traces: bool = True) -> None:
        get_logger()
        self.client = client or make_client()
        self.retriever = retriever or Retriever()
        self.use_rag = use_rag
        self.max_revisions = max_revisions
        self.save_traces = save_traces
        self._fallback = OfflineClient()

    # --- helpers ---------------------------------------------------------

    def _step(self, trace: list[dict], stage: str, summary: str, **details) -> None:
        trace.append({"step": len(trace) + 1, "stage": stage, "summary": summary, **({"details": details} if details else {})})
        log.info("[%s] %s", stage, summary)

    def _call(self, trace: list[dict], kind: str, *args) -> tuple[dict, str]:
        """Call the model; on failure fall back to the offline planner and say so in the trace."""
        method = getattr(self.client, f"{kind}_plan")
        started = clock.perf_counter()
        try:
            plan = method(*args)
            return plan, self.client.name
        except (LLMError, Exception) as exc:  # any model failure must not crash the app
            log.error("%s failed with %s: %s", kind, self.client.name, exc)
            self._step(trace, "fallback", f"{self.client.name} failed ({type(exc).__name__}); used the offline planner instead.",
                       error=str(exc)[:300])
            return getattr(self._fallback, f"{kind}_plan")(*args), "offline (fallback)"
        finally:
            log.info("%s call took %.2fs", kind, clock.perf_counter() - started)

    def _retrieve(self, request: str, known_pets: list[dict]) -> dict:
        pets = find_pets(request, known_pets)
        species = sorted({normalize_species(p["species"]) for p in pets})
        guidelines = [asdict(g) for s in species for g in self.retriever.guidelines_for(s)]
        chunks = [asdict(c) for c in self.retriever.search(request, species, k=5)]
        return {"species": species, "guidelines": guidelines, "chunks": chunks}

    def _check(self, plan: dict, scheduler: Scheduler, task_objects: list[Task]) -> list[dict]:
        issues = []
        tasks = plan["tasks"]
        for index, task in enumerate(tasks):
            if task["category"] in ESSENTIAL_CATEGORIES and task["priority"] != "high":
                issues.append({"code": "essential_low_priority", "task": index,
                               "message": f"'{task['title']}' for {task['pet']} is {task['category']} but only {task['priority']} priority; it must be high."})
        timed = [i for i, t in enumerate(tasks) if t["time"]]
        for a, b in combinations(sorted(timed, key=lambda i: _minutes(tasks[i]["time"])), 2):
            if _minutes(tasks[b]["time"]) < _minutes(tasks[a]["time"]) + tasks[a]["duration_minutes"]:
                issues.append({"code": "conflict", "tasks": [a, b],
                               "message": f"'{tasks[a]['title']}' for {tasks[a]['pet']} at {tasks[a]['time']} ({tasks[a]['duration_minutes']} min) "
                                          f"overlaps '{tasks[b]['title']}' for {tasks[b]['pet']} at {tasks[b]['time']}."})
                break  # fix one conflict at a time; moving a task can create or clear others
        for task_obj in scheduler.skipped:
            index = next(i for i, t in enumerate(task_objects) if t is task_obj)
            if tasks[index]["category"] in ESSENTIAL_CATEGORIES:
                issues.append({"code": "skipped_essential", "task": index,
                               "message": f"'{tasks[index]['title']}' for {tasks[index]['pet']} didn't fit in {plan['available_minutes']} minutes, "
                                          "but essential care can't be skipped."})
            elif tasks[index]["priority"] == "high" and any(t.priority_rank() < 3 for t in scheduler.planned):
                issues.append({"code": "skipped_high", "task": index,
                               "message": f"High-priority '{tasks[index]['title']}' for {tasks[index]['pet']} ({tasks[index]['duration_minutes']} min) "
                                          "was skipped while lower-priority tasks were planned; shorten it so it fits."})
        return issues

    @staticmethod
    def _build(plan: dict, plan_date: date) -> tuple[Owner, Scheduler, list[Task]]:
        owner = Owner("You", plan["available_minutes"])
        pets = {}
        for pet_info in plan["pets"]:
            pets[pet_info["name"].lower()] = Pet(pet_info["name"], pet_info["species"])
            owner.add_pet(pets[pet_info["name"].lower()])
        task_objects = []
        for task in plan["tasks"]:
            task_obj = Task(task["title"], task["duration_minutes"], task["priority"], task["category"],
                            task["frequency"], time=task["time"], due_date=plan_date)
            pets[task["pet"].lower()].add_task(task_obj)
            task_objects.append(task_obj)
        scheduler = Scheduler(owner, start_time=plan["start_time"], plan_date=plan_date)
        scheduler.build_plan(respect_set_times=True)
        return owner, scheduler, task_objects

    # --- main entry point -------------------------------------------------

    def run(self, request: str, known_pets: list[dict] | None = None, available_minutes: int = 60,
            start_time: str = "08:00", plan_date: date | None = None) -> AgentResult:
        plan_date = plan_date or date.today()
        known_pets = known_pets or []
        trace: list[dict] = []
        result = AgentResult(request=request, status="ok", message="", mode=self.client.name, use_rag=self.use_rag, trace=trace)
        log.info("=== New request (%s, rag=%s): %r", self.client.name, self.use_rag, request[:200])

        # 1. Input guardrails
        check = check_request(request)
        self._step(trace, "guardrail", "Request passed input checks." if check.ok else f"Request stopped: {check.flags}",
                   flags=check.flags)
        if not check.ok:
            result.status, result.message = check.status, check.message
            if check.status == "needs_vet":
                chunk = next(c for c in self.retriever.chunks if c.source == "safety.md > Emergencies")
                result.citations = [{"source": chunk.source, "excerpt": chunk.text}]
                result.confidence, result.confidence_label = 1.0, "high"
            return self._finish(result)

        # 2. Retrieve
        context = {"known_pets": known_pets, "available_minutes": available_minutes, "start_time": start_time,
                   "use_rag": self.use_rag, "guidelines": [], "chunks": []}
        if self.use_rag:
            found = self._retrieve(check.cleaned, known_pets)
            context.update(guidelines=found["guidelines"], chunks=found["chunks"])
            self._step(trace, "retrieve",
                       f"Species {found['species'] or ['none found']}: {len(found['guidelines'])} guideline rows, "
                       f"{len(found['chunks'])} note sections.",
                       note_sections=[f"{c['source']} (score {c['score']})" for c in found["chunks"]])
        else:
            self._step(trace, "retrieve", "RAG is off: planning without guidelines or notes.")

        # 3. Draft
        raw, used = self._call(trace, "draft", check.cleaned, context)
        result.mode = used
        self._step(trace, "draft", f"{used} drafted {len(raw.get('tasks') or [])} tasks.", plan=raw)

        valid_sources = {c.source for c in self.retriever.chunks}
        plan, scheduler, task_objects, all_problems = {}, None, [], []
        for attempt in range(self.max_revisions + 1):
            # 4a. Validate
            plan, problems = validate_plan(raw, available_minutes, start_time)
            for task in plan["tasks"]:
                if task["source"] and task["source"] not in valid_sources:
                    problems.append(f"'{task['title']}' cited {task['source']!r}, which isn't in the knowledge base; citation removed.")
                    task["source"] = None
            all_problems.extend(problems)
            self._step(trace, "validate", f"{len(plan['tasks'])} valid tasks; {len(problems)} fixed or dropped.", problems=problems)
            if not plan["tasks"]:
                break

            # 4b. Act
            owner, scheduler, task_objects = self._build(plan, plan_date)
            self._step(trace, "schedule", f"Scheduler planned {len(scheduler.planned)} tasks and skipped {len(scheduler.skipped)}.",
                       planned=[f"{t.scheduled_time} {t.title} ({t.pet_name})" for t in scheduler.planned],
                       skipped=[f"{t.title} ({t.pet_name})" for t in scheduler.skipped])

            # 4c. Check
            issues = self._check(plan, scheduler, task_objects)
            self._step(trace, "check", "No problems found." if not issues else f"{len(issues)} problem(s) found.",
                       issues=[i["message"] for i in issues])
            if not issues:
                result.issues = []
                break
            result.issues = [i["message"] for i in issues]
            if attempt == self.max_revisions:
                self._step(trace, "check", "Stopped revising: reached the revision limit; remaining problems are shown to the owner.")
                break

            # 4d. Revise
            raw, used = self._call(trace, "revise", check.cleaned, context, plan, issues)
            result.revisions += 1
            self._step(trace, "revise", f"Revision {result.revisions} by {used}.", plan=raw)

        result.plan = plan
        if not plan.get("tasks"):
            result.status = "no_tasks"
            result.message = ("I couldn't find any care tasks in that request. Try something like: "
                              "'Rex is my dog. He needs a walk and breakfast at 8. I have 45 minutes.'")
            result.notes = plan.get("notes", [])
            return self._finish(result)

        # 5. Finalize
        notes, removed = filter_notes(plan["notes"])
        if removed:
            self._step(trace, "guardrail", f"Removed {len(removed)} note(s) with medication doses or medicine advice.", removed=removed)
            notes.append("Some advice was removed because it mentioned medication doses. Ask your vet about medication.")
        result.notes = notes + [p for p in all_problems if "dropped" in p]
        index_of = {id(task_obj): i for i, task_obj in enumerate(task_objects)}
        result.schedule = [{**plan["tasks"][index_of[id(t)]], "scheduled_time": t.scheduled_time} for t in scheduler.planned]
        result.skipped = [plan["tasks"][index_of[id(t)]] for t in scheduler.skipped]
        sources = sorted({t["source"] for t in plan["tasks"] if t["source"]})
        chunk_text = {c.source: c.text for c in self.retriever.chunks}
        result.citations = [{"source": s, "excerpt": chunk_text[s]} for s in sources]

        grounded = sum(1 for t in plan["tasks"] if t["source"]) / len(plan["tasks"])
        model_conf = plan["confidence"] if plan["confidence"] is not None else 0.7
        penalty = min(0.15 * len(result.issues), 0.45) + min(0.05 * len(all_problems), 0.2)
        result.confidence = round(min(max(0.4 * model_conf + 0.4 * grounded + 0.2 - penalty, 0.0), 1.0), 2)
        result.confidence_label = "high" if result.confidence >= 0.75 else "medium" if result.confidence >= 0.5 else "low"
        self._step(trace, "finalize",
                   f"Confidence {result.confidence} ({result.confidence_label}): model {model_conf:.2f}, "
                   f"{grounded:.0%} of tasks grounded in sources, {len(result.issues)} open problem(s), {len(all_problems)} fix(es).")
        used_minutes = sum(t["duration_minutes"] for t in result.schedule)
        result.message = (f"Planned {len(result.schedule)} of {len(plan['tasks'])} tasks, {used_minutes} of "
                          f"{plan['available_minutes']} minutes, starting {plan['start_time']}.")
        result.explanation = self._explain(result)
        return self._finish(result)

    def _explain(self, result: AgentResult) -> str:
        lines = [result.message]
        for task in result.schedule:
            cite = f" [{task['source']}]" if task["source"] else ""
            lines.append(f"  {task['scheduled_time']}  {task['title']} for {task['pet']} "
                         f"({task['duration_minutes']} min, {task['priority']}){cite}")
            if task["reason"]:
                lines.append(f"         why: {task['reason']}")
        if result.skipped:
            lines.append("Didn't fit:")
            lines += [f"  {t['title']} for {t['pet']} ({t['duration_minutes']} min, {t['priority']})" for t in result.skipped]
        if result.issues:
            lines.append("Still needs your attention:")
            lines += [f"  - {issue}" for issue in result.issues]
        if result.revisions:
            lines.append(f"The agent revised its plan {result.revisions} time(s) after checking it.")
        lines.append(f"Confidence: {result.confidence} ({result.confidence_label})")
        return "\n".join(lines)

    def _finish(self, result: AgentResult) -> AgentResult:
        log.info("Result: %s, %d planned, confidence %.2f", result.status, len(result.schedule), result.confidence)
        if self.save_traces:
            try:
                result.trace_file = str(save_trace(result.to_dict()))
            except OSError as exc:  # never fail a plan because the log folder isn't writable
                log.error("Couldn't save trace: %s", exc)
        return result
