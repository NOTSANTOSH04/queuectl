from __future__ import annotations

from typing import Any, Dict

from .db import db_session, initialize

DEFAULT_CONFIG: Dict[str, str] = {
    "default_max_retries": "3",
    "backoff_base": "2",
    "poll_interval": "1.0",
    "shutdown_requested": "false",
}


def ensure_config() -> None:
    initialize()
    with db_session() as conn:
        for key, value in DEFAULT_CONFIG.items():
            conn.execute(
                "INSERT OR IGNORE INTO config(key, value) VALUES (?, ?)",
                (key, value),
            )


def set_config(key: str, value: str) -> None:
    ensure_config()
    with db_session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO config(key, value) VALUES (?, ?)",
            (key, value),
        )


def get_config(key: str, default: str | None = None) -> str:
    ensure_config()
    with db_session() as conn:
        row = conn.execute("SELECT value FROM config WHERE key = ?", (key,)).fetchone()
        if row is None:
            if default is None:
                raise KeyError(key)
            return default
        return row["value"]


def get_all_config() -> dict[str, str]:
    ensure_config()
    with db_session() as conn:
        rows = conn.execute("SELECT key, value FROM config ORDER BY key").fetchall()
        return {row["key"]: row["value"] for row in rows}

def request_shutdown() -> None:
    set_config("shutdown_requested", "true")


def clear_shutdown() -> None:
    set_config("shutdown_requested", "false")

def is_shutdown_requested() -> bool:
    return get_config("shutdown_requested", "false").lower() == "true"
