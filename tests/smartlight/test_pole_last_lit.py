from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from nanobot.config.schema import SmartLightToolsConfig
from nanobot.smartlight.errors import SmartLightUnavailableError
from nanobot.smartlight.hezhou_service import HezhouSmartLightService
from nanobot.webui.smartlight_routes import CANVAS_ACTIONS, CanvasPoleLastLitRequest


def _make_service(tmp_path: Path, now: datetime) -> HezhouSmartLightService:
    cfg = SmartLightToolsConfig(
        enabled=True,
        mode="live",
        sql_query_url="http://127.0.0.1:9/query",
        sql_login_id="test",
        sql_api_token="tok",
        diagnosis_base_url="http://127.0.0.1:9",
    )
    return HezhouSmartLightService(cfg, data_dir=tmp_path, clock=lambda: now)


def test_month_slices_are_reverse_chronological_and_single_month() -> None:
    start = datetime(2026, 10, 3, 13, 30, 0)
    end = datetime(2027, 1, 1, 13, 30, 0)
    slices = HezhouSmartLightService._month_slices(start, end)
    assert slices == [
        (datetime(2027, 1, 1, 0, 0, 0), datetime(2027, 1, 1, 13, 30, 0)),
        (datetime(2026, 12, 1, 0, 0, 0), datetime(2026, 12, 31, 23, 59, 59)),
        (datetime(2026, 11, 1, 0, 0, 0), datetime(2026, 11, 30, 23, 59, 59)),
        (datetime(2026, 10, 3, 13, 30, 0), datetime(2026, 10, 31, 23, 59, 59)),
    ]
    for s, e in slices:
        assert (s.year, s.month) == (e.year, e.month)


def test_pole_last_lit_route_validation() -> None:
    assert "smartlight.canvas.pole_last_lit" in CANVAS_ACTIONS
    req = CanvasPoleLastLitRequest.model_validate({"pole_code": "示范路034"})
    assert req.lookback_days == 30
    req90 = CanvasPoleLastLitRequest.model_validate({"pole_code": "示范路034", "lookback_days": 90})
    assert req90.lookback_days == 90


@pytest.mark.asyncio
async def test_get_canvas_pole_last_lit_classifies_lit_energized_and_missing(tmp_path: Path) -> None:
    now = datetime(2027, 1, 1, 13, 30, 0, tzinfo=timezone(timedelta(hours=8)))
    svc = _make_service(tmp_path, now)
    calls: list[str] = []

    async def fake_query(sql: str, *, max_rows: int = 1000, request_id: str | None = None) -> list[dict[str, Any]]:
        calls.append(request_id or "")
        if request_id == "pole-last-lit-meta":
            return [
                {
                    "lamp_post_id": "lp1", "lamp_post_code": "示范路034",
                    "alone_lamp_id": "a1", "alone_lamp_number": 1, "lamp_effect_name": "主道灯",
                    "legacy_elecparam_at": "2025-05-08 21:45:14", "legacy_elecparam_v": 242.8,
                    "legacy_elecparam_a": 0.41, "legacy_elecparam_pf": 0.96,
                },
                {
                    "lamp_post_id": "lp1", "lamp_post_code": "示范路034",
                    "alone_lamp_id": "a2", "alone_lamp_number": 2, "lamp_effect_name": "辅道灯",
                    "legacy_elecparam_at": "2025-05-08 21:45:14", "legacy_elecparam_v": 242.8,
                    "legacy_elecparam_a": 0.03, "legacy_elecparam_pf": 0.68,
                },
                {
                    "lamp_post_id": "lp1", "lamp_post_code": "示范路034",
                    "alone_lamp_id": "a3", "alone_lamp_number": 3, "lamp_effect_name": "景观灯",
                    "legacy_elecparam_at": None, "legacy_elecparam_v": None,
                    "legacy_elecparam_a": None, "legacy_elecparam_pf": None,
                },
            ]
        if request_id == "pole-last-lit-202701":
            return [
                {
                    "alone_lamp_id": "a1", "last_lit_at": "2027-01-01 05:30:12.123",
                    "last_energized_at": "2027-01-01 06:00:00",
                    "max_voltage_v": 236.5, "max_current_a": 0.42, "sample_count": 20, "valid_sample_count": 20,
                },
                {
                    "alone_lamp_id": "a2", "last_lit_at": None,
                    "last_energized_at": "2027-01-01 06:00:00",
                    "max_voltage_v": 238.0, "max_current_a": 0.0, "sample_count": 20, "valid_sample_count": 20,
                },
            ]
        if request_id == "pole-last-lit-202612":
            assert "'a1'" not in sql  # already found in 202701, must not re-scan!
            return [
                {
                    "alone_lamp_id": "a3", "last_lit_at": None, "last_energized_at": None,
                    "max_voltage_v": None, "max_current_a": None, "sample_count": 10, "valid_sample_count": 0,
                },
            ]
        if request_id == "pole-last-lit-detail":
            return [
                {
                    "alone_lamp_id": "a1", "cop_date": "2027-01-01 05:30:12.123",
                    "voltage_v": 234.6, "current_a": 0.39, "active_w": 87.8, "power_factor": 0.96, "dimming": 80,
                },
            ]
        raise AssertionError(f"Unexpected query {request_id}")

    svc._sql.query = fake_query  # type: ignore[method-assign]

    res = await svc.get_canvas_pole_last_lit(pole_code="示范路034", lookback_days=30)
    assert res["partial"] is False
    assert res["scanned_days"] == 30
    arms = {a["alone_lamp_id"]: a for a in res["arms"]}
    assert arms["a1"]["status"] == "lit"
    assert arms["a1"]["last_lit_at"] == "2027-01-01 05:30:12"
    assert arms["a1"]["last_lit_v"] == 234.6
    assert arms["a1"]["last_lit_a"] == 0.39
    assert arms["a1"]["last_lit_w"] == 87.8
    assert arms["a2"]["status"] == "energized_no_load"
    assert arms["a2"]["max_voltage_v"] == 238.0
    assert arms["a2"]["legacy_elecparam"]["current_a"] == 0.03
    assert arms["a3"]["status"] == "no_valid_reading"

    # Second call should hit cache with zero additional SQL queries.
    prev_calls = len(calls)
    res2 = await svc.get_canvas_pole_last_lit(pole_code="示范路034", lookback_days=30)
    assert res2 == res
    assert len(calls) == prev_calls


