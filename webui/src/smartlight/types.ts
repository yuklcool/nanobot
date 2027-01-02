import {
  isSmartLightCanvasTab,
  type SmartLightCanvasFocusTarget as WireSmartLightCanvasFocusTarget,
  type SmartLightCanvasTab,
} from "../../../packages/client-events/openui";

export type { SmartLightCanvasTab };

export type CanvasTopologyScopeMode = "road" | "cabinet";
export type CanvasControlTargetType = "street" | "cabinet" | "pole";

export interface SmartLightCanvasFocusTarget
  extends Omit<WireSmartLightCanvasFocusTarget, "target_type"> {
  dim_start?: string;
  dim_end?: string;
  event_id?: string;
  target_type?: CanvasControlTargetType;
  scope_mode?: CanvasTopologyScopeMode;
  chart_mode?: "rate" | "energy";
}

export interface CanvasClock {
  date: string;
  sunrise: string;
  sunset: string;
  is_daytime_cut: boolean;
}

export interface CanvasScale {
  roads: number | null;
  registered_roads?: number;
  cabinets: number | null;
  rtus_total: number;
  rtus_online: number;
  rtus_offline: number;
  rtus_disabled: number;
  poles: number;
  lamps: number;
  relays?: number;
  rated_kw: number | null;
  active_plans: number | null;
  expiring_plans?: number;
  expiring_today?: number;
  expired_plans?: number;
  native_expiring?: number;
  renewed?: number;
  configured?: number;
}

export interface CanvasKpis {
  open_rate_pct: number | null;
  online_rate_pct: number | null;
  report_date: string;
  online_report_date?: string;
  raw_alarms: number;
  root_cause_clusters: number;
  isolated_faults: number;
  actionable_events?: number;
  noise_reduction_pct: number | null;
  saving_potential_kwh_month: number | null;
}

export interface CanvasInsight {
  id: string;
  level: "critical" | "saving" | "subhealth";
  badge: string;
  title: string;
  detail: string;
  target_tab: SmartLightCanvasTab;
  focus: SmartLightCanvasFocusTarget;
  ask_prompt: string;
}

export interface CanvasBriefingResponse {
  alarm_snapshot_id?: string;
  source_mode: "live" | "demo";
  live_control: boolean;
  clock: CanvasClock;
  scale: CanvasScale;
  kpis: CanvasKpis;
  insights: CanvasInsight[];
  health_summary?: HealthSummary;
}

export interface CanvasStreetOption {
  street_id: string;
  street_name: string;
  pole_count: number;
  lamp_count: number;
  open_rate_pct: number;
  report_open_rate_pct?: number;
  report_online_rate_pct?: number;
  report_date?: string;
  non_calc_lamps?: number;
  live_fault_poles?: number;
  live_unlit_poles?: number;
  live_lit_alarm_poles?: number;
  live_lit_poles?: number;
  unmonitored_poles?: number;
}

export interface CanvasCabinetStreetBreakdown {
  road: string;
  poles: number;
  fault_poles: number;
  unlit: number;
  lit_alarm: number;
  lit: number;
  unmonitored: number;
}

export interface WiringCircuit {
  peak_a?: number;
  mode?: "mute_empty" | "tune_rating";
  original_a?: number;
  dimmed_a?: number;
  lamp_count?: number;
  pole_lamps?: Record<string, number>;
  basis?: string;
  circuit_no: string;
  name: string;
  phase: string;
  relay_no: string;
  rated_a?: number;
  current_a?: number;
  alarm: boolean;
  alarm_labels?: string[];
  pole_count: number;
  pole_codes: string[];
}

export interface WiringRelay {
  relay_no: string;
  name: string;
  state: string;
  enabled: boolean;
  protected_24h: boolean;
  alarm: boolean;
  alarm_labels?: string[];
  current_a?: number;
  leak_ma?: number;
  circuits: WiringCircuit[];
}

export interface CabinetWiring {
  time_based_rating?: boolean;
  outgoing_a?: number;
  rating_periods?: { label: string; matched: boolean; ratings: Record<string, number> }[];
  phases: { name: string; voltage_v?: number; current_a?: number; power_factor?: number }[];
  imbalance_pct?: number;
  status: string;
  relays: WiringRelay[];
}

export interface CanvasCabinetNode {
  wiring?: CabinetWiring;
  total_current_a?: number;
  outgoing_a?: number;
  cabinet_id: string;
  cabinet_code: string;
  rtu_id: string;
  rtu_code: string;
  name: string;
  road: string;
  registered_road?: string;
  is_cross_street?: boolean;
  lng: number;
  lat: number;
  status: "online" | "downstream_warn" | "offline" | "disabled" | "alarm";
  u_a?: number;
  u_b?: number;
  u_c?: number;
  i_a?: number;
  i_b?: number;
  i_c?: number;
  alarm_count: number;
  cop_date: string;
  downstream_poles?: number;
  downstream_faults?: number;
  total_poles?: number;
  total_fault_poles?: number;
  unlit_poles?: number;
  lit_alarm_poles?: number;
  unmonitored_poles?: number;
  road_poles?: number;
  road_fault_poles?: number;
  street_breakdown?: CanvasCabinetStreetBreakdown[];
}

export interface PatrolPoint {
  cop_date: string;
  switch_on: boolean | null;
  dimming: number | null;
  voltage_v: number | null;
  current_a: number | null;
  active_w: number | null;
  power_factor?: number | null;
  event_kind: "normal" | "switch" | "alarm";
  event_tag: string;
}

export interface PatrolAlarm {
  alarm_id: string; event_id: string | null; archivable: boolean; alone_lamp_id: string | null;
  name: string; effect: string; historical: boolean; non_current?: boolean; first_at: string; last_at: string;
  report_first_at?: string | null;
  report_pending_days?: number | null;
  live_state?: "active" | "non_current" | "report_only" | null;
  source_mode?: "both" | "live_only" | "report_only" | null;
  live_event_id?: string | null;
  cleared_at?: string; pending_days: number | null;
  trigger_snapshot: string; refresh_snapshot: string; clear_snapshot?: string;
  trigger_rule?: string | null; threshold_a?: number | null;
  nearest_point_ts: string | null; tag: string; reason: string;
  trigger_points: PatrolPoint[];
}

export interface LegacyElecparam {
  at: string;
  voltage_v?: number;
  current_a?: number;
  power_factor?: number;
}

export interface CanvasPoleLastLitArm {
  alone_lamp_id: string;
  effect: string;
  status: "lit" | "energized_no_load" | "no_valid_reading";
  last_lit_at: string;
  last_lit_v: number | null;
  last_lit_a: number | null;
  last_lit_w: number | null;
  last_lit_pf: number | null;
  last_lit_dimming: number | null;
  last_energized_at: string;
  max_voltage_v: number | null;
  max_current_a: number | null;
  sample_count: number;
  valid_sample_count: number;
  legacy_elecparam: {
    at: string;
    voltage_v: number | null;
    current_a: number | null;
    power_factor: number | null;
  } | null;
}

export interface CanvasPoleLastLitResponse {
  pole_code: string;
  lookback_days: number;
  scanned_days: number;
  partial: boolean;
  arms: CanvasPoleLastLitArm[];
}

export interface CanvasPoleArm {
  historical_at?: string;
  missed_poll_at?: string;
  missed_polls?: number;
  first_missed_at?: string;
  voltage_v?: number;
  current_a?: number;
  power_factor?: number;
  power_deviation_pct?: number;
  restored?: boolean;
  scheduled_off?: boolean;
  dimming_measured?: boolean;
  has_power_reading?: boolean;
  energized?: boolean;
  alarm_names?: string;
  non_current_alarms?: string;
  last_energized_at?: string;
  last_lit_at?: string;
  legacy_elecparam?: LegacyElecparam;
  effect: string;
  rated_w: number;
  reference_w?: number;
  alone_lamp_id?: string;
  power_config?: LampPower;
  active_w: number;
  switch_on: boolean;
  dimming: number;
}

export type CanvasPoleStatus =
  | "lit"
  | "lit_alarm"
  | "unlit"
  | "unmonitored"
  | "daytime_off"
  | "alarm";

export type LocalCoordSource = "interpolated" | "map_picked";
export interface CoordItem {
  pole_code: string;
  road: string;
  cabinet_code: string;
  cabinet_lng?: number | null;
  cabinet_lat?: number | null;
  current_source?: LocalCoordSource | null;
  lng?: number | null;
  lat?: number | null;
  basis: string;
  suggested_lng?: number | null;
  suggested_lat?: number | null;
}

type CoordCounts = { original: number; remaining: number; filled: number; suggested: number; manual: number };
export interface CoordPreview {
  summary: CoordCounts;
  roads: (CoordCounts & { road: string })[];
  items: CoordItem[];
  changed?: number;
}

export type CoordAction =
  | { action: "set_point"; pole_code: string; lng: number; lat: number }
  | ({ action: "apply_suggested" | "restore" } & (
    { scope: "all" } | { scope: "road"; road: string } | { scope: "pole"; pole_code: string }
  ));

export function withCoordinates(data: CanvasTopologyResponse, preview: CoordPreview): CanvasTopologyResponse {
  const lookup = new Map(preview.items.map(item => [item.pole_code, item]));
  return { ...data, poles: data.poles.map(p => {
    const item = lookup.get(p.pole_code);
    if (!item || p.coord_source === "catalog") return p;
    return { ...p, lng: item.lng ?? 0, lat: item.lat ?? 0, coord_source: item.current_source ?? undefined,
      cabinet_lng: item.cabinet_lng ?? undefined, cabinet_lat: item.cabinet_lat ?? undefined, coord_basis: item.basis,
      suggested_coord: !item.current_source && item.suggested_lng && item.suggested_lat
        ? { lng: item.suggested_lng, lat: item.suggested_lat } : undefined };
  }) };
}

export interface CanvasPoleNode {
  patrol_interruption?: {
    last_valid_at: string;
    first_missed_at?: string;
    last_missed_at?: string;
    missed_polls: number;
  };
  coord_source?: "catalog" | LocalCoordSource;
  coord_basis?: string;
  suggested_coord?: { lng: number; lat: number };
  cabinet_lng?: number;
  cabinet_lat?: number;
  pole_id: string;
  pole_code: string;
  road: string;
  cabinet_code: string;
  lng: number;
  lat: number;
  status: CanvasPoleStatus;
  is_lit?: boolean;
  sub_status?: string;
  last_night_status?: string;
  has_coplog?: boolean;
  last_report_at?: string;
  historical_reading?: boolean;
  recent_controllers?: number;
  alarm_count?: number;
  alarm_names?: string[];
  non_current_alarm_names?: string[];
  voltage: number;
  current_a: number;
  power_w: number;
  arms: CanvasPoleArm[];
}

export interface CanvasCausalNode {
  layer: string;
  title: string;
  subtitle: string;
  status: "ok" | "fault" | "warn";
}

export interface CanvasCausalChain {
  verdict_level: "cabinet_root_cause" | "isolated_lamp" | "healthy" | "daytime_cut" | string;
  verdict_title: string;
  verdict_detail: string;
  cross_street_note?: string;
  scope?: "cabinet" | "road";
  focus_cabinet_code?: string;
  nodes: CanvasCausalNode[];
}

export interface CanvasTopologyResponse {
  window_mode?: "realtime" | "last_night";
  replay_window_label?: string;
  scope_mode?: CanvasTopologyScopeMode;
  streets: CanvasStreetOption[];
  selected: {
    road: string;
    origin_road?: string;
    cabinet_code: string;
    pole_code?: string;
    search: string;
    scope_mode?: CanvasTopologyScopeMode;
  };
  cabinets: CanvasCabinetNode[];
  poles: CanvasPoleNode[];
  causal_chain: CanvasCausalChain;
}

export interface CanvasControlTargetOption {
  target_type: CanvasControlTargetType;
  value: string;
  label: string;
  poles: number;
  lamps: number;
  road?: string;
}

