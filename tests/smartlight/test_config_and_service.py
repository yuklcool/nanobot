"""Unit tests for SmartLight V2 config, service cache, protocol compliance, and ToolLoader."""

from __future__ import annotations

from pathlib import Path

import pytest

from nanobot.agent.tools.context import RequestContext, ToolContext
from nanobot.agent.tools.loader import ToolLoader
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.config.schema import Config, ToolsConfig
from nanobot.smartlight import (
    TOOL_COLUMNS,
    DemoSmartLightService,
    HezhouSmartLightService,
    LiveSmartLightService,
    SmartLightConfigError,
    SmartLightService,
    clear_service_cache,
    get_smartlight_service,
)


def setup_function() -> None:
    clear_service_cache()


def teardown_function() -> None:
    clear_service_cache()


def test_config_defaults_hezhou_live_and_camel_case_aliases() -> None:
    default_cfg = SmartLightToolsConfig()
    assert default_cfg.enabled is False
    assert default_cfg.mode == "hezhou"
    assert default_cfg.resolved_mode() == "hezhou"
    assert default_cfg.sql_query_url == "http://http-sql-server:8787/v1/query"
    assert default_cfg.sql_login_id == "hezhou"
    assert default_cfg.diagnosis_base_url == "http://10.10.50.138:5100"
    assert default_cfg.organ_id == "org934271147826487296"
    assert default_cfg.allow_live_control is False
    assert default_cfg.timeout_seconds == 15.0

    parsed = Config.model_validate(
        {
            "tools": {
                "smartlight": {
                    "enabled": True,
                    "mode": "auto",
                    "sqlQueryUrl": "http://http-sql-server:8787/v1/query/",
                    "sqlLoginId": " hezhou ",
                    "sqlApiToken": "sql-secret-tok",
                    "diagnosisBaseUrl": "http://10.10.50.138:5100/",
                    "apiBase": "http://127.0.0.1:9090/smartlight/",
                    "organId": " ORG-01 ",
                    "organroleId": " ROLE-01 ",
                    "headers": {"Authorization": "Bearer secret-token"},
                    "timeoutSeconds": 20,
                    "allowLiveControl": True,
                }
            }
        }
    )
    sl = parsed.tools.smartlight
    assert sl.enabled is True
    assert sl.resolved_mode() == "hezhou"
    assert sl.sql_query_url == "http://http-sql-server:8787/v1/query"
    assert sl.sql_login_id == "hezhou"
    assert sl.diagnosis_base_url == "http://10.10.50.138:5100"
    assert sl.api_base == "http://127.0.0.1:9090/smartlight"
    assert sl.organ_id == "ORG-01"
    assert sl.organrole_id == "ROLE-01"
    assert sl.allow_live_control is True
    assert sl.timeout_seconds == 20.0
    assert "secret-token" not in repr(sl)
    assert "sql-secret-tok" not in repr(sl)


def test_auto_mode_never_silently_falls_back_to_demo() -> None:
    # auto + sql_query_url -> hezhou
    cfg_auto_hezhou = SmartLightToolsConfig(enabled=True, mode="auto")
    assert cfg_auto_hezhou.resolved_mode() == "hezhou"

    # auto + no sql_query_url + api_base -> live
    cfg_auto_live = SmartLightToolsConfig(
        enabled=True,
        mode="auto",
        sql_query_url="",
        api_base="http://127.0.0.1:9090/smartlight",
    )
    assert cfg_auto_live.resolved_mode() == "live"

    # auto + neither sql_query_url nor api_base -> error (never demo!)
    cfg_auto_empty = SmartLightToolsConfig(
        enabled=True,
        mode="auto",
        sql_query_url="",
        api_base="",
    )
    with pytest.raises(SmartLightConfigError):
        get_smartlight_service(cfg_auto_empty)


