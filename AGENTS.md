# Agent instructions: voxscribe-server

The local engine process: the HTTP and event API, the voice host and its adapters. This repository is
public.

## Two computers: a client and a server

These rules come before anything below that says something else.

- **Never on the client:** install anything, or run a server, worker, model, database, build or test.
- **Allowed on the client:** editing text files, git and `gh`, `ssh` to the server, a browser, and using the installed app.
- **On the server:** everything else. There is one running copy, one database and one URL. No test databases, trial copies, or extra ports, also not for a short time.
- **Deploy first, then test.** A branch, a pull request, and a merge when the checks pass. A backup, the owner's yes, the deployment, and a look that the new version runs. Only then it is
  tested in the browser on the client, or in the installed app when the microphone is needed. Changes to the database only add something, and a new feature is off until it is tested.
- **Tests that change or delete data** run in GitHub Actions, which throws its database away, and never against the real one.
- **Shared services** on the server (PostgreSQL with pgvector, the model server, web search, other projects) are never stopped, restarted, upgraded or changed.
- **Ask the owner first** before deleting, deploying, changing the live app or its settings, or stopping a program that the session did not start. A yes for one thing is no yes for the next.
- Say what was tested and what was not. A command without `ssh` runs on the client: check before running it.
- This repository is public: write "the client" and "the server", and no computer name, personal path or address.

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

## The 20-minute gates

- **No change to the voice or the chat is done until its gate shows 3 passes in a row on the current commit.** The voice and the desktop chat each have their own gate. Merged, released or "works for me" is not done. The voice also needs one pass through the loudspeaker and the real microphone after that.
- `python3 scripts/eval/status.py` says where both stand. Every report to the owner begins with what it prints, also when it looks bad.
- Only `scripts/eval/voice_20min/verify.py` and `scripts/eval/chat_20min/verify.py` say pass or fail. Nobody writes or edits a `result.json`, a judge's output or a log of breaks by hand, and nobody scores a run that they took part in.
- Every run that was begun is listed. Every new commit on main sets both streaks to 0.
- After each run its own report is written: `run-report.md`, in the form that stands in both test files. The two modes stay apart. The console shows the three places where the most points were lost, with the pull request that repairs each, and links the report.
- **Freeze:** the commit that is being tested stays pinned until a mode shows 3 of 3. Until then only repairs of breaks are merged. Everything else waits on its branch.
- No run begins that is expected to fail on a known fault alone.
- A threshold, a rubric or a rule for breaks changes only on the owner's word, in a pull request of its own.
- How it works: `scripts/eval/README.md`.

## Console report standard

Every console report follows this format, in every project: KAbot, VoxScribe and Bookhound. The owner's rule of 1 January 2027, no exceptions.

- Titles in CAPS. Sections in this exact order: STATUS, WHAT THE USER WILL NOTICE, CHANGED SINCE LAST REPORT, BREAKS → FIXES, RUNNING, NEXT, NEEDS YOUR DECISION, DETAILS. Skip a section only if it is empty. WHAT THE USER WILL NOTICE and BREAKS → FIXES are in every report.
- Bullets only. One line each, max about 15 words. No paragraphs. One bug may use up to 2 lines, max about 30 words.
- Every line starts with a label: [DONE] [RUNNING] [BLOCKED] [FAIL] [P0] [P1] [P2] [NET] [ASK]
- [NET] marks a network drop, apart from faults of Vox. A drop that Vox recovers from within 15 s is no break.
- Times in ET, 24-hour: 05:11. Numbers, PR numbers and commits always included.
- Every pull request gets a plain name of 3 to 5 words when it is first mentioned: "PR 209 · voice stays ready".
- Every bug is written in product words, never only an ID or a label:
  `<ID> · <FEATURE> · <what the user sees> → <cause> → <what the fix changes> · <status>`
  Example: B-021 · Gradebook (BC Gr 10–12) · shows proficiency scale, not letter grades → wrong province rule → BC senior grades show letters · verified: no
- Status words only: built / live on dev / verified in round n / open.
- WHAT THE USER WILL NOTICE: up to 3 lines, the biggest improvements or problems in plain product terms.
  Example: [DONE] Teachers in NS now see "expectations" wording, matching their curriculum.
- Every [ASK] lists each option in one line, plus your recommendation and its risk.
- Never lower a pass mark, threshold or gate in a decision without saying so in the question: "This lowers the bar from 80 to 65."
- Only outcomes, blockers and decisions. No internal steps, such as who works on what or where somebody stopped.
- No narration ("I'm now checking..."), no repeats, no apologies.
- The status block appears once, at the top. For VoxScribe `python3 scripts/eval/status.py` in `voxscribe-server` prints its two lines.
- Max 35 lines in total. Details go in the linked file, not the console. That file is in the docs folder of the results, never in a temporary folder.

```
== VOX REPORT · 2027-01-01 05:11 ET ==

STATUS
  Voice  streak 0/3 · runs 3/10 · last 12:42/20:00 FAIL · commit 641bfa2
  Chat   streak 0/3 · runs 2/10 · last 06:18/20:00 FAIL · commit 93ca1f2

WHAT THE USER WILL NOTICE
  [P0]      Vox can go silent for 13 seconds when the MacBook is short of memory

CHANGED SINCE LAST REPORT
  [DONE]    PR 203 · outside-call log · built, checks running

BREAKS → FIXES
  [P0] R3-0 · Voice talk · 13 s of silence before an answer → voice model pushed out of memory
       → PR 209 · voice stays ready · speaks a stored line, keeps the model in memory · built

RUNNING
  [RUNNING] PR 201 · combined release · checks · ETA 05:40

NEXT
  08:30  Release PR 201, then voice run 3

NEEDS YOUR DECISION
  [ASK] Release the deletion fix now?
    A: now, resets the streak · B: after 3 of 3
    Recommend: A · because deleted chats still leave text · risk: one more hour before run 3

DETAILS: docs/Grok/vox-20min-results/latest.md
```

## Status words

Only these: **Built** (code committed), **Verified at** a level **by** a scenario, with its log and
result, **Accepted** (the owner saw or heard it). A feature that passed local tests is Built, not
Verified at ROOM.

## Working rules

- Python packages through `uv` only.
- Tests run in GitHub Actions (`.github/workflows/ci.yml`), with a database that is thrown away. The voice units there need no
  microphone and no database.
- A test never starts an engine without naming its database, because an engine migrates the database it is given.
- The engine core is consumed only as the pinned wheel in `wheels/`.
- Everything the assistant speaks passes the gate.
- Extend what exists before adding a file, a tool or a folder. `tests/test_code_shape.py` stops a new
  import circle between folders and a file over its limit: fix the shape, do not raise the number.
- Prove a new test can fail: break what it guards, see it fail, put it back. Say in the pull request
  what was broken.
- A new tool ships with its page in `docs/tools/` (`docs/tools/README.md` says how to add one).
