"""Persist live channel health so multi-hour quota cooldowns survive restarts."""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from pathlib import Path

STATE_FIELDS = (
    "cooldown_until", "model_cooldown_until", "reason", "last_error",
    "consecutive_errors", "half_open", "total_requests", "served_requests",
    "failed_requests", "total_tokens", "handoffs", "last_used", "quota",
    "latency_ewma",
)
WINDOW_SECONDS = 86400


def _snapshot(store, now: float) -> dict:
    channels = {}
    for name, state in store.states.items():
        entry = {field: getattr(state, field) for field in STATE_FIELDS}
        entry["req_times"] = [t for t in state.req_times if 0 <= now - t < WINDOW_SECONDS]
        entry["tok_events"] = [[t, n] for t, n in state.tok_events
                               if 0 <= now - t < WINDOW_SECONDS]
        channels[name] = entry
    catalogs = {
        name: dict(entry) for name, entry in getattr(store, "catalogs", {}).items()
    }
    rr_cursor = {
        key: int(offset) for key, offset in getattr(store, "rr_cursor", {}).items()
    }
    scores = {
        key: [float(value[0]), float(value[1])]
        for key, value in getattr(store, "scores", {}).items()
    }
    bindings = {
        str(model): dict(entry)
        for model, entry in getattr(store, "embedding_bindings", {}).items()
        if isinstance(entry, dict)
    }
    return {"saved_at": now, "channels": channels, "catalogs": catalogs,
            "rr_cursor": rr_cursor, "scores": scores,
            "embedding_bindings": bindings}


