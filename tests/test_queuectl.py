from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from queuectl.cli import app
from queuectl.config_store import clear_shutdown, ensure_config, set_config
from queuectl.models import JobState
from queuectl.repository import (
    get_job,
    reserve_job,
    mark_job_completed,
    mark_job_failed,
    retry_from_dead,
    set_available_now,
)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "queue-home"
    monkeypatch.setenv("QUEUECTL_HOME", str(home))
    ensure_config()
    yield
    clear_shutdown()


def test_enqueue_cli_creates_job():
    runner = CliRunner()
    result = runner.invoke(app, [
        "enqueue",
        '{"id": "job-cli", "command": "echo hi"}'
    ])
    assert result.exit_code == 0
    job = get_job("job-cli")
    assert job is not None
    assert job.state == JobState.PENDING


def test_enqueue_via_options():
    runner = CliRunner()
    result = runner.invoke(app, [
        "enqueue",
        "--id",
        "job-cli-opts",
        "--command",
        "echo hi",
        "--max-retries",
        "4",
    ])
    assert result.exit_code == 0
    job = get_job("job-cli-opts")
    assert job is not None
    assert job.max_retries == 4


def test_successful_execution_marks_completed():
    set_config("backoff_base", "2")
    job_id = "job-success"
    from queuectl.repository import enqueue_job

    enqueue_job(job_id, "echo ok", 3)
    job = reserve_job()
    assert job is not None
    mark_job_completed(job.id, exit_code=0, output="ok")
    stored = get_job(job_id)
    assert stored is not None
    assert stored.state == JobState.COMPLETED
    assert stored.last_exit_code == 0


def test_failed_job_moves_to_dead_after_retries():
    set_config("backoff_base", "2")
    job_id = "job-fail"
    from queuectl.repository import enqueue_job

    enqueue_job(job_id, "exit 1", 1)
    attempt1 = reserve_job()
    assert attempt1 is not None
    mark_job_failed(attempt1, exit_code=1, output="", error_message="boom")

    pending = get_job(job_id)
    assert pending is not None
    assert pending.state == JobState.FAILED

    set_available_now(job_id)
    attempt2 = reserve_job()
    assert attempt2 is not None
    mark_job_failed(attempt2, exit_code=1, output="", error_message="boom")

    dead = get_job(job_id)
    assert dead is not None
    assert dead.state == JobState.DEAD

    revived = retry_from_dead(job_id)
    assert revived is not None
    assert revived.state == JobState.PENDING
    assert revived.attempts == 0
