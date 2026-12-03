"""Persistent, ordered list of recently used graph project files."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

logger = logging.getLogger(__name__)

MAX_RECENT_PROJECTS = 10


class RecentProjectEntry(BaseModel):
    path: str
    name: str | None = None
    last_used: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc).replace(microsecond=0)
    )


class RecentProjectsStore:
    """Stores recently opened/saved graph project files under the app data dir."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.store_path = self.data_dir / "recent_projects.json"

    def list(self) -> list[RecentProjectEntry]:
        if not self.store_path.is_file():
            return []
        try:
            payload = json.loads(self.store_path.read_text(encoding="utf-8"))
            entries = [RecentProjectEntry.model_validate(item) for item in payload]
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError, ValidationError):
            logger.exception("Could not read recent projects; starting with an empty list.")
            return []
        seen: set[str] = set()
        unique: list[RecentProjectEntry] = []
        for entry in entries:
            key = str(Path(entry.path).expanduser().resolve())
            if key in seen:
                continue
            seen.add(key)
            unique.append(entry.model_copy(update={"path": key}))
        return unique[:MAX_RECENT_PROJECTS]

    def record(self, path: Path | str, name: str | None = None) -> list[RecentProjectEntry]:
        resolved = Path(path).expanduser().resolve()
        entries = [entry for entry in self.list() if entry.path != str(resolved)]
        entries.insert(0, RecentProjectEntry(path=str(resolved), name=name or resolved.stem))
        trimmed = entries[:MAX_RECENT_PROJECTS]
        self._write(trimmed)
        return trimmed

    def clear(self) -> None:
        self._write([])

    def _write(self, entries: list[RecentProjectEntry]) -> None:
        payload = json.dumps([entry.model_dump(mode="json") for entry in entries], indent=2)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        temporary = self.store_path.with_name(f".{self.store_path.name}.tmp")
        try:
            temporary.write_text(payload, encoding="utf-8")
            os.replace(temporary, self.store_path)
        finally:
            temporary.unlink(missing_ok=True)
