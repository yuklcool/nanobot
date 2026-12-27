"""Durable SQLite ledger for SmartLight Canvas alarm disposals and control receipts.

Persists at ``<data_dir>/smartlight_ops.sqlite3`` in production so alarm
disposals, 2-step control proposals, rehearsal receipts (when
``allow_live_control=False``), and live execution receipts survive restarts.
Defaults cleanly to an in-memory SQLite database when ``data_dir`` is omitted
in isolated unit tests.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any, cast

from nanobot.smartlight.errors import SmartLightConflictError
from nanobot.smartlight.operations import PROPOSAL_TTL_SECONDS, OperationProposal, OperationResult

LEDGER_FILENAME = "smartlight_ops.sqlite3"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS disposed_alarms (
    event_id TEXT PRIMARY KEY,
    raw_count INTEGER NOT NULL DEFAULT 1,
    remark TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'rehearsal',
    disposed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS control_operations (
    operation_id TEXT PRIMARY KEY,
    target_type TEXT NOT NULL,
    target TEXT NOT NULL,
    proposal_json TEXT NOT NULL,
    params_json TEXT NOT NULL,
    status TEXT NOT NULL,
    rehearsal INTEGER NOT NULL DEFAULT 1,
    receipt_code TEXT,
    result_json TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_control_ops_target
    ON control_operations (target_type, target, updated_at DESC);
"""


@dataclass(frozen=True)
class StoredControlOperation:
    operation_id: str
    target_type: str
    target: str
    proposal: OperationProposal
    params: dict[str, Any]
    status: str
    rehearsal: bool
    receipt_code: str | None
    result: OperationResult | None
    created_at: float
    updated_at: float

    def is_canvas_receipt(self, origin: str) -> bool:
        if self.proposal.kind != "lamp.control" or self.status == "prepared":
            return False
        if "origin" in self.params:
            return self.params["origin"] == origin
        # Existing Hezhou dry runs predate the origin tag. Never infer ownership of a live dispatch.
        return (
            origin == "hezhou.canvas" and self.rehearsal and self.proposal.source_mode == "live"
            and self.params.get("scope") == self.target_type and self.params.get("target") == self.target
            and {"main_enabled", "main_dimming", "aux_enabled", "aux_dimming"} <= self.params.keys()
        )


def extract_disposed_raw_alarm_ids(disposed_map: dict[str, str]) -> set[str]:
    """Return raw underlying RTU/lamp alarm IDs from ``disposed_map`` (excluding ``REC-*`` & ``CAB-*`` package keys)."""
    raw_ids: set[str] = set()
    for key in disposed_map:
        k = key.strip()
        if not k or k.startswith("REC-") or k.startswith("CAB-"):
            continue
        if k.startswith("LAMP-"):
            stripped = k.removeprefix("LAMP-").strip()
            if stripped:
                raw_ids.add(stripped)
        elif k.startswith("RTU-"):
            stripped = k.removeprefix("RTU-").strip()
            if stripped:
                raw_ids.add(stripped)
        else:
            raw_ids.add(k)
    return raw_ids


