"""Settings loading and saving.

Settings live in config/settings.toml. The watch directory can be overridden
with the CLEARED_WATCH_DIR environment variable, and edited from the UI
(which calls save_watch_dir and restarts the watcher).
"""

import logging
import os
import tomllib
from pathlib import Path

log = logging.getLogger("cleared.config")

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_PATH = Path(
    os.environ.get("CLEARED_SETTINGS_PATH") or ROOT / "config" / "settings.toml"
)

DEFAULTS = {
    "app": {"port": 8000, "container_max_width": 1280},
    "db": {"path": "data/cleared.db"},
    "ingest": {"watch_dir": "~/Downloads/upgrades",
               "batch_window_seconds": 90, "debounce_seconds": 3,
               "auto_ingest_on_startup": False},
}

# Pre-rename names, kept only so an existing install migrates itself.
LEGACY_DB_NAME = "flyfree.db"


def load_settings() -> dict:
    """Read settings.toml, falling back to defaults for anything missing."""
    settings = {k: dict(v) for k, v in DEFAULTS.items()}
    if SETTINGS_PATH.exists():
        with open(SETTINGS_PATH, "rb") as f:
            loaded = tomllib.load(f)
        for section, values in loaded.items():
            settings.setdefault(section, {}).update(values)
    if "sources" not in settings.setdefault("seatsaero", {}):
        from app.integrations.awards import ALL_PROGRAMS
        settings["seatsaero"]["sources"] = list(ALL_PROGRAMS)
    return settings


def save_watch_dir(new_dir: str) -> None:
    """Persist a new watch_dir back to settings.toml.

    Edit only that key so API credentials, status targets, display settings,
    comments, and future sections survive a Settings-panel update unchanged.
    """
    escaped = new_dir.replace("\\", "\\\\").replace('"', '\\"')
    if SETTINGS_PATH.exists():
        lines = SETTINGS_PATH.read_text().splitlines(keepends=True)
    else:
        lines = ["# Cleared settings.\n", "\n", "[ingest]\n"]
    section = None
    found = False
    insert_at = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if section == "ingest" and insert_at is None:
                insert_at = i
            section = stripped[1:-1].strip()
        elif section == "ingest" and stripped.split("=", 1)[0].strip() == "watch_dir" \
                and "=" in stripped:
            newline = "\n" if line.endswith("\n") else ""
            lines[i] = f'watch_dir = "{escaped}"{newline}'
            found = True
    if not found:
        line = f'watch_dir = "{escaped}"\n'
        if insert_at is None:
            if section == "ingest":
                insert_at = len(lines)
            else:
                lines.extend(["\n", "[ingest]\n"])
                insert_at = len(lines)
        lines.insert(insert_at, line)
    SETTINGS_PATH.write_text("".join(lines))


def save_setting(section_name: str, key: str, value: str | int | float | bool) -> None:
    """Update one scalar TOML setting without rewriting unrelated sections.

    The local API key lives beside comments and user-edited status targets;
    serializing the entire parsed file would discard both. This deliberately
    small writer changes one assignment or appends it to the requested table.
    """
    if isinstance(value, bool):
        rendered = "true" if value else "false"
    elif isinstance(value, (int, float)):
        rendered = str(value)
    else:
        escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
        rendered = f'"{escaped}"'
    lines = (SETTINGS_PATH.read_text().splitlines(keepends=True)
             if SETTINGS_PATH.exists() else ["# Cleared settings.\n"])
    section = None
    section_found = False
    insert_at = len(lines)
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if section == section_name:
                insert_at = i
                break
            section = stripped[1:-1].strip()
            if section == section_name:
                section_found = True
                insert_at = i + 1
            continue
        if section == section_name:
            insert_at = i + 1
            if "=" in stripped and stripped.split("=", 1)[0].strip() == key:
                newline = "\n" if line.endswith("\n") else ""
                lines[i] = f"{key} = {rendered}{newline}"
                SETTINGS_PATH.write_text("".join(lines))
                return
    if not section_found:
        if lines and lines[-1].strip():
            lines.append("\n")
        lines.extend([f"[{section_name}]\n", f"{key} = {rendered}\n"])
    else:
        lines.insert(insert_at, f"{key} = {rendered}\n")
    SETTINGS_PATH.write_text("".join(lines))


def watch_dir_env() -> str | None:
    """The Cleared watch-directory environment override."""
    return os.environ.get("CLEARED_WATCH_DIR")


def resolved_watch_dir(settings: dict | None = None) -> Path:
    """The watch directory actually in effect: env var beats settings.toml."""
    if settings is None:
        settings = load_settings()
    raw = watch_dir_env() or settings["ingest"]["watch_dir"]
    return Path(raw).expanduser().resolve()


def ensure_watch_dir(path: Path) -> Path:
    """Create the watch dir if missing; fail loudly if unusable."""
    if path.exists():
        if not path.is_dir():
            raise RuntimeError(
                f"Watch path {path} exists but is not a directory. "
                "Fix [ingest] watch_dir in config/settings.toml."
            )
        if not os.access(path, os.R_OK):
            raise RuntimeError(
                f"Watch directory {path} exists but is not readable. "
                "Fix its permissions or point [ingest] watch_dir elsewhere."
            )
    else:
        path.mkdir(parents=True, exist_ok=True)
    return path


def migrate_legacy_db(new_path: Path) -> bool:
    """Rename a pre-rename flyfree.db (and its WAL sidecars) to the new name.

    Only when the old file exists and the new one does not, so it runs exactly
    once and never overwrites live data.
    """
    old = new_path.with_name(LEGACY_DB_NAME)
    if new_path.exists() or not old.exists():
        return False
    old.rename(new_path)
    for suffix in ("-wal", "-shm"):
        side = old.with_name(old.name + suffix)
        if side.exists():
            side.rename(new_path.with_name(new_path.name + suffix))
    log.info("migrated database %s -> %s", old, new_path)
    return True


def db_path(settings: dict | None = None) -> Path:
    if settings is None:
        settings = load_settings()
    # CLEARED_DB_PATH points the app at another database — a copy for a UI
    # review, say — without editing settings.toml.
    raw = os.environ.get("CLEARED_DB_PATH") or settings["db"]["path"]
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = ROOT / p
    p.parent.mkdir(parents=True, exist_ok=True)
    migrate_legacy_db(p)
    return p
