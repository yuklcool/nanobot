"""User-facing SmartLight errors (messages are plain Chinese business language)."""

from __future__ import annotations


class SmartLightError(Exception):
    """A domain error safe to show to operators and the agent."""

    def __init__(self, message: str, *, code: str = "SMARTLIGHT_ERROR") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class SmartLightConfigError(SmartLightError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="SMARTLIGHT_CONFIG")


class SmartLightUnavailableError(SmartLightError):
    """The live SmartWeb backend could not be reached or returned an error."""

    def __init__(self, message: str = "照明业务系统暂时无法访问，请稍后重试。") -> None:
        super().__init__(message, code="SMARTLIGHT_UNAVAILABLE")


class SmartLightOutcomeUnknownError(SmartLightError):
    """A write was (possibly) dispatched but its outcome is unknown. Never auto-retry."""

    def __init__(self, message: str = "指令可能已下发，但未收到明确结果，请查询设备状态后再决定是否重试。") -> None:
        super().__init__(message, code="SMARTLIGHT_OUTCOME_UNKNOWN")
