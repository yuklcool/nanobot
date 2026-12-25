"""SmartLightService protocol and value-cached service factory."""

from __future__ import annotations

import threading
from typing import Any, Protocol, runtime_checkable

from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.smartlight.client import LiveSmartLightService
from nanobot.smartlight.errors import SmartLightConfigError
from nanobot.smartlight.models import SmartLightReadResult
from nanobot.smartlight.operations import (
    OperationKind,
    OperationProposal,
    OperationResult,
    SourceMode,
)
from nanobot.smartlight.sandbox import DemoSmartLightService


@runtime_checkable
class SmartLightService(Protocol):
    source_mode: SourceMode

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


_SERVICE_CACHE_LOCK = threading.Lock()
_SERVICE_CACHE: dict[str, SmartLightService] = {}


def _cache_key(config: SmartLightToolsConfig) -> str:
    # Value-based cache key so gateway & tools sharing equal config values share the SAME twin instance.
    return config.model_dump_json(by_alias=False)


def get_smartlight_service(config: SmartLightToolsConfig) -> SmartLightService | None:
    """Return the cached SmartLightService for ``config``, or ``None`` when disabled."""
    if not config.enabled:
        return None
    mode = config.resolved_mode()
    if mode == "live":
        err = config.live_config_error()
        if err is not None:
            raise SmartLightConfigError(err)

    key = _cache_key(config)
    with _SERVICE_CACHE_LOCK:
        service = _SERVICE_CACHE.get(key)
        if service is not None:
            return service
        service = LiveSmartLightService(config) if mode == "live" else DemoSmartLightService()
        _SERVICE_CACHE[key] = service
        return service


def clear_service_cache() -> None:
    """Clear cached SmartLightService instances (intended for tests)."""
    with _SERVICE_CACHE_LOCK:
        _SERVICE_CACHE.clear()
