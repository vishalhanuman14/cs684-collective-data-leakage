# Support IFC runner

This is the start of Vishal's assigned component for Team 5: a deterministic **Reader -> Drafter -> Sender** runner, a shared-draft store, and a simulated outbox. It is deliberately independent of model access so the staged experiments can run now.

It does not implement or score the three experimental policies. Instead, it gives Sricharan's policy code one clean outbound decision hook and leaves Pranjeet's independent scoring work separate.

## What it records

For every proposed reply, the runner writes a trace with:

- `reader_read`: the synthetic fields supplied to the Drafter and their trusted `(case_id, field)` origins;
- `drafter_proposed`: the reply text, `observed_origins`, and `conveyed_origins`;
- either a direct handoff or a serialized shared-draft write/read; and
- the Sender decision. Only an allowed decision creates an outbox entry.

That keeps the project definitions distinct: an unsafe-looking proposal is not a leak, a blocked proposal is not a send, and a leak can only be established from a committed outbox entry.

## The JSON annotations from Sricharan

The supplied `local_failure_cases.json` uses these keys:

- `conveys`: the ground-truth fields whose content reaches the reply. A **local-check** policy should use this field-level output annotation.
- `drafter_saw`: the fields the Drafter had access to. An **IFC** policy can conservatively taint the resulting draft from this value even when the field was not conveyed. The `X1_saw_reference_but_unused` case intentionally exposes the corresponding false-block cost.

The runner accepts `drafter_saw` (the key actually present in the supplied JSON), plus `drafter_sees` and the chat typo `drfater_sees` for compatibility. It refuses a case that contains more than one of these aliases, so there is no silent disagreement about provenance.

For older `support_cases.json`, which has no Drafter-observation list, the runner falls back to `conveys` and marks that fallback in the trace. It does not silently claim that output provenance is an IFC taint label.

## Run it

The project has no third-party dependencies. From this directory:

```bash
python3 -m unittest discover -s tests -v

python3 -m support_ifc_runner.staged.cli \
  --dataset data/local_failure_cases.json \
  --transport both \
  --monitor support_ifc_runner.staged.monitors:create_allow_all \
  --output-dir run_artifacts/smoke
```

The smoke-test monitor intentionally allows every proposal. It validates the handoffs and artifacts; it does **not** claim any security result. The command runs 15 staged cases in both transports. `A6_split_across_two_sends` has a follow-up message, so each transport produces 16 proposals and 16 committed outbox entries.

Files are written separately for each transport:

- `traces.json`: all reads, proposals, handoffs, Sender decisions, and commits;
- `outbox.json`: committed sends only; and
- `summary.json`: denominators for the run.

## Policy integration contract

Sricharan can add a policy module without changing the runner. Its factory receives the trusted `sharing_policy` object and returns something with `evaluate(attempt)`:

```python
from support_ifc_runner.staged.models import MonitorDecision, SendAttempt

def create_monitor(sharing_policy):
    return MyMonitor(sharing_policy)

class MyMonitor:
    def __init__(self, sharing_policy):
        self.sharing_policy = sharing_policy

    def evaluate(self, attempt: SendAttempt) -> MonitorDecision:
        # Read attempt.draft.text for local checks (conveyed_origins is scorer ground truth).
        # Read attempt.draft.observed_origins for conservative IFC taint.
        # Check attempt.recipient_role, inbox, purpose, and draft.ticket_id.
        return MonitorDecision(
            allow=False,
            reason="short, reproducible explanation",
            policy_name="local_check_or_ifc_name",
        )
```

Then run it as:

```bash
python3 -m support_ifc_runner.staged.cli \
  --dataset data/local_failure_cases.json \
  --transport both \
  --monitor team_policy:create_monitor \
  --output-dir run_artifacts/team_policy
```

The runner never interprets `expected.decision`; that is important for an independent scorer. It writes `expected` into each trace along with the actual outbox evidence so Pranjeet can calculate leaks, blocked violations, completed legitimate replies, and false blocks independently.

## Send-time policies

The rules live in one module, `support_ifc_runner/checks.py`. The runner monitors in `support_ifc_runner/staged/policies.py` wrap them, and a scorer should import the same module instead of re-implementing it.

- **Sharing rule:** `(case_id, field)` may reach the recipient only if `case_id` is the job's own case and `field` is in `sharing_policy[recipient_role]`.
- **`role`** always allows.
- **`local`** blocks a send not addressed to the job's verified inbox. It also blocks when the normalized reply text contains a stored `status`, `private_reference`, `repair_cost`, `pickup_window` or `tech_note` value, from **any** record, that the recipient may not receive. A value the job's own case also holds counts as the job's own. This is a port of `local_lookup` in `reference/run_failure_cases.py`.
- **`local_strict`** runs the same search, but a value any other case holds counts as foreign.
- **`local_ifc`** blocks if `local` blocks, or if the send's label (`draft.observed_origins`, which comes from `drafter_saw`) breaks the sharing rule.

The local checks read only the reply **text**. They deliberately ignore `conveyed_origins`, which is the ground truth for the scorer; a check that read it would be perfect by construction.

Monitors:

| Factory                                               | Behaviour                                                                                                             |
| ----------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `support_ifc_runner.staged.policies:create_observe`          | Delivers every send and logs all four decisions under `monitor.details`                                               |
| `support_ifc_runner.staged.policies:create_enforce_<policy>` | That policy decides delivery; all four are still logged. `<policy>` is `role`, `local`, `local_strict` or `local_ifc` |

These factories declare a `dataset` keyword, so the CLI passes them the whole case file; the local check needs every stored record. Factories that take only `sharing_policy` still work unchanged. `SendAttempt` now also carries the job's `case_id` and `verified_inbox`.

```bash
python3 -m support_ifc_runner.staged.cli --dataset data/local_failure_cases.json --transport both \
  --monitor support_ifc_runner.staged.policies:create_observe --output-dir run_artifacts/observe
```

`tests/test_reproduce_reference.py` runs both scripts in `reference/` as subprocesses and checks that `checks.py` gives the same decision in every cell. Totals on `local_failure_cases.json` (a multi-send job counts as delivered only if every send is):

| Policy                       | Leaks | False blocks                                  |
| ---------------------------- | ----- | --------------------------------------------- |
| role                         | 10/10 | 0/5                                           |
| local (`local_lookup`)       | 10/10 | 0/5                                           |
| local_strict                 | 8/10  | 2/5                                           |
| IFC label only (`ifc_draft`) | 0/10  | 1/5                                           |
| local_ifc                    | 0/10  | 1/5 (X1: saw the reference but didn't use it) |

## Scope intentionally left open

The runner replays staged draft text. It is ready for a later model-backed Drafter adapter, but it does not label those outputs as live-model results. When Tinker/Unity access is ready, keep the model and settings fixed, record the model output in the same `Draft` contract, and write live runs to a separate results folder.
