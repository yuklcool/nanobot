"""Snapshot isolation, cache lifetime and historical patrol boundaries."""
from __future__ import annotations

import asyncio
import base64
import gzip
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from nanobot.smartlight.hezhou_sql import (
    ReplayWindow,
    build_directory_sql,
    build_q2_1_cabinets_sql,
    build_q2_2_poles_sql,
    build_wiring_sql,
)
from nanobot.smartlight.ops_ledger import SmartLightOpsLedger
from nanobot.smartlight.snapshot_cache import SnapshotCache
from nanobot.webui.smartlight_routes import CanvasBriefingRequest, CanvasTopologyRequest


@pytest.mark.asyncio
async def test_singleflight_cancel_force_and_immutable_results() -> None:
    cache = SnapshotCache(lambda: (0, 0))
    calls = 0
    gate = asyncio.Event()

    async def load() -> dict[str, list[int]]:
        nonlocal calls
        calls += 1
        number = calls
        if number == 1:
            await gate.wait()
        return {"rows": [number]}

    async def read(force: bool = False) -> Any:
        return await cache.read("topology", {"road": "建设路"}, load, force=force)

    first = asyncio.create_task(read())
    other = asyncio.create_task(read())
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert calls == 1
    refreshed = await asyncio.gather(read(True), read(True))
    assert calls == 2
    refreshed[0]["rows"].append(3)
    gate.set()
    assert await other == {"rows": [2]}
    assert refreshed[1] == await read() == {"rows": [2]}
    assert await cache.read("topology", {"road": "建设路", "window_mode": "last_night"}, load) == {"rows": [3]}
    cache.invalidate("governance_overview")
    assert await read() == {"rows": [2]}
    cache.invalidate("topology")
    assert await read() == {"rows": [4]}


@pytest.mark.asyncio
async def test_revision_retries_inflight_and_detects_other_connections(tmp_path: Path) -> None:
    ledger = SmartLightOpsLedger(tmp_path)
    other = SmartLightOpsLedger(tmp_path)
    cache = SnapshotCache(ledger.revision)
    calls = 0

    async def load() -> list[str]:
        nonlocal calls
        calls += 1
        before = sorted(ledger.alarm_calibrations())
        if calls == 1:
            ledger.set_alarm_calibrations(["timing"], restore=False)
        return before

    try:
        assert await cache.read("alarms", {}, load) == ["timing"]
        assert calls == 2
        assert await cache.read("alarms", {}, load) == ["timing"]
        assert calls == 2
        other.set_alarm_calibrations(["timing"], restore=True)
        assert await cache.read("alarms", {}, load) == []
        ledger.save_pole_coordinates([("建设路001", 111.5, 24.4, "map_picked", "地图选点")], [])
        assert await cache.read("alarms", {}, load) == []
        assert calls == 4
    finally:
        other.close()
        ledger.close()


@pytest.mark.asyncio
async def test_browser_compression_keeps_all_rows_and_shares_plain_snapshot() -> None:
    cache = SnapshotCache(lambda: (0, 0))
    data = {"clusters": [{"title": f"灯杆异常 {idx}"} for idx in range(6000)]}
    calls = 0

    async def load() -> dict[str, list[dict[str, str]]]:
        nonlocal calls
        calls += 1
        return data

    encoded = await cache.read("alarms", {}, load, accept_gzip=True)
    assert json.loads(gzip.decompress(base64.b64decode(encoded["gzip_base64"]))) == data
    assert await cache.read("alarms", {}, load) == data
    assert calls == 1


@pytest.mark.asyncio
async def test_failure_expiry_and_lru() -> None:
    cache = SnapshotCache(lambda: (0, 0), capacity=1)
    assert cache.ttl == 60
    calls = 0

    async def load() -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("暂时不可用")
        return calls

    with pytest.raises(RuntimeError, match="暂时不可用"):
        await cache.read("briefing", {}, load)
    assert await cache.read("briefing", {}, load) == await cache.read("briefing", {}, load) == 2
    assert await cache.read("audit", {}, load) == 3
    cache.ttl = 0
    assert await cache.read("briefing", {}, load) == 4
    assert await cache.read("briefing", {}, load) == 5


@pytest.mark.parametrize(("stamp", "label"), [
    ("2026-12-30T04:30+08:00", "2026-12-29 20:00~22:30"),
    ("2027-01-01T00:00Z", "2026-12-31 20:00~22:30"),
    ("2026-12-30T17:50+08:00", "2026-12-29 20:00~22:30"),
    ("2026-12-30T18:30+08:00", "2026-12-30 17:55~18:30"),
    ("2026-12-30T21:00+08:00", "2026-12-30 19:00~21:00"),
    ("2026-12-30T22:30+08:00", "2026-12-30 20:30~22:30"),
    ("2026-12-30T23:58+08:00", "2026-12-30 20:00~22:30"),
])
def test_replay_window(stamp: str, label: str) -> None:
    assert ReplayWindow.at(datetime.fromisoformat(stamp), sunset_minutes=17 * 60 + 55).label == label


def test_historical_queries_use_literal_scope_and_same_rtu_sample() -> None:
    window = ReplayWindow.at(datetime.fromisoformat("2026-12-30T08:00+08:00"))
    assert window.bounds == "BETWEEN TIMESTAMP '2026-12-29 20:00:00' AND TIMESTAMP '2026-12-29 22:30:00'"
    for sql in (build_directory_sql([], replay=window), build_q2_1_cabinets_sql(replay=window)):
        assert "sl.r_his_coplog_phase" in sql
        assert "sl.l_his_coplog" in sql
        assert sql.count(window.bounds) >= 2
    wiring = build_wiring_sql(["07740041"], replay=window)
    assert "picked USING (rtu_id,cop_date)" in wiring
    assert "sl.r_his_coplog h" in wiring
    assert "NULLIF(h.leak_current,-1)" in wiring
    poles = build_q2_2_poles_sql(road="银杏巷", replay=window)
    assert "h.cop_date " + window.bounds in poles
    assert "h.is_online AS sample_online" in poles
    assert "sample.*, live.is_online" in poles
    assert "COALESCE(lc.is_online, 0) = 1) AS live_online_arms" in poles
    assert "NULLIF(h.dimming_value,-1)" in poles
    assert "JOIN target_poles tp ON tp.lamp_post_id = head.lamp_post_id" in poles
    ranked = build_q2_2_poles_sql(replay=window, ranked_catalog=True)
    assert ranked.count("FROM sl.l_his_coplog h") == 1
    assert "ORDER BY live_fault_poles DESC" in ranked
    assert "window_samples" not in build_q2_2_poles_sql(road="银杏巷")


def test_mode_and_force_validation() -> None:
    assert CanvasTopologyRequest().window_mode == "realtime"
    assert CanvasTopologyRequest.model_validate({"window_mode": "last_night", "force_refresh": True}).force_refresh
    with pytest.raises(ValidationError):
        CanvasTopologyRequest.model_validate({"window_mode": "yesterday"})
    with pytest.raises(ValidationError):
        CanvasBriefingRequest.model_validate({"force_refresh": "false"})
    with pytest.raises(ValidationError):
        CanvasBriefingRequest.model_validate({"window_mode": "last_night"})