export interface CanvasControlSelectedTarget {
  online_lamps?: number;
  cabinet_state?: string;
  target_type: CanvasControlTargetType;
  target: string;
  label?: string;
  road?: string;
  poles: number;
  main_lamps: number;
  main_kw: number | null;
  aux_lamps: number;
  aux_kw: number | null;
  other_lamps: number;
  other_kw: number;
}

export interface CanvasControlRelay {
  current_a?: number;
  target_lamps?: number;
  cabinet_code?: string;
  cabinet_name?: string;
  last_patrol_time?: string;
  rtu_code: string;
  relay_no: number;
  name: string;
  state: string;
  protected_24h: boolean;
}

export interface CanvasExistingPlan {
  plan_name: string;
  steps_summary: string;
}

export interface CanvasCurvePoint {
  time: string;
  main_pct: number;
  aux_pct: number;
}

export interface CanvasControlSimulation {
  sunrise: string;
  sunset: string;
  is_daytime_cut: boolean;
  nightly_saved_kwh: number | null;
  monthly_saved_kwh: number | null;
  monthly_saved_cny: number | null;
  incremental_saving_kwh_month?: number;
  full_baseline_saving_kwh_month?: number;
  curve: CanvasCurvePoint[];
}

export interface CanvasControlReceipt {
  operation_id: string;
  target_type: CanvasControlTargetType;
  target: string;
  title: string;
  summary: string;
  status: string;
  rehearsal: boolean;
  receipt_code: string;
  updated_at: string;
  can_revert: boolean;
}

export interface CanvasControlSimResponse {
  recent_operations?: CanvasControlReceipt[];
  targets: CanvasControlTargetOption[];
  cabinets: CanvasControlTargetOption[];
  selected_target: CanvasControlSelectedTarget;
  relays: CanvasControlRelay[];
  existing_plans: CanvasExistingPlan[];
  simulation: CanvasControlSimulation;
  live_control: boolean;
}

export interface CanvasControlProposal {
  operation_id: string;
  kind: string;
  title: string;
  summary: string;
  target_count: number;
  risk: "low" | "medium" | "high";
  warnings: string[];
  targets: Array<{ label: string; detail: string }>;
  source_mode: "live" | "demo";
}

export interface CanvasControlResult {
  status: "applied" | "failed" | "conflict";
  message: string;
  receipt_code: string | null;
  executed_at: number;
  affected: number;
}

export type CanvasControlActResponse =
  | { stage: "prepared"; proposal: CanvasControlProposal }
  | { stage: "applied"; proposal?: CanvasControlProposal; result: CanvasControlResult; rehearsal: boolean }
  | { stage: "reverted"; message: string; receipt_code?: string | null }
  | { stage: "conflict" | "failed"; message: string; result?: CanvasControlResult };

export type CanvasAlarmFilter = "all" | "cabinet" | "lamp" | "recovered" | "disposed" | "plan_false" | "urgent" | "communication" | "hardware";
type SingleNoiseRule = "lit_stale" | "early_shutoff" | "sunrise_daylit" | "orphan_ledger";
export type AlarmRuleKey = "under05" | "rating" | "timing" | "overcurrent_mismatch" | "empty_circuit" | "contactor_timing" | SingleNoiseRule;
export type NoiseGroupKey = "dimming" | "ledger" | "switch_window" | SingleNoiseRule;
export type DimmingCalibrationConfig = { band_key?: string } & (
  | { mode: "global"; threshold_a: number }
  | { mode: "pct" | "dim_floor" }
);
export type NoiseRuleCalibrationConfig = {
  event_ids?: string[]; box_codes?: string[];
  buffer_min?: 10 | 15 | 25; delay_min?: 10 | 15 | 20 | 25;
};
export type AlarmCalibration = {
  rule_config?: NoiseRuleCalibrationConfig;
  dimming_config?: DimmingCalibrationConfig;
  action: "calibrate" | "restore";
  rule_key: AlarmRuleKey | NoiseGroupKey | "all" | "chronic_offline_ledger";
  noise_only?: boolean;
};
export interface DimmingBand {
  band_key: string; label: string; family: string;
  threshold_a: number | null; reserve_pct: number | null;
  hit_count: number; share_pct: number; is_primary: boolean;
  wattage_buckets: { label: string; watts: number | null; count: number; is_range?: boolean }[];
}

export interface DimmingAnalysis {
  cycle_context?: {
    phase: "daytime" | "evening_full" | "midnight_dimming";
    sunrise: string;
    sunset: string;
    dimming_start: string;
    evening_cleared_arms: number;
    active_plans?: number;
    expired_plans?: number;
    notice: string;
  };
  applied_1a?: {
    mode: DimmingCalibrationConfig["mode"] | "all"; band_key: string | null; band_label: string | null;
    threshold_a: number | null; reserve_pct: number | null; summary: string;
    resolved_count: number; remaining_count: number;
  } | null;
  applied_1b?: { applied: boolean; resolved_count: number; remaining_count: number };
  single_lamp_count: number;
  cabinet_rating_count: number;
  unrated_boxes: number | null;
  unrated_disabled: number | null;
  unrated_active_boxes: number | null;
  bands: DimmingBand[];
  primary_band_key: string | null;
  band_simulations?: Record<string, Pick<DimmingAnalysis, "threshold_simulation" | "pct_mode" | "dim_floor_mode">>;
  primary_top2_wattages: string[];
  primary_top2_share_pct: number | null;
  wattage_filters: { key: string; label: string; count: number }[];
  threshold_simulation: {
    direct_low_count: number; default_candidate_a: number; basis_note: string;
    candidates: {
      threshold_a: number; estimated_cleared: number; estimated_remain: number;
      direct_cleared: number; direct_remain: number;
      safety_level: "current" | "conservative" | "recommended" | "caution" | "risk";
      safety_label: string; safety_note: string;
    }[];
  } | null;
  pct_mode: {
    configured: boolean; reserve_pct: number | null; estimated_cleared: number; estimated_remain: number;
    examples: { watts: number; count: number; pct_limit_a: number; dim50_a: number; safe_at_dim50: boolean }[];
  };
  dim_floor_mode: {
    covered_count: number; clearable_count: number;
    items: { watts: number; count: number; min_dimming_pct: number; current_a: number; above_threshold: boolean }[];
  };
  cabinet_items: {
    event_id: string; title: string; rtu_code: string; road: string; original_setting: string;
    recommendation: string; evidence: string; periodic: boolean;
  }[];
}

interface NoiseBox {
  rtu_code: string; cabinet_name: string; road: string; event_ids: string[];
  resolved_count: number; alarm_count: number; applied: boolean;
}
export type NoiseCardAnalysis = { total_count: number; done_count: number } & (
  | { kind: "ledger"; sub_2a_count: number; sub_2b_count: number; sub_2c_count: number;
      wiring_count: number; done_2a: number; done_2b: number; done_2c: number }
  | { kind: "switch_window"; presets: (10 | 15 | 25)[]; selected_buffer_min: 10 | 15 | 25;
      boxes: (NoiseBox & { min_diff_min: number | null; max_diff_min: number | null;
        window_label: string; evidence_summary: string; recommendation: string })[] }
  | { kind: "lit_stale"; alarm_types: { name: string; count: number }[] }
  | { kind: "early_shutoff"; boxes: (NoiseBox & { shutoff_time: string; plan_ref: string; early_min: number;
      lamp_count: number; action_note: string;
      batches?: { shutoff_time: string; plan_ref: string; early_min: number; count: number }[];
      poles: { event_id: string; pole_code: string; title: string; evidence: string }[] })[] }
  | { kind: "sunrise_daylit"; grey_zone_min: number | null; daylit_delay_min: number | null;
      daylit_delay_enabled: boolean | null; presets: (10 | 15 | 20 | 25)[];
      applied_delay_min: 10 | 15 | 20 | 25 | null; default_delay_min: 10 | 15 | 20 | 25;
      preset_counts: { delay_min: number; can_count: number; over_count: number }[] }
  | { kind: "orphan_ledger"; sub_7a_count: number; sub_7b_count: number; done_7a: number; done_7b: number }
);
export interface NoiseGroup {
  card_analysis?: NoiseCardAnalysis;
  dimming_analysis?: DimmingAnalysis;
  group_key: NoiseGroupKey;
  rule_keys: AlarmRuleKey[];
  can_count: number;
  pending_count: number;
  applied_count: number;
  active_count: number;
  periodic_count: number;
  applied: boolean;
  keep_count: number;
  keep_items: Array<Pick<CanvasAlarmCluster, "event_id" | "title" | "device_code" | "rtu_code" | "road" | "evidence" | "evidence_detail">
    & { pole_code: string; reason: string }>;
}
export interface AlarmRule {
  rule_key: AlarmRuleKey;
  active: number;
  periodic: number;
  circuit_resolved?: number;
  calibrated: boolean;
  threshold_note?: string;
}

export interface CanvasAlarmCategoryCounts {
  all_active: number;
  cabinet: number;
  lamp: number;
  recovered: number;
  disposed: number;
}

export interface RawAlarmBreakdown {
  lamp_total: number;
  cabinet_total: number;
  lamp_types: { name: string; count: number }[];
  cabinet_types: { name: string; count: number }[];
}

export interface CanvasAlarmFunnel {
  raw_breakdown?: RawAlarmBreakdown;
  non_dispatch?: number;
  plan_total?: number;
  plan_calibrated?: number;
  unrated_boxes?: number;
  unrated_disabled?: number;
  grey_zone_min?: number;
  daylit_delay_min?: number;
  daylit_delay_enabled?: boolean;
  raw_total: number;
  daytime_or_transient_filtered: number;
  disabled_excluded?: number;
  recent_offline?: number;
  archived_active?: number;
  chronic_comm_offline: number;
  maintenance_enabled?: boolean;
  maintenance_eligible?: number;
  maintenance_count?: number;
  self_recovered: number;
  clustered_lamp_alarms: number;
  active_clusters: number;
  isolated_faults: number;
  actionable_events?: number;
  category_counts?: CanvasAlarmCategoryCounts;
}

export interface CanvasAlarmCluster {
  original_setting?: string; alarm_name?: string;
  ledger_sub?: string; ledger_kind?: string; action_label?: string;
  diff_min?: number; window_label?: string;
  alarm_first_at?: string; alarm_last_at?: string; lit_sample_at?: string; lit_v?: number; lit_w?: number; alarm_type?: string;
  shutoff_time?: string; plan_ref?: string; early_min?: number;
  after_off_min?: number; alarm_time?: string; off_ref?: string;
  orphan_sub?: string; controller_code?: string; orphan_action_label?: string;
  resolved?: boolean;
  lamp_type_name?: string | null;
  rated_w?: number | null;
  measured_a?: number | null;
  measured_w?: number | null;
  measured_v?: number | null;
  dimming_pct?: number | null;
  band_key?: string | null;
  threshold_a?: number | null;
  has_pole?: boolean;
  lng?: number;
  lat?: number;
  event_id: string;
  kind: "cabinet" | "lamp" | "recovered" | "plan_false";
  nature?: "urgent" | "communication" | "hardware";
  rule_key?: AlarmRuleKey;
  recommendation?: string;
  periodic?: boolean;
  circuit_resolved?: boolean;
  severity: "critical" | "high" | "medium" | "recovered";
  title: string;
  road: string;
  focus_road?: string;
  device_code: string;
  rtu_code?: string;
  raw_count: number;
  evidence: string;
  evidence_detail?: { timeline?: string; telemetry?: string; verdict?: string; advice?: string };
  sample_poles: string[];
  related_poles?: string[];
  recovered: boolean;
  disposed: boolean;
  disposed_at: string | null;
}

export interface CanvasAlarmsResponse {
  snapshot_id?: string;
  plan_rules?: AlarmRule[];
  noise_groups?: NoiseGroup[];
  offline_ledger?: Array<{ movable?: boolean; moved?: boolean; id: string; pole: string; road: string; cabinet: string; effect: string; name: string; since: string; hours?: number }>;
  funnel: CanvasAlarmFunnel;
  clusters: CanvasAlarmCluster[];
}

export interface CanvasAlarmsDisposeResponse {
  rehearsal: boolean;
  disposed_count: number;
  raw_archived: number;
  alarms: CanvasAlarmsResponse;
}

