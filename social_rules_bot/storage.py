"""Opt-in state and nudge rate limiting via Zulip bot storage (server-side)."""

from __future__ import annotations

import time
from typing import Any, List, Set

KEY_OPTED_IN = "social_rules_v1_opted_in"
KEY_LAST_NUDGE = "social_rules_v1_last_nudge"


def _safe_get(storage: Any, key: str, default: Any) -> Any:
    try:
        return storage.get(key)
    except KeyError:
        return default


class SocialRulesState:
    """Persists opted-in user ids and last-nudge timestamps using Zulip `bot_storage`."""

    def __init__(self, storage: Any) -> None:
        self._storage = storage

    @property
    def opted_in(self) -> Set[int]:
        raw = _safe_get(self._storage, KEY_OPTED_IN, [])
        if not isinstance(raw, list):
            return set()
        return {int(x) for x in raw}

    def is_opted_in(self, user_id: int) -> bool:
        return user_id in self.opted_in

    def opt_in(self, user_id: int) -> None:
        ids: List[int] = list(self.opted_in)
        if user_id not in ids:
            ids.append(user_id)
            self._storage.put(KEY_OPTED_IN, ids)

    def opt_out(self, user_id: int) -> None:
        ids = [x for x in self.opted_in if x != user_id]
        self._storage.put(KEY_OPTED_IN, ids)
        last = _safe_get(self._storage, KEY_LAST_NUDGE, {})
        if isinstance(last, dict) and str(user_id) in last:
            last = {k: v for k, v in last.items() if k != str(user_id)}
            self._storage.put(KEY_LAST_NUDGE, last)

    def can_nudge(self, user_id: int, cooldown_seconds: float) -> bool:
        last_map = _safe_get(self._storage, KEY_LAST_NUDGE, {})
        if not isinstance(last_map, dict):
            return True
        key = str(user_id)
        raw = last_map.get(key)
        if raw is None:
            return True
        return (time.time() - float(raw)) >= cooldown_seconds

    def record_nudge(self, user_id: int) -> None:
        last_map = _safe_get(self._storage, KEY_LAST_NUDGE, {})
        if not isinstance(last_map, dict):
            last_map = {}
        last_map = dict(last_map)
        last_map[str(user_id)] = time.time()
        self._storage.put(KEY_LAST_NUDGE, last_map)
