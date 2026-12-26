"""Configuration contract for the SmartLight domain tools (``tools.smartlight``)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator

from nanobot.config_base import Base


class SmartLightToolsConfig(Base):
    """SmartLight AI console tools.

    Default ``mode="hezhou"`` connects directly to live Hezhou PostgreSQL via
    ``sql_query_url`` (with ``X-Login-Id`` for RLS) plus the ``:5100`` lighting
    diagnosis engine. ``mode="auto"`` resolves to ``"hezhou"`` when
    ``sql_query_url`` is set, else ``"live"`` when ``api_base`` is set, and
    never silently falls back to fake demo data. ``DemoSmartLightService`` is
    used ONLY when ``mode="demo"`` is explicitly configured.
    """

    enabled: bool = False
    mode: Literal["hezhou", "auto", "live", "demo"] = "hezhou"
    sql_query_url: str = "http://http-sql-server:8787/v1/query"
    sql_login_id: str = "hezhou"
    sql_api_token: str = Field(default="", repr=False)
    diagnosis_base_url: str = "http://10.10.50.138:5100"
    api_base: str = ""
    organ_id: str = "org934271147826487296"
    organrole_id: str = ""
    headers: dict[str, str] = Field(default_factory=dict, repr=False)
    timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    allow_live_control: bool = False

    @field_validator("sql_query_url", "diagnosis_base_url", "api_base")
    @classmethod
    def _normalize_http_urls(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and not value.lower().startswith(("http://", "https://")):
            raise ValueError("tools.smartlight endpoint URL must be an http(s) URL")
        return value

    @field_validator("sql_login_id", "sql_api_token", "organ_id", "organrole_id")
    @classmethod
    def _strip_ids(cls, value: str) -> str:
        return value.strip()

    def resolved_mode(self) -> Literal["hezhou", "live", "demo"]:
        """Return the effective data source for this configuration (no silent demo fallback)."""
        if self.mode == "auto":
            if self.sql_query_url:
                return "hezhou"
            if self.api_base:
                return "live"
            raise ValueError(
                "tools.smartlight.mode='auto' requires sqlQueryUrl or apiBase (no silent demo fallback)"
            )
        return self.mode

    def hezhou_config_error(self) -> str | None:
        """Explain why Hezhou SQL mode cannot run, or ``None`` when it can."""
        if not self.sql_query_url:
            return "hezhou mode requires tools.smartlight.sqlQueryUrl"
        if not self.sql_login_id:
            return "hezhou mode requires tools.smartlight.sqlLoginId (X-Login-Id for PostgreSQL RLS)"
        return None

    def live_config_error(self) -> str | None:
        """Explain why SmartWeb live mode cannot run, or ``None`` when it can."""
        if not self.api_base:
            return "live mode requires tools.smartlight.apiBase"
        if not (self.organ_id or self.organrole_id):
            return "live mode requires tools.smartlight.organId or organroleId (tenant scope)"
        return None