export interface CanvasRateRankRow {
  report_date?: string;
  road: string;
  poles: number;
  lamp_count?: number;
  open_rate_pct?: number;
  online_rate_pct?: number;
  unlit_count?: number;
  live_fault_poles?: number;
  status: "critical" | "warn" | "ok";
}

export interface CanvasEnergyAnomalyRow {
  target_date?: string;
  rtu_code: string;
  name: string;
  road: string;
  prev_avg_kwh: number;
  latest_kwh: number;
  delta_pct: number;
  flag: "drop" | "spike" | "missing_upload" | "normal";
  status_code?: string;
  status_label?: string;
  comparable?: boolean;
  prior_days?: number;
  nonzero_prior_days?: number;
  has_target_reading?: boolean;
}

export interface HealthSummary {
  score?: number;
  grade: string;
  checked: number;
  total: number;
  rule: string;
  dimensions: Array<{ category: string; title: string; score?: number; checked: number; total: number }>;
}

export const governanceDomains = ["alarms", "coords", "circuits", "bindings", "plans", "power"] as const;
export type GovernanceDomain = typeof governanceDomains[number];
type GovernanceCounts = { original: number; automatic: number; applied: number; manual: number; saved: number };
export interface LampPower {
  alone_lamp_id: string;
  pole_code: string;
  effect: string;
  applied: boolean;
  catalog_w: number;
  calibrated_w: number;
  basis: string;
}
export interface PowerActions {
  items?: LampPower[];
  apply: (arm: LampPower) => Promise<boolean>;
}
export interface GovernanceOverview {
  power?: LampPower[];
  pending_noise: number;
  domains: Array<GovernanceCounts & { domain: GovernanceDomain; title: string; note: string }>;
  totals: GovernanceCounts;
  comparisons: Array<{ title: string; before: number | null; after: number | null }>;
  recent: Array<{ time: string; title: string; label: string }>;
}

export interface CanvasHealthCard {
  governance_domain?: GovernanceDomain;
  category?: string;
  available?: boolean;
  advice?: string;
  deduction?: number;
  node: string;
  title: string;
  count: number;
  severity: "critical" | "high" | "medium" | "low" | string;
  summary: string;
}

export interface CanvasHealthDetail {
  node: string;
  title: string;
  total_count: number;
  columns: string[];
  rows: Array<Record<string, unknown>>;
}

export interface TrendDay {
  day: string;
  open_pct?: number;
  online_pct?: number;
  missing?: number;
  invalid?: number;
  kwh?: number;
}

export interface CurrentHour {
  hour: string;
  a?: number;
  b?: number;
  c?: number;
  total?: number;
  outgoing?: number;
  feedback_mismatch?: boolean;
  leak_ma?: number;
  over_limit: boolean;
}

export interface CanvasTrends {
  cabinet_state?: string;
  name: string;
  rtu_code: string;
  days: TrendDay[];
  week_change: Omit<TrendDay, "day">;
  baseline_kwh?: number;
  baseline_days: number;
  hours: CurrentHour[];
  notes: string[];
  unavailable: string;
}

function trendValues(value: unknown) {
  const row = asRecord(value);
  return { open_pct: asOptNum(row.open_pct), online_pct: asOptNum(row.online_pct),
    kwh: asOptNum(row.kwh), missing: asOptNum(row.missing), invalid: asOptNum(row.invalid) };
}

export function normalizeTrends(value: unknown): CanvasTrends {
  const raw = asRecord(value);
  return {
    name: asStr(raw.name), rtu_code: asStr(raw.rtu_code), cabinet_state: asStr(raw.cabinet_state),
    days: asArray(raw.days).map((v) => ({ day: asStr(asRecord(v).day), ...trendValues(v) })),
    week_change: trendValues(raw.week_change),
    baseline_kwh: asOptNum(raw.baseline_kwh), baseline_days: asNum(raw.baseline_days, 0),
    hours: asArray(raw.hours).map((v) => {
      const h = asRecord(v);
      return { hour: asStr(h.hour), a: asOptNum(h.a), b: asOptNum(h.b), c: asOptNum(h.c),
        outgoing: asOptNum(h.outgoing), feedback_mismatch: asBool(h.feedback_mismatch),
        total: asOptNum(h.total), leak_ma: asOptNum(h.leak_ma), over_limit: asBool(h.over_limit) };
    }),
    notes: asArray(raw.notes).map((v) => asStr(v)).filter(Boolean),
    unavailable: asStr(raw.unavailable),
  };
}

export interface CanvasAuditResponse {
  plan_checks?: ReturnType<typeof planChecks>;
  rate_ranking: CanvasRateRankRow[];
  energy_anomalies: CanvasEnergyAnomalyRow[];
  health_summary?: HealthSummary;
  health_cards: CanvasHealthCard[];
  health_detail: CanvasHealthDetail | null;
}

export type CanvasExportKind = "repair_sheet" | "subhealth_sheet" | "energy_audit" | "shift_handover" | "config_governance" | "noise_fix_sheet";

export interface CanvasExportXlsxResponse {
  filename: string;
  mime_type: string;
  base64: string;
  row_count: number;
}

function asRecord(val: unknown): Record<string, unknown> {
  return val && typeof val === "object" && !Array.isArray(val) ? (val as Record<string, unknown>) : {};
}

function asStr(val: unknown, fallback = ""): string {
  if (typeof val === "string") return val;
  if (typeof val === "number" && Number.isFinite(val)) return String(val);
  return fallback;
}

function asNum(val: unknown, fallback = 0): number {
  if (typeof val === "number" && Number.isFinite(val)) return val;
  if (typeof val === "string" && val.trim().length > 0) {
    const parsed = Number(val);
    if (Number.isFinite(parsed)) return parsed;
  }
  return fallback;
}

function asOptNum(val: unknown): number | undefined {
  if (val === undefined || val === null || val === "") return undefined;
  if (typeof val === "number" && Number.isFinite(val)) return val;
  if (typeof val === "string" && val.trim().length > 0) {
    const parsed = Number(val);
    if (Number.isFinite(parsed)) return parsed;
  }
  return undefined;
}

function asBool(val: unknown, fallback = false): boolean {
  if (typeof val === "boolean") return val;
  if (val === 1 || val === "1" || val === "true") return true;
  if (val === 0 || val === "0" || val === "false") return false;
  return fallback;
}

function asArray(val: unknown): unknown[] {
  return Array.isArray(val) ? val : [];
}

function parseControlTargetType(val: unknown, fallback: CanvasControlTargetType = "street"): CanvasControlTargetType {
  if (val === "pole" || val === "cabinet" || val === "street") return val;
  return fallback;
}

function normalizeHealthSummary(value: unknown): HealthSummary | undefined {
  const report = asRecord(value);
  const dimensions = asArray(report.dimensions).map((d) => {
    const row = asRecord(d);
    return { category: asStr(row.category), title: asStr(row.title), score: asOptNum(row.score),
      checked: asNum(row.checked), total: asNum(row.total) };
  });
  return dimensions.length ? {
    dimensions, score: asOptNum(report.score), grade: asStr(report.grade), rule: asStr(report.rule),
    checked: asNum(report.checked), total: asNum(report.total),
  } : undefined;
}

export function normalizeBriefing(raw: unknown): CanvasBriefingResponse {
  const data = asRecord(raw);
  const clock = asRecord(data.clock);
  const scale = asRecord(data.scale);
  const kpis = asRecord(data.kpis);
  const insights = asArray(data.insights).map((item, idx): CanvasInsight => {
    const rec = asRecord(item);
    const level = rec.level === "critical" || rec.level === "saving" || rec.level === "subhealth"
      ? rec.level
      : "subhealth";
    const targetTab = isSmartLightCanvasTab(rec.target_tab) ? rec.target_tab : "topology";
    const focusRec = asRecord(rec.focus);
    const focus: SmartLightCanvasFocusTarget = {};
    if (typeof focusRec.road === "string" && focusRec.road) focus.road = focusRec.road;
    if (focusRec.category === "expired_plans") focus.category = focusRec.category;
    if (typeof focusRec.cabinet_code === "string" && focusRec.cabinet_code) focus.cabinet_code = focusRec.cabinet_code;
    if (typeof focusRec.rtu_code === "string" && focusRec.rtu_code) focus.rtu_code = focusRec.rtu_code;
    if (typeof focusRec.pole_code === "string" && focusRec.pole_code) focus.pole_code = focusRec.pole_code;
    if (typeof focusRec.target === "string" && focusRec.target) focus.target = focusRec.target;
    if (focusRec.target_type === "street" || focusRec.target_type === "cabinet" || focusRec.target_type === "pole") {
      focus.target_type = focusRec.target_type;
    }
    if (focusRec.scope_mode === "road" || focusRec.scope_mode === "cabinet") {
      focus.scope_mode = focusRec.scope_mode;
    }
    if (focusRec.chart_mode === "rate" || focusRec.chart_mode === "energy") {
      focus.chart_mode = focusRec.chart_mode;
    }
    if (typeof focusRec.main_enabled === "boolean") focus.main_enabled = focusRec.main_enabled;
    if (typeof focusRec.aux_enabled === "boolean") focus.aux_enabled = focusRec.aux_enabled;
    if (typeof focusRec.main_dimming === "number") focus.main_dimming = focusRec.main_dimming;
    if (typeof focusRec.aux_dimming === "number") focus.aux_dimming = focusRec.aux_dimming;
    if (typeof focusRec.health_node === "string" && focusRec.health_node) focus.health_node = focusRec.health_node;
    return {
      id: asStr(rec.id, `insight-${idx}`),
      level,
      badge: asStr(rec.badge, level === "critical" ? "紧急根因" : level === "saving" ? "AI节能" : "亚健康"),
      title: asStr(rec.title),
      detail: asStr(rec.detail),
      target_tab: targetTab,
      focus,
      ask_prompt: asStr(rec.ask_prompt),
    };
  });

  const rootCauseClusters = asNum(kpis.root_cause_clusters, 0);
  const isolatedFaults = asNum(kpis.isolated_faults, 0);
  const actionableEvents = asOptNum(kpis.actionable_events);
  const registeredRoads = asOptNum(scale.registered_roads);
  const relays = asOptNum(scale.relays);

  return {
    alarm_snapshot_id: asStr(data.alarm_snapshot_id) || undefined,
    source_mode: data.source_mode === "demo" ? "demo" : "live",
    live_control: asBool(data.live_control, false),
    health_summary: normalizeHealthSummary(data.health_summary),
    clock: {
      date: asStr(clock.date, ""),
      sunrise: asStr(clock.sunrise, "07:15"),
      sunset: asStr(clock.sunset, "17:53"),
      is_daytime_cut: asBool(clock.is_daytime_cut, false),
    },
    scale: {
      roads: asOptNum(scale.roads) ?? null,
      ...(registeredRoads !== undefined ? { registered_roads: registeredRoads } : {}),
      cabinets: asOptNum(scale.cabinets) ?? null,
      rtus_total: asNum(scale.rtus_total, asNum(scale.cabinets, 0)),
      rtus_online: asNum(scale.rtus_online, 0),
      rtus_offline: asNum(scale.rtus_offline, 0),
      rtus_disabled: asNum(scale.rtus_disabled, 0),
      poles: asNum(scale.poles, 0),
      lamps: asNum(scale.lamps, 0),
      ...(relays !== undefined ? { relays } : {}),
      rated_kw: asOptNum(scale.rated_kw) ?? null,
      active_plans: asOptNum(scale.active_plans) ?? null,
      expiring_plans: asOptNum(scale.expiring_plans),
      expiring_today: asOptNum(scale.expiring_today),
      expired_plans: asOptNum(scale.expired_plans),
      native_expiring: asOptNum(scale.native_expiring), renewed: asNum(scale.renewed), configured: asNum(scale.configured),
    },
    kpis: {
      open_rate_pct: asOptNum(kpis.open_rate_pct) ?? null,
      online_rate_pct: asOptNum(kpis.online_rate_pct) ?? null,
      report_date: asStr(kpis.report_date, ""),
      online_report_date: asStr(kpis.online_report_date),
      raw_alarms: asNum(kpis.raw_alarms, 0),
      root_cause_clusters: rootCauseClusters,
      isolated_faults: isolatedFaults,
      ...(actionableEvents !== undefined ? { actionable_events: actionableEvents } : {}),
      noise_reduction_pct: asOptNum(kpis.noise_reduction_pct) ?? null,
      saving_potential_kwh_month: asOptNum(kpis.saving_potential_kwh_month) ?? null,
    },
    insights,
  };
}

