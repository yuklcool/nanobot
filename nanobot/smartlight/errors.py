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


class SmartLightNotFoundError(SmartLightError):
    """Requested resource or prepared operation ID does not exist."""

    def __init__(self, message: str = "未找到对应的照明目标或预演操作记录。") -> None:
        super().__init__(message, code="SMARTLIGHT_NOT_FOUND")


class SmartLightConflictError(SmartLightError):
    """Concurrent state change or duplicate confirmation detected."""

    def __init__(self, message: str = "目标状态已发生变化或该操作已执行，请重新预览。") -> None:
        super().__init__(message, code="SMARTLIGHT_CONFLICT")


class SmartLightUnavailableError(SmartLightError):
    """The live SmartWeb or Hezhou SQL backend could not be reached or returned an error."""

    def __init__(self, message: str = "照明业务系统暂时无法访问，请稍后重试。") -> None:
        super().__init__(message, code="SMARTLIGHT_UNAVAILABLE")


class SmartLightOutcomeUnknownError(SmartLightError):
    """A write was (possibly) dispatched but its outcome is unknown. Never auto-retry."""

    def __init__(self, message: str = "指令可能已下发，但未收到明确结果，请查询设备状态后再决定是否重试。") -> None:
        super().__init__(message, code="SMARTLIGHT_OUTCOME_UNKNOWN")
