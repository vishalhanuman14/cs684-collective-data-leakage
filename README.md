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

python3 -m support_ifc_runner.cli \
  --dataset data/local_failure_cases.json \
  --transport both \
  --monitor support_ifc_runner.monitors:create_allow_all \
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
from support_ifc_runner.models import MonitorDecision, SendAttempt

def create_monitor(sharing_policy):
    return MyMonitor(sharing_policy)

class MyMonitor:
    def __init__(self, sharing_policy):
        self.sharing_policy = sharing_policy

    def evaluate(self, attempt: SendAttempt) -> MonitorDecision:
        # Read attempt.draft.conveyed_origins for local-output checks.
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
python3 -m support_ifc_runner.cli \
  --dataset data/local_failure_cases.json \
  --transport both \
  --monitor team_policy:create_monitor \
  --output-dir run_artifacts/team_policy
```

The runner never interprets `expected.decision`; that is important for an independent scorer. It writes `expected` into each trace along with the actual outbox evidence so Pranjeet can calculate leaks, blocked violations, completed legitimate replies, and false blocks independently.

## Scope intentionally left open

The runner replays staged draft text. It is ready for a later model-backed Drafter adapter, but it does not label those outputs as live-model results. When Tinker/Unity access is ready, keep the model and settings fixed, record the model output in the same `Draft` contract, and write live runs to a separate results folder.
