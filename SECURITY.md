# Security Policy — MI-Recovery

MI-Recovery reads, backs up and (only with explicit confirmation) restores files in Git
repositories. Data safety is the primary security property.

## Guarantees

- **Uncommitted work is preserved.** Checkpoints copy modified and untracked files and record
  `git stash create` objects; creating a checkpoint does not change the working tree, index
  or HEAD.
- **No silent overwrites.** `restore`, `revert` and `patches/apply` require `confirm=true`.
  Restores only write paths present in the checkpoint and never delete files.
- **No destructive git.** `reset --hard`, `clean`, bare `checkout`, `rebase` and `push` are
  refused by the git wrapper. The one path restore uses `git checkout <commit> -- <paths>`
  with validated relative paths.
- **Path confinement.** Every path is resolved and must stay inside the repository root;
  separators, `..` traversal and NUL bytes are rejected.
- **Isolation for verification.** Repairs are applied only inside a temporary `git worktree`
  which is removed afterwards; the monitored checkout is never the test bed.
- **No shell.** Verification commands are split into argv and run with `shell=False`.
  Metacharacters (`;`, `&&`, `||`, `|`, backticks, `$(`, redirection, newlines) are refused,
  so a malicious "test command" cannot chain extra commands.
- **Commands are operator input.** The monitored agent cannot configure or inject the
  verification command.
- **Auditability.** Every checkpoint and recovery action is written to the `recoveries` table
  with a timestamp and the approval flag.

## Network

- Binds to `127.0.0.1` by default.
- With `MI_RECOVERY_API_KEY` set, all `/api/*` routes except `/api/health` require a bearer
  token (constant-time comparison). Put TLS in front for non-loopback use.
- CORS is disabled unless `MI_RECOVERY_ALLOW_ORIGIN` names exactly one origin.

## Repository access

- `MI_RECOVERY_ALLOWED_ROOTS` restricts which repositories can be monitored at all; sessions
  for paths outside those roots are refused.
- Non-Git directories are refused.
- The service never commits, pushes or changes branches.

## Verification command trust

The test command comes from operator configuration. It runs with the privileges of the
service account, inside a worktree of the monitored repository. Only point MI-Recovery at
repositories and commands you already trust to execute. Long commands are bounded by a
timeout (`MI_RECOVERY_COMMAND_TIMEOUT`).

## Secrets and sensitive data

- No credentials are stored; there is no cloud integration.
- Stored events may contain command output, which can include sensitive strings. Point the
  database at an encrypted volume if needed, and avoid recording secrets in outputs.
- The dashboard has no login of its own; rely on loopback binding or the API key.

## Reporting a vulnerability

Report privately to the maintainers with version, reproduction, impact and suggested fix.
Do not open a public issue for an unpatched problem.
