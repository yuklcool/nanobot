/** Optional OpenUI capability and action metadata. No UI/runtime dependencies. */
export type OpenUIMode = "markdown" | "openui" | "auto";
export const SMARTLIGHT_CANVAS_TABS = ["briefing", "topology", "control", "alarms", "audit"] as const;
export type SmartLightCanvasTab = (typeof SMARTLIGHT_CANVAS_TABS)[number];

export interface SmartLightCapability {
  enabled: boolean;
  source_mode: "live" | "demo";
  operations: boolean;
  canvas?: boolean;
  live_control?: boolean;
}

export interface SmartLightCanvasFocusTarget {
  road?: string;
  cabinet_code?: string;
  rtu_code?: string;
  pole_code?: string;
  category?: string;
  summary?: string;
  kind?: string;
  source?: string;
  alarm_type?: string;
  device?: string;
  severity?: string;
  target_type?: "street" | "cabinet" | "pole";
  chart_mode?: "rate" | "energy";
  target?: string;
  main_enabled?: boolean;
  main_dimming?: number;
  aux_enabled?: boolean;
  aux_dimming?: number;
  health_node?: string;
  event_id?: string;
  scope_mode?: "road" | "cabinet";
}

export interface SmartLightCanvasFocusEvent {
  event: "smartlight.canvas_focus";
  chat_id: string;
  tab: SmartLightCanvasTab;
  focus: SmartLightCanvasFocusTarget;
  turn_id: string | null;
}

export interface OpenUICapability {
  protocol: 1; library_hash: string; modes?: OpenUIMode[]; form_recovery?: boolean; readonly_query?: boolean; session_rename?: boolean;
  default_mode?: OpenUIMode; smartlight?: SmartLightCapability;
}
export interface OpenUIAction {
  session_generation: string;
  block_id: string;
  revision: number;
  request_id: string;
  action_id: "conversation.followup" | "record.analyze";
  data_ref?: string;
  record_id?: string;
  form_id?: string;
}
function isMode(mode: unknown): mode is OpenUIMode {
  return mode === "markdown" || mode === "openui" || mode === "auto";
}
export function isSmartLightCanvasTab(value: unknown): value is SmartLightCanvasTab {
  return typeof value === "string" && (SMARTLIGHT_CANVAS_TABS as readonly string[]).includes(value);
}

const FOCUS_STRING_KEYS = [
  "road",
  "cabinet_code",
  "rtu_code",
  "pole_code",
  "category",
  "summary",
  "kind",
  "source",
  "alarm_type",
  "device",
  "severity",
  "target",
  "health_node",
  "event_id",
] as const;

function sanitizeFocusTarget(raw: unknown): SmartLightCanvasFocusTarget {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const source = raw as Record<string, unknown>;
  const target: SmartLightCanvasFocusTarget = {};
  for (const key of FOCUS_STRING_KEYS) {
    const val = source[key];
    if (typeof val === "string" && val.trim().length > 0 && val.length <= 400) {
      target[key] = val.trim();
    }
  }
  if (source.scope_mode === "road" || source.scope_mode === "cabinet") target.scope_mode = source.scope_mode;
  if (source.chart_mode === "rate" || source.chart_mode === "energy") {
    target.chart_mode = source.chart_mode;
  }
  if (source.target_type === "street" || source.target_type === "pole" || source.target_type === "cabinet") {
    target.target_type = source.target_type;
  }
  if (typeof source.main_enabled === "boolean") target.main_enabled = source.main_enabled;
  if (typeof source.aux_enabled === "boolean") target.aux_enabled = source.aux_enabled;
  if (typeof source.main_dimming === "number" && Number.isFinite(source.main_dimming)) {
    target.main_dimming = Math.min(100, Math.max(0, Math.round(source.main_dimming)));
  }
  if (typeof source.aux_dimming === "number" && Number.isFinite(source.aux_dimming)) {
    target.aux_dimming = Math.min(100, Math.max(0, Math.round(source.aux_dimming)));
  }
  return target;
}

export function parseSmartLightCanvasFocus(frame: unknown): SmartLightCanvasFocusEvent | null {
  if (!frame || typeof frame !== "object" || Array.isArray(frame)) return null;
  const data = frame as Record<string, unknown>;
  if (data.event !== "smartlight.canvas_focus") return null;
  if (typeof data.chat_id !== "string" || data.chat_id.trim().length === 0) return null;
  if (!isSmartLightCanvasTab(data.tab)) return null;
  const turnId = typeof data.turn_id === "string" && data.turn_id.trim().length > 0
    ? data.turn_id.trim()
    : null;
  return {
    event: "smartlight.canvas_focus",
    chat_id: data.chat_id,
    tab: data.tab,
    focus: sanitizeFocusTarget(data.focus),
    turn_id: turnId,
  };
}

function smartLightCapability(value: unknown): SmartLightCapability | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const data = value as Record<string, unknown>;
  return typeof data.enabled === "boolean" && (data.source_mode === "live" || data.source_mode === "demo")
    ? {
      enabled: data.enabled,
      source_mode: data.source_mode,
      operations: data.operations === true,
      ...(typeof data.canvas === "boolean" ? { canvas: data.canvas } : {}),
      ...(typeof data.live_control === "boolean" ? { live_control: data.live_control } : {}),
    } : null;
}
export function openUICapability(value: unknown): OpenUICapability | null {
  if (!value || typeof value !== "object") return null;
  const data = value as Record<string, unknown>;
  const smartlight = smartLightCapability(data.smartlight);
  return data.protocol === 1 && typeof data.library_hash === "string" && /^[a-f0-9]{64}$/.test(data.library_hash)
    ? { protocol: 1, library_hash: data.library_hash,
      ...(data.form_recovery === true ? { form_recovery: true } : {}),
      ...(data.readonly_query === true ? { readonly_query: true } : {}),
      ...(data.session_rename === true ? { session_rename: true } : {}),
      ...(Array.isArray(data.modes) && data.modes.length <= 8 && data.modes.every((mode) => typeof mode === "string")
        ? { modes: data.modes.filter(isMode) } : {}),
      ...(isMode(data.default_mode) ? { default_mode: data.default_mode } : {}),
      ...(smartlight ? { smartlight } : {}),
    } : null;
}