function alarmLabels(raw: unknown): string[] {
  return [...new Set(asArray(raw).map((v) => typeof v === "string" ? v.trim() : "").filter(Boolean))];
}

function normalizeWiring(raw: unknown): CabinetWiring | undefined {
  const data = asRecord(raw);
  if (!Array.isArray(data.phases)) return undefined;
  return {
    status: asStr(data.status, "数据不足"),
    time_based_rating: asBool(data.time_based_rating),
    outgoing_a: asOptNum(data.outgoing_a),
    rating_periods: asArray(data.rating_periods).map((item) => {
      const period = asRecord(item);
      const ratings: Record<string, number> = {};
      for (const [circuit, value] of Object.entries(asRecord(period.ratings))) {
        const amps = asOptNum(value);
        if (/^\d+$/.test(circuit) && amps !== undefined) ratings[circuit] = amps;
      }
      return { label: asStr(period.label), matched: asBool(period.matched), ratings };
    }),
    imbalance_pct: asOptNum(data.imbalance_pct),
    phases: asArray(data.phases).map((item) => {
      const p = asRecord(item);
      return { name: asStr(p.name), voltage_v: asOptNum(p.voltage_v),
        current_a: asOptNum(p.current_a), power_factor: asOptNum(p.power_factor) };
    }),
    relays: asArray(data.relays).map((item) => {
      const r = asRecord(item);
      return {
        relay_no: asStr(r.relay_no), name: asStr(r.name), state: asStr(r.state, "未知"),
        enabled: asBool(r.enabled, true), protected_24h: asBool(r.protected_24h),
        alarm: asBool(r.alarm), alarm_labels: alarmLabels(r.alarm_labels).filter((label) => label.startsWith("支路")),
        current_a: asOptNum(r.current_a), leak_ma: asOptNum(r.leak_ma),
        circuits: asArray(r.circuits).map((entry) => {
          const c = asRecord(entry);
          const codes = [...new Set(asArray(c.pole_codes).map((v) => asStr(v)).filter(Boolean))];
          const poleLamps: Record<string, number> = {};
          for (const [poleCode, lamps] of Object.entries(asRecord(c.pole_lamps))) {
            const count = asOptNum(lamps);
            if (poleCode && count !== undefined && count > 0) poleLamps[poleCode] = count;
          }
          return {
            circuit_no: asStr(c.circuit_no), relay_no: asStr(r.relay_no), name: asStr(c.name), phase: asStr(c.phase),
            current_a: asOptNum(c.current_a), rated_a: asOptNum(c.rated_a), alarm: asBool(c.alarm),
            mode: c.mode === "mute_empty" || c.mode === "tune_rating" ? c.mode : undefined,
            peak_a: asOptNum(c.peak_a), original_a: asOptNum(c.original_a), dimmed_a: asOptNum(c.dimmed_a), lamp_count: asOptNum(c.lamp_count),
            ...(Object.keys(poleLamps).length > 0 ? { pole_lamps: poleLamps } : {}),
            basis: asStr(c.basis),
            alarm_labels: alarmLabels(c.alarm_labels),
            pole_codes: codes, pole_count: codes.length,
          };
        }),
      };
    }),
  };
}

export function normalizeTopology(raw: unknown): CanvasTopologyResponse {
  const data = asRecord(raw);
  const selected = asRecord(data.selected);
  const chain = asRecord(data.causal_chain);

  const streets = asArray(data.streets).map((item, idx): CanvasStreetOption => {
    const rec = asRecord(item);
    const reportOpenRate = asOptNum(rec.report_open_rate_pct);
    const openRate = asNum(rec.open_rate_pct, reportOpenRate ?? 0);
    const liveFaultPoles = asOptNum(rec.live_fault_poles);
    const liveUnlitPoles = asOptNum(rec.live_unlit_poles);
    const liveLitAlarmPoles = asOptNum(rec.live_lit_alarm_poles);
    const liveLitPoles = asOptNum(rec.live_lit_poles);
    const unmonitoredPoles = asOptNum(rec.unmonitored_poles);
    const nonCalcLamps = asOptNum(rec.non_calc_lamps);
    const reportDate = asStr(rec.report_date);
    return {
      street_id: asStr(rec.street_id, `st-${idx}`),
      street_name: asStr(rec.street_name),
      pole_count: asNum(rec.pole_count, 0),
      lamp_count: asNum(rec.lamp_count, 0),
      open_rate_pct: openRate,
      report_online_rate_pct: asOptNum(rec.report_online_rate_pct),
      ...(reportOpenRate !== undefined ? { report_open_rate_pct: reportOpenRate } : {}),
      ...(reportDate ? { report_date: reportDate } : {}),
      ...(nonCalcLamps !== undefined ? { non_calc_lamps: nonCalcLamps } : {}),
      ...(liveFaultPoles !== undefined ? { live_fault_poles: liveFaultPoles } : {}),
      ...(liveUnlitPoles !== undefined ? { live_unlit_poles: liveUnlitPoles } : {}),
      ...(liveLitAlarmPoles !== undefined ? { live_lit_alarm_poles: liveLitAlarmPoles } : {}),
      ...(liveLitPoles !== undefined ? { live_lit_poles: liveLitPoles } : {}),
      ...(unmonitoredPoles !== undefined ? { unmonitored_poles: unmonitoredPoles } : {}),
    };
  });

  const cabinets = asArray(data.cabinets).map((item, idx): CanvasCabinetNode => {
    const rec = asRecord(item);
    const rawStatus = asStr(rec.status, "online");
    const alarmCount = asNum(rec.alarm_count, 0);
    const downstreamPoles = asOptNum(rec.downstream_poles) ?? asOptNum(rec.total_poles);
    const downstreamFaults = asOptNum(rec.downstream_faults) ?? asOptNum(rec.total_fault_poles);
    const totalPoles = asOptNum(rec.total_poles) ?? downstreamPoles;
    const totalFaultPoles = asOptNum(rec.total_fault_poles) ?? downstreamFaults;
    const unlitPoles = asOptNum(rec.unlit_poles);
    const litAlarmPoles = asOptNum(rec.lit_alarm_poles);
    const unmonitoredPoles = asOptNum(rec.unmonitored_poles) ?? asOptNum(rec.total_unmonitored_poles);
    const roadPoles = asOptNum(rec.road_poles);
    const roadFaultPoles = asOptNum(rec.road_fault_poles);

    const breakdownRaw = asArray(rec.street_breakdown);
    const streetBreakdown: CanvasCabinetStreetBreakdown[] = breakdownRaw.map((b) => {
      const br = asRecord(b);
      const bUnlit = asNum(br.unlit, 0);
      const bLitAlarm = asNum(br.lit_alarm, 0);
      return {
        road: asStr(br.road),
        poles: asNum(br.poles, 0),
        fault_poles: asNum(br.fault_poles, bUnlit + bLitAlarm),
        unlit: bUnlit,
        lit_alarm: bLitAlarm,
        lit: asNum(br.lit, 0),
        unmonitored: asNum(br.unmonitored, 0),
      };
    });

    const road = asStr(rec.road);
    const registeredRoad = asStr(rec.registered_road, road);
    const isCrossStreet =
      typeof rec.is_cross_street === "boolean"
        ? rec.is_cross_street
        : streetBreakdown.length > 1
          || (streetBreakdown.length === 1
            && Boolean(registeredRoad)
            && Boolean(streetBreakdown[0]?.road)
            && streetBreakdown[0]!.road !== registeredRoad);

    const status: CanvasCabinetNode["status"] =
      rawStatus === "offline"
      || rawStatus === "disabled"
      || rawStatus === "alarm"
      || rawStatus === "downstream_warn"
        ? rawStatus
        : alarmCount === 0 && (downstreamFaults ?? 0) > 0
          ? "downstream_warn"
          : "online";

    const outgoingA = asOptNum(rec.outgoing_a);

    return {
      cabinet_id: asStr(rec.cabinet_id, `cab-${idx}`),
      wiring: normalizeWiring(rec.wiring),
      total_current_a: asOptNum(rec.total_current_a),
      ...(outgoingA !== undefined ? { outgoing_a: outgoingA } : {}),
      cabinet_code: asStr(rec.cabinet_code, asStr(rec.rtu_code)),
      rtu_id: asStr(rec.rtu_id),
      rtu_code: asStr(rec.rtu_code, asStr(rec.cabinet_code)),
      name: asStr(rec.name, asStr(rec.cabinet_code)),
      road,
      ...(registeredRoad ? { registered_road: registeredRoad } : {}),
      ...(isCrossStreet ? { is_cross_street: true } : {}),
      lng: asNum(rec.lng, 0),
      lat: asNum(rec.lat, 0),
      status,
      u_a: asOptNum(rec.u_a),
      u_b: asOptNum(rec.u_b),
      u_c: asOptNum(rec.u_c),
      i_a: asOptNum(rec.i_a),
      i_b: asOptNum(rec.i_b),
      i_c: asOptNum(rec.i_c),
      alarm_count: alarmCount,
      cop_date: asStr(rec.cop_date),
      ...(downstreamPoles !== undefined ? { downstream_poles: downstreamPoles } : {}),
      ...(downstreamFaults !== undefined ? { downstream_faults: downstreamFaults } : {}),
      ...(totalPoles !== undefined ? { total_poles: totalPoles } : {}),
      ...(totalFaultPoles !== undefined ? { total_fault_poles: totalFaultPoles } : {}),
      ...(unlitPoles !== undefined ? { unlit_poles: unlitPoles } : {}),
      ...(litAlarmPoles !== undefined ? { lit_alarm_poles: litAlarmPoles } : {}),
      ...(unmonitoredPoles !== undefined ? { unmonitored_poles: unmonitoredPoles } : {}),
      ...(roadPoles !== undefined ? { road_poles: roadPoles } : {}),
      ...(roadFaultPoles !== undefined ? { road_fault_poles: roadFaultPoles } : {}),
      ...(streetBreakdown.length > 0 ? { street_breakdown: streetBreakdown } : {}),
    };
  });

  const poles = asArray(data.poles).map((item, idx): CanvasPoleNode => {
    const rec = asRecord(item);
    const rawStatus = asStr(rec.status, "lit");
    const isLitOpt = typeof rec.is_lit === "boolean" ? rec.is_lit : undefined;
    let status: CanvasPoleStatus = "lit";
    let subStatus = asStr(rec.sub_status);

    if (rawStatus === "lit_alarm") {
      status = "lit_alarm";
    } else if (rawStatus === "unmonitored" || rawStatus === "patrol_pending") {
      status = "unmonitored";
      if (rawStatus === "patrol_pending" && !subStatus) {
        subStatus = "patrol_pending";
      }
    } else if (rawStatus === "unlit") {
      status = "unlit";
    } else if (rawStatus === "daytime_off") {
      status = "daytime_off";
    } else if (rawStatus === "alarm") {
      status = isLitOpt === true ? "lit_alarm" : "alarm";
    }

    const arms = asArray(rec.arms).map((arm): CanvasPoleArm => {
      const a = asRecord(arm);
      const nonCurrentAlarms = asStr(a.non_current_alarms);
      return {
        effect: asStr(a.effect, "未分类"),
        voltage_v: asOptNum(a.voltage_v),
        current_a: asOptNum(a.current_a),
        power_factor: asOptNum(a.power_factor),
        power_deviation_pct: asOptNum(a.power_deviation_pct),
        energized: typeof a.energized === "boolean" ? a.energized : undefined,
        restored: a.restored === true,
        scheduled_off: a.scheduled_off === true,
        dimming_measured: a.dimming_measured !== false && typeof a.dimming === "number",
        has_power_reading: asBool(a.has_power_reading, asOptNum(a.active_w) !== undefined),
        alarm_names: asStr(a.alarm_names),
        ...(nonCurrentAlarms ? { non_current_alarms: nonCurrentAlarms } : {}),
        historical_at: asStr(a.historical_at) || undefined,
        last_energized_at: asStr(a.last_energized_at),
        last_lit_at: asStr(a.last_lit_at) || undefined,
        missed_poll_at: asStr(a.missed_poll_at) || undefined,
        missed_polls: asOptNum(a.missed_polls),
        first_missed_at: asStr(a.first_missed_at) || undefined,
        legacy_elecparam: asStr(asRecord(a.legacy_elecparam).at)
          ? {
              at: asStr(asRecord(a.legacy_elecparam).at),
              voltage_v: asOptNum(asRecord(a.legacy_elecparam).voltage_v),
              current_a: asOptNum(asRecord(a.legacy_elecparam).current_a),
              power_factor: asOptNum(asRecord(a.legacy_elecparam).power_factor),
            }
          : undefined,
        rated_w: asNum(a.rated_w, 0),
        reference_w: asOptNum(a.reference_w),
        alone_lamp_id: asStr(a.alone_lamp_id),
        power_config: asRecord(a.power_config).calibrated_w ? a.power_config as LampPower : undefined,
        active_w: asNum(a.active_w, 0),
        switch_on: asBool(a.switch_on, false),
        dimming: asNum(a.dimming, 100),
      };
    });

    const alarmNames =
      typeof rec.alarm_names === "string"
        ? rec.alarm_names
            .split(/[、,;，；]+/)
            .map((n) => n.trim())
            .filter(Boolean)
        : asArray(rec.alarm_names).map((n) => asStr(n).trim()).filter(Boolean);
    const nonCurrentAlarmNames =
      typeof rec.non_current_alarm_names === "string"
        ? rec.non_current_alarm_names
            .split(/[、,;，；]+/)
            .map((n) => n.trim())
            .filter(Boolean)
        : asArray(rec.non_current_alarm_names).map((n) => asStr(n).trim()).filter(Boolean);
    const alarmCount = asOptNum(rec.alarm_count);
    const lastNightStatus = asStr(rec.last_night_status);
    const suggestion = asRecord(rec.suggested_coord);
    const interruption = asRecord(rec.patrol_interruption);

    return {
      pole_id: asStr(rec.pole_id, `pole-${idx}`),
      patrol_interruption: asStr(interruption.last_valid_at) ? {
        last_valid_at: asStr(interruption.last_valid_at),
        first_missed_at: asStr(interruption.first_missed_at) || undefined,
        last_missed_at: asStr(interruption.last_missed_at) || undefined,
        missed_polls: asNum(interruption.missed_polls),
      } : undefined,
      coord_source: rec.coord_source === "interpolated" || rec.coord_source === "map_picked"
        || rec.coord_source === "catalog" ? rec.coord_source : undefined,
      coord_basis: asStr(rec.coord_basis),
      cabinet_lng: asOptNum(rec.cabinet_lng), cabinet_lat: asOptNum(rec.cabinet_lat),
      suggested_coord: suggestion.lng && suggestion.lat
        ? { lng: asNum(suggestion.lng), lat: asNum(suggestion.lat) } : undefined,
      pole_code: asStr(rec.pole_code, `杆-${idx + 1}`),
      road: asStr(rec.road),
      cabinet_code: asStr(rec.cabinet_code),
      lng: asNum(rec.lng, 0),
      lat: asNum(rec.lat, 0),
      status,
      ...(isLitOpt !== undefined ? { is_lit: isLitOpt } : {}),
      ...(subStatus ? { sub_status: subStatus } : {}),
      ...(lastNightStatus ? { last_night_status: lastNightStatus } : {}),
      ...(typeof rec.has_coplog === "boolean" ? { has_coplog: rec.has_coplog } : {}),
      last_report_at: asStr(rec.last_report_at),
      historical_reading: rec.historical_reading === true,
      recent_controllers: asOptNum(rec.recent_controllers),
      ...(alarmCount !== undefined ? { alarm_count: alarmCount } : {}),
      ...(alarmNames.length > 0 ? { alarm_names: alarmNames } : {}),
      ...(nonCurrentAlarmNames.length > 0 ? { non_current_alarm_names: nonCurrentAlarmNames } : {}),
      voltage: asNum(rec.voltage, 0),
      current_a: asNum(rec.current_a, 0),
      power_w: asNum(rec.power_w, 0),
      arms,
    };
  });

  const nodes = asArray(chain.nodes).map((item): CanvasCausalNode => {
    const rec = asRecord(item);
    const rawStatus = asStr(rec.status, "ok");
    return {
      layer: asStr(rec.layer),
      title: asStr(rec.title),
      subtitle: asStr(rec.subtitle),
      status: rawStatus === "fault" || rawStatus === "warn" ? rawStatus : "ok",
    };
  });

  const rawScopeMode = data.scope_mode ?? selected.scope_mode;
  const scopeMode: CanvasTopologyScopeMode | undefined =
    rawScopeMode === "cabinet" || rawScopeMode === "road" ? rawScopeMode : undefined;
  const originRoad = asStr(selected.origin_road);
  const poleCode = asStr(selected.pole_code);
  const crossStreetNote = asStr(chain.cross_street_note);

  return {
    ...(scopeMode ? { scope_mode: scopeMode } : {}),
    window_mode: data.window_mode === "last_night" ? "last_night" : "realtime",
    replay_window_label: asStr(data.replay_window_label),
    streets,
    selected: {
      road: asStr(selected.road),
      ...(originRoad ? { origin_road: originRoad } : {}),
      cabinet_code: asStr(selected.cabinet_code),
      ...(poleCode ? { pole_code: poleCode } : {}),
      search: asStr(selected.search),
      ...(scopeMode ? { scope_mode: scopeMode } : {}),
    },
    cabinets,
    poles,
    causal_chain: {
      verdict_level: asStr(chain.verdict_level, "healthy"),
      verdict_title: asStr(chain.verdict_title, "供电逐级排查已完成"),
      verdict_detail: asStr(chain.verdict_detail),
      ...(crossStreetNote ? { cross_street_note: crossStreetNote } : {}),
      ...(chain.scope === "cabinet" || chain.scope === "road" ? { scope: chain.scope } : {}),
      ...(typeof chain.focus_cabinet_code === "string" && chain.focus_cabinet_code
        ? { focus_cabinet_code: chain.focus_cabinet_code }
        : {}),
      nodes,
    },
  };
}

