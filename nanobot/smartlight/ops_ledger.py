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
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, cast

from nanobot.smartlight.errors import SmartLightConflictError, SmartLightNotFoundError
from nanobot.smartlight.operations import PROPOSAL_TTL_SECONDS, OperationProposal, OperationResult
from nanobot.smartlight.work_orders import NoteAction, OrderAction

_BEIJING = timezone(timedelta(hours=8))
_STATES = ("pending", "in_progress", "verified", "closed")
LEDGER_FILENAME = "smartlight_ops.sqlite3"

CONFIG_TABLES = {
    "alarms": ("local_alarm_calibrations",),
    "coords": ("local_pole_coordinates",),
    "power": ("local_lamp_power_configs",),
    "circuits": ("local_circuit_configs",),
    "bindings": ("local_lamp_circuit_bindings",),
    "plans": ("local_plan_overrides", "local_road_plans"),
}
ConfigRows = dict[str, list[dict[str, Any]]]

_CALIBRATIONS = """
CREATE TABLE IF NOT EXISTS local_alarm_calibrations (
    rule_key TEXT PRIMARY KEY CHECK(rule_key IN (
        'under05', 'rating', 'timing', 'lit_stale', 'overcurrent_mismatch', 'empty_circuit',
        'contactor_timing', 'chronic_offline_ledger', 'early_shutoff', 'sunrise_daylit', 'orphan_ledger'
    )),
    calibrated_at TEXT NOT NULL,
    config_json TEXT
);
"""

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS local_lighting_plans (
    plan_id TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS local_strategy_receipts (
    receipt_id TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS local_lamp_power_configs (
    alone_lamp_id TEXT PRIMARY KEY, pole_code TEXT NOT NULL, effect TEXT NOT NULL,
    catalog_w REAL NOT NULL CHECK(catalog_w>0), calibrated_w INTEGER NOT NULL CHECK(calibrated_w>0),
    basis TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS local_plan_overrides (
    plan_id TEXT PRIMARY KEY, plan_name TEXT NOT NULL, renewed_end_date TEXT,
    conflict_resolved TEXT, custom_steps_json TEXT, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS local_road_plans (
    road_name TEXT PRIMARY KEY, plan_name TEXT NOT NULL, end_date TEXT NOT NULL,
    template_key TEXT NOT NULL, steps_json TEXT NOT NULL,
    sync_dimming_rating INTEGER NOT NULL CHECK(sync_dimming_rating IN (0,1)), updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS local_circuit_configs (
    rturoad_id TEXT PRIMARY KEY, rtu_code TEXT NOT NULL, circuit_addr TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('mute_empty','tune_rating')),
    rated_a REAL NOT NULL CHECK(rated_a>=0), dimmed_rated_a REAL,
    warn_enabled INTEGER NOT NULL CHECK(warn_enabled IN (0,1)), basis TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS local_lamp_circuit_bindings (
    alone_lamp_id TEXT PRIMARY KEY, pole_code TEXT NOT NULL, rtu_code TEXT NOT NULL,
    rturoad_id TEXT NOT NULL, circuit_addr TEXT NOT NULL, basis TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS local_pole_coordinates (
    pole_code TEXT PRIMARY KEY,
    lng REAL NOT NULL CHECK(lng BETWEEN 110.5 AND 112.5),
    lat REAL NOT NULL CHECK(lat BETWEEN 23.5 AND 25.5),
    source TEXT NOT NULL CHECK(source IN ('interpolated','map_picked')),
    basis TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS repair_orders (
    serial INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT UNIQUE NOT NULL,
    source_kind TEXT NOT NULL, source_ref TEXT NOT NULL,
    title TEXT NOT NULL, road TEXT NOT NULL, cabinet_code TEXT NOT NULL, pole_code TEXT NOT NULL,
    lng REAL, lat REAL, severity TEXT NOT NULL, diagnosis TEXT NOT NULL, suggested_parts TEXT NOT NULL,
    crew TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('pending','in_progress','verified','closed')),
    note TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_active_repair ON repair_orders(source_kind, source_ref)
    WHERE status <> 'closed';

CREATE TABLE IF NOT EXISTS shift_notes (
    note_id TEXT PRIMARY KEY, shift_date TEXT NOT NULL, shift_type TEXT NOT NULL, author TEXT NOT NULL,
    content TEXT NOT NULL, pinned INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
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
            # SQLite cannot widen a CHECK in place. Preserve the original switch times atomically.
            with self._conn as db:
                db.execute("BEGIN IMMEDIATE")
                old = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='local_alarm_calibrations'").fetchone()
                migrate = old and "orphan_ledger" not in old[0]
                columns = {row[1] for row in db.execute("PRAGMA table_info(local_alarm_calibrations)")}
                if old and "config_json" not in columns:
                    db.execute("ALTER TABLE local_alarm_calibrations ADD COLUMN config_json TEXT")
                if migrate:
                    db.execute("ALTER TABLE local_alarm_calibrations RENAME TO previous_calibrations")
                db.execute(_CALIBRATIONS)
                if migrate:
                    db.execute("INSERT INTO local_alarm_calibrations SELECT rule_key, calibrated_at, config_json FROM previous_calibrations")
                    db.execute("DROP TABLE previous_calibrations")
            if self._db_path is not None:
                self._merge_legacy_root_ledger_locked(self._db_path)
            self._conn.commit()

    def revision(self) -> tuple[int, int]:
        """Local DML and other connections' commits, sampled under the transaction lock."""
        with self._lock:
            return self._conn.total_changes, self._conn.execute("PRAGMA data_version").fetchone()[0]

    def _config_rows(self) -> ConfigRows:
        return {table: [dict(r) for r in self._conn.execute(f"SELECT * FROM {table} ORDER BY 1")]
                for tables in CONFIG_TABLES.values() for table in tables}

    def config_snapshot(self) -> ConfigRows:
        with self._lock:
            return self._config_rows()

    def commit_configs(self, before: ConfigRows, after: ConfigRows) -> None:
        """Publish a staged batch atomically, without overwriting a concurrent operator's work."""
        with self._lock, self._conn as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._config_rows()
            if current != before:
                raise SmartLightConflictError("配置已被更新，请刷新后重新确认。")
            for table, rows in current.items():
                if rows == after[table]:
                    continue
                db.execute(f"DELETE FROM {table}")
                if after[table]:
                    fields = [info[1] for info in db.execute(f"PRAGMA table_info({table})")]
                    params = ",".join(":" + name for name in fields)
                    db.executemany(f"INSERT INTO {table} VALUES ({params})", after[table])

    def lighting_plans(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {r[0]: json.loads(r[1]) for r in self._conn.execute(
                "SELECT plan_id,payload FROM local_lighting_plans ORDER BY rowid DESC")}

    def save_lighting(self, key: str, payload: dict[str, Any] | None, *, receipt: bool = False) -> None:
        with self._lock, self._conn as db:
            if payload is None:
                db.execute("DELETE FROM local_lighting_plans WHERE plan_id=?", (key,))
            elif receipt:
                db.execute("INSERT INTO local_strategy_receipts VALUES (?,?)", (key, json.dumps(payload)))
            else:
                db.execute("INSERT INTO local_lighting_plans VALUES (?,?)", (key, json.dumps(payload)))

    def plan_records(self) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        with self._lock:
            return (
                {r["plan_id"]: dict(r) for r in self._conn.execute("SELECT * FROM local_plan_overrides")},
                {r["road_name"]: dict(r) for r in self._conn.execute("SELECT * FROM local_road_plans")},
            )

    def save_plans(self, overrides: list[dict[str, Any]], roads: list[dict[str, Any]]) -> None:
        stamp = datetime.now(_BEIJING).isoformat(timespec="microseconds")
        with self._lock, self._conn as db:
            db.execute("BEGIN IMMEDIATE")
            db.executemany(
                """INSERT OR REPLACE INTO local_plan_overrides VALUES
                   (:plan_id,:plan_name,:renewed_end_date,:conflict_resolved,:custom_steps_json,:stamp)""",
                [dict(row, stamp=stamp) for row in overrides],
            )
            db.executemany(
                """INSERT OR REPLACE INTO local_road_plans VALUES
                   (:road_name,:plan_name,:end_date,:template_key,:steps_json,:sync_dimming_rating,:stamp)""",
                [dict(row, stamp=stamp) for row in roads],
            )

    def restore_plans(self, *, plan_id: str | None, road: str | None, renewals_only: bool) -> None:
        with self._lock, self._conn as db:
            db.execute("BEGIN IMMEDIATE")
            if renewals_only:
                db.execute("UPDATE local_plan_overrides SET renewed_end_date=NULL,updated_at=? WHERE renewed_end_date IS NOT NULL",
                           (datetime.now(_BEIJING).isoformat(timespec="microseconds"),))
                db.execute("DELETE FROM local_plan_overrides WHERE conflict_resolved IS NULL AND custom_steps_json IS NULL")
            elif plan_id:
                db.execute("DELETE FROM local_plan_overrides WHERE plan_id=?", (plan_id,))
            elif road:
                db.execute("DELETE FROM local_road_plans WHERE road_name=?", (road,))
            else:
                db.execute("DELETE FROM local_plan_overrides")
                db.execute("DELETE FROM local_road_plans")

    def circuit_records(self) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        with self._lock:
            return (
                {r["rturoad_id"]: dict(r) for r in self._conn.execute("SELECT * FROM local_circuit_configs")},
                {r["alone_lamp_id"]: dict(r) for r in self._conn.execute("SELECT * FROM local_lamp_circuit_bindings")},
            )

    def save_circuit_records(
        self, *, configs: list[dict[str, Any]], bindings: list[dict[str, Any]],
        remove_configs: list[str], remove_bindings: list[str],
    ) -> int:
        with self._lock, self._conn as db:
            db.execute("BEGIN IMMEDIATE")
            before = db.total_changes
            stamp = datetime.now(_BEIJING).isoformat(timespec="microseconds")
            db.executemany("DELETE FROM local_circuit_configs WHERE rturoad_id=?", [(i,) for i in remove_configs])
            db.executemany("DELETE FROM local_lamp_circuit_bindings WHERE alone_lamp_id=?", [(i,) for i in remove_bindings])
            db.executemany(
                """INSERT INTO local_circuit_configs VALUES
                   (:rturoad_id,:rtu_code,:addr,:mode,:recommended_a,:dimmed_a,:warn_enabled,:basis,:stamp)""",
                [dict(c, stamp=stamp) for c in configs],
            )
            db.executemany(
                """INSERT INTO local_lamp_circuit_bindings VALUES
                   (:alone_lamp_id,:pole_code,:rtu_code,:rturoad_id,:addr,:basis,:stamp)""",
                [dict(b, stamp=stamp) for b in bindings],
            )
            return db.total_changes - before

    def lamp_power_configs(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {r["alone_lamp_id"]: dict(r) for r in self._conn.execute("SELECT * FROM local_lamp_power_configs")}

    def save_lamp_power(self, items: list[dict[str, Any]]) -> None:
        stamp = datetime.now(_BEIJING).isoformat(timespec="microseconds")
        with self._lock, self._conn:
            self._conn.executemany(
                """INSERT OR IGNORE INTO local_lamp_power_configs VALUES
                   (:alone_lamp_id,:pole_code,:effect,:catalog_w,:calibrated_w,:basis,:stamp)""",
                [dict(row, stamp=stamp) for row in items],
            )

    def pole_coordinates(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {r["pole_code"]: dict(r) for r in self._conn.execute("SELECT * FROM local_pole_coordinates")}

    def save_pole_coordinates(self, updates: list[tuple[str, float, float, str, str]], deletes: list[str]) -> int:
        with self._lock, self._conn as db:
            db.execute("BEGIN IMMEDIATE")
            before = db.total_changes
            db.executemany("DELETE FROM local_pole_coordinates WHERE pole_code=?", [(code,) for code in deletes])
            stamp = datetime.now(_BEIJING).isoformat(timespec="seconds")
            db.executemany(
                """INSERT INTO local_pole_coordinates(pole_code,lng,lat,source,basis,updated_at)
                   VALUES(?,?,?,?,?,?) ON CONFLICT(pole_code) DO UPDATE SET
                   lng=excluded.lng, lat=excluded.lat, source=excluded.source,
                   basis=excluded.basis, updated_at=excluded.updated_at WHERE excluded.source='map_picked'""",
                [(*entry, stamp) for entry in updates],
            )
            return db.total_changes - before

    def work_orders(self, *, status: str | None = None, query: str = "") -> dict[str, Any]:
        """Return filtered orders, global counters and seven Beijing dates plus older pinned notes."""
        since = (datetime.now(_BEIJING) - timedelta(days=6)).date().isoformat()
        with self._lock, self._conn as db:
            db.execute("BEGIN")
            counts = dict.fromkeys(_STATES, 0)
            counts.update(db.execute("SELECT status, COUNT(*) FROM repair_orders GROUP BY status").fetchall())
            orders = [dict(r) for r in db.execute(
                """SELECT * FROM repair_orders WHERE (? IS NULL OR status = ?)
                   AND instr(lower(order_id||' '||title||' '||road||' '||cabinet_code||' '||pole_code||' '||crew),lower(?)) > 0
                   ORDER BY updated_at DESC, serial DESC""", (status, status, query),
            )]
            notes = [dict(r, pinned=bool(r["pinned"])) for r in db.execute(
                """SELECT * FROM shift_notes WHERE pinned = 1 OR shift_date >= ?
                   ORDER BY pinned DESC, created_at DESC, rowid DESC""", (since,),
            )]
        return {"orders": orders, "counts": counts, "notes": notes}

    def act_work_order(self, req: OrderAction) -> dict[str, Any]:
        with self._lock, self._conn as db:
            db.execute("BEGIN IMMEDIATE")
            now = datetime.now(_BEIJING)
            stamp = now.strftime("%Y-%m-%d %H:%M:%S")
            if req.action == "create":
                duplicate = db.execute(
                    """SELECT * FROM repair_orders WHERE source_kind=? AND source_ref=?
                       AND (status <> 'closed' OR source_kind='alarm_cluster') ORDER BY serial DESC LIMIT 1""",
                    (req.source_kind, req.source_ref),
                ).fetchone()
                if duplicate:
                    return {"order": dict(duplicate), "duplicate": True}
                seq = db.execute("SELECT seq FROM sqlite_sequence WHERE name='repair_orders'").fetchone()
                order_id = f"WO-{now:%Y%m%d}-{(seq[0] if seq else 0) + 1:03d}"
                db.execute(
                    """INSERT INTO repair_orders
                       (order_id, source_kind, source_ref, title, road, cabinet_code, pole_code, lng, lat,
                        severity, diagnosis, suggested_parts, crew, status, note, created_at, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'pending',?,?,?)""",
                    (order_id, req.source_kind, req.source_ref, req.title, req.road, req.cabinet_code, req.pole_code,
                     req.lng, req.lat, req.severity, req.diagnosis, req.suggested_parts, req.crew, req.note, stamp, stamp),
                )
            else:
                order_id = req.order_id
                row = db.execute("SELECT * FROM repair_orders WHERE order_id=?", (order_id,)).fetchone()
                if not row:
                    raise SmartLightNotFoundError("未找到抢修工单。")
                if req.revision is not None and req.revision != row["revision"]:
                    raise SmartLightConflictError("工单已更新，请刷新后重试。")
                if req.action == "delete":
                    db.execute("DELETE FROM repair_orders WHERE order_id=?", (order_id,))
                    return {"deleted": order_id}
                current = row["status"]
                status = req.status or current
                if current == "closed" or _STATES.index(status) - _STATES.index(current) not in (0, 1):
                    raise SmartLightConflictError("请按待派单、抢修中、复亮验收、关闭的顺序办理。")
                crew = req.crew or row["crew"]
                note = row["note"] if req.note is None else req.note
                if status != "pending" and crew == "待指派":
                    raise SmartLightConflictError("请先填写抢修班组。")
                if status in ("verified", "closed") and (not note or (current == "in_progress" and not req.note)):
                    raise SmartLightConflictError("请填写现场复亮验收说明。")
                db.execute(
                    """UPDATE repair_orders SET crew=?, note=?, status=?, updated_at=?, revision=revision+1
                       WHERE order_id=?""", (crew, note, status, stamp, order_id),
                )
            result = db.execute("SELECT * FROM repair_orders WHERE order_id=?", (order_id,)).fetchone()
            return {"order": dict(result), "duplicate": False}

    def act_shift_note(self, req: NoteAction) -> dict[str, Any]:
        with self._lock, self._conn as db:
            db.execute("BEGIN IMMEDIATE")
            stamp = datetime.now(_BEIJING).strftime("%Y-%m-%d %H:%M:%S")
            if req.action == "create":
                note_id = f"SN-{uuid.uuid4().hex}"
                db.execute(
                    """INSERT INTO shift_notes (note_id,shift_date,shift_type,author,content,pinned,created_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (note_id, stamp[:10], req.shift_type, req.author, req.content, req.pinned, stamp, stamp),
                )
            else:
                note_id = req.note_id
                if req.action == "delete":
                    if not db.execute("DELETE FROM shift_notes WHERE note_id=?", (note_id,)).rowcount:
                        raise SmartLightNotFoundError("备忘已删除或不存在。")
                    return {"deleted": note_id}
                db.execute("UPDATE shift_notes SET pinned=1-pinned,updated_at=? WHERE note_id=?", (stamp, note_id))
            row = db.execute("SELECT * FROM shift_notes WHERE note_id=?", (note_id,)).fetchone()
            if not row:
                raise SmartLightNotFoundError("备忘已删除或不存在。")
            return {"note": dict(row, pinned=bool(row["pinned"]))}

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

    def alarm_calibrations(self) -> set[str]:
        with self._lock:
            return {row[0] for row in self._conn.execute("SELECT rule_key FROM local_alarm_calibrations")}

    def _alarm_configs(self) -> dict[str, dict[str, Any]]:
        return {key: json.loads(raw) if raw else {} for key, raw in self._conn.execute(
            "SELECT rule_key, config_json FROM local_alarm_calibrations"
        )}

    def alarm_calibration_configs(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return self._alarm_configs()

    def set_alarm_calibrations(
        self, keys: Iterable[str], *, restore: bool, config: dict[str, Any] | None = None,
    ) -> None:
        changes: dict[str, dict[str, Any] | None] = {}
        for key in keys:
            value = config if key == "under05" else None
            changes[key] = None if restore else (value or {})
        self.update_alarm_configs(changes)

    def update_alarm_configs(
        self, changes: dict[str, dict[str, Any] | None], expected: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        """Commit both rules of a group together. None deletes a switch, {} enables the whole rule."""
        with self._lock, self._conn as db:
            db.execute("BEGIN IMMEDIATE")
            if expected is not None and self._alarm_configs() != expected:
                raise SmartLightConflictError("降噪设置已更新，请刷新后重试。")
            for key, cfg in changes.items():
                if cfg is None:
                    db.execute("DELETE FROM local_alarm_calibrations WHERE rule_key = ?", (key,))
                else:
                    db.execute(
                        "INSERT INTO local_alarm_calibrations (rule_key, calibrated_at, config_json) "
                        "VALUES (?, CURRENT_TIMESTAMP, ?) ON CONFLICT(rule_key) DO UPDATE SET "
                        "calibrated_at = CURRENT_TIMESTAMP, config_json = excluded.config_json",
                        (key, json.dumps(cfg, allow_nan=False) if cfg else None),
                    )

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
