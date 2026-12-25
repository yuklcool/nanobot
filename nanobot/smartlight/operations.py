"""Gateway-owned SmartLight operation contract (proposal -> human confirm -> result)."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints

OperationKind = Literal["lamp.control", "lamp.cancel_override", "rtu.switch", "alarm.dispose"]
OPERATION_KINDS: tuple[OperationKind, ...] = (
    "lamp.control",
    "lamp.cancel_override",
    "rtu.switch",
    "alarm.dispose",
)
SourceMode = Literal["live", "demo"]
OperationStatus = Literal["applied", "failed", "conflict"]

_Warning = Annotated[str, StringConstraints(max_length=120)]


class OperationTarget(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    label: str = Field(max_length=80)
    detail: str = Field(default="", max_length=120)


class OperationProposal(BaseModel):
    """A side-effect-free preview of one controlled business operation."""

    model_config = ConfigDict(strict=True, extra="forbid")

    operation_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    kind: OperationKind
    title: str = Field(min_length=1, max_length=80)
    summary: str = Field(max_length=300)
    params: dict[str, JsonValue]
    targets: list[OperationTarget] = Field(max_length=20)
    target_count: int = Field(ge=0)
    risk: Literal["low", "medium", "high"]
    warnings: list[_Warning] = Field(max_length=5)
    expected_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_mode: SourceMode
    created_at: float


class OperationResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    status: OperationStatus
    message: str = Field(max_length=300)
    receipt_code: str | None = None
    executed_at: float
    affected: int = Field(default=0, ge=0)


def clip(text: str, limit: int) -> str:
    """Bound user-facing text without breaking the model limits."""
    text = " ".join(text.split()) if "\n" in text else text
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def compute_revision(state_payload: Any) -> str:
    """Compute a deterministic 64-char SHA-256 hex digest of target states."""
    canonical = json.dumps(
        state_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_preview_records(proposal: OperationProposal) -> list[dict[str, Any]]:
    """Project an OperationProposal's target preview into the exact contract columns."""
    records: list[dict[str, Any]] = []
    for idx, target in enumerate(proposal.targets, start=1):
        if " -> " in target.detail:
            before, after = target.detail.split(" -> ", 1)
        else:
            before, after = target.detail, proposal.title
        records.append(
            {
                "序号": idx,
                "对象": clip(target.label, 256),
                "当前状态": clip(before.strip(), 256),
                "变更后": clip(after.strip(), 256),
            }
        )
    return records

