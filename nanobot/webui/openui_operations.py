"""Gateway-executed SmartLight operations confirmed from an OpenUI card.

The Agent can only *propose* (a side-effect free tool result captured by the
collector). Execution happens here, after an authenticated WebUI confirmation
for the exact chat, generation, block, revision and operation ID. The pre-dispatch
``unknown`` fence commits before the service is called, so a crash or lost
response can never cause an automatic second execution.
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Literal, Protocol

from pydantic import JsonValue

from nanobot.openui.smartlight import (
    OPERATION_ENTRIES,
    OperationEntry,
    operations_state,
    recent_receipts,
)
from nanobot.openui.snapshots import (
    MAX_STATE_BYTES,
    UiConflictError,
    UiScope,
    UiSnapshot,
    UiSnapshotStore,
)
from nanobot.smartlight.operations import OperationProposal, OperationResult

OperationAction = Literal["confirm", "cancel", "status"]
PROPOSAL_TTL_SECONDS = 30 * 60
RESULT_KEYS = ("status", "message", "receipt_code", "executed_at", "affected")
_DECIDABLE = frozenset({"complete", "failed", "cancelled"})


class OperationService(Protocol):
    @property
    def source_mode(self) -> Literal["live", "demo"]: ...

    async def execute_operation(self, proposal: OperationProposal) -> OperationResult: ...


def _refused(status: Literal["conflict"], message: str, now: float) -> dict[str, JsonValue]:
    return {"status": status, "message": message, "receipt_code": None, "executed_at": now, "affected": 0}


def _write(
    store: UiSnapshotStore, db: sqlite3.Connection, scope: UiScope, block: UiSnapshot,
    entries: dict[str, OperationEntry],
) -> UiSnapshot:
    updated = UiSnapshot.model_validate({
        **block.model_dump(), "state": operations_state(block.state, entries, limit=MAX_STATE_BYTES),
        "state_version": block.state_version + 1,
    })
    store.write_in_transaction(db, scope, updated)
    return updated


def begin_operation(
    store: UiSnapshotStore, scope: UiScope, block_id: str, *, revision: int, operation_id: str,
    operation: OperationAction, source_mode: str | None, now: float | None = None,
) -> tuple[UiSnapshot, OperationProposal | None]:
    """Apply one card decision; return the proposal to dispatch only for a newly fenced confirm."""
    now = time.time() if now is None else now
    with store.transaction() as db:
        block = store.read_in_transaction(db, scope, block_id)
        if block.revision != revision or block.status not in _DECIDABLE:
            raise UiConflictError("STALE_REVISION")
        entries = OPERATION_ENTRIES.validate_python(block.state.get("$operations", {}))
        entry = entries.get(operation_id)
        if entry is None or entry.proposal.get("operation_id") != operation_id:
            raise UiConflictError("STALE_OPERATION")
        if operation == "status" or entry.status != "prepared":
            # Replayed confirm/cancel and status reads return the stored receipt.
            return block, None
        dispatch: OperationProposal | None = None
        if operation == "cancel":
            entry = OperationEntry(proposal=entry.proposal, status="cancelled", result=None)
        else:
            if source_mode is None:
                raise UiConflictError("SMARTLIGHT_UNAVAILABLE")
            created = entry.proposal.get("created_at")
            if entry.proposal.get("source_mode") != source_mode:
                entry = OperationEntry(proposal=entry.proposal, status="conflict", result=_refused(
                    "conflict", "运行环境已切换（演示/真实系统），该方案未执行，请重新生成控制方案。", now))
            elif not isinstance(created, (int, float)) or isinstance(created, bool) or now - created > PROPOSAL_TTL_SECONDS:
                entry = OperationEntry(proposal=entry.proposal, status="conflict", result=_refused(
                    "conflict", "控制方案已超过 30 分钟，设备状态可能已变化，该方案未执行，请重新生成。", now))
            else:
                dispatch = proposal_model(entry)
                entry = OperationEntry(proposal=entry.proposal, status="unknown", result=None)
        entries[operation_id] = entry
        return _write(store, db, scope, block, entries), dispatch


def finish_operation(
    store: UiSnapshotStore, scope: UiScope, block_id: str, *, revision: int,
    operation_id: str, result: dict[str, JsonValue],
) -> UiSnapshot:
    """Record the service result over the unknown fence."""
    with store.transaction() as db:
        block = store.read_in_transaction(db, scope, block_id)
        if block.revision != revision:
            raise UiConflictError("STALE_REVISION")
        entries = OPERATION_ENTRIES.validate_python(block.state.get("$operations", {}))
        entry = entries.get(operation_id)
        status = result.get("status")
        if entry is None or entry.status != "unknown":
            raise UiConflictError("STALE_OPERATION")
        if isinstance(status, str) and status in {"applied", "failed", "conflict"}:
            final_status: Literal["applied", "failed", "conflict"] = (
                "applied" if status == "applied" else "failed" if status == "failed" else "conflict"
            )
        else:
            raise UiConflictError("STALE_OPERATION")
        entries[operation_id] = OperationEntry(proposal=entry.proposal, status=final_status, result=result)
        return _write(store, db, scope, block, entries)


def result_payload(result: OperationResult) -> dict[str, JsonValue]:
    dumped: dict[str, JsonValue] = result.model_dump(mode="json")
    receipt_code = dumped.get("receipt_code")
    if isinstance(receipt_code, str) and len(receipt_code) > 128:
        dumped["receipt_code"] = receipt_code[:128]
    return {key: dumped.get(key) for key in RESULT_KEYS}


def proposal_model(entry: OperationEntry) -> OperationProposal:
    return OperationProposal.model_validate_json(json.dumps(entry.proposal, ensure_ascii=False))


def recent_operation_receipts(store: UiSnapshotStore, scope: UiScope) -> list[dict[str, JsonValue]]:
    """Bounded receipts for the next Agent turn, without internal operation IDs."""
    with store.transaction() as db:
        rows = db.execute(
            "SELECT json_extract(snapshot, '$.state.$operations') FROM ui_snapshots WHERE owner=? AND session_key=? "
            "AND generation=? AND json_type(snapshot, '$.state.$operations')='object' ORDER BY rowid DESC LIMIT 5",
            store.key(scope),
        ).fetchall()
    return recent_receipts([json.loads(row[0]) for row in rows])