class SmartLightOpsLedger:
    """Thread-safe local SQLite ledger for SmartLight operational state."""

    def __init__(self, data_dir: Path | None = None, *, display_zone: tzinfo | None = None) -> None:
        self._display_zone = display_zone
        self._lock = threading.Lock()
        self._db_path: Path | None = None
        if data_dir is not None:
            resolved_dir = Path(data_dir)
            resolved_dir.mkdir(parents=True, exist_ok=True)
            self._db_path = resolved_dir / LEDGER_FILENAME
            self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        else:
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            if self._db_path is not None:
                self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.executescript(_SCHEMA_SQL)
            if self._db_path is not None:
                self._merge_legacy_root_ledger_locked(self._db_path)
            self._conn.commit()

    def _merge_legacy_root_ledger_locked(self, active_db: Path) -> None:
        """Import disposals from legacy ``<data_root>/smartlight_ops.sqlite3`` when running under ``sessions/<id>/``."""
        try:
            if active_db.parent.parent.name != "sessions":
                return
            legacy_db = active_db.parent.parent.parent / LEDGER_FILENAME
            if not legacy_db.is_file() or legacy_db.resolve() == active_db.resolve():
                return
            with sqlite3.connect(f"file:{legacy_db}?mode=ro", uri=True) as legacy_conn:
                legacy_conn.row_factory = sqlite3.Row
                rows = legacy_conn.execute(
                    "SELECT event_id, raw_count, remark, mode, disposed_at FROM disposed_alarms"
                ).fetchall()
            for r in rows:
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO disposed_alarms (event_id, raw_count, remark, mode, disposed_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        str(r["event_id"]),
                        int(r["raw_count"]),
                        str(r["remark"]),
                        str(r["mode"]),
                        str(r["disposed_at"]),
                    ),
                )
        except sqlite3.Error:
            return

    @property
    def db_path(self) -> Path | None:
        return self._db_path

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # Alarm disposal persistence
    # ------------------------------------------------------------------

    def get_disposed_map(self, *, rehearsal: bool = True) -> dict[str, str]:
        mode = "rehearsal" if rehearsal else "live"
        with self._lock:
            rows = self._conn.execute(
                "SELECT event_id, disposed_at FROM disposed_alarms WHERE mode = ?", (mode,)
            )
            return {str(row["event_id"]).removeprefix(f"{mode}:"): str(row["disposed_at"]) for row in rows}

    def mark_alarms_disposed(
        self,
        items: Iterable[tuple[str, int]],
        *,
        remark: str = "运维确认已处置",
        rehearsal: bool = True,
        disposed_at: str,
    ) -> tuple[int, int]:
        """Persist alarm/cluster disposals; returns ``(disposed_count, raw_archived)``."""
        mode = "rehearsal" if rehearsal else "live"
        disposed_count = 0
        raw_archived = 0
        with self._lock:
            existing = {
                str(row["event_id"]).removeprefix(f"{mode}:")
                for row in self._conn.execute("SELECT event_id FROM disposed_alarms WHERE mode = ?", (mode,))
            }
            for event_id, raw_count in items:
                eid = event_id.strip()
                if not eid or eid in existing:
                    continue
                cnt = max(1, int(raw_count))
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO disposed_alarms (event_id, raw_count, remark, mode, disposed_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (f"{mode}:{eid}", cnt, remark, mode, disposed_at),
                )
                existing.add(eid)
                disposed_count += 1
                raw_archived += cnt
            self._conn.commit()
        return disposed_count, raw_archived

    # ------------------------------------------------------------------
    # 2-Step Control proposals, confirmations & reverts
    # ------------------------------------------------------------------

    def save_prepared_operation(
        self,
        proposal: OperationProposal,
        *,
        target_type: str,
        target: str,
        extra_params: dict[str, Any] | None = None,
        rehearsal: bool = True,
    ) -> None:
        now = time.time()
        merged_params = {**proposal.params, **(extra_params or {})}
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO control_operations (
                    operation_id, target_type, target, proposal_json, params_json,
                    status, rehearsal, receipt_code, result_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'prepared', ?, NULL, NULL, ?, ?)
                """,
                (
                    proposal.operation_id,
                    target_type,
                    target,
                    proposal.model_dump_json(),
                    json.dumps(merged_params, ensure_ascii=False, separators=(",", ":")),
                    1 if rehearsal else 0,
                    proposal.created_at,
                    now,
                ),
            )
            self._conn.commit()

    def _row_to_stored(self, row: sqlite3.Row) -> StoredControlOperation:
        proposal = OperationProposal.model_validate_json(str(row["proposal_json"]))
        raw_params = json.loads(str(row["params_json"]))
        params_dict = cast(dict[str, Any], raw_params) if isinstance(raw_params, dict) else {}
        raw_res = row["result_json"]
        result = OperationResult.model_validate_json(str(raw_res)) if raw_res else None
        return StoredControlOperation(
            operation_id=str(row["operation_id"]),
            target_type=str(row["target_type"]),
            target=str(row["target"]),
            proposal=proposal,
            params=params_dict,
            status=str(row["status"]),
            rehearsal=bool(row["rehearsal"]),
            receipt_code=str(row["receipt_code"]) if row["receipt_code"] else None,
            result=result,
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    def recent_operations(
        self, *, rehearsal: bool, origin: str | None = None, limit: int = 10,
    ) -> list[dict[str, Any]]:
        """List submitted controls, never exposing dispatch parameters or changing operation state."""
        recent: list[dict[str, Any]] = []
        if limit <= 0:
            return recent
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM control_operations
                WHERE rehearsal = ? AND status <> 'prepared'
                ORDER BY updated_at DESC, rowid DESC
                """,
                (int(rehearsal),),
            )
            for row in rows:
                op = self._row_to_stored(row)
                if op.proposal.kind == "alarm.dispose" or (origin and not op.is_canvas_receipt(origin)):
                    continue
                recent.append({
                    "operation_id": op.operation_id, "target_type": op.target_type, "target": op.target,
                    "title": op.proposal.title, "summary": op.proposal.summary,
                    "status": op.status, "rehearsal": op.rehearsal, "receipt_code": op.receipt_code,
                    "updated_at": datetime.fromtimestamp(op.updated_at, self._display_zone).strftime("%Y-%m-%d %H:%M:%S"),
                    "can_revert": origin is not None and op.status == "applied",
                })
                if len(recent) == limit:
                    break
        return recent

    def recent_disposals(self, *, rehearsal: bool, limit: int = 10) -> list[dict[str, Any]]:
        mode = "rehearsal" if rehearsal else "live"
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT event_id, raw_count, remark, disposed_at FROM disposed_alarms
                WHERE mode = ? ORDER BY disposed_at DESC, rowid DESC LIMIT ?
                """,
                (mode, max(0, limit)),
            ).fetchall()
        results = [{**dict(row), "event_id": row["event_id"].removeprefix(f"{mode}:")} for row in rows]
        if self._display_zone:
            for item in results:
                # Disposal times are written in the service's local wall clock.
                stamp = datetime.fromisoformat(item["disposed_at"])
                item["disposed_at"] = stamp.astimezone(self._display_zone).strftime("%Y-%m-%d %H:%M:%S")
        return results

    def get_operation(self, operation_id: str) -> StoredControlOperation | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM control_operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
        return self._row_to_stored(row) if row is not None else None

    def claim_operation(
        self, operation_id: str, *, rehearsal: bool, revert: bool = False,
    ) -> StoredControlOperation:
        """Reserve the only dispatch before awaiting I/O. A timeout must not re-enable confirmation."""
        now = time.time()
        expected = "applied" if revert else "prepared"
        with self._lock, self._conn:
            claimed = self._conn.execute(
                """
                UPDATE control_operations SET status = 'unknown', updated_at = ?
                WHERE operation_id = ? AND status = ? AND rehearsal = ?
                  AND (? OR created_at >= ?)
                """,
                (now, operation_id, expected, int(rehearsal), int(revert), now - PROPOSAL_TTL_SECONDS),
            )
            if claimed.rowcount != 1:
                raise SmartLightConflictError("操作已提交、已过期或运行模式已变化，请核对回执并重新预览。")
            row = self._conn.execute(
                "SELECT * FROM control_operations WHERE operation_id = ?", (operation_id,)
            ).fetchone()
            return self._row_to_stored(row)

    def finalize_operation(
        self,
        operation_id: str,
        *,
        status: str,
        result: OperationResult,
        rehearsal: bool,
    ) -> StoredControlOperation | None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                UPDATE control_operations
                SET status = ?, rehearsal = ?, receipt_code = ?, result_json = ?, updated_at = ?
                WHERE operation_id = ?
                """,
                (
                    status,
                    1 if rehearsal else 0,
                    result.receipt_code,
                    result.model_dump_json(),
                    now,
                    operation_id,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM control_operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
        return self._row_to_stored(row) if row is not None else None

    def mark_reverted(
        self,
        *,
        operation_id: str | None = None,
        target_type: str = "",
        target: str = "",
        receipt_code: str | None = None,
    ) -> StoredControlOperation | None:
        now = time.time()
        with self._lock:
            row: sqlite3.Row | None = None
            if operation_id:
                row = self._conn.execute(
                    "SELECT * FROM control_operations WHERE operation_id = ?",
                    (operation_id,),
                ).fetchone()
            elif target_type and target:
                row = self._conn.execute(
                    """
                    SELECT * FROM control_operations
                    WHERE target_type = ? AND target = ?
                    ORDER BY updated_at DESC
                    LIMIT 1
                    """,
                    (target_type, target),
                ).fetchone()
            if row is None:
                return None
            oid = str(row["operation_id"])
            self._conn.execute(
                """
                UPDATE control_operations
                SET status = 'reverted',
                    receipt_code = COALESCE(?, receipt_code),
                    updated_at = ?
                WHERE operation_id = ?
                """,
                (receipt_code, now, oid),
            )
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT * FROM control_operations WHERE operation_id = ?",
                (oid,),
            ).fetchone()
        return self._row_to_stored(updated) if updated is not None else None