export function normalizeControlSim(raw: unknown): CanvasControlSimResponse {
  const data = asRecord(raw);
  const sel = asRecord(data.selected_target);
  const sim = asRecord(data.simulation);

  const targets = asArray(data.targets).map((item): CanvasControlTargetOption => {
    const rec = asRecord(item);
    const targetType = parseControlTargetType(rec.target_type, "street");
    const value = asStr(rec.value);
    const road = asStr(rec.road);
    return {
      target_type: targetType,
      value,
      label: asStr(rec.label, value),
      poles: asNum(rec.poles, 0),
      lamps: asNum(rec.lamps, 0),
      ...(road ? { road } : {}),
    };
  });

  const explicitCabinets = asArray(data.cabinets).map((item): CanvasControlTargetOption => {
    const rec = asRecord(item);
    const rtu = asStr(rec.rtu_code, asStr(rec.value, asStr(rec.cabinet_code)));
    const shortCode = asStr(rec.cabinet_code, rtu.slice(-4));
    const name = asStr(rec.name);
    const poles = asNum(rec.poles, asNum(rec.downstream_poles, 0));
    const lamps = asNum(rec.lamps, 0);
    const road = asStr(rec.road);
    const defaultLabel = `${shortCode} ${name || rtu}（${poles}杆${lamps > 0 ? ` / ${lamps}灯` : ""}）`;
    return {
      target_type: "cabinet",
      value: asStr(rec.value, rtu),
      label: asStr(rec.label, defaultLabel),
      poles,
      lamps,
      ...(road ? { road } : {}),
    };
  });

  const cabinetsFromTargets = targets.filter((t) => t.target_type === "cabinet");
  const cabinets = explicitCabinets.length > 0 ? explicitCabinets : cabinetsFromTargets;

  const relays = asArray(data.relays).map((item, idx): CanvasControlRelay => {
    const rec = asRecord(item);
    return {
      rtu_code: asStr(rec.rtu_code),
      relay_no: asNum(rec.relay_no, idx + 1),
      name: asStr(rec.name),
      cabinet_code: asStr(rec.cabinet_code),
      cabinet_name: asStr(rec.cabinet_name),
      last_patrol_time: asStr(rec.last_patrol_time),
      state: asStr(rec.state, "状态待回传"),
      current_a: asOptNum(rec.current_a), target_lamps: asOptNum(rec.target_lamps),
      protected_24h: asBool(rec.protected_24h, false),
    };
  });

  const existingPlans = asArray(data.existing_plans).map((item): CanvasExistingPlan => {
    const rec = asRecord(item);
    return {
      plan_name: asStr(rec.plan_name),
      steps_summary: asStr(rec.steps_summary),
    };
  });

  const curve = asArray(sim.curve).map((item): CanvasCurvePoint => {
    const rec = asRecord(item);
    return {
      time: asStr(rec.time),
      main_pct: asNum(rec.main_pct, 0),
      aux_pct: asNum(rec.aux_pct, 0),
    };
  });

  const incrementalSaving =
    asOptNum(sim.incremental_saving_kwh_month) ?? asOptNum(sim.monthly_incremental_saved_kwh);
  const fullBaselineSaving =
    asOptNum(sim.full_baseline_saving_kwh_month) ?? asOptNum(sim.monthly_full_baseline_saved_kwh);
  const selType = parseControlTargetType(sel.target_type, "street");
  const selLabel = asStr(sel.label);
  const selRoad = asStr(sel.road);

  return {
    targets,
    cabinets,
    selected_target: {
      target_type: selType,
      cabinet_state: asStr(sel.cabinet_state),
      online_lamps: asOptNum(sel.online_lamps),
      target: asStr(sel.target, targets[0]?.value ?? ""),
      ...(selLabel ? { label: selLabel } : {}),
      ...(selRoad ? { road: selRoad } : {}),
      poles: asNum(sel.poles, 0),
      main_lamps: asNum(sel.main_lamps, 0),
      main_kw: asOptNum(sel.main_kw) ?? null,
      aux_lamps: asNum(sel.aux_lamps, 0),
      aux_kw: asOptNum(sel.aux_kw) ?? null,
      other_lamps: asNum(sel.other_lamps, 0),
      other_kw: asNum(sel.other_kw, 0),
    },
    relays,
    existing_plans: existingPlans,
    recent_operations: asArray(data.recent_operations).flatMap((item): CanvasControlReceipt[] => {
      const r = asRecord(item);
      if (!asStr(r.operation_id) || !asStr(r.target) || typeof r.rehearsal !== "boolean"
        || (r.target_type !== "street" && r.target_type !== "cabinet" && r.target_type !== "pole")) return [];
      return [{
        operation_id: asStr(r.operation_id),
        target_type: r.target_type,
        target: asStr(r.target),
        title: asStr(r.title),
        summary: asStr(r.summary),
        status: asStr(r.status),
        rehearsal: r.rehearsal,
        receipt_code: asStr(r.receipt_code),
        updated_at: asStr(r.updated_at),
        can_revert: r.can_revert === true && r.status === "applied" && r.rehearsal === !data.live_control,
      }];
    }),
    simulation: {
      sunrise: asStr(sim.sunrise, "07:15"),
      sunset: asStr(sim.sunset, "17:53"),
      is_daytime_cut: asBool(sim.is_daytime_cut, false),
      nightly_saved_kwh: asOptNum(sim.nightly_saved_kwh) ?? null,
      monthly_saved_kwh: asOptNum(sim.monthly_saved_kwh) ?? null,
      monthly_saved_cny: asOptNum(sim.monthly_saved_cny) ?? null,
      ...(incrementalSaving !== undefined ? { incremental_saving_kwh_month: incrementalSaving } : {}),
      ...(fullBaselineSaving !== undefined ? { full_baseline_saving_kwh_month: fullBaselineSaving } : {}),
      curve,
    },
    live_control: asBool(data.live_control, false),
  };
}