@pytest.mark.asyncio
async def test_get_canvas_pole_last_lit_degrades_gracefully_on_old_partition_timeout(tmp_path: Path) -> None:
    now = datetime(2027, 1, 1, 13, 30, 0, tzinfo=timezone(timedelta(hours=8)))
    svc = _make_service(tmp_path, now)

    async def fake_query(sql: str, *, max_rows: int = 1000, request_id: str | None = None) -> list[dict[str, Any]]:
        if request_id == "pole-last-lit-meta":
            return [
                {
                    "lamp_post_id": "lp1", "lamp_post_code": "示范路099",
                    "alone_lamp_id": "a1", "alone_lamp_number": 1, "lamp_effect_name": "主道灯",
                    "legacy_elecparam_at": None, "legacy_elecparam_v": None,
                    "legacy_elecparam_a": None, "legacy_elecparam_pf": None,
                },
            ]
        if request_id == "pole-last-lit-202701":
            return []
        raise SmartLightUnavailableError("timeout")

    svc._sql.query = fake_query  # type: ignore[method-assign]
    res = await svc.get_canvas_pole_last_lit(pole_code="示范路099", lookback_days=90)
    assert res["partial"] is True
    assert res["arms"][0]["status"] == "no_valid_reading"


@pytest.mark.asyncio
async def test_get_canvas_pole_last_lit_recovers_from_cold_multi_arm_partition_timeout(tmp_path: Path) -> None:
    now = datetime(2027, 1, 3, 1, 30, 0, tzinfo=timezone(timedelta(hours=8)))
    svc = _make_service(tmp_path, now)
    dec_attempts = 0

    async def fake_query(sql: str, *, max_rows: int = 1000, request_id: str | None = None) -> list[dict[str, Any]]:
        nonlocal dec_attempts
        if request_id == "pole-last-lit-meta":
            return [
                {
                    "lamp_post_id": "lp1", "lamp_post_code": "示范路131",
                    "alone_lamp_id": f"a{i}", "alone_lamp_number": i, "lamp_effect_name": eff,
                    "legacy_elecparam_at": None, "legacy_elecparam_v": None,
                    "legacy_elecparam_a": None, "legacy_elecparam_pf": None,
                }
                for i, eff in enumerate(("主道灯", "辅道灯", "人行道", "景观灯"), 1)
            ]
        if request_id == "pole-last-lit-202701":
            return []
        if request_id == "pole-last-lit-202612":
            dec_attempts += 1
            if dec_attempts == 1:
                raise SmartLightUnavailableError("cold partition statement timeout")
            if "'a1'" in sql:
                return [
                    {
                        "alone_lamp_id": "a1", "last_lit_at": "2026-12-17 04:19:46",
                        "last_energized_at": "2026-12-17 04:19:46",
                        "max_voltage_v": 224.1, "max_current_a": 2.06, "sample_count": 50, "valid_sample_count": 50,
                    },
                    {
                        "alone_lamp_id": "a2", "last_lit_at": "2026-12-17 04:19:46",
                        "last_energized_at": "2026-12-17 04:19:46",
                        "max_voltage_v": 224.1, "max_current_a": 2.07, "sample_count": 50, "valid_sample_count": 50,
                    },
                ]
            return []
        if request_id == "pole-last-lit-detail":
            return [
                {
                    "alone_lamp_id": "a1", "cop_date": "2026-12-17 04:19:46",
                    "voltage_v": 224.1, "current_a": 2.06, "active_w": 452.4, "power_factor": 0.98, "dimming": 100,
                },
                {
                    "alone_lamp_id": "a2", "cop_date": "2026-12-17 04:19:46",
                    "voltage_v": 224.1, "current_a": 2.07, "active_w": 454.6, "power_factor": 0.98, "dimming": 100,
                },
            ]
        raise AssertionError(f"Unexpected query {request_id}")

    svc._sql.query = fake_query  # type: ignore[method-assign]
    res = await svc.get_canvas_pole_last_lit(pole_code="示范路131", lookback_days=30)
    assert res["partial"] is False
    assert dec_attempts == 3  # 1 initial 4-arm cold timeout + 2 warmed 2-arm chunks
    arms = {a["alone_lamp_id"]: a for a in res["arms"]}
    assert arms["a1"]["status"] == "lit" and arms["a1"]["last_lit_at"] == "2026-12-17 04:19:46"
    assert arms["a2"]["status"] == "lit" and arms["a2"]["last_lit_w"] == 454.6
    assert arms["a3"]["status"] == "no_valid_reading"
