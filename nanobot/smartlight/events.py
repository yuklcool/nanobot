"""Typed SmartLight Canvas focus events and deterministic tool-to-tab mapper."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast

from nanobot.events import AgentEvent
from nanobot.smartlight.operations import clip

SmartLightCanvasTab = Literal["briefing", "topology", "control", "alarms", "audit"]
SMARTLIGHT_CANVAS_TABS: tuple[SmartLightCanvasTab, ...] = (
    "briefing",
    "topology",
    "control",
    "alarms",
    "audit",
)

_TOOL_TO_TAB: dict[str, tuple[SmartLightCanvasTab, str]] = {
    "smartlight_overview": ("briefing", "overview"),
    "smartlight_schedule": ("briefing", "schedule"),
    "smartlight_query_poles": ("topology", "poles"),
    "smartlight_rtu_status": ("topology", "rtu"),
    "smartlight_diagnose_dark_area": ("topology", "diagnosis"),
    "smartlight_propose_operation": ("control", "operation"),
    "smartlight_alarm_summary": ("alarms", "alarm_summary"),
    "smartlight_alarm_list": ("alarms", "alarm_list"),
    "smartlight_lighting_rate": ("audit", "rate"),
    "smartlight_energy": ("audit", "energy"),
    "smartlight_daily_energy": ("audit", "daily_energy"),
    "smartlight_data_health": ("audit", "subhealth"),
}

_CAB_OR_RTU_RE = re.compile(r"^(?:0774\d{4}|\d{4}|CAB-[A-Za-z0-9_-]+|RTU-[A-Za-z0-9_-]+)$", re.IGNORECASE)


@dataclass(frozen=True)
class SmartLightCanvasFocus(AgentEvent):
    """Server-push focus synchronization event emitted when a SmartLight tool finishes."""

    chat_id: str
    tab: SmartLightCanvasTab
    focus: dict[str, Any]
    turn_id: str | None = None


def _clean_str(value: Any, *, max_len: int = 120) -> str | None:
    if not isinstance(value, str):
        return None
    s = value.strip()
    return clip(s, max_len) if s else None


def _parse_result_json(result_text: Any) -> dict[str, Any] | None:
    raw_str: str | None = None
    if isinstance(result_text, str):
        raw_str = result_text
    elif hasattr(result_text, "is_error") and getattr(result_text, "is_error", False):
        return None
    elif hasattr(result_text, "content") and isinstance(getattr(result_text, "content"), str):
        raw_str = cast(str, getattr(result_text, "content"))
    if not raw_str or len(raw_str) > 512 * 1024:
        return None
    text = raw_str.strip()
    if not text.startswith("{"):
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return cast(dict[str, Any], parsed) if isinstance(parsed, dict) else None


def canvas_focus_from_tool_call(
    tool_name: str,
    params: Mapping[str, Any] | None,
    result_text: Any,
) -> tuple[SmartLightCanvasTab, dict[str, Any]] | None:
    """Map any of the 12 ``smartlight_*`` tool calls to ``(tab, focus_dict)``.

    Returns ``None`` for non-SmartLight tools or error results so callers can
    safely invoke this unconditionally in ``after_execute_tool``.
    """
    mapped = _TOOL_TO_TAB.get(tool_name)
    if mapped is None:
        return None

    parsed = _parse_result_json(result_text)
    if parsed is None and isinstance(result_text, str) and result_text.strip().startswith("Error"):
        return None
    if hasattr(result_text, "is_error") and getattr(result_text, "is_error", False):
        return None

    tab, default_category = mapped
    args: Mapping[str, Any] = params or {}

    road = _clean_str(args.get("road") or args.get("street"))
    cabinet_code = _clean_str(args.get("rtu_code") or args.get("cabinet_code"))
    pole_code = _clean_str(args.get("pole_code"))
    if pole_code is None and isinstance(args.get("pole_codes"), list):
        raw_codes = cast(list[Any], args["pole_codes"])
        if raw_codes:
            pole_code = _clean_str(raw_codes[0])

    device = _clean_str(args.get("device"))
    if device:
        if _CAB_OR_RTU_RE.match(device) and cabinet_code is None:
            cabinet_code = device
        elif pole_code is None:
            pole_code = device

    category = (
        _clean_str(args.get("kind"))
        or _clean_str(args.get("alarm_type"))
        or _clean_str(args.get("severity"))
        or _clean_str(args.get("source"))
        or default_category
    )

    summary = ""
    if parsed is not None:
        summary = _clean_str(parsed.get("summary"), max_len=240) or ""
        raw_records = parsed.get("records")
        first_rec: dict[str, Any] = (
            cast(dict[str, Any], raw_records[0])
            if isinstance(raw_records, list) and raw_records and isinstance(raw_records[0], dict)
            else {}
        )
        if road is None:
            road = _clean_str(first_rec.get("道路"))
        if cabinet_code is None:
            cabinet_code = _clean_str(first_rec.get("RTU编号") or first_rec.get("控制箱编号"))
        if pole_code is None:
            pole_code = _clean_str(first_rec.get("灯杆编号"))
        rec_device = _clean_str(first_rec.get("设备编号"))
        if rec_device:
            if _CAB_OR_RTU_RE.match(rec_device) and cabinet_code is None:
                cabinet_code = rec_device
            elif pole_code is None:
                pole_code = rec_device

        # When smartlight_diagnose_dark_area runs with no road param, extract road from summary if present.
        if road is None and cabinet_code is None and tool_name == "smartlight_diagnose_dark_area" and summary:
            m = re.search(r"已完成「([^」]+)」", summary) or re.search(
                r"已完成([^\s「」，,。:：]+?)黑灯", summary
            )
            if m:
                candidate = m.group(1)
                if candidate not in {"目标区域", "目标路段"}:
                    road = _clean_str(candidate)

    focus: dict[str, Any] = {
        "category": category,
        "summary": summary,
    }
    if tool_name in {"smartlight_energy", "smartlight_daily_energy", "smartlight_lighting_rate"}:
        focus["chart_mode"] = "rate" if tool_name == "smartlight_lighting_rate" else "energy"
    if tool_name == "smartlight_propose_operation":
        proposal = (parsed or {}).get("operation_proposal")
        if not isinstance(proposal, dict):
            return None
        control = proposal.get("params")
        if proposal.get("kind") != "lamp.control" or not isinstance(control, dict):
            return None
        scope = control.get("scope")
        codes = control.get("pole_codes") or []
        if scope == "pole" and isinstance(codes, list) and len(codes) == 1:
            target = codes[0]
        elif scope in {"cabinet", "street"}:
            target = control.get("cabinet_code" if scope == "cabinet" else "street")
        else:
            return None
        effect = control.get("lamp_effect")
        dimming = control.get("dimming")
        if (not isinstance(target, str) or not target or effect not in {"主道灯", "辅道灯"}
                or type(dimming) is not int or not 0 <= dimming <= 100
                or control.get("switch_on_mode", "all") != "all"):
            # The simulator cannot represent arbitrary sets of lamp heads.
            return None
        main = effect == "主道灯"
        focus.update(target_type=scope, target=target, main_enabled=main, aux_enabled=not main)
        focus["main_dimming" if main else "aux_dimming"] = dimming
    if road is not None:
        focus["road"] = road
    if cabinet_code is not None:
        focus["cabinet_code"] = cabinet_code
    if pole_code is not None:
        focus["pole_code"] = pole_code
    return tab, focus
