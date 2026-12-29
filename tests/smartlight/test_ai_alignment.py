"""AI results and canvas focus use the same read-only lighting services."""

import json
from datetime import datetime

import pytest

from nanobot.agent.tools.smartlight import (
    SmartLightDispatchFaultsTool,
    SmartLightGovernanceOverviewTool,
    SmartLightPolePatrolTool,
)
from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.smartlight import DemoSmartLightService, SmartLightError
from nanobot.smartlight.alarm_triage import dispatch_report
from nanobot.smartlight.events import canvas_focus_from_tool_call
from nanobot.smartlight.hezhou_sql import build_pole_patrol_sql
from nanobot.smartlight.pole_patrol import patrol_windows


async def test_read_only_canvas_queries_and_focus() -> None:
    svc = DemoSmartLightService(clock=lambda: datetime(2026, 12, 30, 6, 32))
    cfg = SmartLightToolsConfig(enabled=True, mode="demo")
    patrol = SmartLightPolePatrolTool(svc, cfg)
    dispatch = SmartLightDispatchFaultsTool(svc, cfg)
    governance = SmartLightGovernanceOverviewTool(svc, cfg)
    assert patrol.read_only and dispatch.read_only and governance.read_only
    code = (await svc.get_canvas_topology(road="解放路"))["poles"][0]["pole_code"]
    data = await svc.get_canvas_pole_patrol(pole_code=code, hours=48)
    msg = await patrol.execute(code, hours=48)
    payload = json.loads(msg)
    assert data["verdict_text"] in payload["summary"]
    assert payload["分臂巡测"][0]["采样次数"] == len(data["arms"][0]["points"])
    focus = canvas_focus_from_tool_call(patrol.name, {"pole_code": code, "hours": 48}, msg)
    assert focus and focus[0] == "topology" and focus[1]["pole_code"] == code
    assert focus[1]["category"] == "pole_patrol_48"
    msg = await dispatch.execute("urgent", limit=1)
    focus = canvas_focus_from_tool_call(dispatch.name, {"nature": "urgent"}, msg)
    assert focus and focus[0] == "alarms" and focus[1]["category"] == "urgent"
    funnel = (await svc.get_canvas_alarms())["funnel"]
    assert sum(json.loads(msg)["分级统计"].values()) == funnel["active_clusters"] + funnel["isolated_faults"]
    msg = await governance.execute()
    focus = canvas_focus_from_tool_call(governance.name, {}, msg)
    assert focus and focus[0] == "briefing" and focus[1]["category"] == "governance"
    domains = (await svc.get_canvas_governance_overview())["domains"]
    assert [d["可一键配置"] for d in json.loads(msg)["records"]] == [d["automatic"] for d in domains]


def test_dispatch_excludes_noise_and_prioritizes_safety() -> None:
    row = dict(kind="lamp", title="故障", disposed=False, recovered=False)
    data = dict(funnel=dict(active_clusters=1, isolated_faults=2, actionable_events=3), clusters=[
        dict(row, nature="communication"), dict(row, nature="hardware"), dict(row, kind="cabinet"),
        dict(row, disposed=True), dict(row, recovered=True), dict(row, kind="plan_false"),
    ])
    assert dispatch_report(data, "all", 1, 1)["records"][0]["类别"] == "紧急漏电与配电箱"
    assert dispatch_report(data, "all", 3, 1)["records"][0]["类别"] == "通信离线待维保"
    assert not dispatch_report(data, "communication", 1, 1)["还有下一页"]
    with pytest.raises(SmartLightError):
        dispatch_report(data, "all", 1, 51)
    with pytest.raises(SmartLightError):
        dispatch_report(dict(data, clusters=[]), "all", 1, 1)


def test_patrol_merges_overlaps_before_querying_separate_months() -> None:
    windows = patrol_windows(datetime(2026, 12, 29), datetime(2026, 12, 30), [
        {"occur_time": "2026-11-17 05:18:14", "last_seen_time": "2026-11-17 05:28:14"},
        {"occur_time": "2026-12-28 23:59:00"},
    ])
    sql = build_pole_patrol_sql("006", windows)
    assert len(windows) == 2 and sql.count("UNION ALL") == 1
    assert sql.count("lamp_post_id = '006'") == 2
    assert "2026-11-17 04:48:14" in sql and "2026-12-28 23:29:00" in sql
