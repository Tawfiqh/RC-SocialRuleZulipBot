"""Persistent opt-in state and nudge rate limiting."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Set


def _default_state_path() -> Path:
    return Path(os.environ.get("SOCIAL_RULES_STATE_PATH", "opted_in_users.json"))


class StateStore:
    """JSON file: opted-in user ids and last nudge timestamps."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or _default_state_path()
        self._data: Dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            self._data = {"opted_in_user_ids": [], "last_nudge_epoch": {}}
            return
        with open(self.path, encoding="utf-8") as f:
            self._data = json.load(f)
        if "opted_in_user_ids" not in self._data:
            self._data["opted_in_user_ids"] = []
        if "last_nudge_epoch" not in self._data:
            self._data["last_nudge_epoch"] = {}

    def _atomic_write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._data, indent=2, sort_keys=True)
        fd, tmp = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=".opted_in_", suffix=".json"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    @property
    def opted_in(self) -> Set[int]:
        return set(int(x) for x in self._data["opted_in_user_ids"])

    def is_opted_in(self, user_id: int) -> bool:
        return user_id in self.opted_in

    def opt_in(self, user_id: int) -> None:
        ids = self._data["opted_in_user_ids"]
        if user_id not in ids:
            ids.append(user_id)
            self._atomic_write()

    def opt_out(self, user_id: int) -> None:
        ids = self._data["opted_in_user_ids"]
        self._data["opted_in_user_ids"] = [x for x in ids if int(x) != user_id]
        self._data["last_nudge_epoch"].pop(str(user_id), None)
        self._atomic_write()

    def can_nudge(self, user_id: int, cooldown_seconds: float) -> bool:
        key = str(user_id)
        last = self._data["last_nudge_epoch"].get(key)
        if last is None:
            return True
        return (time.time() - float(last)) >= cooldown_seconds

    def record_nudge(self, user_id: int) -> None:
        self._data["last_nudge_epoch"][str(user_id)] = time.time()
        self._atomic_write()
