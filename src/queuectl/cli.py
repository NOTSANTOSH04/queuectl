from __future__ import annotations

import json
import sqlite3
import sys
import uuid
from pathlib import Path
from typing import Optional

import typer

from . import __version__
from .config_store import (
    DEFAULT_CONFIG,
    clear_shutdown,
    ensure_config,
    get_all_config,
    get_config,
    request_shutdown,
    set_config,
)
from .repository import get_job, list_jobs, list_workers, retry_from_dead
from .worker import force_stop_all_workers, start_workers, stop_workers, summarize
from .models import JobState

app = typer.Typer(help="queuectl - lightweight background job queue")
worker_app = typer.Typer(help="Manage worker processes")
dlq_app = typer.Typer(help="Dead letter queue operations")
config_app = typer.Typer(help="Inspect and mutate configuration")
app.add_typer(worker_app, name="worker")
app.add_typer(dlq_app, name="dlq")
app.add_typer(config_app, name="config")

ALLOWED_CONFIG_KEYS = set(DEFAULT_CONFIG.keys())


def _print_table(headers: list[str], rows: list[list[str]]) -> None:
    column_widths = [len(header) for header in headers]
    for row in rows:
        for idx, value in enumerate(row):
            column_widths[idx] = max(column_widths[idx], len(value))

    def fmt(row: list[str]) -> str:
        return "  ".join(value.ljust(column_widths[idx]) for idx, value in enumerate(row))

    typer.echo(fmt(headers))
    typer.echo("  ".join("-" * width for width in column_widths))
    for row in rows:
        typer.echo(fmt(row))


@app.command()
def enqueue(
    job_json: Optional[str] = typer.Argument(
        None,
        help="Job payload as JSON string",
        metavar="JOB_JSON",
    ),
    command_opt: Optional[str] = typer.Option(
        None,
        "--command",
        "-c",
        help="Shell command to execute",
    ),
    job_id_opt: Optional[str] = typer.Option(
        None,
        "--id",
        help="Explicit job identifier (auto-generated if omitted)",
    ),
    max_retries_opt: Optional[int] = typer.Option(
        None,
        "--max-retries",
        min=0,
        help="Override default max retries for this job",
    ),
    payload_file: Optional[Path] = typer.Option(
        None,
        "--file",
        exists=True,
        dir_okay=False,
        readable=True,
        resolve_path=True,
        help="Read job JSON from file",
    ),
) -> None:
    """Enqueue a new job definition."""

    ensure_config()

    raw_json: Optional[str] = None
    if payload_file is not None:
        raw_json = payload_file.read_text(encoding="utf-8").strip()
    elif job_json is not None:
        raw_json = job_json.strip()

    data: dict[str, object]
    if raw_json:
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise typer.BadParameter(f"Invalid JSON: {exc}") from exc
    elif command_opt:
        data = {
            "id": job_id_opt or uuid.uuid4().hex,
            "command": command_opt,
        }
        if max_retries_opt is not None:
            data["max_retries"] = max_retries_opt
    else:
        raise typer.BadParameter(
            "Provide job JSON, --file, or the --command option to define the job",
        )

    if "command" not in data or not data["command"]:
        raise typer.BadParameter("Job payload must include 'command'")

    job_id = str(data.get("id") or uuid.uuid4().hex)
    command = str(data["command"])
    max_retries = data.get("max_retries")
    if max_retries is None:
        max_retries_value = int(get_config("default_max_retries"))
    else:
        max_retries_value = int(max_retries)  # type: ignore[arg-type]
    state = JobState.PENDING

    from .repository import enqueue_job

    try:
        job = enqueue_job(job_id, command, max_retries_value, state)
    except sqlite3.IntegrityError as exc:
        raise typer.BadParameter(f"Job with id '{job_id}' already exists") from exc
    typer.echo(f"Enqueued job {job.id} -> {job.command}")


@worker_app.command("start")
def worker_start(
    count: int = typer.Option(1, "--count", "-c", min=1, help="Number of worker processes"),
) -> None:
    """Start one or more worker processes."""

    ensure_config()
    pids = start_workers(count)
    typer.echo(f"Started {len(pids)} worker(s): {', '.join(str(pid) for pid in pids)}")


