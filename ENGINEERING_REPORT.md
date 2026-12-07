# MI-Recovery — Engineering Report

## What was built

A working reliability layer around coding agents: event ingestion, seven deterministic
detectors, evidence-based diagnostics, safe Git checkpoints, confirmed recovery operations,
and repair verification inside a throwaway git worktree.

| Layer | Files | Behaviour |
|---|---|---|
| Git | `gitops.py` | validated subprocess git, status/diff/diff-stat, checkpoint (file copies + patch + `stash create` object), path-confined restore, `git apply --check` then apply, worktrees, destructive-command refusal |
| Detection | `detector.py` | repeated failure (normalised signature), repeated patch, no-progress window, regression, change conflict, error recurrence, excessive footprint, dependency/import failure (output + import resolution) |
| Diagnostics | `diagnostics.py` | verified findings (real command/test evidence) vs labelled hypotheses, error signatures, related files, suggested next steps |
| Recovery | `engine.py` | sessions/events, detection persistence with de-duplication, checkpoints, confirmed restore/revert/apply, recovery log, loop-status for agents |
| Verification | `verify.py` | isolated worktree, baseline run, patch check/apply, second run, comparison, cleanup; no shell, metacharacter refusal, timeouts |
| Interfaces | `api.py`, `cli.py`, `sdk.py` | REST control plane, `mi-recovery` CLI, Python SDK |
| UI | `dashboard/index.html` | Overview, Sessions, Timeline, Detection, Root Cause, Checkpoints, Patch Review, Verification, Integrations, Settings — real records |

## Verification (actual runs)

```
python -m pytest -p no:warnings   → 41 passed in 104.49s
python scripts/acceptance.py      → 13/13 checks passed
```

The acceptance script creates a real Git repository with a passing pytest suite, starts a real
uvicorn server, and records agent behaviour over HTTP. Verified:

- session bound to the real repository
- three identical failing command runs → `repeated_failure` (critical, evidence event ids)
- `/loop-status` reports looping with 3 failed attempts and recommendations
- diagnostics contain verified findings and separate hypotheses
- checkpoint captures real uncommitted work (1 file)
- restore without `confirm` → HTTP 409 and the file is untouched
- restore with `confirm` rebuilds the checkpointed file
- verification runs in an isolated worktree: baseline passed → patched failed → `regressed`
- the real working tree keeps its uncommitted edit
- patch preview against the real repository
- statistics and dashboard served

Tests cover checkpoint capture/restore, uncommitted-work preservation, path traversal refusal,
destructive-git refusal, revert via tracked paths without deleting untracked files, signature
normalisation, every detector (positive, below-threshold and false-positive guard), detection
de-duplication, completion suppression, isolation of verification, workspace immutability,
patch rejection, shell-metacharacter refusal, command timeout, evidence/hypothesis separation,
recovery logging, allowed-roots enforcement, non-git refusal, API auth and confirmation flow.

## Acceptance criteria mapping

1. Install — `pip install -e .` (git required).
2. Connect an agent or event source — REST/SDK/CLI ingest.
3. Monitor a real coding task — session bound to a real repo (acceptance).
4. View file/command history — timeline endpoint and dashboard.
5. Detect repeated failures — repeated failure detector, verified.
6. Detect test regressions — regression detector, verified.
7. Create recovery checkpoints — file copies + patch + stash object.
8. Diagnostic report — verified findings vs hypotheses.
9. Test a repair in isolation — worktree verification, verified.
10. Review and approve — `confirm=true` required, logged.
11. Restore a previous state safely — restore/revert, uncommitted work preserved.
12. Verify repository health — post-repair verification records baseline vs result.

## Limitations (honest)

- Dashboard is static HTML (no React/Vite build) so it installs offline; all data is real.
- Detection is heuristic and deterministic. It can miss novel failure modes, and the
  no-progress window can fire during legitimately slow investigation.
- Tree-sitter is not used: dependency analysis combines test output parsing with
  `importlib.util.find_spec`, so it is not full language-server analysis.
- Observation requires instrumentation. The tool cannot see an agent that reports no events,
  and nothing in the UI pretends an agent is connected when it is not.
- Verification executes operator-configured commands with service-account privileges; it is
  not a sandbox. Run it against repositories you already trust.
- No automatic repair generation: MI-Recovery verifies a supplied patch and can restore
  state, but does not invent fixes (deliberately, to avoid claiming unverified repairs).
- SQLite is single-writer.

## Run

```bash
cd "D:/MI-Recovery — AI Agent Failure Recovery Engine"
python -m pip install -e ".[dev]"
mi-recovery serve                       # http://127.0.0.1:8789
mi-recovery session create --repo "D:/code/app" --task "fix parser"
mi-recovery checkpoint create <session> --label "green state"
mi-recovery diagnose <session>
python -m pytest -q
```
