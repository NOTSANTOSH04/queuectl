from __future__ import annotations

from pathlib import Path

QUEUECTL_HOME_ENV = "QUEUECTL_HOME"
DEFAULT_HOME_DIRNAME = ".queuectl"
DB_FILENAME = "queuectl.db"
STATE_FILENAME = "supervisor.json"


def get_home_dir() -> Path:
    """Return the directory used for persistent queuectl state."""

    import os

    override = os.getenv(QUEUECTL_HOME_ENV)
    if override:
        home = Path(override).expanduser().resolve()
    else:
        home = Path.home() / DEFAULT_HOME_DIRNAME
    home.mkdir(parents=True, exist_ok=True)
    return home


def get_db_path() -> Path:
    return get_home_dir() / DB_FILENAME


def get_state_file() -> Path:
    return get_home_dir() / STATE_FILENAME
