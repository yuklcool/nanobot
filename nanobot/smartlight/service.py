"""SmartLightService protocol and value-cached service factory."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.smartlight.client import LiveSmartLightService
from nanobot.smartlight.errors import SmartLightConfigError
from nanobot.smartlight.governance_center import GovernanceAction
from nanobot.smartlight.hezhou_service import HezhouSmartLightService
from nanobot.smartlight.models import SmartLightReadResult
from nanobot.smartlight.operations import (
    OperationKind,
    OperationProposal,
    OperationResult,
    SourceMode,
)
from nanobot.smartlight.plan_governance import PlanAction
from nanobot.smartlight.sandbox import DemoSmartLightService
from nanobot.smartlight.work_orders import NoteAction, OrderAction, WorkQuery


@runtime_checkable
class SmartLightService(Protocol):
    source_mode: SourceMode

    async def get_canvas_work_orders(self, req: WorkQuery) -> dict[str, Any]: ...
    async def act_canvas_work_order(self, req: OrderAction) -> dict[str, Any]: ...
    async def act_canvas_shift_note(self, req: NoteAction) -> dict[str, Any]: ...

    # Agent tool & two-step confirmation methods
    async def overview(self) -> SmartLightReadResult: ...
    async def alarm_summary(
        self,
        *,
        source: str | None = None,
        road: str | None = None,
        only_undisposed: bool = False,
    ) -> SmartLightReadResult: ...
    async def alarm_list(
        self,
        *,
        source: str | None = None,
        alarm_type: str | None = None,
        road: str | None = None,
        device: str | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> SmartLightReadResult: ...
    async def lighting_rate(
        self,
        *,
        road: str | None = None,
        district: str | None = None,
        days: int = 1,
    ) -> SmartLightReadResult: ...
    async def energy(
        self,
        *,
        cabinet_code: str | None = None,
        road: str | None = None,
        days: int = 7,
    ) -> SmartLightReadResult: ...
    async def daily_energy(
        self,
        *,
        cabinet_code: str | None = None,
        days: int = 7,
    ) -> SmartLightReadResult: ...
    async def query_poles(
        self,
        *,
        road: str | None = None,
        district: str | None = None,
        pole_code: str | None = None,
        cabinet_code: str | None = None,
        lamp_effect: str | None = None,
        only_abnormal: bool = False,
        limit: int = 20,
    ) -> SmartLightReadResult: ...
    async def rtu_status(
        self,
        *,
        rtu_code: str | None = None,
        cabinet_code: str | None = None,
        road: str | None = None,
        only_abnormal: bool = False,
    ) -> SmartLightReadResult: ...
    async def diagnose_dark_area(
        self,
        *,
        road: str | None = None,
        district: str | None = None,
        cabinet_code: str | None = None,
    ) -> SmartLightReadResult: ...
    async def data_health(self, *, severity: str | None = None) -> SmartLightReadResult: ...
    async def schedule(self, *, road: str | None = None) -> SmartLightReadResult: ...
    async def propose_operation(
        self,
        kind: OperationKind,
        params: dict[str, Any],
    ) -> OperationProposal: ...
    async def execute_operation(self, proposal: OperationProposal) -> OperationResult: ...

    # Split-pane canvas queries and actions
    async def get_canvas_governance_overview(self) -> dict[str, Any]: ...

    async def act_canvas_governance(self, req: GovernanceAction) -> dict[str, Any]: ...

    async def act_canvas_plans(self, req: PlanAction) -> dict[str, Any]: ...
    async def get_canvas_plans_overview(self) -> dict[str, Any]: ...
    async def get_canvas_briefing(self) -> dict[str, Any]: ...
    async def get_canvas_pole_patrol(self, *, pole_code: str, hours: int = 24) -> dict[str, Any]: ...
    async def get_canvas_pole_last_lit(self, *, pole_code: str, lookback_days: int = 30) -> dict[str, Any]: ...
    async def get_canvas_topology(
        self,
        *,
        road: str | None = None,
        cabinet_code: str | None = None,
        search: str | None = None,
    ) -> dict[str, Any]: ...
    async def get_canvas_control_sim(
        self,
        *,
        target_type: Literal["street", "pole"] = "street",
        target: str | None = None,
        main_enabled: bool = True,
        main_dimming: int = 100,
        aux_enabled: bool = True,
        aux_dimming: int = 50,
        dim_start: str = "22:30",
        dim_end: str | None = None,
    ) -> dict[str, Any]: ...
    async def act_canvas_control(
        self,
        *,
        step: Literal["prepare", "confirm", "revert"],
        target_type: Literal["street", "pole"] = "street",
        target: str = "",
        main_enabled: bool = True,
        main_dimming: int = 100,
        aux_enabled: bool = True,
        aux_dimming: int = 50,
        operation_id: str | None = None,
    ) -> dict[str, Any]: ...
    async def get_canvas_alarms(
        self,
        *,
        filter: Literal["all", "cabinet", "lamp", "recovered"] = "all",
    ) -> dict[str, Any]: ...
    async def dispose_canvas_alarms(
        self,
        *,
        event_ids: list[str] | None = None,
        recovered_only: bool = False,
    ) -> dict[str, Any]: ...
    async def get_canvas_audit(
        self,
        *,
        chart_mode: Literal["rate", "energy"] = "rate",
        health_node: str | None = None,
    ) -> dict[str, Any]: ...
    async def export_canvas_xlsx(
        self,
        *,
        kind: Literal["repair_sheet", "subhealth_sheet", "energy_audit", "shift_handover", "config_governance"] = "repair_sheet",
        node: str | None = None,
    ) -> dict[str, Any]: ...


_SERVICE_CACHE_LOCK = threading.Lock()
_SERVICE_CACHE: dict[tuple[str, str], SmartLightService] = {}
_DEFAULT_DIR_CACHE: dict[str, SmartLightService] = {}


def _cache_key(config: SmartLightToolsConfig) -> str:
    return config.model_dump_json(by_alias=False)


def get_smartlight_service(
    config: SmartLightToolsConfig,
    data_dir: Path | None = None,
) -> SmartLightService | None:
    """Return the cached SmartLightService for ``config``, or ``None`` when disabled."""
    if not config.enabled:
        return None
    try:
        mode = config.resolved_mode()
    except ValueError as exc:
        raise SmartLightConfigError("照明服务配置无效，请联系管理员。") from exc

    if mode == "hezhou":
        err = config.hezhou_config_error()
        if err is not None:
            raise SmartLightConfigError("照明服务配置不完整，请联系管理员。")
    elif mode == "live":
        err = config.live_config_error()
        if err is not None:
            raise SmartLightConfigError("照明服务配置不完整，请联系管理员。")

    cfg_key = _cache_key(config)
    dir_key = str(Path(data_dir).resolve()) if data_dir is not None else ""

    with _SERVICE_CACHE_LOCK:
        if data_dir is None and cfg_key in _DEFAULT_DIR_CACHE:
            return _DEFAULT_DIR_CACHE[cfg_key]

        service = _SERVICE_CACHE.get((cfg_key, dir_key))
        if service is not None:
            return service

        if mode == "hezhou":
            service = HezhouSmartLightService(config, data_dir=data_dir)
        elif mode == "live":
            service = LiveSmartLightService(config, data_dir=data_dir)
        else:
            service = DemoSmartLightService(data_dir=data_dir)

        _SERVICE_CACHE[(cfg_key, dir_key)] = service
        if data_dir is not None:
            _DEFAULT_DIR_CACHE[cfg_key] = service
        return service


def clear_service_cache() -> None:
    """Clear cached SmartLightService instances (intended for tests)."""
    with _SERVICE_CACHE_LOCK:
        _SERVICE_CACHE.clear()
        _DEFAULT_DIR_CACHE.clear()
