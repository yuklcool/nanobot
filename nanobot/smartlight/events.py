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
    "smartlight_work_orders": ("alarms", "work_orders"),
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
    """Map any of the ``smartlight_*`` tool calls to ``(tab, focus_dict)``.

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
    if tool_name == "smartlight_work_orders":
        if not parsed:
            return None
        if args.get("action") == "add_note":
            return "briefing", {"category": "shift_notes", "summary": summary}
        focus["category"] = "work_orders"
        order = parsed.get("order")
        if isinstance(order, dict):
            focus["target"] = _clean_str(cast(dict[str, Any], order).get("order_id"))
        else:
            focus["target"] = _clean_str(args.get("query") or pole_code or cabinet_code or road) or ""
            focus["source"] = _clean_str(args.get("status")) or "all"
    if tool_name == "smartlight_schedule" and args.get("view") in ("expiring", "gaps"):
        return "control", {"category": "plan_gaps" if args["view"] == "gaps" else "plans_overview", "summary": summary}
    if tool_name == "smartlight_schedule" and (requested_road := _clean_str(args.get("road"))):
        tab = "control"
        focus.update(target_type="street", target=requested_road)
    if tool_name == "smartlight_propose_operation":
        proposal = (parsed or {}).get("operation_proposal")
        if not isinstance(proposal, dict):
            return None
        proposal = cast(dict[str, Any], proposal)
        kind = proposal.get("kind")
        control = proposal.get("params")
        if not isinstance(control, dict) or not isinstance(kind, str):
            return None
        control = cast(dict[str, Any], control)
        focus["category"] = kind
        if kind == "alarm.dispose":
            tab = "alarms"
        elif kind == "rtu.switch":
            cabinet_code = _clean_str(control.get("rtu_code") or control.get("cabinet_code"))
            if not cabinet_code:
                return None
            focus.update(target_type="cabinet", target=cabinet_code)
        elif kind in {"lamp.control", "lamp.cancel_override"}:
            scope = control.get("scope")
            raw_poles = control.get("pole_codes")
            codes = cast(list[Any], raw_poles) if isinstance(raw_poles, list) else []
            if scope == "pole" and len(codes) == 1:
                target = codes[0]
            elif scope == "cabinet":
                target = control.get("cabinet_code") or control.get("rtu_code")
            elif scope == "street":
                target = control.get("street")
            else:
                return None
            if not isinstance(target, str) or not target.strip() or control.get("switch_on_mode", "all") != "all":
                return None
            focus.update(target_type=scope, target=target.strip())
            if kind == "lamp.control":
                effect = control.get("lamp_effect")
                dimming = control.get("dimming")
                if dimming is None:
                    dimming = {"on": 100, "off": 0}.get(str(control.get("action")))
                if effect not in (None, "", "主道灯", "辅道灯") or type(dimming) is not int or not 0 <= dimming <= 100:
                    return None
                focus.update(main_enabled=effect != "辅道灯", aux_enabled=effect != "主道灯")
                if focus["main_enabled"]:
                    focus["main_dimming"] = dimming
                if focus["aux_enabled"]:
                    focus["aux_dimming"] = dimming
        else:
            return None
    if road is not None:
        focus["road"] = road
    if cabinet_code is not None:
        focus["cabinet_code"] = cabinet_code
    if pole_code is not None:
        focus["pole_code"] = pole_code
    return tab, focus
