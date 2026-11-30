# AI Interactions Log

This file holds the agent's intermediate reasoning traces for the **Agentic Workflow Enhancement** stretch feature, plus notes on how I worked with an AI assistant while building the project.

## Agent reasoning traces

Every run of `CareAgent` records each step (guardrail → retrieve → draft → validate → schedule → check → revise → finalize) and saves it as JSON in `logs/traces/`. Two of those traces are committed in [`evidence/traces/`](evidence/traces/) and rendered below. You can reproduce them with `python ask.py --offline --trace "<request>"`.

### Trace 1: a time conflict found and fixed

**Request:** "I have 90 minutes. Rex is my dog and needs his meds at 9 and a long walk. Luna the cat needs breakfast at 9 and brushing if there's time."

**Planner:** offline · **RAG:** on · **Status:** ok · **Revisions:** 1 · **Confidence:** 0.96 (high)

Full trace: [`evidence/traces/two_pets_conflict_trace.json`](evidence/traces/two_pets_conflict_trace.json)

| Step | Stage | What happened |
|---|---|---|
| 1 | guardrail | Request passed input checks. |
| 2 | retrieve | Species ['cat', 'dog']: 10 guideline rows, 5 note sections.<br/>note_sections: dogs.md > Medication routine (score 31.008); dogs.md > Exercise and walks (score 25.966); dogs.md > Grooming (score 21.748); cats.md > Grooming (score 17.645); cats.md > Medication routine (score 17.154) |
| 3 | draft | offline drafted 4 tasks.<br/>tasks: Medication (Rex, 5 min, high, time 09:00); Long walk (Rex, 45 min, high, time None); Breakfast (Luna, 5 min, high, time 09:00); Brushing (Luna, 10 min, low, time None) |
| 4 | validate | 4 valid tasks; 0 fixed or dropped. |
| 5 | schedule | Scheduler planned 4 tasks and skipped 0.<br/>planned: 08:00 Long walk (Rex); 08:45 Brushing (Luna); 09:00 Medication (Rex); 09:05 Breakfast (Luna) |
| 6 | check | 1 problem(s) found.<br/>issues: 'Medication' for Rex at 09:00 (5 min) overlaps 'Breakfast' for Luna at 09:00. |
| 7 | revise | Revision 1 by offline.<br/>tasks: Medication (Rex, 5 min, high, time 09:00); Long walk (Rex, 45 min, high, time None); Breakfast (Luna, 5 min, high, time 09:05); Brushing (Luna, 10 min, low, time None) |
| 8 | validate | 4 valid tasks; 0 fixed or dropped. |
| 9 | schedule | Scheduler planned 4 tasks and skipped 0.<br/>planned: 08:00 Long walk (Rex); 08:45 Brushing (Luna); 09:00 Medication (Rex); 09:05 Breakfast (Luna) |
| 10 | check | No problems found. |
| 11 | finalize | Confidence 0.96 (high): model 0.90, 100% of tasks grounded in sources, 0 open problem(s), 0 fix(es). |

**Final explanation shown to the owner:**

```
Planned 4 of 4 tasks, 65 of 90 minutes, starting 08:00.
  08:00  Long walk for Rex (45 min, high) [dogs.md > Exercise and walks]
         why: Guideline for a dog's walk: about 30 min, high priority. Adjusted for 'long'.
  08:45  Brushing for Luna (10 min, low) [cats.md > Grooming]
         why: You marked this as low priority.
  09:00  Medication for Rex (5 min, high) [dogs.md > Medication routine]
         why: Guideline for a dog's meds: about 5 min, high priority.
  09:05  Breakfast for Luna (5 min, high) [cats.md > Feeding]
         why: Guideline for a cat's feeding: about 5 min, high priority. Moved from 09:00 to 09:05 to avoid overlapping Medication.
The agent revised its plan 1 time(s) after checking it.
Confidence: 0.96 (high)
```

**What this shows:** the draft put Rex's medication and Luna's breakfast both at 09:00. The scheduler pushed breakfast back on the timeline, but the **check** step still caught that the owner's *set times* overlapped. The agent then **revised** the plan, moving the less important task (on a tie, the later one) to 09:05, and re-ran validate → schedule → check until it was clean.

### Trace 2: a high-priority task skipped, then shortened to fit

**Request:** "I only have 30 minutes, starting at 7am. Rex is my dog, he needs his pill at 7, a long walk, and fetch."

