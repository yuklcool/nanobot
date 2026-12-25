"""Unit tests for SmartLight config, service cache, and ToolLoader registration."""

from __future__ import annotations

import pytest

from nanobot.agent.tools.context import RequestContext, ToolContext
from nanobot.agent.tools.loader import ToolLoader
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.config.schema import Config, ToolsConfig
from nanobot.smartlight import (
    TOOL_COLUMNS,
    SmartLightConfigError,
    clear_service_cache,
    get_smartlight_service,
)


def setup_function() -> None:
    clear_service_cache()


def teardown_function() -> None:
    clear_service_cache()


def test_config_defaults_and_camel_case_aliases() -> None:
    default_cfg = SmartLightToolsConfig()
    assert default_cfg.enabled is False
    assert default_cfg.mode == "auto"
    assert default_cfg.resolved_mode() == "demo"
    assert default_cfg.allow_live_control is False
    assert default_cfg.timeout_seconds == 15.0

    parsed = Config.model_validate(
        {
            "tools": {
                "smartlight": {
                    "enabled": True,
                    "mode": "auto",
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
    assert sl.resolved_mode() == "live"
    assert sl.api_base == "http://127.0.0.1:9090/smartlight"
    assert sl.organ_id == "ORG-01"
    assert sl.organrole_id == "ROLE-01"
    assert sl.allow_live_control is True
    assert sl.timeout_seconds == 20.0
    assert "secret-token" not in repr(sl)


def test_config_rejects_invalid_api_base() -> None:
    with pytest.raises(ValueError, match="http"):
        SmartLightToolsConfig(api_base="ftp://example.com/smartlight")


def test_live_mode_requires_tenant_scope() -> None:
    cfg_no_tenant = SmartLightToolsConfig(
        enabled=True,
        mode="live",
        api_base="http://127.0.0.1:9090/smartlight",
    )
    assert cfg_no_tenant.live_config_error() is not None
    with pytest.raises(SmartLightConfigError):
        get_smartlight_service(cfg_no_tenant)

    cfg_auto_no_tenant = SmartLightToolsConfig(
        enabled=True,
        mode="auto",
        api_base="http://127.0.0.1:9090/smartlight",
    )
    with pytest.raises(SmartLightConfigError):
        get_smartlight_service(cfg_auto_no_tenant)

    cfg_no_base = SmartLightToolsConfig(
        enabled=True,
        mode="live",
        organ_id="ORG-01",
    )
    with pytest.raises(SmartLightConfigError):
        get_smartlight_service(cfg_no_base)


def test_get_smartlight_service_disabled_and_value_cached() -> None:
    assert get_smartlight_service(SmartLightToolsConfig(enabled=False)) is None

    cfg_a = SmartLightToolsConfig(enabled=True, mode="demo")
    cfg_b = SmartLightToolsConfig(enabled=True, mode="demo")
    svc_a = get_smartlight_service(cfg_a)
    svc_b = get_smartlight_service(cfg_b)
    assert svc_a is not None
    assert svc_a is svc_b
    assert svc_a.source_mode == "demo"

    cfg_live = SmartLightToolsConfig(
        enabled=True,
        mode="live",
        api_base="http://127.0.0.1:9090/smartlight",
        organrole_id="ROLE-1",
    )
    svc_live = get_smartlight_service(cfg_live)
    assert svc_live is not None
    assert svc_live is not svc_a
    assert svc_live.source_mode == "live"


async def test_tool_loader_discovery_and_runtime_context() -> None:
    loader = ToolLoader()

    # Disabled by default -> 0 smartlight tools registered.
    reg_disabled = ToolRegistry()
    ctx_disabled = ToolContext(config=ToolsConfig(), workspace=".")
    loader.load(ctx_disabled, reg_disabled)
    assert not any(name.startswith("smartlight_") for name in reg_disabled.tool_names)

    # Enabled -> all 12 contract tools registered with proper read_only flags.
    reg_enabled = ToolRegistry()
    ctx_enabled = ToolContext(
        config=ToolsConfig(smartlight=SmartLightToolsConfig(enabled=True, mode="demo")),
        workspace=".",
    )
    loader.load(ctx_enabled, reg_enabled)
    sl_names = sorted(name for name in reg_enabled.tool_names if name.startswith("smartlight_"))
    assert sl_names == sorted(TOOL_COLUMNS.keys())
    assert len(sl_names) == 12

    providers = []
    for name in sl_names:
        tool = reg_enabled.get(name)
        assert tool is not None
        if name == "smartlight_propose_operation":
            assert tool.read_only is False
            assert "确认执行" in tool.description
        else:
            assert tool.read_only is True
        prov = tool.runtime_context_provider()
        if prov is not None:
            providers.append(prov)

    # Exactly one tool registers the SmartLight runtime context provider (no duplicate blocks).
    assert len(providers) == 1
    block = await providers[0](RequestContext(channel="websocket", chat_id="c1"))
    assert block is not None
    assert block.source == "smartlight"
    assert "小羲" in block.content
    assert "白天" in block.content
    assert "smartlight_propose_operation" in block.content
    assert "确认执行" in block.content
