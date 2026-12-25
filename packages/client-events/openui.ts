/** Optional OpenUI capability and action metadata. No UI/runtime dependencies. */
export type OpenUIMode = "markdown" | "openui" | "auto";
export interface SmartLightCapability { enabled: boolean; source_mode: "live" | "demo"; operations: boolean }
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
function smartLightCapability(value: unknown): SmartLightCapability | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const data = value as Record<string, unknown>;
  return typeof data.enabled === "boolean" && (data.source_mode === "live" || data.source_mode === "demo")
    ? { enabled: data.enabled, source_mode: data.source_mode, operations: data.operations === true } : null;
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
