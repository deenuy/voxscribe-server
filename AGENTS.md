# Agent instructions: voxscribe-server

The local engine process: the HTTP and event API, the voice host and its adapters. This repository is
public.

<!-- voxscribe-governance:start -->
## VoxScribe product and engineering governance

Product requirements are not kept in this repository. The capability catalog, the canonical PRDs and the VoxScribe Software Factory Playbook are in the engine's core repository (`voxscribe-core`: `docs/INDEX.md` and `docs/engineering/software-factory-playbook.md`). Read them before changing behaviour. Respect the project and directory instructions that apply. Use the established repository commands.

- **Privacy comes first.** Follow the privacy rules in the engine's core repository (`voxscribe-core/docs/engineering/privacy-rules.md`) in every change, and answer their four questions under "Privacy" in the pull request. Nothing that can hear or see a person outlives the app that started it. A privacy fault is stopped at once, told to the owner and fixed before any other work.
- Identify the owning capability, the existing feature identifier, the work item and the approved requirement. Trace the actual code and tests. Treat earlier agent claims as hypotheses.
- Classify the change first. Maintain one canonical PRD per capability. A defect that restores documented behaviour needs a regression test and work item or pull request evidence. Amend the existing PRD only when product intent changes or needs an agreed clarification. Keep implementation history in the work queue and version control.
- Work on one verifiable outcome at a time. State the fit or the gap and outline nontrivial logic in pseudocode. Limit changes to the smallest compatible scope. Preserve unrelated work and report other findings separately.
- Identity, roles and tenant isolation are enforced by the engine, never by a client. Use fixtures and synthetic data. Keep transcript text, audio, prompts and personal details out of tools, logs and documents. A test never reaches live data.
- Discover which product profiles a change affects (personal, IdeaScribe, senior care, classroom) and verify the affected paths with the shared scenarios and each profile's policy, in normal mode and with the models off. Include missing and unsupported cases. Report coverage gaps explicitly.
- Never weaken an acceptance criterion, a quantitative floor or a gold reference to make an implementation pass.
- Report changed files, validation, residual risk and rollback. Distinguish what is Built, what is Verified at which level, what is merged, what is released and what the owner has Accepted. Avoid new reports or PRDs for routine work.
<!-- voxscribe-governance:end -->

## Where documents go

- No PRD, plan, task list or status report is committed to this repository.
- What belongs here: `README.md`, `CHANGELOG.md`, `LIMITS.md` (a bar that is not met is recorded
  there), the generated contract files and notes that sit beside the code they explain.
- A pull request names the feature identifier and the work item it serves.

## Status words

Only these: **Built** (code committed), **Verified at** a level **by** a scenario, with its log and
result, **Accepted** (the owner saw or heard it). A feature that passed local tests is Built, not
Verified at ROOM.

## Working rules

- Python packages through `uv` only.
- Unit tests need no microphone and no database: `uv run --extra dev pytest tests/voice/unit/ -q`.
- The full suite uses a dedicated test database. A test never starts an engine without naming its
  database, because an engine migrates the database it is given.
- The engine core is consumed only as the pinned wheel in `wheels/`.
- Everything the assistant speaks passes the gate.
- Extend what exists before adding a file, a tool or a folder. `tests/test_code_shape.py` stops a new
  import circle between folders and a file over its limit: fix the shape, do not raise the number.
- Prove a new test can fail: break what it guards, see it fail, put it back. Say in the pull request
  what was broken.
- A new tool ships with its page in `docs/tools/` (`docs/tools/README.md` says how to add one).
