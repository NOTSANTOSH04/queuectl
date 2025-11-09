from __future__ import annotations

from datetime import datetime, timedelta
from typing import Iterable, Optional

from .config_store import get_config
from .db import db_session, initialize, utcnow
from .models import Job, JobState, WorkerHeartbeat


def _row_to_job(row) -> Job:
    return Job(
        id=row["id"],
        command=row["command"],
        state=JobState(row["state"]),
        attempts=row["attempts"],
        max_retries=row["max_retries"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
        available_at=datetime.fromisoformat(row["available_at"]),
        last_error=row["last_error"],
        last_exit_code=row["last_exit_code"],
        last_output=row["last_output"],
    )


def _row_to_worker(row) -> WorkerHeartbeat:
    return WorkerHeartbeat(
        id=row["id"],
        pid=row["pid"],
        name=row["name"],
        status=row["status"],
        started_at=datetime.fromisoformat(row["started_at"]),
        heartbeat_at=datetime.fromisoformat(row["heartbeat_at"]),
    )


def enqueue_job(job_id: str, command: str, max_retries: int, state: JobState = JobState.PENDING) -> Job:
    initialize()
    now = utcnow()
    available_at = now
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO jobs(id, command, state, attempts, max_retries, created_at, updated_at, available_at)
            VALUES (?, ?, ?, 0, ?, ?, ?, ?)
            """,
            (
                job_id,
                command,
                state.value,
                max_retries,
                now.isoformat(),
                now.isoformat(),
                available_at.isoformat(),
            ),
        )
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return _row_to_job(row)


def list_jobs(state: Optional[JobState] = None, limit: Optional[int] = None) -> list[Job]:
    initialize()
    with db_session() as conn:
        query = "SELECT * FROM jobs"
        params: list = []
        if state:
            query += " WHERE state = ?"
            params.append(state.value)
        query += " ORDER BY datetime(updated_at) DESC"
        if limit:
            query += " LIMIT ?"
            params.append(limit)
        rows = conn.execute(query, params).fetchall()
    return [_row_to_job(row) for row in rows]


def get_job(job_id: str) -> Optional[Job]:
    initialize()
    with db_session() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
    return _row_to_job(row)


def counts_by_state() -> dict[JobState, int]:
    initialize()
    with db_session() as conn:
        rows = conn.execute(
            "SELECT state, COUNT(*) as count FROM jobs GROUP BY state"
        ).fetchall()
    data = {JobState(row["state"]): row["count"] for row in rows}
    for state in JobState:
        data.setdefault(state, 0)
    return data


def reserve_job(now: datetime | None = None) -> Optional[Job]:
    initialize()
    now = now or utcnow()
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT * FROM jobs
            WHERE state IN (?, ?)
              AND datetime(available_at) <= datetime(?)
            ORDER BY datetime(created_at)
            LIMIT 1
            """,
            (JobState.PENDING.value, JobState.FAILED.value, now.isoformat()),
        ).fetchone()
        if row is None:
            conn.commit()
            return None
        attempts = row["attempts"] + 1
        conn.execute(
            """
            UPDATE jobs
               SET state = ?,
                   attempts = ?,
                   updated_at = ?,
                   available_at = ?
             WHERE id = ?
            """,
            (
                JobState.PROCESSING.value,
                attempts,
                now.isoformat(),
                now.isoformat(),
                row["id"],
            ),
        )
        conn.commit()
        row = dict(row)
        row["state"] = JobState.PROCESSING.value
        row["attempts"] = attempts
        row["updated_at"] = now.isoformat()
        row["available_at"] = now.isoformat()
        return _row_to_job(row)


def mark_job_completed(job_id: str, exit_code: int, output: str | None = None) -> None:
    now = utcnow()
    with db_session() as conn:
        conn.execute(
            """
            UPDATE jobs
               SET state = ?,
                   updated_at = ?,
                   last_exit_code = ?,
                   last_output = ?,
                   last_error = NULL
             WHERE id = ?
            """,
            (
                JobState.COMPLETED.value,
                now.isoformat(),
                exit_code,
                output,
                job_id,
            ),
        )


def mark_job_failed(job: Job, exit_code: int, output: str | None, error_message: str | None) -> None:
    now = utcnow()
    base = int(get_config("backoff_base"))
    delay_seconds = base ** job.attempts
    next_time = now + timedelta(seconds=delay_seconds)
    exceeded = job.attempts > job.max_retries
    new_state = JobState.DEAD if exceeded else JobState.FAILED
    available_at = next_time if not exceeded else now
    with db_session() as conn:
        conn.execute(
            """
            UPDATE jobs
               SET state = ?,
                   updated_at = ?,
                   available_at = ?,
                   last_error = ?,
                   last_exit_code = ?,
                   last_output = ?
             WHERE id = ?
            """,
            (
                new_state.value,
                now.isoformat(),
                available_at.isoformat(),
                error_message,
                exit_code,
                output,
                job.id,
            ),
        )


def retry_from_dead(job_id: str) -> Optional[Job]:
    job = get_job(job_id)
    if job is None or job.state is not JobState.DEAD:
        return None
    now = utcnow()
    with db_session() as conn:
        conn.execute(
            """
            UPDATE jobs
               SET state = ?,
                   attempts = 0,
                   updated_at = ?,
                   available_at = ?,
                   last_error = NULL,
                   last_exit_code = NULL
             WHERE id = ?
            """,
            (
                JobState.PENDING.value,
                now.isoformat(),
                now.isoformat(),
                job_id,
            ),
        )
    return get_job(job_id)


def record_worker_start(worker_id: str, pid: int, name: str) -> None:
    now = utcnow()
    with db_session() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO worker_state(id, pid, name, status, started_at, heartbeat_at)
            VALUES (?, ?, ?, 'running', ?, ?)
            """,
            (worker_id, pid, name, now.isoformat(), now.isoformat()),
        )


def update_worker_heartbeat(worker_id: str, status: str = "running") -> None:
    now = utcnow()
    with db_session() as conn:
        conn.execute(
            """
            UPDATE worker_state
               SET status = ?,
                   heartbeat_at = ?
             WHERE id = ?
            """,
            (status, now.isoformat(), worker_id),
        )


def remove_worker(worker_id: str) -> None:
    with db_session() as conn:
        conn.execute("DELETE FROM worker_state WHERE id = ?", (worker_id,))


def list_workers() -> list[WorkerHeartbeat]:
    initialize()
    with db_session() as conn:
        rows = conn.execute("SELECT * FROM worker_state ORDER BY started_at").fetchall()
    return [_row_to_worker(row) for row in rows]


def active_worker_count(max_age_seconds: int = 10) -> int:
    now = utcnow()
    threshold = now - timedelta(seconds=max_age_seconds)
    initialize()
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT COUNT(*) as count
              FROM worker_state
             WHERE status = 'running'
               AND datetime(heartbeat_at) >= datetime(?)
            """,
            (threshold.isoformat(),),
        ).fetchone()
    return rows["count"] if rows else 0


def set_available_now(job_id: str) -> None:
    now = utcnow()
    with db_session() as conn:
        conn.execute(
            "UPDATE jobs SET available_at = ?, updated_at = ? WHERE id = ?",
            (now.isoformat(), now.isoformat(), job_id),
        )
