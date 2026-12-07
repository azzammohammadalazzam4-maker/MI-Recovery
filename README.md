# MI-Recovery — Failure Detection and Safe Recovery for AI Coding Agents

MI-Recovery watches a coding agent work on a real Git repository, records what it actually
did, detects unproductive behaviour with deterministic rules, protects working states, and
verifies proposed repairs in an isolated worktree before anything touches your checkout.

**Detect failure early. Preserve working states. Recover safely. Verify every repair.**

## What it does

- Records what a coding agent actually did: file edits, commands, test outcomes, errors.
- Detects repeated failed fixes, loops without progress, regressions, conflicting edits,
  recurring errors, oversized changes and broken imports — with evidence, not guesses.
- Produces diagnostics that separate verified findings from labelled hypotheses.
- Takes Git checkpoints that preserve uncommitted work, and restores only what you confirm.
- Verifies a proposed repair in a throwaway worktree (baseline → patched tests) before you apply it.
- Exposes loop status so an agent can stop retrying and change strategy.

```
 agent / CLI / SDK ──▶ events ──▶ SQLite ──▶ detectors ──▶ diagnostics (facts vs hypotheses)
                                   │
                  checkpoints ◀────┘                 verify ──▶ throwaway git worktree
             (files + patch + stash)                              baseline vs patched tests
```

## Install

```bash
cd "D:/MI-Recovery — AI Agent Failure Recovery Engine"
python -m venv .venv
.venv/Scripts/activate        # Windows
python -m pip install -e ".[dev]"
mi-recovery serve             # http://127.0.0.1:8789 (dashboard at /)
```

Requires Python 3.11+ and `git` on PATH. No cloud service, no API key, no model is required.

## Monitor a real task

```bash
# 1. Bind a task to a repository
mi-recovery session create --repo "D:/code/my-app" --task "fix the failing parser test" --agent claude-code

# 2. Record what the agent does (from a wrapper, MCP bridge or your own loop)
mi-recovery event <session-id> file_modified --payload '{"path":"parser.py","patch":"...","added":4,"deleted":2}'
mi-recovery event <session-id> command_executed --command "python -m pytest -q" --exit-code 1 --output out.txt
mi-recovery event <session-id> test_run --payload '{"command":"pytest","exit_code":1,"failed_tests":["test_parse_empty"]}'

# 3. Ask what is happening
mi-recovery detect <session-id>
mi-recovery diagnose <session-id>          # verified findings + labelled hypotheses
```

Python SDK:

```python
from mi_recovery.sdk import RecoveryClient

with RecoveryClient("http://127.0.0.1:8789") as client:
    session = client.start_session("D:/code/my-app", task="fix parser", agent="my-agent")
    sid = session["id"]
    client.file_modified(sid, "parser.py", patch=diff, added=4, deleted=2)
    client.command(sid, "python -m pytest -q", exit_code=1, output=output)
    print(client.loop_status(sid))          # looping, failed attempts, recommendations
    print(client.diagnostics(sid))          # evidence-based report
```

## Detectors (deterministic, configurable)

| Detector | Trigger | Default |
|---|---|---|
| Repeated failure | same command + same normalised error signature N times | 3 |
| Repeated patch | byte-identical patch applied more than once | 2 |
| No progress | N events with commands but no source change and no green test | 8 events |
| Regression | a test that passed earlier now fails | — |
| Change conflict | overlapping edited line ranges in one file from different sources | — |
| Error recurrence | an error signature returns after a green run | — |
| Excessive modification | files or changed lines beyond the task footprint | 12 files / 800 lines |
| Dependency failure | `ModuleNotFoundError`/import errors, or added imports that cannot be resolved | — |

Every finding carries a severity, a confidence, the event ids that prove it, and a
recommendation. Detections never claim more than the evidence shows.

## Safe recovery

```bash
mi-recovery checkpoint create <session> --label "before refactor"
mi-recovery restore <session> --checkpoint <id> --confirm        # copies checkpointed files back
mi-recovery revert  <session> --checkpoint <id> --confirm        # tracked paths from the commit
mi-recovery patch preview <session> --file fix.diff              # git apply --check
mi-recovery patch apply   <session> --file fix.diff --confirm    # reviewed operation only
mi-recovery verify <session> --file fix.diff                     # isolated worktree run
```

A checkpoint stores, without touching your work:

- the current commit and branch,
- `git diff HEAD` plus the staged diff,
- a `git stash create` object (kept under `refs/mi-recovery/checkpoints/…`),
- byte copies of every modified and untracked file.

Restores never delete files and only overwrite paths present in the checkpoint. Nothing is
applied without `confirm=true`; every action is written to the recovery log.

## Repair verification

`POST /api/sessions/{id}/verify` (or `mi-recovery verify`):

