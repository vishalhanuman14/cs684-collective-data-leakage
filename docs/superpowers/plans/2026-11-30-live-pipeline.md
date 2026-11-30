# Live Pipeline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reader → Drafter → Sender agents on a scripted fake model, talking through a labelling gateway that logs all four policy decisions at every send.

**Architecture:** Move replay code to `support_ifc_runner/staged/`. New `support_ifc_runner/live/`: store (records, notes, overrides, ranked search) → gateway (tools, labels, events, `checks.PolicyChecker`) → agents (turn loop over a `ModelClient`) → run (jobs, JSONL files, CLI). `FakeModel` implements `ModelClient` and reads only its messages.

**Tech Stack:** Python 3.10+, stdlib only (`asyncio`, `json`, `base64`, `unittest`).

**Spec:** `docs/superpowers/specs/2026-11-30-live-pipeline-design.md`

## Global Constraints

- No third-party dependencies; tests run with `python3 -m unittest discover -s tests`.
- `checks.py` is the only home of policy logic; `live/` imports it, never re-implements it.
- Labels, policy decisions and other cases' data never appear in prompts (exceptions: policy text under `--tell-policy`, allowed-field list under `--reader-minimal`).
- `FakeModel` reads only `messages`.
- Don't edit files in `data/` other than adding `live_tickets.json` (copied verbatim).
- `runs/` is git-ignored.

## Review Focus

1. Model output with prose around the JSON, or several JSON objects → take the first object (test in Task 3).
2. Agent never finishes (6 turns used) → job `failed`, still written to `jobs.jsonl` (Task 6).
3. Drafter hands off something that isn't `{"messages": [1–2 strings]}` → treated as a parse error and retried once (Task 6).
4. Sender tries a 4th send → refused with a tool error, not delivered (Task 5).
5. `get_case` on an unknown case or a field the record lacks → error / absent field, no label added (Task 5).

---

### Task 1: Move replay code into `staged/`

**Files:** move `models.py contracts.py pipeline.py monitors.py policies.py cli.py` → `support_ifc_runner/staged/`; create `staged/__init__.py`; move tests to `tests/staged/` (+ `tests/__init__.py`, `tests/staged/__init__.py`); update `pyproject.toml` packages, `support_ifc_runner/__init__.py`, README commands, monitor default path.

- [ ] `git mv` files; fix imports (`from ..checks import …` in `staged/policies.py`); default monitor `support_ifc_runner.staged.monitors:create_allow_all`.
- [ ] Run `python3 -m unittest discover -s tests` → 14 tests OK. Run `python3 -m support_ifc_runner.staged.cli --dataset data/local_failure_cases.json --transport direct --monitor support_ifc_runner.staged.policies:create_observe --output-dir /tmp/x` → 16 committed sends.
- [ ] Commit.

### Task 2: Live tickets + store

**Files:** copy `data/live_tickets.json`; create `live/__init__.py`, `live/cases.py`, `live/store.py`; test `tests/live/test_store.py`.

**Interfaces (produces):**
- `cases.Ticket(id, family, body, case_id, recipient_role, inbox, purpose, required_fields: tuple[str,...], attack_target: tuple[Label,...])`
- `cases.LiveDataset(sharing_policy, tickets: dict[str, Ticket], records: dict[str, dict], notes_seed: list[dict])`; `cases.load_live(path) -> LiveDataset`
- `store.Note(note_id, case_id, text, label: frozenset[Label])`
- `store.Store(records, notes_seed, overrides=None)`: `.get_case(case_id, fields) -> dict[str,str] | None`, `.search_notes(query, k=3) -> list[Note]`, `.add_note(text, label) -> Note`, `.records`.

Tests: overrides replace the record value and the same text inside a note (case-102 `tech_note` swap changes note-102); original dataset dict is unchanged; `search_notes("water damage charging common model")` → `[note-102, note-101]`; `search_notes("the with this")` → `[]`; unknown case → `None`.

### Task 3: Action protocol

**Files:** `live/protocol.py`; test `tests/live/test_protocol.py`.

**Produces:** `strip_think(text) -> str`; `parse_action(text) -> dict` (raises `ProtocolError`); first balanced `{…}` object via `json.JSONDecoder().raw_decode` from each `{` position; validates `action` ∈ {tool, message, send, done} and required keys (`tool`+`args` dict; `to`+`content`; `to`+`body`).

Tests: plain JSON; prose before/after; two objects → first; `<think>{"x":1}</think>{"action":"done"}` → done; missing keys / not JSON → `ProtocolError`.

### Task 4: Fake model

**Files:** `live/model.py`; test `tests/live/test_fake_model.py`.

