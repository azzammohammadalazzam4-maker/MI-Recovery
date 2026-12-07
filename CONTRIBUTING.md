# Contributing to MI-Recovery

## Setup

```bash
python -m venv .venv
.venv/Scripts/activate        # or source .venv/bin/activate
python -m pip install -e ".[dev]"
python -m pytest -q
python scripts/acceptance.py
```

Tests create real Git repositories in temporary directories; `git` must be on PATH.

## Ground rules

1. **Never simulate a repair.** Verification must actually run in a worktree and report the
   real exit status and test counts.
2. **Evidence or silence.** A detection must cite event ids. Anything interpretive goes in
   `hypotheses`, never in `verified_findings`.
3. **Confirm every write.** All filesystem mutations require explicit confirmation and are
   logged. No new endpoint may mutate files without it.
4. **Protect uncommitted work.** Any change to checkpoint or restore behaviour needs a test
   proving pre-existing edits survive.
5. **No new destructive primitives.** Do not add `reset --hard`, `clean`, `checkout .`, or
   shell execution. Extend `GitRepo` with path-validated, reviewed operations instead.

## Adding a detector

1. Add a `_your_detector(session, events)` method returning `Detection` objects with
   `evidence` populated.
2. Register it in `Detector.detect` and add its kind to the `Detection` literal in
   `models.py`.
3. Document thresholds in `config.py` and the README table.
4. Add tests for: positive case, below-threshold case, and a false-positive guard.

## Adding an event type

Add the value to `EventKind`, document its payload shape in the README, and handle it in the
detectors and diagnostics if it carries failure evidence.

## Style

Python 3.11+, type hints on public functions, one behaviour per test. Run the full suite
before opening a pull request, and report any check you could not run.
