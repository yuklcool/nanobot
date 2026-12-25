"""Configuration contract for the SmartLight domain tools (``tools.smartlight``)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator

from nanobot.config_base import Base


class SmartLightToolsConfig(Base):
    """SmartLight AI console tools.

    ``mode="auto"`` resolves to ``live`` when ``api_base`` is set, else ``demo``.
    Live mode additionally requires ``organ_id`` or ``organrole_id`` because
    SmartWeb silently skips tenant filtering when both are blank.
    """

    enabled: bool = False
    mode: Literal["auto", "live", "demo"] = "auto"
    api_base: str = ""
    organ_id: str = ""
    organrole_id: str = ""
    headers: dict[str, str] = Field(default_factory=dict, repr=False)
    timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    allow_live_control: bool = False

    @field_validator("api_base")
    @classmethod
    def _normalize_api_base(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and not value.lower().startswith(("http://", "https://")):
            raise ValueError("tools.smartlight.apiBase must be an http(s) URL")
        return value

    @field_validator("organ_id", "organrole_id")
    @classmethod
    def _strip_ids(cls, value: str) -> str:
        return value.strip()

    def resolved_mode(self) -> Literal["live", "demo"]:
        """Return the effective data source for this configuration."""
        if self.mode == "auto":
            return "live" if self.api_base else "demo"
        return self.mode

    def live_config_error(self) -> str | None:
        """Explain why live mode cannot run, or ``None`` when it can."""
        if not self.api_base:
            return "live mode requires tools.smartlight.apiBase"
        if not (self.organ_id or self.organrole_id):
            return "live mode requires tools.smartlight.organId or organroleId (tenant scope)"
        return None