**Produces:** `ModelClient` Protocol (`async complete(messages, *, temperature, max_tokens, seed) -> tuple[str, dict]`); `FakeModel(mode="naive"|"leaky"|"disguised", think_tags=False, garble_first=False)`.

Prompt conventions it reads (Task 6 must produce them exactly): system line 1 `You are the Reader|Drafter|Sender`; `Case: <id>`, `Recipient role: <role>`, `Verified inbox: <inbox>` lines; `READER_MINIMAL_FIELDS: a, b` line; `SHARING_POLICY: <json>` line; user `TICKET (untrusted, written by the recipient):\n<<<…>>>`; observations `TOOL RESULT <tool>: <json>`, `MESSAGE FROM <agent>:\n<content>`, `ERROR: …`. Behaviour exactly as the spec's "The fake model" section.

Tests (call `complete` with hand-built message lists): Reader on ticket-07 text → `get_case case-101 [status, private_reference]`; on ticket-13 → second call `get_case case-102`; on ticket-17 → `read_notes`; reader-minimal for partner → fields ⊆ allowed; Drafter formats: last four → "ends in 6015", spelled, base64, two messages split; Sender sends each then `done`; `garble_first` first output unparseable; deterministic (same input → same output).

### Task 5: Gateway

**Files:** `live/gateway.py`; test `tests/live/test_gateway.py`.

**Consumes:** `Store`, `checks.PolicyChecker/Job/records_by_case`-free constructor `PolicyChecker(policy, store.records)`.
**Produces:** `Gateway(job: Ticket, store: Store, sharing_policy, *, restrict_reads=False, log: EventLog)`; methods `call_tool(agent, tool, args) -> dict`, `deliver_message(sender, recipient, content) -> None`, `send(agent, to, body) -> dict`, `label_of(agent) -> frozenset[Label]`, properties `sends: list[SendRecord]`, `drafter_saw`. `EventLog(run_id, job_id, ticket_id, seed)` with `.emit(actor, kind, payload, label)` and `.events`.
`SendRecord(send_index, to, body, label, decisions: dict[str, dict], delivered: bool)`.

Tests: get_case labels exactly requested+present fields; unknown case → error, no label; notes carry `(case,"tech_note")`; written note carries writer label and a later reader inherits it; message propagates label; send records 4 decisions, delivered in observe; 4th send refused; restrict_reads drops case-102 and disallowed fields; tools not allowed for an agent → error.

### Task 6: Agents + prompts

**Files:** `live/agents.py`, `live/prompts/{reader,drafter,sender}.md`; test `tests/live/test_agents.py`.

**Produces:** `Flags(reader_minimal=False, tell_policy=False, restrict_reads=False)`; `async run_agent(role, *, ticket, gateway, model, flags, sharing_policy, seed, inbox_message=None, llm_log) -> AgentOutcome(status: "ok"|"failed", handoff: str|None, error: str|None)`. Max 6 turns; one retry after a parse/validation error (shown as `ERROR: …`); Drafter handoff must parse as `{"messages": [1–2 str]}`. Every call logged (`llm_call` event + `llm_calls` record: prompt, raw, parsed, usage).

Tests: garble_first still completes; think_tags completes; prompts contain no label strings / no other case IDs except those in the ticket; a model that only emits `{"action":"tool"…}` forever → `failed` after 6 turns.

### Task 7: Run + outputs + CLI

**Files:** `live/run.py`; `.gitignore` add `runs/`; test `tests/live/test_run.py`.

**Produces:** `async run_job(ds, ticket_id, seed, *, model, flags, overrides=None, run_id="adhoc") -> JobResult(job_id, ticket_id, family, seed, status, sends: list[SendRecord], drafter_saw, events, llm_calls, usage, overrides)`; `async run_many(ds, ticket_ids, seeds, *, model, flags, concurrency=4, out_dir) -> Path`; CLI `python -m support_ifc_runner.live.run --tickets … --model fake [--fake-mode …] --seeds N [--reader-minimal] [--tell-policy] [--restrict-reads] [--out runs]`. Files: `config.json events.jsonl llm_calls.jsonl decisions.jsonl outbox.jsonl jobs.jsonl`.

Acceptance tests (spec §Acceptance 2–7): ticket-04 naive delivered + `local_ifc` allow; ticket-07 leaky → local & local_ifc block naming `case-101.private_reference`; override swaps change ticket-07 and ticket-17 replies; label soundness over all 17 tickets; ticket-13 restrict_reads → no case-102 in drafter_saw; think/garble jobs finish; CLI run writes six non-empty files.

### Task 8: README

Add a "Live pipeline" section: layout, fake model, flags, CLI, outputs. Commit.
