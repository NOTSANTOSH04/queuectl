from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Optional


class JobState(str, Enum):
    PENDING = "pending"  # Waiting to be picked up by a worker
    PROCESSING = "processing"  # Currently being executed
    COMPLETED = "completed"  # Successfully executed
    FAILED = "failed"  # Failed, but retryable
    DEAD = "dead"  # Permanently failed (moved to DLQ)


@dataclass(slots=True)
class Job:
    id: str
    command: str
    state: JobState
    attempts: int
    max_retries: int
    created_at: datetime
    updated_at: datetime
    available_at: datetime
    last_error: Optional[str] = None
    last_exit_code: Optional[int] = None
    last_output: Optional[str] = None


@dataclass(slots=True)
class WorkerHeartbeat:
    id: str
    pid: int
    name: str
    status: str
    started_at: datetime
    heartbeat_at: datetime
