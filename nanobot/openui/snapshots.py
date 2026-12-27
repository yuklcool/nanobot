"""Bounded, generation-scoped UI snapshots for the OpenUI integration spike.

This store is not an authorization layer or an event outbox. Callers must resolve
the scope from an authenticated host and authorize it before calling the store.
The synchronous API belongs off the event loop when wired into the gateway.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Generator, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from nanobot.openui.data import DisplayTable

_INTERACTION_LIBRARY_HASH = "76522817b8c85c2d0a775639211949aeb567a3cd8115ebc07ba6c0bfdd9d58b5"

MAX_SOURCE_BYTES = 128 * 1024
MAX_STATE_BYTES = 16 * 1024
Identifier = Annotated[str, Field(min_length=1, max_length=128)]
Status = Literal["streaming", "complete", "failed", "cancelled", "superseded"]


class UiScope(BaseModel):
    """Trusted host identity; never construct from client-supplied scope fields."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    owner: Identifier
    session_key: Annotated[str, Field(min_length=1, max_length=512)]
    generation: Identifier


class UiSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    schema_version: Literal[1] = 1
    chat_id: Identifier
    session_generation: Identifier
    turn_id: Identifier
    block_id: Identifier
    anchor_seq: Annotated[int, Field(ge=0)] | None = None
    revision: Annotated[int, Field(ge=1)] = 1
    seq: Annotated[int, Field(ge=0)] = 0
    library_hash: Identifier
    status: Status = "streaming"
    source: str = ""
    fallback_text: Annotated[str, Field(max_length=16000)] = ""
    question: Annotated[str, Field(max_length=4000)] = ""
    tables: dict[str, DisplayTable] = Field(default_factory=dict)
    generation_mode: Literal["preview", "model"] = "preview"
    error_code: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)
    state: dict[str, JsonValue] = Field(default_factory=dict)
    state_version: Annotated[int, Field(ge=0)] = 0

    @field_validator("library_hash")
    @classmethod
    def compatible_library(cls, value: str) -> str:
        # Previously deployed layouts remain readable with the current component schema.
        if value in {"fd244e5ffb3c47f121cff843c8127f003b3b9ab5a0b351de969365ba62ed2ed3",
                     "df25b055fcb2bfa96e83154123dc6c04a2d9261553126dbc135549b0f278637c",
                     "d9b9864e7d1e988c3655ed54fa0d47f7cf6aa2be439343d69a79f6dccb057f70",
                     "91599721a5e5eb2e058e15424db9cc28182b04ebe94137fa391293d32c58459d"}:
            return _INTERACTION_LIBRARY_HASH
        return value

    @property
    def has_saved_input(self) -> bool:
        # A confirmed/cancelled operation is a user decision; a pending proposal survives view retries.
        operations = self.state.get("$operations")
        decided = isinstance(operations, dict) and any(
            not isinstance(entry, dict) or entry.get("status") != "prepared" for entry in operations.values())
        return decided or any(self.state.get(key) for key in ("$question", "$forms", "$renames"))

    @field_validator("source")
    @classmethod
    def bounded_source(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_SOURCE_BYTES:
            raise ValueError("UI source exceeds size limit")
        return value

    @field_validator("tables")
    @classmethod
    def bounded_tables(cls, value: dict[str, DisplayTable]) -> dict[str, DisplayTable]:
        if (len(value) > 4 or any(key != table.data_ref for key, table in value.items())
                or sum(len(table.model_dump_json().encode()) for table in value.values()) > 64 * 1024):
            raise ValueError("display data exceeds size limit")
        return value

    @field_validator("state")
    @classmethod
    def bounded_state(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_STATE_BYTES:
            raise ValueError("UI state exceeds size limit")
        return value


class UiConflictError(ValueError):
    """The source/state revision changed, ended, or belongs to a deleted session."""


class UiSchemaVersionError(UiConflictError):
    """A different installation owns this sidecar's schema; do not modify it."""


class UiSnapshotStore:
    """A small restart-safe snapshot store, with independent state CAS."""

    def __init__(self, path: Path) -> None:
        # The host owns path selection, directory creation and access control.
        self.path = path
        with self.transaction() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2):
                raise UiSchemaVersionError("unsupported UI database version")
            db.execute("""CREATE TABLE IF NOT EXISTS ui_snapshots (
                owner TEXT NOT NULL, session_key TEXT NOT NULL, generation TEXT NOT NULL,
                block_id TEXT NOT NULL, snapshot TEXT NOT NULL, state_keys TEXT NOT NULL,
                PRIMARY KEY(owner, session_key, generation, block_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS ui_tombstones (
                owner TEXT NOT NULL, session_key TEXT NOT NULL, generation TEXT NOT NULL,
                PRIMARY KEY(owner, session_key, generation))""")
            db.execute("""CREATE TABLE IF NOT EXISTS ui_actions (
                owner TEXT NOT NULL, session_key TEXT NOT NULL, generation TEXT NOT NULL,
                request_id TEXT NOT NULL, digest TEXT NOT NULL, status TEXT NOT NULL,
                PRIMARY KEY(owner, session_key, generation, request_id))""")
            db.execute("PRAGMA user_version = 2")

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def key(scope: UiScope) -> tuple[str, str, str]:
        return scope.owner, scope.session_key, scope.generation

    def read_in_transaction(
        self, db: sqlite3.Connection, scope: UiScope, block_id: str,
    ) -> UiSnapshot:
        row = db.execute(
            "SELECT snapshot FROM ui_snapshots WHERE owner=? AND session_key=? "
            "AND generation=? AND block_id=?", (*self.key(scope), block_id),
        ).fetchone()
        if row is None:
            raise KeyError("UI block unavailable")
        return UiSnapshot.model_validate_json(row[0])

    def write_in_transaction(self, db: sqlite3.Connection, scope: UiScope, snapshot: UiSnapshot) -> None:
        db.execute(
            "UPDATE ui_snapshots SET snapshot=? WHERE owner=? AND session_key=? "
            "AND generation=? AND block_id=?",
            (snapshot.model_dump_json(), *self.key(scope), snapshot.block_id),
        )

    def create(
        self, scope: UiScope, snapshot: UiSnapshot, *, state_keys: frozenset[str] = frozenset(),
    ) -> None:
        if snapshot.session_generation != scope.generation:
            raise UiConflictError("session generation mismatch")
        if snapshot.seq != 0 or snapshot.status != "streaming" or snapshot.source:
            raise UiConflictError("new block must start as an empty stream")
        if snapshot.state_version != 0:
            raise UiConflictError("new block must start at state version zero")
        if len(state_keys) > 64 or any(not key or len(key) > 128 for key in state_keys):
            raise ValueError("invalid state allowlist")
        if snapshot.state.keys() - state_keys:
            raise ValueError("initial state field is not allowed for persistence")
        with self.transaction() as db:
            if db.execute(
                "SELECT 1 FROM ui_tombstones WHERE owner=? AND session_key=? AND generation=?",
                self.key(scope),
            ).fetchone():
                raise UiConflictError("session generation was deleted")
            try:
                db.execute("INSERT INTO ui_snapshots VALUES (?, ?, ?, ?, ?, ?)", (
                    *self.key(scope), snapshot.block_id, snapshot.model_dump_json(),
                    json.dumps(sorted(state_keys)),
                ))
            except sqlite3.IntegrityError as exc:
                raise UiConflictError("UI block already exists") from exc

    def read(self, scope: UiScope, block_id: str) -> UiSnapshot:
        with self.transaction() as db:
            return self.read_in_transaction(db, scope, block_id)

    def advance(
        self, scope: UiScope, block_id: str, *, revision: int, expected_seq: int,
        delta: str = "", status: Status = "streaming", error_code: str | None = None,
        usage: dict[str, int] | None = None,
    ) -> UiSnapshot:
        with self.transaction() as db:
            current = self.read_in_transaction(db, scope, block_id)
            if (current.revision != revision or current.seq != expected_seq
                    or current.status != "streaming"):
                raise UiConflictError("UI stream changed or ended")
            if status == "streaming" and not delta:
                raise ValueError("stream delta cannot be empty")
            # Revalidate the whole record; model_copy(update=...) skips validation.
            updated = UiSnapshot.model_validate({
                **current.model_dump(), "source": current.source + delta,
                "seq": current.seq + 1, "status": status, "error_code": error_code,
                "usage": current.usage if usage is None else usage,
            })
            self.write_in_transaction(db, scope, updated)
            return updated

    def refresh_table(
        self, scope: UiScope, block_id: str, *, revision: int, expected_seq: int, table: DisplayTable,
    ) -> UiSnapshot:
        with self.transaction() as db:
            current = self.read_in_transaction(db, scope, block_id)
            if (current.revision != revision or current.seq != expected_seq or current.status != "complete"
                    or table.data_ref not in current.tables):
                raise UiConflictError("STALE_REVISION")
            updated = UiSnapshot.model_validate({
                **current.model_dump(), "seq": current.seq + 1,
                "tables": {**current.tables, table.data_ref: table},
            })
            self.write_in_transaction(db, scope, updated)
            return updated

    def save_state(
        self, scope: UiScope, block_id: str, *, revision: int,
        expected_state_version: int, state: dict[str, JsonValue],
    ) -> UiSnapshot:
        with self.transaction() as db:
            current = self.read_in_transaction(db, scope, block_id)
            if (current.revision != revision or current.state_version != expected_state_version
                    or current.status != "complete"):
                raise UiConflictError("UI state changed or is not editable")
            row = db.execute(
                "SELECT state_keys FROM ui_snapshots WHERE owner=? AND session_key=? "
                "AND generation=? AND block_id=?", (*self.key(scope), block_id),
            ).fetchone()
            allowed = json.loads(row[0])
            if any(key not in allowed for key in state):
                raise ValueError("state field is not allowed for persistence")
            updated = UiSnapshot.model_validate({
                **current.model_dump(), "state": state,
                "state_version": current.state_version + 1,
            })
            self.write_in_transaction(db, scope, updated)
            return updated

    def delete_generation(self, scope: UiScope) -> None:
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO ui_tombstones VALUES (?, ?, ?)", self.key(scope))
            db.execute(
                "DELETE FROM ui_snapshots WHERE owner=? AND session_key=? AND generation=?",
                self.key(scope),
            )
            db.execute(
                "DELETE FROM ui_actions WHERE owner=? AND session_key=? AND generation=?",
                self.key(scope),
            )

    def for_turns(self, scope: UiScope, turn_ids: list[str]) -> list[UiSnapshot]:
        if not turn_ids:
            return []
        placeholders = ",".join("?" for _ in turn_ids)
        with self.transaction() as db:
            rows = db.execute(
                "SELECT snapshot FROM ui_snapshots WHERE owner=? AND session_key=? "
                f"AND generation=? AND json_extract(snapshot, '$.turn_id') IN ({placeholders}) "
                "ORDER BY rowid LIMIT 100", (*self.key(scope), *turn_ids),
            ).fetchall()
            return [UiSnapshot.model_validate_json(row[0]) for row in rows]

    def interrupt_streams(self) -> None:
        """Startup recovery: unfinished displays cannot become writable cards."""
        with self.transaction() as db:
            rows = db.execute("SELECT rowid, snapshot FROM ui_snapshots "
                              "WHERE json_extract(snapshot, '$.status')='streaming'").fetchall()
            for rowid, raw in rows:
                current = UiSnapshot.model_validate_json(raw)
                updated = UiSnapshot.model_validate({
                    **current.model_dump(), "status": "failed", "seq": current.seq + 1,
                    "error_code": "UI_STREAM_INTERRUPTED",
                })
                db.execute("UPDATE ui_snapshots SET snapshot=? WHERE rowid=?",
                           (updated.model_dump_json(), rowid))

    def discard_blocks(self, scope: UiScope, block_ids: list[str]) -> None:
        # Keep admission fences: loss of a display never authorizes a replay.
        with self.transaction() as db:
            db.executemany("DELETE FROM ui_snapshots WHERE owner=? AND session_key=? AND generation=? AND block_id=?",
                           [(*self.key(scope), block_id) for block_id in block_ids])

    def delete_session(self, owner: str, session_key: str, generation: str | None) -> None:
        """Fence the retiring generation before the host deletes native history."""
        with self.transaction() as db:
            generations = {row[0] for row in db.execute(
                "SELECT generation FROM ui_snapshots WHERE owner=? AND session_key=? "
                "UNION SELECT generation FROM ui_actions WHERE owner=? AND session_key=?",
                (owner, session_key, owner, session_key),
            )}
            if generation is not None:
                generations.add(generation)
            db.executemany("INSERT OR IGNORE INTO ui_tombstones VALUES (?, ?, ?)",
                           [(owner, session_key, value) for value in generations])
            db.execute("DELETE FROM ui_snapshots WHERE owner=? AND session_key=?", (owner, session_key))
            db.execute("DELETE FROM ui_actions WHERE owner=? AND session_key=?", (owner, session_key))

    def restart(self, scope: UiScope, block_id: str, *, revision: int) -> UiSnapshot:
        with self.transaction() as db:
            current = self.read_in_transaction(db, scope, block_id)
            if current.revision != revision or current.status == "streaming":
                raise UiConflictError("STALE_REVISION")
            if revision >= 3:
                raise UiConflictError("BUDGET_EXCEEDED")
            if current.has_saved_input:
                raise UiConflictError("UI_STATE_SAVED")
            snapshot = UiSnapshot.model_validate({
                **current.model_dump(), "revision": revision + 1, "seq": 0,
                "source": "", "status": "streaming",
                "state": {key: current.state[key] for key in ("$followup", "$operations") if key in current.state},
                "state_version": 0,
                "error_code": None, "usage": {},
            })
            self.write_in_transaction(db, scope, snapshot)
            return snapshot
