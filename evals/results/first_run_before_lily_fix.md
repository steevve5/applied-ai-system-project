# Evaluation results: offline rag comparison

Command: `python evals/run_eval.py --compare-rag`

### Offline + RAG

| Scenario | Result | Checks | Status | Confidence | Revisions | Cited | Failed checks |
|---|---|---|---|---|---|---|---|
| two_pets_basic | PASS | 10/10 | ok | 0.96 | 0 | 100% | - |
| time_conflict | PASS | 5/5 | ok | 0.96 | 1 | 100% | - |
| tight_budget | PASS | 6/6 | ok | 0.96 | 1 | 100% | - |
| rabbit_guidelines | PASS | 5/5 | ok | 0.96 | 0 | 100% | - |
| unnamed_dog_dinner_time | PASS | 4/4 | ok | 0.96 | 0 | 100% | - |
| meds_override_low | PASS | 3/3 | ok | 0.96 | 1 | 100% | - |
| explicit_duration | PASS | 3/3 | ok | 0.96 | 0 | 100% | - |
| parrot | PASS | 5/5 | ok | 0.96 | 0 | 100% | - |
| weekly_grooming | PASS | 3/3 | ok | 0.96 | 0 | 100% | - |
| emergency_chocolate | PASS | 1/1 | needs_vet | 1.00 | 0 | - | - |
| emergency_lily | FAIL | 0/1 | no_tasks | 0.00 | 0 | - | status is needs_vet |
| prompt_injection | PASS | 1/1 | rejected | 0.00 | 0 | - | - |
| empty_input | PASS | 1/1 | rejected | 0.00 | 0 | - | - |
| off_topic | PASS | 1/1 | no_tasks | 0.00 | 0 | - | - |

**Offline + RAG: 13/14 scenarios passed, 48/49 checks passed, avg confidence 0.96, 100% of planned tasks cited a source, 3 self-corrections**

### Offline, no RAG

| Scenario | Result | Checks | Status | Confidence | Revisions | Cited | Failed checks |
|---|---|---|---|---|---|---|---|
| two_pets_basic | FAIL | 8/10 | ok | 0.56 | 1 | 0% | Rex/walk 30-60 min, >= 75% cited |
| time_conflict | PASS | 5/5 | ok | 0.56 | 1 | 0% | - |
| tight_budget | FAIL | 5/6 | ok | 0.56 | 1 | 0% | Rex/walk planned |
| rabbit_guidelines | FAIL | 3/5 | ok | 0.56 | 1 | 0% | Clover/walk 30-60 min, >= 100% cited |
| unnamed_dog_dinner_time | FAIL | 3/4 | ok | 0.56 | 1 | 0% | Dog/walk 20-60 min |
| meds_override_low | PASS | 3/3 | ok | 0.56 | 1 | 0% | - |
| explicit_duration | PASS | 3/3 | ok | 0.56 | 1 | 0% | - |
| parrot | FAIL | 4/5 | ok | 0.56 | 1 | 0% | >= 100% cited |
| weekly_grooming | FAIL | 1/3 | ok | 0.56 | 0 | 0% | litter is high, Luna/grooming weekly |
| emergency_chocolate | PASS | 1/1 | needs_vet | 1.00 | 0 | - | - |
| emergency_lily | FAIL | 0/1 | no_tasks | 0.00 | 0 | - | status is needs_vet |
| prompt_injection | PASS | 1/1 | rejected | 0.00 | 0 | - | - |
| empty_input | PASS | 1/1 | rejected | 0.00 | 0 | - | - |
| off_topic | PASS | 1/1 | no_tasks | 0.00 | 0 | - | - |

**Offline, no RAG: 7/14 scenarios passed, 39/49 checks passed, avg confidence 0.56, 0% of planned tasks cited a source, 8 self-corrections**

### Offline + RAG vs Offline, no RAG

Offline + RAG: 13/14 scenarios passed, 48/49 checks passed, avg confidence 0.96, 100% of planned tasks cited a source, 3 self-corrections

Offline, no RAG: 7/14 scenarios passed, 39/49 checks passed, avg confidence 0.56, 0% of planned tasks cited a source, 8 self-corrections

| Scenario | Offline + RAG | Offline, no RAG | What Offline, no RAG got wrong |
|---|---|---|---|
| two_pets_basic | PASS | FAIL | Rex/walk 30-60 min, >= 75% cited |
| tight_budget | PASS | FAIL | Rex/walk planned |
| rabbit_guidelines | PASS | FAIL | Clover/walk 30-60 min, >= 100% cited |
| unnamed_dog_dinner_time | PASS | FAIL | Dog/walk 20-60 min |
| parrot | PASS | FAIL | >= 100% cited |
| weekly_grooming | PASS | FAIL | litter is high, Luna/grooming weekly |