def capture(store, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    # capture() iterates the live dicts that serving threads mutate under
    # the store lock; taking the same lock keeps the snapshot atomic (the
    # lock is reentrant, so a capture from a thread already inside the
    # store's critical section stays safe). Stores without a lock attribute
    # (tests, plain dict-like stand-ins) still work.
    lock = getattr(store, "lock", None)
    if lock is None:
        return _snapshot(store, now)
    with lock:
        return _snapshot(store, now)


def restore(store, data: dict, now: float | None = None) -> int:
    """Apply a snapshot to an existing StateStore. Return restored channel count."""
    now = time.time() if now is None else now
    restored = 0
    for name, entry in (data.get("channels") or {}).items():
        state = store.states.get(name)
        if not state or not isinstance(entry, dict):
            continue
        for field in STATE_FIELDS:
            if field in entry:
                value = entry[field]
                if field == "quota" and not isinstance(value, dict):
                    value = {}
                setattr(state, field, value)
        if not isinstance(state.model_cooldown_until, dict):
            state.model_cooldown_until = {}
        state.model_cooldown_until = {
            str(wire): float(until)
            for wire, until in state.model_cooldown_until.items()
            if isinstance(until, (int, float)) and not isinstance(until, bool)
            and float(until) > now
        }
        state.req_times = deque(
            float(t) for t in (entry.get("req_times") or [])
            if isinstance(t, (int, float)) and 0 <= now - float(t) < WINDOW_SECONDS
        )
        state.tok_events = deque(
            (float(t), int(n)) for t, n in (entry.get("tok_events") or [])
            if isinstance(t, (int, float)) and 0 <= now - float(t) < WINDOW_SECONDS
        )
        if state.cooldown_until <= now:
            state.cooldown_until = 0.0
            state.reason = ""
            state.half_open = False
        restored += 1
    if hasattr(store, "catalogs"):
        for name, entry in (data.get("catalogs") or {}).items():
            if not isinstance(entry, dict) or not isinstance(entry.get("models"), list):
                continue
            changes = entry.get("changes")
            store.catalogs[name] = {
                "fetched_at": float(entry.get("fetched_at") or 0),
                "endpoint": str(entry.get("endpoint") or ""),
                "models": [str(m) for m in entry["models"]],
                "changes": dict(changes) if isinstance(changes, dict) else {},
            }
    if hasattr(store, "rr_cursor"):
        restored_cursor = {}
        for key, offset in (data.get("rr_cursor") or {}).items():
            if isinstance(key, str) and isinstance(offset, int):
                restored_cursor[key] = offset
        store.rr_cursor = restored_cursor
    if hasattr(store, "scores"):
        # Drop scores of channels that no longer exist (deleted or renamed).
        restored_scores = {}
        for key, raw in (data.get("scores") or {}).items():
            if not isinstance(key, str) or key.split("|", 1)[0] not in store.states:
                continue
            if isinstance(raw, list) and len(raw) == 2:
                try:
                    restored_scores[key] = [float(raw[0]), float(raw[1])]
                except (TypeError, ValueError):
                    continue
            elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
                # Legacy snapshot kept a bare running total with no timestamp:
                # treat it as just-recorded so upgrading never wipes history.
                restored_scores[key] = [float(raw), float(now)]
        store.scores = restored_scores
    if hasattr(store, "embedding_bindings"):
        restored_bindings = {}
        for model, entry in (data.get("embedding_bindings") or {}).items():
            if not isinstance(model, str) or not isinstance(entry, dict):
                continue
            wire = str(entry.get("wire") or "")
            if not wire:
                continue
            restored_bindings[model] = {
                "channel": str(entry.get("channel") or ""),
                "wire": wire,
                "base_url": str(entry.get("base_url") or ""),
                "since": float(entry.get("since") or now),
            }
        store.embedding_bindings = restored_bindings
    return restored


class StatePersistence:
    """Periodically write a snapshot; a background thread coalesces changes."""

    def __init__(self, path, store_getter, interval: float = 5.0,
                 on_error=None, on_ok=None):
        self.path = Path(path)
        self._get_store = store_getter
        self.interval = interval
        self._last = ""
        self._lock = threading.Lock()
        self._stop = threading.Event()
        # Persistence outcome callbacks (kind, exc) / (kind): a failed snapshot
        # (full disk, read-only volume) becomes a runtime alert instead of a
        # silent drop, matching the usage/notifier recorders.
        self._on_error = on_error
        self._on_ok = on_ok
        self._thread = threading.Thread(target=self._loop, daemon=True, name="planrouter-state")

    @property
    def _bak_path(self) -> Path:
        return self.path.with_name(self.path.name + ".bak")

    @staticmethod
    def _read_snapshot(path: Path) -> dict:
        """Parse a snapshot file; raises FileNotFoundError/OSError on I/O
        problems and ValueError/TypeError on damaged content."""
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("state snapshot is not a JSON object")
        return data

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2)
        self.flush()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self.flush()

    def restore_from_disk(self) -> None:
        try:
            data = self._read_snapshot(self.path)
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError) as exc:
            # A damaged primary (crash mid-write, disk fault) used to mean a
            # silent blank slate: frozen channels re-armed and quota state
            # vanished on restart. Fall back to the rotated .bak copy and
            # surface the damage instead of swallowing it. A *missing*
            # primary still resets state — deleting the file remains the
            # admin's "start fresh" gesture.
            if self._on_error:
                self._on_error("state_restore", exc)
            try:
                data = self._read_snapshot(self._bak_path)
            except FileNotFoundError:
                return
            except (OSError, ValueError, TypeError) as exc:
                if self._on_error:
                    self._on_error("state_restore_backup", exc)
                return
        try:
            restore(self._get_store(), data)
            snap = capture(self._get_store())
            self._last = json.dumps(self._fingerprint(snap), sort_keys=True)
        except (OSError, ValueError, TypeError) as exc:
            # Parseable but unusable payload (e.g. wrong types inside
            # catalogs): alert instead of silently dropping the snapshot.
            if self._on_error:
                self._on_error("state_restore", exc)

    def flush(self) -> None:
        with self._lock:
            try:
                snapshot = capture(self._get_store())
                compare = json.dumps(self._fingerprint(snapshot), sort_keys=True)
            except Exception as exc:
                # A capture that explodes (store mutated mid-iteration, a
                # broken field) must not kill the persistence thread: report
                # it through the runtime-alert channel and keep looping.
                if self._on_error:
                    self._on_error("state", exc)
                return
            if compare == self._last:
                return
            tmp = self.path.with_name(self.path.name + ".tmp")
            try:
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                if self.path.is_file():
                    # Keep the previous good copy for restore_from_disk to
                    # fall back on when the new file turns out damaged.
                    try:
                        os.replace(self.path, self._bak_path)
                    except OSError:
                        pass  # rotation must not block the fresh write
                os.replace(tmp, self.path)
                self._last = compare
            except OSError as exc:
                if self._on_error:
                    self._on_error("state", exc)
            else:
                if self._on_ok:
                    self._on_ok("state")

    @staticmethod
    def _fingerprint(snapshot: dict) -> dict:
        return {"channels": snapshot.get("channels", {}),
                "catalogs": snapshot.get("catalogs", {}),
                "rr_cursor": snapshot.get("rr_cursor", {}),
                "scores": snapshot.get("scores", {}),
                "embedding_bindings": snapshot.get("embedding_bindings", {})}
