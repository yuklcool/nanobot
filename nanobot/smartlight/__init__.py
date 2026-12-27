"""SmartLight domain layer: config re-export, operation contracts, Hezhou SQL/Diagnosis & Canvas engine."""

from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.smartlight.client import LiveSmartLightService, SmartWebClient
from nanobot.smartlight.diagnosis_client import HezhouDiagnosisClient
from nanobot.smartlight.errors import (
    SmartLightConfigError,
    SmartLightConflictError,
    SmartLightError,
    SmartLightNotFoundError,
    SmartLightOutcomeUnknownError,
    SmartLightUnavailableError,
)
from nanobot.smartlight.events import (
    SMARTLIGHT_CANVAS_TABS,
    SmartLightCanvasFocus,
    SmartLightCanvasTab,
    canvas_focus_from_tool_call,
)
from nanobot.smartlight.hezhou_service import HezhouSmartLightService
from nanobot.smartlight.hezhou_sql import HezhouSqlClient, sql_ilike_contains, sql_quote
from nanobot.smartlight.models import TOOL_COLUMNS, SmartLightReadResult
from nanobot.smartlight.operations import (
    OPERATION_KINDS,
    OperationKind,
    OperationProposal,
    OperationResult,
    OperationStatus,
    OperationTarget,
    SourceMode,
    build_preview_records,
    compute_revision,
)
from nanobot.smartlight.ops_ledger import SmartLightOpsLedger, StoredControlOperation
from nanobot.smartlight.sandbox import DemoSmartLightService
from nanobot.smartlight.service import (
    SmartLightService,
    clear_service_cache,
    get_smartlight_service,
)
from nanobot.smartlight.xlsx_export import (
    XLSX_MIME_TYPE,
    build_multi_sheet_xlsx_bytes,
    build_xlsx_bytes,
    encode_xlsx_export_payload,
)

__all__ = [
    "DemoSmartLightService",
    "HezhouDiagnosisClient",
    "HezhouSmartLightService",
    "HezhouSqlClient",
    "LiveSmartLightService",
    "OPERATION_KINDS",
    "OperationKind",
    "OperationProposal",
    "OperationResult",
    "OperationStatus",
    "OperationTarget",
    "SMARTLIGHT_CANVAS_TABS",
    "SmartLightCanvasFocus",
    "SmartLightCanvasTab",
    "SmartLightConfigError",
    "SmartLightConflictError",
    "SmartLightError",
    "SmartLightNotFoundError",
    "SmartLightOpsLedger",
    "SmartLightOutcomeUnknownError",
    "SmartLightReadResult",
    "SmartLightService",
    "SmartLightToolsConfig",
    "SmartLightUnavailableError",
    "SmartWebClient",
    "SourceMode",
    "StoredControlOperation",
    "TOOL_COLUMNS",
    "XLSX_MIME_TYPE",
    "build_multi_sheet_xlsx_bytes",
    "build_preview_records",
    "build_xlsx_bytes",
    "canvas_focus_from_tool_call",
    "clear_service_cache",
    "compute_revision",
    "encode_xlsx_export_payload",
    "get_smartlight_service",
    "sql_ilike_contains",
    "sql_quote",
]