function normalizeProposal(raw: unknown): CanvasControlProposal {
  const rec = asRecord(raw);
  const risk = rec.risk === "high" || rec.risk === "medium" || rec.risk === "low" ? rec.risk : "medium";
  return {
    operation_id: asStr(rec.operation_id),
    kind: asStr(rec.kind, "lamp.control"),
    title: asStr(rec.title, "控灯调光操作预览"),
    summary: asStr(rec.summary),
    target_count: asNum(rec.target_count, 0),
    risk,
    warnings: asArray(rec.warnings).map((w) => asStr(w)).filter(Boolean),
    targets: asArray(rec.targets).map((t) => {
      const tr = asRecord(t);
      return { label: asStr(tr.label), detail: asStr(tr.detail) };
    }),
    source_mode: rec.source_mode === "demo" ? "demo" : "live",
  };
}

function normalizeControlResult(raw: unknown, fallbackStatus: CanvasControlResult["status"]): CanvasControlResult {
  const res = asRecord(raw);
  const status: CanvasControlResult["status"] =
    res.status === "failed" || res.status === "conflict" || res.status === "applied"
      ? res.status
      : fallbackStatus;
  return {
    status,
    message: asStr(
      res.message,
      status === "conflict"
        ? "操作状态发生并发冲突，请重新生成预览"
        : status === "failed"
          ? "现场执行失败，请核查终端通信后重试"
          : "指令已记录",
    ),
    receipt_code: typeof res.receipt_code === "string" && res.receipt_code ? res.receipt_code : null,
    executed_at: asNum(res.executed_at, Math.floor(Date.now() / 1000)),
    affected: asNum(res.affected, 0),
  };
}

export function normalizeControlAct(raw: unknown): CanvasControlActResponse {
  const data = asRecord(raw);
  const stage = asStr(data.stage);
  if (stage === "reverted") {
    return {
      stage: "reverted",
      message: asStr(data.message, "已解除临时人工控制，恢复按既有方案自主运行"),
      receipt_code: typeof data.receipt_code === "string" ? data.receipt_code : null,
    };
  }
  if (stage === "conflict" || stage === "failed") {
    const hasResult = Boolean(data.result && typeof data.result === "object");
    const parsedResult = hasResult ? normalizeControlResult(data.result, stage) : undefined;
    const message = asStr(
      parsedResult?.message || data.message,
      stage === "conflict"
        ? "控灯状态冲突或预览已过期，请重新生成影响预览"
        : "现场控灯指令执行失败",
    );
    return {
      stage,
      message,
      ...(parsedResult ? { result: parsedResult } : {}),
    };
  }
  if (stage === "applied") {
    const parsedResult = normalizeControlResult(data.result, "applied");
    if (parsedResult.status !== "applied") {
      return {
        stage: parsedResult.status,
        message: parsedResult.message,
        result: parsedResult,
      };
    }
    return {
      stage: "applied",
      ...(data.proposal ? { proposal: normalizeProposal(data.proposal) } : {}),
      result: parsedResult,
      rehearsal: asBool(data.rehearsal, true),
    };
  }
  return {
    stage: "prepared",
    proposal: normalizeProposal(data.proposal),
  };
}

function singleNoiseRule(value: unknown): value is SingleNoiseRule {
  return value === "lit_stale" || value === "early_shutoff" || value === "sunrise_daylit" || value === "orphan_ledger";
}

function alarmRuleKey(value: unknown): AlarmRuleKey | undefined {
  return value === "under05" || value === "rating" || value === "timing" || singleNoiseRule(value)
    || value === "overcurrent_mismatch" || value === "empty_circuit" || value === "contactor_timing" ? value : undefined;
}

function normalizeRawBreakdown(raw: unknown, total: number): RawAlarmBreakdown | undefined {
  if (!raw) return undefined;
  const data = asRecord(raw);
  const lampTotal = asOptNum(data.lamp_total);
  const cabinetTotal = asOptNum(data.cabinet_total);
  if (lampTotal === undefined || cabinetTotal === undefined || lampTotal + cabinetTotal !== total) return undefined;
  function types(input: unknown, fallback: string) {
    return asArray(input).map(item => {
      const row = asRecord(item);
      const name = asStr(row.name).replace(/htch\d+|sl\.[a-z0-9_]+|[a-z]+_[a-z0-9_]+/gi, "")
        .replace(/（\s*）|\(\s*\)|\[\s*\]|【\s*】/g, "").trim();
      return { name: name || fallback, count: asNum(row.count) };
    }).filter(row => Number.isSafeInteger(row.count) && row.count > 0);
  }
  const lamps = types(data.lamp_types, "单灯告警");
  const cabinets = types(data.cabinet_types, "配电箱告警");
  if (lamps.reduce((sum, row) => sum + row.count, 0) !== lampTotal
    || cabinets.reduce((sum, row) => sum + row.count, 0) !== cabinetTotal) return undefined;
  return { lamp_total: lampTotal, cabinet_total: cabinetTotal, lamp_types: lamps, cabinet_types: cabinets };
}

function hasBandSimulation(value: unknown): boolean {
  const row = asRecord(value);
  return Array.isArray(asRecord(row.pct_mode).examples) && Array.isArray(asRecord(row.dim_floor_mode).items)
    && (!row.threshold_simulation || Array.isArray(asRecord(row.threshold_simulation).candidates));
}

function hasDimmingAnalysis(value: unknown): value is DimmingAnalysis {
  const row = asRecord(value);
  return Array.isArray(row.bands) && row.bands.every(band => Array.isArray(asRecord(band).wattage_buckets))
    && Array.isArray(row.wattage_filters) && Array.isArray(row.primary_top2_wattages)
    && Array.isArray(row.cabinet_items) && hasBandSimulation(row)
    && (row.band_simulations === undefined || (typeof row.band_simulations === "object" && row.band_simulations !== null
      && !Array.isArray(row.band_simulations) && Object.values(row.band_simulations).every(hasBandSimulation)));
}

function normalizeDimmingAnalysis(value: unknown): DimmingAnalysis | undefined {
  if (!hasDimmingAnalysis(value)) return undefined;
  const cycle = value.cycle_context;
  if (!cycle) return value;
  return { ...value, cycle_context: {
    ...cycle, active_plans: asOptNum(cycle.active_plans), expired_plans: asOptNum(cycle.expired_plans),
  } };
}

function normalizeEvidenceDetail(raw: unknown): CanvasAlarmCluster["evidence_detail"] {
  const row = asRecord(raw);
  const detail: NonNullable<CanvasAlarmCluster["evidence_detail"]> = {};
  for (const key of ["timeline", "telemetry", "verdict", "advice"] as const) {
    const text = row[key];
    if (typeof text === "string" && text.trim()) detail[key] = text.trim();
  }
  return Object.keys(detail).length ? detail : undefined;
}

export function normalizeAlarms(raw: unknown): CanvasAlarmsResponse {
  const data = asRecord(raw);
  const funnel = asRecord(data.funnel);
  const clusters = asArray(data.clusters).map((item, idx): CanvasAlarmCluster => {
    const rec = asRecord(item);
    const rawKind = asStr(rec.kind, "cabinet");
    const kind = rawKind === "lamp" || rawKind === "recovered" || rawKind === "plan_false" ? rawKind : "cabinet";
    const rawSev = asStr(rec.severity, "medium");
    const severity = rawSev === "critical" || rawSev === "high" || rawSev === "recovered" ? rawSev : "medium";
    const focusRoad = typeof rec.focus_road === "string" ? rec.focus_road : undefined;
    const rtuCode = asStr(rec.rtu_code);
    return {
      has_pole: typeof rec.has_pole === "boolean" ? rec.has_pole : undefined,
      event_id: asStr(rec.event_id, `EV-${idx + 1}`),
      alarm_name: asStr(rec.alarm_name),
      alarm_first_at: asStr(rec.alarm_first_at), alarm_last_at: asStr(rec.alarm_last_at),
      rule_key: alarmRuleKey(rec.rule_key),
      ...(kind === "plan_false" ? {
        original_setting: asStr(rec.original_setting),
        ledger_sub: asStr(rec.ledger_sub), ledger_kind: asStr(rec.ledger_kind), action_label: asStr(rec.action_label),
        diff_min: asOptNum(rec.diff_min), window_label: asStr(rec.window_label),
        lit_sample_at: asStr(rec.lit_sample_at),
        lit_v: asOptNum(rec.lit_v), lit_w: asOptNum(rec.lit_w), alarm_type: asStr(rec.alarm_type),
        shutoff_time: asStr(rec.shutoff_time), plan_ref: asStr(rec.plan_ref), early_min: asOptNum(rec.early_min),
        after_off_min: asOptNum(rec.after_off_min), alarm_time: asStr(rec.alarm_time), off_ref: asStr(rec.off_ref),
        orphan_sub: asStr(rec.orphan_sub), controller_code: asStr(rec.controller_code),
        orphan_action_label: asStr(rec.orphan_action_label),
      } : {}),
      ...(rec.rule_key === "under05" ? {
        lamp_type_name: asStr(rec.lamp_type_name) || null, band_key: asStr(rec.band_key) || null,
        rated_w: asOptNum(rec.rated_w) ?? null, threshold_a: asOptNum(rec.threshold_a) ?? null,
        measured_a: asOptNum(rec.measured_a) ?? null, measured_w: asOptNum(rec.measured_w) ?? null,
        measured_v: asOptNum(rec.measured_v) ?? null, dimming_pct: asOptNum(rec.dimming_pct) ?? null,
      } : {}),
      recommendation: asStr(rec.recommendation),
      nature: kind === "cabinet" || rec.nature === "urgent" ? "urgent" : rec.nature === "communication" ? "communication" : "hardware",
      periodic: asBool(rec.periodic),
      resolved: typeof rec.resolved === "boolean" ? rec.resolved : undefined,
      circuit_resolved: asBool(rec.circuit_resolved),
      kind,
      severity,
      title: asStr(rec.title),
      road: asStr(rec.road),
      ...(focusRoad !== undefined ? { focus_road: focusRoad } : {}),
      device_code: asStr(rec.device_code),
      ...(rtuCode ? { rtu_code: rtuCode } : {}),
      raw_count: asNum(rec.raw_count, 1),
      evidence: asStr(rec.evidence),
      evidence_detail: normalizeEvidenceDetail(rec.evidence_detail),
      lng: asOptNum(rec.lng), lat: asOptNum(rec.lat),
      related_poles: asArray(rec.related_poles).map((p) => asStr(p)).filter(Boolean),
      sample_poles: asArray(rec.sample_poles).map((p) => asStr(p)).filter(Boolean),
      recovered: asBool(rec.recovered, kind === "recovered"),
      disposed: asBool(rec.disposed, false),
      disposed_at: typeof rec.disposed_at === "string" ? rec.disposed_at : null,
    };
  });

  const activeClusters = asNum(funnel.active_clusters, 0);
  const isolatedFaults = asNum(funnel.isolated_faults, 0);
  const actionableEvents = asOptNum(funnel.actionable_events);
  const catRaw = asRecord(funnel.category_counts);
  const hasCategoryCounts =
    funnel.category_counts !== undefined
    && funnel.category_counts !== null
    && typeof funnel.category_counts === "object";

  return {
    snapshot_id: asStr(data.snapshot_id) || undefined,
    noise_groups: asArray(data.noise_groups).flatMap((item): NoiseGroup[] => {
      const row = asRecord(item);
      const key = row.group_key;
      if (key !== "dimming" && key !== "ledger" && key !== "switch_window" && !singleNoiseRule(key)) return [];
      return [{
        card_analysis: key !== "dimming" && asRecord(row.card_analysis).kind === key
          ? row.card_analysis as NoiseCardAnalysis : undefined,
        dimming_analysis: key === "dimming" ? normalizeDimmingAnalysis(row.dimming_analysis) : undefined,
        group_key: key, rule_keys: asArray(row.rule_keys).map(alarmRuleKey).filter((k): k is AlarmRuleKey => !!k),
        can_count: asNum(row.can_count), applied_count: asNum(row.applied_count), pending_count: asNum(row.pending_count),
        active_count: asNum(row.active_count), periodic_count: asNum(row.periodic_count), applied: asBool(row.applied),
        keep_count: asNum(row.keep_count), keep_items: asArray(row.keep_items).map(value => {
          const r = asRecord(value);
          return { event_id: asStr(r.event_id), title: asStr(r.title), device_code: asStr(r.device_code),
            rtu_code: asStr(r.rtu_code), road: asStr(r.road), pole_code: asStr(r.pole_code),
            evidence: asStr(r.evidence), evidence_detail: normalizeEvidenceDetail(r.evidence_detail), reason: asStr(r.reason) };
        }),
      }];
    }),
    plan_rules: asArray(data.plan_rules).flatMap((item): AlarmRule[] => {
      const row = asRecord(item);
      const key = alarmRuleKey(row.rule_key);
      const note = typeof row.threshold_note === "string" && row.threshold_note.trim()
        ? row.threshold_note.trim()
        : undefined;
      return key ? [{ rule_key: key, active: asNum(row.active), periodic: asNum(row.periodic),
        circuit_resolved: asNum(row.circuit_resolved),
        calibrated: asBool(row.calibrated),
        ...(note ? { threshold_note: note } : {}) }] : [];
    }),
    funnel: {
      raw_total: asNum(funnel.raw_total, 0),
      raw_breakdown: normalizeRawBreakdown(funnel.raw_breakdown, asNum(funnel.raw_total)),
      plan_total: asNum(funnel.plan_total),
      non_dispatch: asOptNum(funnel.non_dispatch),
      plan_calibrated: asNum(funnel.plan_calibrated),
      unrated_boxes: asOptNum(funnel.unrated_boxes),
      unrated_disabled: asOptNum(funnel.unrated_disabled),
      grey_zone_min: asOptNum(funnel.grey_zone_min),
      daylit_delay_min: asOptNum(funnel.daylit_delay_min),
      daylit_delay_enabled: typeof funnel.daylit_delay_enabled === "boolean" ? funnel.daylit_delay_enabled : undefined,
      disabled_excluded: asOptNum(funnel.disabled_excluded),
      recent_offline: asOptNum(funnel.recent_offline),
      archived_active: asOptNum(funnel.archived_active),
      daytime_or_transient_filtered: asNum(funnel.daytime_or_transient_filtered, 0),
      chronic_comm_offline: asNum(funnel.chronic_comm_offline, 0),
      maintenance_enabled: asBool(funnel.maintenance_enabled),
      maintenance_eligible: asOptNum(funnel.maintenance_eligible),
      maintenance_count: asOptNum(funnel.maintenance_count),
      self_recovered: asNum(funnel.self_recovered, 0),
      clustered_lamp_alarms: asNum(funnel.clustered_lamp_alarms, 0),
      active_clusters: activeClusters,
      isolated_faults: isolatedFaults,
      ...(actionableEvents !== undefined ? { actionable_events: actionableEvents } : {}),
      ...(hasCategoryCounts
        ? {
            category_counts: {
              all_active: asNum(catRaw.all_active, activeClusters + isolatedFaults),
              cabinet: asNum(catRaw.cabinet, activeClusters),
              lamp: asNum(catRaw.lamp, isolatedFaults),
              recovered: asNum(catRaw.recovered, 0),
              disposed: asNum(catRaw.disposed, 0),
            },
          }
        : {}),
    },
    offline_ledger: asArray(data.offline_ledger).map((item) => {
      const r = asRecord(item);
      return { movable: asBool(r.movable), moved: asBool(r.moved), id: asStr(r.id), pole: asStr(r.pole), road: asStr(r.road), cabinet: asStr(r.cabinet),
        effect: asStr(r.effect), name: asStr(r.name), since: asStr(r.since), hours: asOptNum(r.hours) };
    }),
    clusters,
  };
}

