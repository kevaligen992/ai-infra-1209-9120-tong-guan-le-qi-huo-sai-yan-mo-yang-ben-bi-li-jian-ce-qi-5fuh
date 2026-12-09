from __future__ import annotations

import os
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class VaultConnectionStatus:
    requested_path: str
    active_target: str
    degraded_to_memory: bool
    wal_enabled: bool
    fallback_reason: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "requested_path": self.requested_path,
            "active_target": self.active_target,
            "degraded_to_memory": self.degraded_to_memory,
            "wal_enabled": self.wal_enabled,
            "fallback_reason": self.fallback_reason,
        }


class BrassWalVault:
    """Thread-safe SQLite WAL connection manager with automatic :memory: fallback."""

    def __init__(self, db_path: str | Path) -> None:
        self._requested_path = str(db_path)
        self._lock = threading.RLock()
        self._conn, self._status = self._open_with_fallback(self._requested_path)

    @property
    def status(self) -> VaultConnectionStatus:
        return self._status

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    @staticmethod
    def _configure_connection(conn: sqlite3.Connection, is_memory: bool) -> bool:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        if is_memory:
            return False
        row = conn.execute("PRAGMA journal_mode=WAL").fetchone()
        conn.execute("PRAGMA synchronous=NORMAL")
        mode = str(row[0]).lower() if row else ""
        return mode == "wal"

    @classmethod
    def _open_with_fallback(cls, target: str) -> tuple[sqlite3.Connection, VaultConnectionStatus]:
        if target == ":memory:":
            conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
            wal_ok = cls._configure_connection(conn, is_memory=True)
            return conn, VaultConnectionStatus(
                requested_path=target,
                active_target=":memory:",
                degraded_to_memory=False,
                wal_enabled=wal_ok,
                fallback_reason="",
            )

        path_obj = Path(target)
        try:
            parent = path_obj.parent
            if str(parent) not in {"", "."}:
                if parent.exists() and not parent.is_dir():
                    raise NotADirectoryError(f"Parent path is not a directory: {parent}")
                parent.mkdir(parents=True, exist_ok=True)
            if path_obj.exists() and path_obj.is_dir():
                raise IsADirectoryError(f"Database path points to a directory: {path_obj}")
            if parent.exists() and not os.access(parent, os.W_OK | os.X_OK):
                raise PermissionError(f"Parent directory is not writable: {parent}")
            if path_obj.exists() and not os.access(path_obj, os.W_OK):
                raise PermissionError(f"Database file is not writable: {path_obj}")

            conn = sqlite3.connect(str(path_obj), check_same_thread=False, isolation_level=None)
            wal_ok = cls._configure_connection(conn, is_memory=False)
            return conn, VaultConnectionStatus(
                requested_path=target,
                active_target=str(path_obj),
                degraded_to_memory=False,
                wal_enabled=wal_ok,
                fallback_reason="",
            )
        except (OSError, sqlite3.Error) as exc:
            conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
            wal_ok = cls._configure_connection(conn, is_memory=True)
            return conn, VaultConnectionStatus(
                requested_path=target,
                active_target=":memory:",
                degraded_to_memory=True,
                wal_enabled=wal_ok,
                fallback_reason=f"{type(exc).__name__}: {exc}",
            )

    def run_immediate(self, fn: Callable[[sqlite3.Connection], object]) -> object:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                result = fn(self._conn)
                self._conn.execute("COMMIT")
                return result
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def run_readonly(self, fn: Callable[[sqlite3.Connection], object]) -> object:
        with self._lock:
            return fn(self._conn)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