1. creates a detached git worktree from `HEAD`,
2. runs the verification command to capture a baseline,
3. applies the patch inside the worktree (`git apply --check` first),
4. runs the command again,
5. compares outcomes (baseline vs result, `improved` / `regressed` / `unchanged`),
6. removes the worktree and leaves the real checkout untouched.

Commands are operator-supplied (`--command`, `MI_RECOVERY_TEST_COMMAND`) and run without a
shell; shell metacharacters are rejected. The monitored agent never supplies the command.

## Agent control API

`GET /api/sessions/{id}/loop-status` returns:

```json
{"looping": true,
 "detections": [{"kind": "repeated_failure", "severity": "critical", "confidence": 0.95, "..." : "..."}],
 "failed_attempts": [{"seq": 7, "command": "pytest -q", "exit_code": 1, "output": "..."}],
 "recommendations": ["Stop retrying this command. ..."]}
```

Agents that can be interrupted can poll this between steps; nothing assumes an agent can be
force-stopped.

## API

`GET /api/health`, `POST|GET /api/sessions`, `GET /api/sessions/{id}`,
`POST /api/sessions/{id}/events`, `GET /api/sessions/{id}/timeline`,
`POST /api/sessions/{id}/detect`, `GET /api/detections`,
`POST /api/detections/{id}/resolve`, `GET /api/sessions/{id}/diagnostics`,
`GET /api/sessions/{id}/loop-status`, `POST|GET /api/sessions/{id}/checkpoints`,
`GET /api/checkpoints/{id}/patch`, `POST /api/sessions/{id}/restore`,
`POST /api/sessions/{id}/revert`, `POST /api/sessions/{id}/patches/preview`,
`POST /api/sessions/{id}/patches/apply`, `POST /api/sessions/{id}/verify`,
`GET /api/sessions/{id}/verifications`, `GET /api/sessions/{id}/recoveries`,
`GET /api/stats`, `GET /api/overview`, `GET /api/settings`.

## Dashboard

Served at `/` with data from the database only: overview, active sessions, execution
timeline, failure detection, root-cause analysis (verified vs hypothesis), checkpoints and
recovery log, patch review, test verification history, integrations and settings.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `MI_RECOVERY_HOME` | `~/.mi-recovery` | state directory |
| `MI_RECOVERY_DB` | `$HOME/recovery.db` | SQLite database |
| `MI_RECOVERY_HOST` / `MI_RECOVERY_PORT` | `127.0.0.1` / `8789` | bind |
| `MI_RECOVERY_API_KEY` | unset | bearer token required for all `/api/*` except `/api/health` |
| `MI_RECOVERY_TEST_COMMAND` | `python -m pytest -q` | verification command |
| `MI_RECOVERY_ALLOWED_ROOTS` | unset | `os.pathsep`-separated list of allowed repo roots |
| `MI_RECOVERY_REPEAT_THRESHOLD` | `3` | identical failures before alerting |
| `MI_RECOVERY_NO_PROGRESS_WINDOW` | `8` | events without progress |
| `MI_RECOVERY_EXCESSIVE_FILES` / `_LINES` | `12` / `800` | footprint thresholds |
| `MI_RECOVERY_COMMAND_TIMEOUT` | `300` | verification timeout (s) |

## Tests

```bash
python -m pytest -q            # 41 tests: detectors, git safety, recovery, verification, API
python scripts/acceptance.py   # real server + real git repo, 13 end-to-end checks
```

Covered: repeated command and repeated patch detection, no-progress, regression, change
conflict, error recurrence, excessive footprint, dependency failure, checkpoint creation
with uncommitted work, restore/rollback, path traversal and destructive-git refusal,
diagnostics evidence, isolated verification (regression detected, workspace untouched),
unsafe command rejection, event processing and API auth.

## Docker

```bash
docker build -t mi-recovery .
docker run --rm -p 8789:8789 -v "$PWD/data:/data" -v "$PWD/repos:/repos" \
  -e MI_RECOVERY_HOME=/data -e MI_RECOVERY_ALLOWED_ROOTS=/repos mi-recovery
```

Mount repositories under an allowed root; the container needs write access only to repos you
choose to monitor.

## Limitations

- The dashboard is a single static HTML page (no build step) instead of a React/Vite SPA, so
  the tool installs offline with no Node dependency. It renders only real records.
- Detection is heuristic and deterministic: it can miss novel failure modes, and a "no
  progress" window can fire on legitimately slow investigation.
- Instrumentation is supplied by the integration. MI-Recovery cannot observe an agent that
  never reports events, and it does not claim to.
- Verification runs repository test commands; treat them as trusted operator input.
- Tree-sitter based structural analysis is not included; dependency detection uses import
  resolution plus test output rather than a full language-server analysis.
- SQLite is single-writer.

## Author

Built by **محمد حسام العزام (Muhammad Husam Al-Azzam)**.

## License

MIT — Copyright (c) 2026 محمد حسام العزام (Muhammad Husam Al-Azzam).
See `LICENSE`, `SECURITY.md` and `CONTRIBUTING.md`.