def test_config_rejects_invalid_urls_and_missing_required_fields() -> None:
    with pytest.raises(ValueError, match="http"):
        SmartLightToolsConfig(api_base="ftp://example.com/smartlight")
    with pytest.raises(ValueError, match="http"):
        SmartLightToolsConfig(sql_query_url="tcp://127.0.0.1:8787")

    cfg_hezhou_no_url = SmartLightToolsConfig(enabled=True, mode="hezhou", sql_query_url="")
    with pytest.raises(SmartLightConfigError):
        get_smartlight_service(cfg_hezhou_no_url)

    cfg_hezhou_no_login = SmartLightToolsConfig(enabled=True, mode="hezhou", sql_login_id="")
    with pytest.raises(SmartLightConfigError):
        get_smartlight_service(cfg_hezhou_no_login)

    cfg_live_no_tenant = SmartLightToolsConfig(
        enabled=True,
        mode="live",
        api_base="http://127.0.0.1:9090/smartlight",
        organ_id="",
        organrole_id="",
    )
    assert cfg_live_no_tenant.live_config_error() is not None
    with pytest.raises(SmartLightConfigError):
        get_smartlight_service(cfg_live_no_tenant)

    cfg_live_no_base = SmartLightToolsConfig(
        enabled=True,
        mode="live",
        organ_id="ORG-01",
    )
    with pytest.raises(SmartLightConfigError):
        get_smartlight_service(cfg_live_no_base)


def test_get_smartlight_service_caching_data_dir_and_protocol(tmp_path: Path) -> None:
    assert get_smartlight_service(SmartLightToolsConfig(enabled=False)) is None

    cfg_demo = SmartLightToolsConfig(enabled=True, mode="demo")
    svc_demo = get_smartlight_service(cfg_demo)
    assert isinstance(svc_demo, DemoSmartLightService)
    assert isinstance(svc_demo, SmartLightService)
    assert svc_demo.source_mode == "demo"

    cfg_hezhou = SmartLightToolsConfig(enabled=True, mode="hezhou")
    svc_hezhou_dir = get_smartlight_service(cfg_hezhou, data_dir=tmp_path)
    # 1-arg lookup reuses the gateway's disk-backed instance for the same config!
    svc_hezhou_shared = get_smartlight_service(cfg_hezhou)
    assert isinstance(svc_hezhou_dir, HezhouSmartLightService)
    assert isinstance(svc_hezhou_dir, SmartLightService)
    assert svc_hezhou_dir is svc_hezhou_shared
    assert svc_hezhou_dir.source_mode == "live"
    assert (tmp_path / "smartlight_ops.sqlite3").exists()

    cfg_live = SmartLightToolsConfig(
        enabled=True,
        mode="live",
        api_base="http://127.0.0.1:9090/smartlight",
        organrole_id="ROLE-1",
    )
    svc_live = get_smartlight_service(cfg_live)
    assert isinstance(svc_live, LiveSmartLightService)
    assert isinstance(svc_live, SmartLightService)
    assert svc_live.source_mode == "live"


async def test_tool_loader_discovery_and_runtime_context() -> None:
    loader = ToolLoader()

    reg_disabled = ToolRegistry()
    ctx_disabled = ToolContext(config=ToolsConfig(), workspace=".")
    loader.load(ctx_disabled, reg_disabled)
    assert not any(name.startswith("smartlight_") for name in reg_disabled.tool_names)

    reg_enabled = ToolRegistry()
    ctx_enabled = ToolContext(
        config=ToolsConfig(smartlight=SmartLightToolsConfig(enabled=True, mode="hezhou")),
        workspace=".",
    )
    loader.load(ctx_enabled, reg_enabled)
    sl_names = sorted(name for name in reg_enabled.tool_names if name.startswith("smartlight_"))
    canvas_queries = ["smartlight_pole_patrol", "smartlight_governance_overview", "smartlight_dispatch_faults"]
    assert sl_names == sorted([*TOOL_COLUMNS, "smartlight_work_orders", *canvas_queries])
    assert len(sl_names) == 16

    providers = []
    for name in sl_names:
        tool = reg_enabled.get(name)
        assert tool is not None
        if name == "smartlight_work_orders":
            assert tool.read_only is False and "不控灯" in tool.description
        elif name == "smartlight_propose_operation":
            assert tool.read_only is False
            assert "确认执行" in tool.description
        else:
            assert tool.read_only is True
        prov = tool.runtime_context_provider()
        if prov is not None:
            providers.append(prov)

    assert len(providers) == 1
    block = await providers[0](RequestContext(channel="websocket", chat_id="c1"))
    assert block is not None
    assert block.source == "smartlight"
    assert "小羲" in block.content
    assert "真实系统" in block.content
    assert "演示环境" not in block.content
    assert "白天" in block.content
    assert all(name in block.content for name in canvas_queries)
    assert "smartlight_propose_operation" in block.content
