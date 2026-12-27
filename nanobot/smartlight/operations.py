"""Gateway-owned SmartLight operation contract (proposal -> human confirm -> result)."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints

from nanobot.smartlight.errors import SmartLightConflictError, SmartLightNotFoundError

PROPOSAL_TTL_SECONDS = 30 * 60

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


def lamp_revision(lamps: list[dict[str, Any]], *, include_state: bool = True) -> str:
    return compute_revision([
        [r["post_id"], r["lamp_id"], r["effect_id"], r.get("effect_name"),
         *([r.get("is_online"), r.get("is_switch_on"), r.get("dimming_value")] if include_state else [])]
        for r in lamps
    ])


def lamp_command(
    lamps: list[dict[str, Any]], *, dimming: int = 100, cancel: bool = False,
) -> dict[str, Any]:
    # SmartWeb STREET uses road-side IDs. Send the exact confirmed pole set instead.
    if not lamps:
        raise SmartLightConflictError("未匹配到可操作灯具。")
    levels: dict[str, int] = {}
    for row in lamps:
        effect_id = str(row["effect_id"])
        level = 100 if cancel else int(row.get("_target_dimming", dimming))
        if levels.setdefault(effect_id, level) != level:
            raise SmartLightConflictError("灯臂用途与调光值冲突，请重新选择。")
    return {
        "controlMode": "LAMPPOST",
        "idList": sorted({str(row["post_id"]) for row in lamps}),
        "paramList": [
            {
                "lampPostLampEffectId": effect_id,
                "lampPostOperationMode": "OFF" if level == 0 else "ON",
                "lampPostEnergyMode": "NONE" if level in (0, 100) else "DIMMING",
                "lampPostDimmingValue": str(level),
            }
            for effect_id, level in sorted(levels.items())
        ],
        "onSpecialLamp": "0",
    }


def selected_arms(
    lamps: list[dict[str, Any]], main_enabled: bool, main_dim: int, aux_enabled: bool, aux_dim: int,
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for row in lamps:
        label = str(row.get("effect_name") or "")
        if main_enabled and "主道" in label:
            selected.append({**row, "_target_dimming": main_dim})
        elif aux_enabled and "辅道" in label:
            selected.append({**row, "_target_dimming": aux_dim})
    if not selected:
        raise SmartLightNotFoundError("目标没有所选灯臂，请重新选择。")
    return selected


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

