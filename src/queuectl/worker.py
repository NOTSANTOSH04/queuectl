from __future__ import annotations

import multiprocessing as mp
import os
import signal
import time
import uuid
from dataclasses import dataclass

from . import __version__
from .config_store import clear_shutdown, get_config, is_shutdown_requested, request_shutdown
from .executor import run_command
from .repository import (
    active_worker_count,
    counts_by_state,
    list_workers,
    mark_job_completed,
    mark_job_failed,
    record_worker_start,
    remove_worker,
    reserve_job,
    update_worker_heartbeat,
)


@dataclass(slots=True)
class WorkerOptions:
    poll_interval: float
    name: str


def _worker_entry(worker_id: str, options: WorkerOptions) -> None:
    pid = os.getpid()
    record_worker_start(worker_id, pid, options.name)
    poll_interval = options.poll_interval
    try:
        while True:
            if is_shutdown_requested():
                update_worker_heartbeat(worker_id, "stopping")
                break
            job = reserve_job()
            if job is None:
                update_worker_heartbeat(worker_id, "idle")
                time.sleep(poll_interval)
                continue
            update_worker_heartbeat(worker_id, "running")
            result = run_command(job.command)
            if result.succeeded:
                mark_job_completed(job.id, result.exit_code, result.stdout)
            else:
                mark_job_failed(
                    job,
                    result.exit_code,
                    result.stdout,
                    result.stderr or "Command failed",
                )
            update_worker_heartbeat(worker_id, "running")
    except KeyboardInterrupt:
        update_worker_heartbeat(worker_id, "stopping")
    finally:
        update_worker_heartbeat(worker_id, "stopped")
        remove_worker(worker_id)


def start_workers(count: int) -> list[int]:
    clear_shutdown()
    poll_interval = float(get_config("poll_interval"))
    spawned: list[int] = []
    for index in range(count):
        worker_id = uuid.uuid4().hex
        options = WorkerOptions(poll_interval=poll_interval, name=f"worker-{index}")
        process = mp.Process(target=_worker_entry, args=(worker_id, options), daemon=False)
        process.start()
        spawned.append(process.pid)
    return spawned


def stop_workers(wait: bool = True, timeout: float = 30.0) -> None:
    request_shutdown()
    if not wait:
        return
    start_time = time.time()
    while time.time() - start_time < timeout:
        running = active_worker_count()
        if running == 0:
            break
        time.sleep(1.0)


def force_stop_all_workers() -> None:
    for worker in list_workers():
        try:
            os.kill(worker.pid, signal.SIGTERM)
        except Exception:
            continue


def summarize() -> dict[str, int]:
    summary = {state.value: count for state, count in counts_by_state().items()}
    summary["workers"] = active_worker_count()
    summary["version"] = __version__
    return summary
