# QueueCTL

QueueCTL is a CLI-first background job queue. It uses SQLite for persistence, Typer for the command interface, multiprocessing workers for execution, and an exponential backoff strategy with a dead-letter queue for unrecoverable jobs. No external services are required and the entire system runs from the command line.

## Table of Contents

- [Overview](#overview)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
- [Configuration](#configuration)
- [Quick Start](#quick-start)
- [Command Reference](#command-reference)
- [Worker Lifecycle &amp; Internals](#worker-lifecycle--internals)
- [Demo Script](#demo-script)
- [Testing](#testing)
- [Troubleshooting &amp; Tips](#troubleshooting--tips)
- [Project Layout](#project-layout)

## Overview

QueueCTL lets you enqueue shell commands, run worker processes that execute them, and inspect the system from a single CLI. Every command is available via `python -m queuectl ...`, making it approachable for scripting and demos.

## Prerequisites

- Python 3.12 or newer (the project is developed and tested against 3.12).
- Windows PowerShell 5.1 or later for the examples shown here. On macOS/Linux, translate the commands to your shell (`source .venv/bin/activate`, etc.).
- Git (optional) if you plan to clone the repository instead of downloading it.

## Installation

```powershell
# Optional: clone your fork and change into the project directory
# git clone https://github.com/<you>/queuectl.git
# cd queuectl

python -m venv .venv
.\.venv\Scripts\activate
pip install --upgrade pip
pip install -r requirements.txt    # installs QueueCTL in editable mode
```

- All runtime state lives under `%USERPROFILE%\.queuectl` by default (database, logs, pidfile).
- Because the package is installed in editable mode, any code change under `src/` is picked up immediately.

## Configuration

`QUEUECTL_HOME` controls where the SQLite database (`queuectl.db`) and supporting metadata are stored.

```powershell
$env:QUEUECTL_HOME = "C:\\temp\\queue-state"
```

Unset or change the variable to switch between environments. This is particularly helpful when running tests or demos that should not touch your main queue state.

Core settings (such as `default_max_retries`, `backoff_base`, `poll_interval_seconds`, and the worker shutdown flag) are persisted in the `config` table. Use the CLI to inspect or update them:

```powershell
python -m queuectl config list
python -m queuectl config set default_max_retries 5
```

## Quick Start

1. Activate your virtual environment: `.\.venv\Scripts\activate`
2. Enqueue a job:

   ```powershell
   python -m queuectl enqueue --id job-hello --command "echo hello"
   ```

   > PowerShell quoting can be tricky for complex commands. Use `--file` with a JSON payload when in doubt:
   >
   > ```powershell
   > Set-Content job.json '{"id":"job-wait","command":"timeout 3","max_retries":2}'
   > python -m queuectl enqueue --file job.json
   > ```
   >
3. Start one or more workers:

   ```powershell
   python -m queuectl worker start --count 2
   ```
4. Observe the system:

   ```powershell
   python -m queuectl status
   python -m queuectl list --state completed
   ```
5. When you are done, request a graceful stop:

   ```powershell
   python -m queuectl worker stop
   ```

## Command Reference

Run `python -m queuectl --help` to see the complete tree. Highlights:

- **enqueue** – Add a new job.

  ```powershell
  python -m queuectl enqueue --id job-1 --command "echo hello"
  python -m queuectl enqueue --file payload.json   # JSON keys: id, command, cwd?, env?, max_retries?
  ```
- **list** – Show jobs with optional filtering.

  ```powershell
  python -m queuectl list --state pending
  python -m queuectl list --limit 5 --order newest
  ```
- **status** – Display aggregate counts (pending, processing, completed, failed, dead) and worker heartbeat information.
- **inspect** – Fetch full details for a single job (timestamps, attempts, stdout/stderr snapshot, last error).

  ```powershell
  python -m queuectl inspect job-1
  ```
- **worker start** – Launch one or more worker processes. Workers keep polling until a shutdown is requested.

  ```powershell
  python -m queuectl worker start --count 3 --poll-interval 1.5
  ```
- **worker stop** – Flip the `shutdown_requested` flag so workers exit once idle. Use `--force` to send SIGTERM as a last resort.

  ```powershell
  python -m queuectl worker stop
  python -m queuectl worker stop --force
  ```
- **dlq list / dlq retry** – Inspect or requeue dead jobs. Retried jobs return to `pending` with attempts reset.

  ```powershell
  python -m queuectl dlq list
  python -m queuectl dlq retry job-failed
  ```
- **config** – View or update persisted configuration keys.

  ```powershell
  python -m queuectl config list
  python -m queuectl config set poll_interval_seconds 0.5
  ```

## Worker Lifecycle & Internals

- **Storage** – A single SQLite database manages the `jobs`, `config`, and `worker_state` tables. WAL mode keeps writes isolated so multiple workers can reserve work concurrently.
- **Reservation** – Workers call into the repository, which wraps `SELECT ... FOR UPDATE` semantics using `BEGIN IMMEDIATE`. One worker reserves a job by flipping its state from `pending` to `processing` inside the same transaction.
- **Execution** – Jobs run via `subprocess.run` in a separate process. Captured stdout/stderr and return codes are stored for auditing.
- **Retries & Backoff** – Failures increment the `attempts` counter and schedule the job for later by setting `available_at = now + backoff_base ** attempts`. Once attempts exceed `max_retries`, the job transitions to `dead`.
- **Dead-Letter Queue** – Dead jobs remain in the `jobs` table with state `dead`. `dlq list` surfaces them; `dlq retry` resets the state to `pending` and clears error metadata.
- **Graceful Shutdown** – `worker stop` sets `shutdown_requested` in the `config` table. Workers check the flag between jobs, finish any in-flight work, mark themselves as `stopped`, and exit. `worker stop --force` additionally terminates lingering processes by PID.

## Demo Script

Use the following sequence to showcase the system end-to-end. Run everything from an activated virtual environment and remove any previous database (`Remove-Item "$env:USERPROFILE\.queuectl\queuectl.db"`).

```powershell
# 1. Seed demo jobs
python -m queuectl enqueue --id job-ok --command "echo demo-success"
python -m queuectl enqueue --id job-fail --command "exit 1" --max-retries 1
python -m queuectl enqueue --file demo.json

# Contents of demo.json (create once before running the command)
# {
#   "id": "job-sleep",
#   "command": "timeout 3",
#   "max_retries": 2
# }

# 2. Show initial status
python -m queuectl status
python -m queuectl list --state pending

# 3. Start workers and let them process
python -m queuectl worker start --count 2
timeout 5

# 4. Display outcomes and the dead letter queue
python -m queuectl status
python -m queuectl list --state completed
python -m queuectl dlq list

# 5. Retry the failed job and confirm it finishes
python -m queuectl dlq retry job-fail
timeout 5
python -m queuectl status

# 6. Inspect a job record and shut everything down
python -m queuectl inspect job-ok
python -m queuectl worker stop
```

Demo Link: https://drive.google.com/file/d/14K3Ji7CrtMpU1iVJwpMIjpN888ca1cAO/view?usp=sharing

## Testing

Automated checks rely on `pytest` and run against an isolated temporary queue home, so they never mutate your main database.

```powershell
python -m pytest
```

The suite currently covers:

1. Enqueue flows (CLI arguments and JSON payloads) persisting the expected job details.
2. Successful job execution with captured output and state transitions.
3. Retry exhaustion leading to the dead-letter queue and manual retry back to `pending`.

## Troubleshooting & Tips

- Remove `%USERPROFILE%\.queuectl\queuectl.db` to reset the system between demos.
- If PowerShell quoting causes issues, prefer the `--file` option with JSON payloads.
- Workers log their heartbeat timestamp—if `status` shows stale heartbeats, stop and restart them.
- Use a dedicated `QUEUECTL_HOME` when running parallel experiments to avoid cross-contamination.

## Project Layout

```
queuectl/
├── pyproject.toml
├── requirements.txt
├── src/
│   └── queuectl/
│       ├── cli.py
│       ├── config_store.py
│       ├── db.py
│       ├── executor.py
│       ├── models.py
│       ├── paths.py
│       ├── repository.py
│       ├── worker.py
│       └── __main__.py
└── tests/
    ├── conftest.py
    └── test_queuectl.py
```
