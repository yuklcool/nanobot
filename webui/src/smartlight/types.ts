import {
  isSmartLightCanvasTab,
  type SmartLightCanvasFocusTarget,
  type SmartLightCanvasTab,
} from "../../../packages/client-events/openui";

export type { SmartLightCanvasFocusTarget, SmartLightCanvasTab };

export interface CanvasClock {
  date: string;
  sunrise: string;
  sunset: string;
  is_daytime_cut: boolean;
}

export interface CanvasScale {
  roads: number;
  cabinets: number;
  rtus_total: number;
  rtus_online: number;
  rtus_offline: number;
  rtus_disabled: number;
  poles: number;
  lamps: number;
  rated_kw: number;
  active_plans: number;
}

export interface CanvasKpis {
  open_rate_pct: number;
  online_rate_pct: number;
  report_date: string;
  raw_alarms: number;
  root_cause_clusters: number;
  isolated_faults: number;
  noise_reduction_pct: number;
  saving_potential_kwh_month: number;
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
  source_mode: "live" | "demo";
  live_control: boolean;
  clock: CanvasClock;
  scale: CanvasScale;
  kpis: CanvasKpis;
  insights: CanvasInsight[];
}

export interface CanvasStreetOption {
  street_id: string;
  street_name: string;
  pole_count: number;
  lamp_count: number;
  open_rate_pct: number;
}

export interface CanvasCabinetNode {
  cabinet_id: string;
  cabinet_code: string;
  rtu_id: string;
  rtu_code: string;
  name: string;
  road: string;
  lng: number;
  lat: number;
  status: "online" | "downstream_warn" | "offline" | "disabled" | "alarm";
  u_a: number;
  u_b: number;
  u_c: number;
  i_a: number;
  i_b: number;
  i_c: number;
  alarm_count: number;
  cop_date: string;
  downstream_poles?: number;
  downstream_faults?: number;
}

export interface CanvasPoleArm {
  effect: string;
  rated_w: number;
  active_w: number;
  switch_on: boolean;
  dimming: number;
}

export interface CanvasPoleNode {
  pole_id: string;
  pole_code: string;
  road: string;
  cabinet_code: string;
  lng: number;
  lat: number;
  status: "lit" | "unlit" | "alarm" | "daytime_off";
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
  scope?: "cabinet" | "road";
  focus_cabinet_code?: string;
  nodes: CanvasCausalNode[];
}

export interface CanvasTopologyResponse {
  streets: CanvasStreetOption[];
  selected: {
    road: string;
    cabinet_code: string;
    search: string;
  };
  cabinets: CanvasCabinetNode[];
  poles: CanvasPoleNode[];
  causal_chain: CanvasCausalChain;
}

export interface CanvasControlTargetOption {
  target_type: "street" | "pole";
  value: string;
  label: string;
  poles: number;
  lamps: number;
}

export interface CanvasControlSelectedTarget {
  target_type: "street" | "pole";
  target: string;
  poles: number;
  main_lamps: number;
  main_kw: number;
  aux_lamps: number;
  aux_kw: number;
  other_lamps: number;
  other_kw: number;
}

export interface CanvasControlRelay {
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
  nightly_saved_kwh: number;
  monthly_saved_kwh: number;
  monthly_saved_cny: number;
  curve: CanvasCurvePoint[];
}

