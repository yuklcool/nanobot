"""Optional WebUI-owned generation and data-adapter settings."""

from typing import Literal

from pydantic import Field

from nanobot.config_base import Base
from nanobot.openui.data import TableAdapterConfig
from nanobot.openui.smartlight import SMARTLIGHT_TABLE_PRESETS, with_smartlight_presets

__all__ = ["OpenUIOptions", "SMARTLIGHT_TABLE_PRESETS", "with_smartlight_presets"]


class OpenUIOptions(Base):
    generation: Literal["preview", "model"] = "preview"
    # Advertised to clients without a stored per-chat display preference.
    default_mode: Literal["markdown", "auto", "openui"] = "markdown"
    timeout_seconds: float = Field(default=45, ge=1, le=120)
    max_output_tokens: int = Field(default=4096, ge=128, le=8192)
    concurrency: int = Field(default=2, ge=1, le=4)
    capacity: int = Field(default=16, ge=1, le=32)
    tables: dict[str, TableAdapterConfig] = Field(default_factory=dict)