@worker_app.command("stop")
def worker_stop(
    no_wait: bool = typer.Option(
        False,
        "--no-wait",
        help="Return immediately without waiting for workers",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Force terminate lingering workers after graceful stop",
    ),
) -> None:
    """Signal running workers to finish current job and exit."""

    request_shutdown()
    typer.echo("Shutdown signal recorded. Waiting for workers to exit...")
    stop_workers(wait=not no_wait)
    if force:
        force_stop_all_workers()
        typer.echo("Issued forced termination.")
    clear_shutdown()


@app.command()
def status() -> None:
    """Show histogram of job states and worker activity."""

    summary = summarize()
    headers = ["Metric", "Value"]
    rows = [[key, str(value)] for key, value in summary.items()]
    _print_table(headers, rows)

    workers = list_workers()
    if workers:
        typer.echo("\nActive workers:")
        worker_rows = [
            [
                worker.id,
                str(worker.pid),
                worker.status,
                worker.started_at.isoformat(),
                worker.heartbeat_at.isoformat(),
            ]
            for worker in workers
        ]
        _print_table(["id", "pid", "status", "started", "heartbeat"], worker_rows)
    else:
        typer.echo("\nNo worker metadata recorded.")


@app.command("list")
def list_command(
    state: Optional[JobState] = typer.Option(None, "--state", "-s", case_sensitive=False),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", min=1),
) -> None:
    """List jobs, optionally filtered by state."""

    jobs = list_jobs(state=state, limit=limit)
    if not jobs:
        typer.echo("No jobs found.")
        return
    rows = [
        [
            job.id,
            job.state.value,
            job.command,
            str(job.attempts),
            str(job.max_retries),
            job.available_at.isoformat(),
        ]
        for job in jobs
    ]
    _print_table(["id", "state", "command", "attempts", "max", "available"], rows)


@dlq_app.command("list")
def dlq_list() -> None:
    """List dead letter queue jobs."""

    jobs = list_jobs(state=JobState.DEAD)
    if not jobs:
        typer.echo("Dead letter queue is empty.")
        return
    rows = [
        [job.id, job.command, str(job.attempts), job.last_error or "", job.updated_at.isoformat()]
        for job in jobs
    ]
    _print_table(["id", "command", "attempts", "last_error", "updated"], rows)


@dlq_app.command("retry")
def dlq_retry(job_id: str = typer.Argument(..., help="Job identifier to requeue")) -> None:
    job = retry_from_dead(job_id)
    if not job:
        typer.echo("No dead-letter job with that id.")
        raise typer.Exit(code=1)
    typer.echo(f"Requeued job {job.id} from DLQ.")


@config_app.command("set")
def config_set(
    key: str = typer.Argument(...),
    value: str = typer.Argument(...),
) -> None:
    """Persist configuration key/value pair."""

    if key not in ALLOWED_CONFIG_KEYS:
        valid = ", ".join(sorted(ALLOWED_CONFIG_KEYS))
        raise typer.BadParameter(f"Unsupported config key '{key}'. Allowed: {valid}")
    set_config(key, value)
    typer.echo(f"Set {key} = {value}")


@config_app.command("get")
def config_get(key: str = typer.Argument(...)) -> None:
    try:
        value = get_config(key)
    except KeyError:
        raise typer.BadParameter(f"Unknown config key '{key}'")
    typer.echo(value)


@config_app.command("list")
def config_list() -> None:
    settings = get_all_config()
    rows = [[key, value] for key, value in sorted(settings.items())]
    _print_table(["key", "value"], rows)


@app.command()
def inspect(job_id: str = typer.Argument(..., help="Job identifier")) -> None:
    job = get_job(job_id)
    if not job:
        typer.echo("Job not found")
        raise typer.Exit(code=1)
    payload = {
        "id": job.id,
        "command": job.command,
        "state": job.state.value,
        "attempts": job.attempts,
        "max_retries": job.max_retries,
        "available_at": job.available_at.isoformat(),
        "updated_at": job.updated_at.isoformat(),
        "last_exit_code": job.last_exit_code,
        "last_output": job.last_output,
        "last_error": job.last_error,
    }
    typer.echo(json.dumps(payload, indent=2))


@app.callback(invoke_without_command=True)
def main_callback(
    ctx: typer.Context,
    version: bool = typer.Option(
        False,
        "--version",
        help="Show QueueCTL version and exit",
        is_eager=True,
    ),
) -> None:
    if version:
        typer.echo(__version__)
        raise typer.Exit()
    ensure_config()


if __name__ == "__main__":
    app()