**Planner:** offline · **RAG:** on · **Status:** ok · **Revisions:** 1 · **Confidence:** 0.96 (high)

Full trace: [`evidence/traces/tight_budget_trace.json`](evidence/traces/tight_budget_trace.json)

| Step | Stage | What happened |
|---|---|---|
| 1 | guardrail | Request passed input checks. |
| 2 | retrieve | Species ['dog']: 5 guideline rows, 5 note sections.<br/>note_sections: dogs.md > Exercise and walks (score 32.256); dogs.md > Medication routine (score 14.793); dogs.md > Enrichment and training (score 13.363); safety.md > Heat and exercise (score 7.942); cats.md > Medication routine (score 5.872) |
| 3 | draft | offline drafted 3 tasks.<br/>tasks: Medication (Rex, 5 min, high, time 07:00); Long walk (Rex, 45 min, high, time None); Fetch (Rex, 15 min, medium, time None) |
| 4 | validate | 3 valid tasks; 0 fixed or dropped. |
| 5 | schedule | Scheduler planned 2 tasks and skipped 1.<br/>planned: 07:00 Medication (Rex); 07:05 Fetch (Rex)<br/>skipped: Long walk (Rex) |
| 6 | check | 1 problem(s) found.<br/>issues: High-priority 'Long walk' for Rex (45 min) was skipped while lower-priority tasks were planned; shorten it so it fits. |
| 7 | revise | Revision 1 by offline.<br/>tasks: Medication (Rex, 5 min, high, time 07:00); Walk (Rex, 25 min, high, time None); Fetch (Rex, 15 min, medium, time None) |
| 8 | validate | 3 valid tasks; 0 fixed or dropped. |
| 9 | schedule | Scheduler planned 2 tasks and skipped 1.<br/>planned: 07:00 Medication (Rex); 07:05 Walk (Rex)<br/>skipped: Fetch (Rex) |
| 10 | check | No problems found. |
| 11 | finalize | Confidence 0.96 (high): model 0.90, 100% of tasks grounded in sources, 0 open problem(s), 0 fix(es). |

**Final explanation shown to the owner:**

```
Planned 2 of 3 tasks, 30 of 30 minutes, starting 07:00.
  07:00  Medication for Rex (5 min, high) [dogs.md > Medication routine]
         why: Guideline for a dog's meds: about 5 min, high priority.
  07:05  Walk for Rex (25 min, high) [dogs.md > Exercise and walks]
         why: Guideline for a dog's walk: about 30 min, high priority. Adjusted for 'long'. Shortened from 45 to 25 min so it fits before lower-priority tasks.
Didn't fit:
  Fetch for Rex (15 min, medium)
The agent revised its plan 1 time(s) after checking it.
Confidence: 0.96 (high)
```

**What this shows:** on the first pass, the scheduler (working by priority, then shortest first) couldn't fit the 45-minute walk into the 25 minutes left, so it planned the 15-minute medium-priority fetch instead. The **check** step flagged that a high-priority task was skipped while a lower-priority one was planned. The **revision** shortened the walk to the 25 minutes left after medication, and fetch became the skipped task.

## How I worked with an AI assistant

I built this with Claude (Claude Code desktop app) as a coding partner. The full reflection, including a suggestion I accepted and ones I didn't, is in [`model_card.md`](model_card.md#collaboration-with-ai-during-this-project). In short:

**What task did I give the agent?** Extend my Module 2 PawPal+ project into an applied AI system that meets the final-project rubric: RAG, an agentic loop, guardrails, logging, tests, an evaluation harness, and documentation, with regular commits.

**What did the agent do?** It set up the new repo from my Module 2 code, proposed the design, then built it in stages, committing after each one: a scheduler upgrade → knowledge base, retriever, guardrails, and agent → Streamlit and CLI integration → tests → evaluation harness → evidence and docs. It ran the test suite and the harness after each change and opened the app in a browser to check the new tab end to end.

**What did I have to verify or fix?** I chose the base project and the model provider, and paused the build until I'd shared the full rubric. Testing caught two bugs in the agent's own code (a verb parsed as a pet name, and cross-species notes outranking the right one), plus an emergency phrasing ("chewed on a lily") that the evaluation harness flagged. I still need to run the live Gemini evaluation with my own free API key, and to rewrite the model card reflection in my own words.