export interface CanvasControlSimResponse {
  targets: CanvasControlTargetOption[];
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
  | { stage: "reverted"; message: string; receipt_code?: string | null };

export type CanvasAlarmFilter = "all" | "cabinet" | "lamp" | "recovered";

export interface CanvasAlarmFunnel {
  raw_total: number;
  daytime_or_transient_filtered: number;
  chronic_comm_offline: number;
  self_recovered: number;
  clustered_lamp_alarms: number;
  active_clusters: number;
  isolated_faults: number;
}

export interface CanvasAlarmCluster {
  event_id: string;
  kind: "cabinet" | "lamp" | "recovered";
  severity: "critical" | "high" | "medium" | "recovered";
  title: string;
  road: string;
  device_code: string;
  raw_count: number;
  evidence: string;
  sample_poles: string[];
  recovered: boolean;
  disposed: boolean;
  disposed_at: string | null;
}

export interface CanvasAlarmsResponse {
  funnel: CanvasAlarmFunnel;
  clusters: CanvasAlarmCluster[];
}

export interface CanvasAlarmsDisposeResponse {
  disposed_count: number;
  raw_archived: number;
  alarms: CanvasAlarmsResponse;
}

export interface CanvasRateRankRow {
  road: string;
  poles: number;
  open_rate_pct: number;
  online_rate_pct: number;
  unlit_count: number;
  status: "critical" | "warn" | "ok";
}

export interface CanvasEnergyAnomalyRow {
  rtu_code: string;
  name: string;
  road: string;
  prev_avg_kwh: number;
  latest_kwh: number;
  delta_pct: number;
  flag: "drop" | "spike" | "normal";
}

export interface CanvasHealthCard {
  node: string;
  title: string;
  count: number;
  severity: "critical" | "high" | "medium" | "low" | string;
  summary: string;
}

export interface CanvasHealthDetail {
  node: string;
  title: string;
  columns: string[];
  rows: Array<Record<string, unknown>>;
}

export interface CanvasAuditResponse {
  rate_ranking: CanvasRateRankRow[];
  energy_anomalies: CanvasEnergyAnomalyRow[];
  health_cards: CanvasHealthCard[];
  health_detail: CanvasHealthDetail | null;
}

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

function asBool(val: unknown, fallback = false): boolean {
  if (typeof val === "boolean") return val;
  if (val === 1 || val === "1" || val === "true") return true;
  if (val === 0 || val === "0" || val === "false") return false;
  return fallback;
}

function asArray(val: unknown): unknown[] {
  return Array.isArray(val) ? val : [];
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
    if (typeof focusRec.cabinet_code === "string" && focusRec.cabinet_code) focus.cabinet_code = focusRec.cabinet_code;
    if (typeof focusRec.rtu_code === "string" && focusRec.rtu_code) focus.rtu_code = focusRec.rtu_code;
    if (typeof focusRec.pole_code === "string" && focusRec.pole_code) focus.pole_code = focusRec.pole_code;
    if (typeof focusRec.target === "string" && focusRec.target) focus.target = focusRec.target;
    if (focusRec.target_type === "street" || focusRec.target_type === "pole") focus.target_type = focusRec.target_type;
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

  return {
    source_mode: data.source_mode === "demo" ? "demo" : "live",
    live_control: asBool(data.live_control, false),
    clock: {
      date: asStr(clock.date, ""),
      sunrise: asStr(clock.sunrise, "07:15"),
      sunset: asStr(clock.sunset, "17:53"),
      is_daytime_cut: asBool(clock.is_daytime_cut, false),
    },
    scale: {
      roads: asNum(scale.roads, 0),
      cabinets: asNum(scale.cabinets, 0),
      rtus_total: asNum(scale.rtus_total, asNum(scale.cabinets, 0)),
      rtus_online: asNum(scale.rtus_online, 0),
      rtus_offline: asNum(scale.rtus_offline, 0),
      rtus_disabled: asNum(scale.rtus_disabled, 0),
      poles: asNum(scale.poles, 0),
      lamps: asNum(scale.lamps, 0),
      rated_kw: asNum(scale.rated_kw, 0),
      active_plans: asNum(scale.active_plans, 0),
    },
    kpis: {
      open_rate_pct: asNum(kpis.open_rate_pct, 0),
      online_rate_pct: asNum(kpis.online_rate_pct, 0),
      report_date: asStr(kpis.report_date, ""),
      raw_alarms: asNum(kpis.raw_alarms, 0),
      root_cause_clusters: asNum(kpis.root_cause_clusters, 0),
      isolated_faults: asNum(kpis.isolated_faults, 0),
      noise_reduction_pct: asNum(kpis.noise_reduction_pct, 0),
      saving_potential_kwh_month: asNum(kpis.saving_potential_kwh_month, 0),
    },
    insights,
  };
}

export function normalizeTopology(raw: unknown): CanvasTopologyResponse {
  const data = asRecord(raw);
  const selected = asRecord(data.selected);
  const chain = asRecord(data.causal_chain);

  const streets = asArray(data.streets).map((item, idx): CanvasStreetOption => {
    const rec = asRecord(item);
    return {
      street_id: asStr(rec.street_id, `st-${idx}`),
      street_name: asStr(rec.street_name),
      pole_count: asNum(rec.pole_count, 0),
      lamp_count: asNum(rec.lamp_count, 0),
      open_rate_pct: asNum(rec.open_rate_pct, 0),
    };
  });

  const cabinets = asArray(data.cabinets).map((item, idx): CanvasCabinetNode => {
    const rec = asRecord(item);
    const rawStatus = asStr(rec.status, "online");
    const alarmCount = asNum(rec.alarm_count, 0);
    const hasDownstreamPoles = rec.downstream_poles !== undefined && rec.downstream_poles !== null;
    const hasDownstreamFaults = rec.downstream_faults !== undefined && rec.downstream_faults !== null;
    const downstreamPoles = hasDownstreamPoles ? asNum(rec.downstream_poles, 0) : undefined;
    const downstreamFaults = hasDownstreamFaults ? asNum(rec.downstream_faults, 0) : undefined;
    const status: CanvasCabinetNode["status"] =
      rawStatus === "offline"
      || rawStatus === "disabled"
      || rawStatus === "alarm"
      || rawStatus === "downstream_warn"
        ? rawStatus
        : alarmCount === 0 && (downstreamFaults ?? 0) > 0
          ? "downstream_warn"
          : "online";
    return {
      cabinet_id: asStr(rec.cabinet_id, `cab-${idx}`),
      cabinet_code: asStr(rec.cabinet_code, asStr(rec.rtu_code)),
      rtu_id: asStr(rec.rtu_id),
      rtu_code: asStr(rec.rtu_code, asStr(rec.cabinet_code)),
      name: asStr(rec.name, asStr(rec.cabinet_code)),
      road: asStr(rec.road),
      lng: asNum(rec.lng, 0),
      lat: asNum(rec.lat, 0),
      status,
      u_a: asNum(rec.u_a, 0),
      u_b: asNum(rec.u_b, 0),
      u_c: asNum(rec.u_c, 0),
      i_a: asNum(rec.i_a, 0),
      i_b: asNum(rec.i_b, 0),
      i_c: asNum(rec.i_c, 0),
      alarm_count: alarmCount,
      cop_date: asStr(rec.cop_date),
      ...(downstreamPoles !== undefined ? { downstream_poles: downstreamPoles } : {}),
      ...(downstreamFaults !== undefined ? { downstream_faults: downstreamFaults } : {}),
    };
  });

  const poles = asArray(data.poles).map((item, idx): CanvasPoleNode => {
    const rec = asRecord(item);
    const rawStatus = asStr(rec.status, "lit");
    const status = rawStatus === "unlit" || rawStatus === "alarm" || rawStatus === "daytime_off"
      ? rawStatus
      : "lit";
    const arms = asArray(rec.arms).map((arm): CanvasPoleArm => {
      const a = asRecord(arm);
      return {
        effect: asStr(a.effect, "主道灯"),
        rated_w: asNum(a.rated_w, 0),
        active_w: asNum(a.active_w, 0),
        switch_on: asBool(a.switch_on, false),
        dimming: asNum(a.dimming, 100),
      };
    });
    return {
      pole_id: asStr(rec.pole_id, `pole-${idx}`),
      pole_code: asStr(rec.pole_code, `杆-${idx + 1}`),
      road: asStr(rec.road),
      cabinet_code: asStr(rec.cabinet_code),
      lng: asNum(rec.lng, 0),
      lat: asNum(rec.lat, 0),
      status,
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

  return {
    streets,
    selected: {
      road: asStr(selected.road),
      cabinet_code: asStr(selected.cabinet_code),
      search: asStr(selected.search),
    },
    cabinets,
    poles,
    causal_chain: {
      verdict_level: asStr(chain.verdict_level, "healthy"),
      verdict_title: asStr(chain.verdict_title, "供电拓扑链路研判就绪"),
      verdict_detail: asStr(chain.verdict_detail),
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
    const targetType = rec.target_type === "pole" ? "pole" : "street";
    const value = asStr(rec.value);
    return {
      target_type: targetType,
      value,
      label: asStr(rec.label, value),
      poles: asNum(rec.poles, 0),
      lamps: asNum(rec.lamps, 0),
    };
  });

  const relays = asArray(data.relays).map((item, idx): CanvasControlRelay => {
    const rec = asRecord(item);
    return {
      rtu_code: asStr(rec.rtu_code),
      relay_no: asNum(rec.relay_no, idx + 1),
      name: asStr(rec.name, `支路${idx + 1}`),
      state: asStr(rec.state, "合闸"),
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

  return {
    targets,
    selected_target: {
      target_type: sel.target_type === "pole" ? "pole" : "street",
      target: asStr(sel.target, targets[0]?.value ?? ""),
      poles: asNum(sel.poles, 0),
      main_lamps: asNum(sel.main_lamps, 0),
      main_kw: asNum(sel.main_kw, 0),
      aux_lamps: asNum(sel.aux_lamps, 0),
      aux_kw: asNum(sel.aux_kw, 0),
      other_lamps: asNum(sel.other_lamps, 0),
      other_kw: asNum(sel.other_kw, 0),
    },
    relays,
    existing_plans: existingPlans,
    simulation: {
      sunrise: asStr(sim.sunrise, "07:15"),
      sunset: asStr(sim.sunset, "17:53"),
      is_daytime_cut: asBool(sim.is_daytime_cut, false),
      nightly_saved_kwh: asNum(sim.nightly_saved_kwh, 0),
      monthly_saved_kwh: asNum(sim.monthly_saved_kwh, 0),
      monthly_saved_cny: asNum(sim.monthly_saved_cny, 0),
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
  if (stage === "applied") {
    const res = asRecord(data.result);
    const status = res.status === "failed" || res.status === "conflict" ? res.status : "applied";
    return {
      stage: "applied",
      ...(data.proposal ? { proposal: normalizeProposal(data.proposal) } : {}),
      result: {
        status,
        message: asStr(res.message, "指令已记录"),
        receipt_code: typeof res.receipt_code === "string" && res.receipt_code ? res.receipt_code : null,
        executed_at: asNum(res.executed_at, Math.floor(Date.now() / 1000)),
        affected: asNum(res.affected, 0),
      },
      rehearsal: asBool(data.rehearsal, true),
    };
  }
  return {
    stage: "prepared",
    proposal: normalizeProposal(data.proposal),
  };
}

export function normalizeAlarms(raw: unknown): CanvasAlarmsResponse {
  const data = asRecord(raw);
  const funnel = asRecord(data.funnel);
  const clusters = asArray(data.clusters).map((item, idx): CanvasAlarmCluster => {
    const rec = asRecord(item);
    const rawKind = asStr(rec.kind, "cabinet");
    const kind = rawKind === "lamp" || rawKind === "recovered" ? rawKind : "cabinet";
    const rawSev = asStr(rec.severity, "medium");
    const severity = rawSev === "critical" || rawSev === "high" || rawSev === "recovered" ? rawSev : "medium";
    return {
      event_id: asStr(rec.event_id, `EV-${idx + 1}`),
      kind,
      severity,
      title: asStr(rec.title),
      road: asStr(rec.road),
      device_code: asStr(rec.device_code),
      raw_count: asNum(rec.raw_count, 1),
      evidence: asStr(rec.evidence),
      sample_poles: asArray(rec.sample_poles).map((p) => asStr(p)).filter(Boolean),
      recovered: asBool(rec.recovered, kind === "recovered"),
      disposed: asBool(rec.disposed, false),
      disposed_at: typeof rec.disposed_at === "string" ? rec.disposed_at : null,
    };
  });

  return {
    funnel: {
      raw_total: asNum(funnel.raw_total, 0),
      daytime_or_transient_filtered: asNum(funnel.daytime_or_transient_filtered, 0),
      chronic_comm_offline: asNum(funnel.chronic_comm_offline, 0),
      self_recovered: asNum(funnel.self_recovered, 0),
      clustered_lamp_alarms: asNum(funnel.clustered_lamp_alarms, 0),
      active_clusters: asNum(funnel.active_clusters, 0),
      isolated_faults: asNum(funnel.isolated_faults, 0),
    },
    clusters,
  };
}

export function normalizeAlarmsDispose(raw: unknown): CanvasAlarmsDisposeResponse {
  const data = asRecord(raw);
  return {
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
    return {
      road: asStr(rec.road),
      poles: asNum(rec.poles, 0),
      open_rate_pct: asNum(rec.open_rate_pct, 0),
      online_rate_pct: asNum(rec.online_rate_pct, 0),
      unlit_count: asNum(rec.unlit_count, 0),
      status: rawStatus === "critical" || rawStatus === "warn" ? rawStatus : "ok",
    };
  });

  const energyAnomalies = asArray(data.energy_anomalies).map((item): CanvasEnergyAnomalyRow => {
    const rec = asRecord(item);
    const rawFlag = asStr(rec.flag, "normal");
    return {
      rtu_code: asStr(rec.rtu_code),
      name: asStr(rec.name, asStr(rec.rtu_code)),
      road: asStr(rec.road),
      prev_avg_kwh: asNum(rec.prev_avg_kwh, 0),
      latest_kwh: asNum(rec.latest_kwh, 0),
      delta_pct: asNum(rec.delta_pct, 0),
      flag: rawFlag === "drop" || rawFlag === "spike" ? rawFlag : "normal",
    };
  });

  const healthCards = asArray(data.health_cards).map((item, idx): CanvasHealthCard => {
    const rec = asRecord(item);
    return {
      node: asStr(rec.node, `node-${idx}`),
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
    healthDetail = {
      node: asStr(dRec.node),
      title: asStr(dRec.title),
      columns,
      rows,
    };
  }

  return {
    rate_ranking: rateRanking,
    energy_anomalies: energyAnomalies,
    health_cards: healthCards,
    health_detail: healthDetail,
  };
}

export function normalizeExportXlsx(raw: unknown): CanvasExportXlsxResponse {
  const data = asRecord(raw);
  return {
    filename: asStr(data.filename, "贺州照明现场导出单.xlsx"),
    mime_type: asStr(
      data.mime_type,
      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
    base64: asStr(data.base64),
    row_count: asNum(data.row_count, 0),
  };
}