export function normalizeAlarmsDispose(raw: unknown): CanvasAlarmsDisposeResponse {
  const data = asRecord(raw);
  return {
    rehearsal: asBool(data.rehearsal, true),
    disposed_count: asNum(data.disposed_count, 0),
    raw_archived: asNum(data.raw_archived, 0),
    alarms: normalizeAlarms(data.alarms),
  };
}

export function normalizeAudit(raw: unknown): CanvasAuditResponse {
  const data = asRecord(raw);
  const rateRanking = asArray(data.rate_ranking).map((item): CanvasRateRankRow => {
    const rec = asRecord(item);
    const rawStatus = asStr(rec.status, "ok");
    const liveFaultPoles = asOptNum(rec.live_fault_poles);
    return {
      road: asStr(rec.road),
      poles: asNum(rec.poles, 0),
      lamp_count: asOptNum(rec.lamp_count),
      open_rate_pct: asOptNum(rec.open_rate_pct),
      report_date: asStr(rec.report_date),
      online_rate_pct: asOptNum(rec.online_rate_pct),
      unlit_count: asOptNum(rec.unlit_count),
      ...(liveFaultPoles !== undefined ? { live_fault_poles: liveFaultPoles } : {}),
      status: rawStatus === "critical" || rawStatus === "warn" ? rawStatus : "ok",
    };
  });

  const energyAnomalies = asArray(data.energy_anomalies).map((item): CanvasEnergyAnomalyRow => {
    const rec = asRecord(item);
    const rawFlag = asStr(rec.flag, asStr(rec.status, "normal"));
    const statusCode = asStr(rec.status_code, asStr(rec.status));
    const upperFlag = rawFlag.toUpperCase();
    const upperStatus = statusCode.toUpperCase();
    const hasTargetReading =
      rec.has_target_reading === undefined ? undefined : asBool(rec.has_target_reading, true);

    const isMissing =
      (hasTargetReading === false && !["DISABLED", "INVALID_METER_READING"].includes(upperStatus))
      || upperFlag === "MISSING_METER_UPLOAD"
      || upperFlag === "MISSING_UPLOAD"
      || upperFlag === "MISSING"
      || upperStatus === "MISSING_METER_UPLOAD";

    const flag: CanvasEnergyAnomalyRow["flag"] = isMissing
      ? "missing_upload"
      : rawFlag === "drop" || upperFlag === "DROP_GT_50PCT"
        ? "drop"
        : rawFlag === "spike" || upperFlag === "SPIKE_GT_50PCT"
          ? "spike"
          : "normal";

    return {
      rtu_code: asStr(rec.rtu_code),
      name: asStr(rec.name, asStr(rec.rtu_code)),
      road: asStr(rec.road),
      target_date: asStr(rec.target_date),
      prev_avg_kwh: asNum(rec.prev_avg_kwh, 0),
      latest_kwh: asNum(rec.latest_kwh, 0),
      delta_pct: asNum(rec.delta_pct, 0),
      flag,
      status_label: asStr(rec.status_label),
      comparable: asBool(rec.comparable, !isMissing && hasTargetReading !== false),
      prior_days: asOptNum(rec.prior_days), nonzero_prior_days: asOptNum(rec.nonzero_prior_days),
      ...(statusCode ? { status_code: statusCode } : {}),
      ...(hasTargetReading !== undefined ? { has_target_reading: hasTargetReading } : {}),
    };
  });

  const healthCards = asArray(data.health_cards).map((item, idx): CanvasHealthCard => {
    const rec = asRecord(item);
    return {
      node: asStr(rec.node, `node-${idx}`),
      governance_domain: governanceDomains.find(key => key === rec.governance_domain),
      category: asStr(rec.category), advice: asStr(rec.advice),
      available: rec.available !== false, deduction: asOptNum(rec.deduction),
      title: asStr(rec.title),
      count: asNum(rec.count, 0),
      severity: asStr(rec.severity, "medium"),
      summary: asStr(rec.summary),
    };
  });

  const detailRaw = data.health_detail;
  let healthDetail: CanvasHealthDetail | null = null;
  if (detailRaw && typeof detailRaw === "object" && !Array.isArray(detailRaw)) {
    const dRec = detailRaw as Record<string, unknown>;
    const rows = asArray(dRec.rows).map((r) => asRecord(r));
    const explicitCols = asArray(dRec.columns).map((c) => asStr(c)).filter(Boolean);
    const columns = explicitCols.length > 0
      ? explicitCols
      : rows.length > 0
        ? Object.keys(rows[0]!)
        : [];
    const totalCount = asNum(dRec.total_count, asNum(dRec.total, rows.length));
    healthDetail = {
      node: asStr(dRec.node),
      title: asStr(dRec.title),
      total_count: Math.max(rows.length, totalCount),
      columns,
      rows,
    };
  }

  return {
    rate_ranking: rateRanking,
    plan_checks: data.plan_checks ? planChecks(data.plan_checks) : undefined,
    energy_anomalies: energyAnomalies,
    health_summary: normalizeHealthSummary(data.health_summary),
    health_cards: healthCards,
    health_detail: healthDetail,
  };
}

export function normalizeExportXlsx(raw: unknown): CanvasExportXlsxResponse {
  const data = asRecord(raw);
  return {
    filename: asStr(data.filename, "智慧照明现场导出单.xlsx"),
    mime_type: asStr(
      data.mime_type,
      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
    base64: asStr(data.base64),
    row_count: asNum(data.row_count, 0),
  };
}

export const healthLabels = {
  alarm: "箱体告警", offline: "离线", downstream_warn: "箱体正常，灯杆有异常", healthy: "箱与下游无告警", disabled: "停用",
} as const;
export type CabinetStatus = keyof typeof healthLabels;
// A box without registered poles has no downstream health to report.
export const cabinetLabels = { ...healthLabels, unmounted: "箱无告警（未挂杆）" } as const;
export function cabinetGroup(c: Pick<CabinetHealth, "status" | "downstream_poles">) {
  return c.status === "healthy" && c.downstream_poles === 0 ? "unmounted" : c.status;
}

export function hasHezhouCoord(point: { lng?: number; lat?: number }): point is { lng: number; lat: number } {
  const { lng, lat } = point;
  return typeof lng === "number" && lng >= 110.4 && lng <= 112.6
    && typeof lat === "number" && lat >= 23.4 && lat <= 25.6;
}

export interface CabinetHealth {
  lng?: number;
  lat?: number;
  coord_valid: boolean;
  cabinet_code: string;
  rtu_code: string;
  name: string;
  registered_road: string;
  roads: string[];
  status: CabinetStatus;
  u_a?: number;
  u_b?: number;
  u_c?: number;
  total_current_a?: number;
  outgoing_a?: number;
  imbalance_status: string;
  imbalance_pct?: number;
  downstream_poles: number;
  downstream_faults: number;
  alarm_count: number;
  cop_date: string;
}

export function currentText(incoming?: number, outgoing?: number) {
  const amps = (value?: number) => value === undefined ? "暂无" : value + " A";
  return "进线 " + amps(incoming) + (outgoing === undefined ? "" : " / 出线 " + amps(outgoing));
}

export function balanceText(status: string, pct?: number) {
  if (pct !== undefined) return "三相电流不平衡度 " + pct.toFixed(1) + "% / " + status;
  return status === "非实时" ? "历史读数" : status || "电压电流待上报";
}

export function isCabinetReadingWarning(line: string, imbalanceStatus = ""): boolean {
  if (line.includes("偏高") || line.includes("缺相") || line.includes("待核") || line.includes("进线为零")) {
    return true;
  }
  return line.includes("0.0 V") && imbalanceStatus.includes("电压为零");
}

export function cabinetReadings(c: CabinetHealth) {
  const historical = c.status === "offline" || c.status === "disabled";
  if (c.status === "disabled") return ["台账停用，暂无实时电压电流数据"];
  const volts = [c.u_a, c.u_b, c.u_c].map((v) => v?.toFixed(1) ?? "暂无");
  return [
    (historical ? "历史 " : "") + currentText(c.total_current_a, c.outgoing_a),
    (historical ? "历史三相 " : "A/B/C 相 ") + volts.join(" / ") + " V",
    historical ? "" : balanceText(c.imbalance_status, c.imbalance_pct),
  ].filter(Boolean);
}

export function normalizeCabinets(raw: unknown): CabinetHealth[] {
  return asArray(asRecord(raw).cabinets).map((item) => {
    const c = asRecord(item);
    const status = asStr(c.status);
    const point = { lng: asOptNum(c.lng), lat: asOptNum(c.lat) };
    const valid = c.coord_valid !== false && hasHezhouCoord(point);
    if (!Object.prototype.hasOwnProperty.call(healthLabels, status)) throw new Error("配电箱状态无法识别，请刷新重试");
    return {
      ...(valid ? point : {}), coord_valid: valid,
      rtu_code: asStr(c.rtu_code), cabinet_code: asStr(c.cabinet_code), name: asStr(c.name),
      registered_road: asStr(c.registered_road), roads: asArray(c.roads).map((v) => asStr(v)),
      status: status as CabinetStatus, u_a: asOptNum(c.u_a), u_b: asOptNum(c.u_b), u_c: asOptNum(c.u_c),
      total_current_a: asOptNum(c.total_current_a), outgoing_a: asOptNum(c.outgoing_a), imbalance_status: asStr(c.imbalance_status),
      imbalance_pct: asOptNum(c.imbalance_pct), downstream_poles: asNum(c.downstream_poles, 0),
      downstream_faults: asNum(c.downstream_faults, 0), alarm_count: asNum(c.alarm_count, 0), cop_date: asStr(c.cop_date),
    };
  });
}

export function normalizeSearch(raw: unknown) {
  const data = asRecord(raw);
  return {
    cabinets: normalizeCabinets(raw),
    streets: asArray(data.streets).map((v) => {
      const s = asRecord(v);
      return { road: asStr(s.road), pole_count: asOptNum(s.pole_count), fault_poles: asOptNum(s.fault_poles),
        open_rate_pct: asOptNum(s.open_rate_pct), report_date: asStr(s.report_date) };
    }),
    poles: asArray(data.poles).map((v) => {
      const p = asRecord(v);
      const rawIntr = p.patrol_interruption;
      const intrRec = rawIntr && typeof rawIntr === "object" && !Array.isArray(rawIntr) ? (rawIntr as Record<string, unknown>) : null;
      const patrolInterruption = intrRec && asStr(intrRec.last_valid_at)
        ? {
            last_valid_at: asStr(intrRec.last_valid_at),
            first_missed_at: asStr(intrRec.first_missed_at),
            last_missed_at: asStr(intrRec.last_missed_at),
            missed_polls: asNum(intrRec.missed_polls, 0),
          }
        : undefined;
      return { pole_code: asStr(p.pole_code), road: asStr(p.road), cabinet_code: asStr(p.cabinet_code),
        coord_source: asStr(p.coord_source),
        status: asStr(p.status), alarms: asStr(p.alarms), non_current_alarms: asStr(p.non_current_alarms),
        sub_status: asStr(p.sub_status),
        last_report_at: asStr(p.last_report_at),
        ...(patrolInterruption ? { patrol_interruption: patrolInterruption } : {}),
        has_coplog: typeof p.has_coplog === "boolean" ? p.has_coplog : undefined,
        historical_reading: asBool(p.historical_reading) };
    }),
    alarms: asArray(data.alarms).map((v) => {
      const a = asRecord(v);
      const rawKind = asStr(a.kind, "lamp");
      const kind: "cabinet" | "lamp" | "recovered" | "plan_false" =
        rawKind === "cabinet" || rawKind === "recovered" || rawKind === "plan_false" ? rawKind : "lamp";
      return { event_id: asStr(a.event_id), title: asStr(a.title), detail: asStr(a.detail), raw_count: asNum(a.raw_count, 1),
        road: asStr(a.road), device_code: asStr(a.device_code),
        kind, periodic: asBool(a.periodic), recovered: asBool(a.recovered, kind === "recovered") };
    }),
  };
}

export interface DirectoryActions {
  onClose: () => void;
  onHistory: (code: string) => void;
  onPatrol?: (poleCode: string) => void;
  onNavigate: (tab: SmartLightCanvasTab, focus: SmartLightCanvasFocusTarget) => void;
}

function planChecks(raw: unknown) {
  const p = asRecord(raw);
  return {
    expiring: asNum(p.expiring), expired: asNum(p.expired), renewed: asNum(p.renewed), native_expiring: asNum(p.native_expiring),
    expired_renewable: asNum(p.expired_renewable), recent_expired: asNum(p.recent_expired), renew_target: asStr(p.renew_target),
    gaps: asNum(p.gaps), native_gaps: asNum(p.native_gaps), configured: asNum(p.configured),
    eligible: asNum(p.eligible), overrides: asNum(p.overrides),
  };
}

export type PlanRequest = {
  action: "renew" | "resolve_conflict" | "update_plan_steps" | "configure_road_plan" | "restore";
  plan_id?: string; road?: string; scope?: "all_expiring" | "all_expired" | "renewals" | "all" | "all_online_gaps";
  steps?: { time: string; brightness: number }[];
  template_key?: "three_stage" | "half_night" | "custom"; sync_dimming_rating?: boolean;
};

export function normalizePlansOverview(raw: unknown) {
  const data = asRecord(raw);
  if (!Array.isArray(data.plans) || !Array.isArray(data.gaps) || !data.sunset || !data.sunrise) {
    throw new Error("节能方案数据不完整");
  }
  const strings = (values: unknown) => asArray(values).map((v) => asStr(v));
  return {
    sunset: asStr(data.sunset), sunrise: asStr(data.sunrise), disabled: asNum(data.disabled), expired: asNum(data.expired),
    total_roads: asNum(data.total_roads), covered_roads: asNum(data.covered_roads),
    total_lamps: asNum(data.total_lamps), covered_lamps: asNum(data.covered_lamps),
    as_of: asStr(data.as_of), potential_cny: asOptNum(data.potential_cny),
    potential_kwh: asNum(data.potential_kwh), checks: planChecks(data.plan_checks), tariff: asNum(data.tariff),
    expired_plans: asArray(data.expired_plans).map(value => {
      const p = asRecord(value);
      return { plan_id: asStr(p.plan_id), name: asStr(p.name), end_date: asStr(p.end_date),
        days_expired: asNum(p.days_expired), roads: strings(p.roads), recent: asBool(p.recent) };
    }),
    plans: asArray(data.plans).map((value) => {
      const p = asRecord(value);
      const check = asRecord(p.verification);
      return {
        days_left: asOptNum(p.days_left), conflicts: asBool(p.conflicts), unmatched_effects: strings(p.unmatched_effects),
        modified: asBool(p.modified), renewed: asBool(p.renewed), localRoad: asStr(p.local_road),
        sync: asBool(p.sync_dimming_rating), resolution: asStr(p.resolution), preview: asStr(p.resolution_preview),
        same: asNum(check.same), different: asNum(check.different), uncertain: asNum(check.uncertain),
        plan_id: asStr(p.plan_id), name: asStr(p.name), end_date: asStr(p.end_date), expiring: asBool(p.expiring),
        effects: strings(p.effects), roads: strings(p.roads), overlap_roads: strings(p.overlap_roads),
        unmatched_roads: strings(p.unmatched_roads),
        poles: asNum(p.poles), lamps: asNum(p.lamps), monthly_kwh: asOptNum(p.monthly_kwh), monthly_cny: asOptNum(p.monthly_cny),
        segments: asArray(p.segments).map((item) => {
          const s = asRecord(item);
          return { minutes: asNum(s.minutes), brightness: asOptNum(s.brightness) };
        }),
        steps: asArray(p.steps).map((item) => {
          const s = asRecord(item);
          return {
            time: asStr(s.time), relative: asStr(s.relative), action: asStr(s.action), brightness: asNum(s.brightness),
            effects: strings(s.effects), sides: strings(s.sides), numbers: strings(s.numbers),
            roads: strings(s.roads), lamps: asNum(s.lamps),
          };
        }),
      };
    }),
    gaps: asArray(data.gaps).map((value) => {
      const g = asRecord(value);
      return { road: asStr(g.road), unmatched: asBool(g.unmatched), poles: asNum(g.poles), main_lamps: asNum(g.main_lamps),
        controllers: asNum(g.controllers), online: asNum(g.online), onlineLamps: asNum(g.online_lamps),
        lamps: asNum(g.lamps), eligible: asBool(g.eligible),
        aux_lamps: asNum(g.aux_lamps), kw: asOptNum(g.kw), monthly_cny: asOptNum(g.monthly_cny), monthly_kwh: asOptNum(g.monthly_kwh) };
    }),
  };
}
export type CityPlans = ReturnType<typeof normalizePlansOverview>;

export const repairStates = {
  pending: "待派单", in_progress: "抢修中", verified: "已复亮验收", closed: "已关闭",
} as const;
export type RepairStatus = keyof typeof repairStates;
export type RepairDraft = {
  source_kind: "alarm_cluster" | "pole" | "cabinet" | "subhealth" | "manual";
  source_ref: string;
  title: string;
  road?: string;
  cabinet_code?: string;
  pole_code?: string;
  severity?: string;
  diagnosis?: string;
  suggested_parts?: string;
  lng?: number;
  lat?: number;
};
export type CreateRepair = (draft: RepairDraft) => void;
export function normalizeWorkBoard(raw: unknown) {
  const data = asRecord(raw);
  if (!Array.isArray(data.orders) || !Array.isArray(data.notes)) throw new Error("运维台账数据不完整");
  const counts = asRecord(data.counts);
  return {
    pending: asNum(counts.pending) + asNum(counts.in_progress),
    orders: asArray(data.orders).map((value) => {
      const o = asRecord(value);
      const status = asStr(o.status);
      if (!Object.hasOwn(repairStates, status)) throw new Error("工单状态无法识别");
      return {
        order_id: asStr(o.order_id), status: status as RepairStatus, revision: asNum(o.revision),
        source_kind: asStr(o.source_kind), source_ref: asStr(o.source_ref), title: asStr(o.title),
        road: asStr(o.road), cabinet_code: asStr(o.cabinet_code), pole_code: asStr(o.pole_code),
        severity: asStr(o.severity), diagnosis: asStr(o.diagnosis), suggested_parts: asStr(o.suggested_parts),
        crew: asStr(o.crew), note: asStr(o.note), updated_at: asStr(o.updated_at), created_at: asStr(o.created_at),
        lng: asOptNum(o.lng), lat: asOptNum(o.lat),
      };
    }),
    notes: asArray(data.notes).map((value) => {
      const n = asRecord(value);
      return { note_id: asStr(n.note_id), shift_type: asStr(n.shift_type), created_at: asStr(n.created_at),
        content: asStr(n.content), author: asStr(n.author), pinned: asBool(n.pinned) };
    }),
  };
}
export type WorkBoard = ReturnType<typeof normalizeWorkBoard>;
export type RepairOrder = WorkBoard["orders"][number];
export type BoardAction = (payload: Record<string, unknown>) => Promise<boolean>;

const shanghaiDateFmt = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});
const shanghaiClockFmt = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

export function replayTitle(label?: string, today?: string, now: Date = new Date()): "今晚回看" | "昨夜回看" {
  const refDate = today || shanghaiDateFmt.format(now);
  if (label && /^\d{4}-\d{2}-\d{2}/.test(label)) {
    return label.slice(0, 10) === refDate ? "今晚回看" : "昨夜回看";
  }
  return "昨夜回看";
}

export function defaultReplayTitle(
  clock?: { date: string; is_daytime_cut: boolean } | null,
  label?: string,
  now: Date = new Date(),
): "今晚回看" | "昨夜回看" {
  if (label && /^\d{4}-\d{2}-\d{2}/.test(label)) {
    return replayTitle(label, clock?.date, now);
  }
  const hhmm = shanghaiClockFmt.format(now);
  if (clock ? (!clock.is_daytime_cut && hhmm >= "18:30") : hhmm >= "19:30") {
    return "今晚回看";
  }
  return "昨夜回看";
}
