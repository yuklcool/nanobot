import "@testing-library/jest-dom/vitest";
import { gzipSync } from "node:zlib";
import L from "leaflet";
import { Profiler, useState } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import manifest from "../../../../nanobot/openui/generated/chat-library.json";
import {
  openUICapability,
  parseSmartLightCanvasFocus,
} from "../../../../packages/client-events/openui";
import { useHasOpenSidebarPanel } from "../../components/ui/sidebar-panel";
import { ToastProvider } from "../../components/ui/toast";
import { ThreadShell } from "../../components/thread/ThreadShell";
import { NanobotClient } from "../../lib/nanobot-client";
import { ClientProvider } from "../../providers/ClientProvider";
import { NoiseGovernancePanel } from "../../smartlight/NoiseGovernancePanel";
import { NoiseCardDetails } from "../../smartlight/NoiseCardDetails";
import { TrendChartsPanel } from "../../smartlight/TrendChartsPanel";
import { WorkOrderDrawer } from "../../smartlight/WorkOrderDrawer";
import { AlarmsFunnelView } from "../../smartlight/AlarmsFunnelView";
import { PolePatrolDrawer } from "../../smartlight/PolePatrolDrawer";
import { BriefingView } from "../../smartlight/BriefingView";
import { CabinetHistoryDrawer } from "../../smartlight/CabinetHistoryDrawer";
import { CabinetWiringDiagram } from "../../smartlight/CabinetWiringDiagram";
import { CircuitGovernanceDrawer } from "../../smartlight/CircuitGovernanceDrawer";
import { CoordGovernanceDrawer } from "../../smartlight/CoordGovernanceDrawer";
import { ControlSimulatorView } from "../../smartlight/ControlSimulatorView";
import { CityPlansTimelinePanel } from "../../smartlight/CityPlansTimelinePanel";
import { EnergyAuditView } from "../../smartlight/EnergyAuditView";
import { GovernanceCenterDrawer } from "../../smartlight/GovernanceCenterDrawer";
import { LeafletMapCanvas } from "../../smartlight/LeafletMapCanvas";
import { normalizeExportXlsx, normalizeWorkBoard, type CanvasAlarmFilter, type GovernanceOverview } from "../../smartlight/types";
import {
  TILE_SIZE,
  buildSequentialCableRoutes,
  cabinetFillColor,
  computeAutoFitView,
  getPoleMarkerStyle,
  latToWorldPx,
  lngToWorldPx,
  poleFillColor,
  worldPxToLat,
  worldPxToLng,
} from "../../smartlight/SlippyMapCanvas";
import { createLabelGrid, isUnmonitoredPole, poleStatusLabel } from "../../smartlight/map-geometry";
import { cabinetIconSvg, poleFarIconSvg, poleNearIconSvg, resolveCabinetVisualKind, resolvePoleVisualKind } from "../../smartlight/map-icons";
import { TopologySpatialView } from "../../smartlight/TopologySpatialView";
import { normalizeAlarms, normalizeAudit, normalizeBriefing, normalizeControlAct, normalizeControlSim, normalizeTopology, normalizeTrends, withCoordinates, type CanvasTopologyResponse, type CoordAction } from "../../smartlight/types";

class MockCanvasSocket {
  static instances: MockCanvasSocket[] = [];
  readyState = 1;
  sent: Array<Record<string, unknown>> = [];
  onopen: (() => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: ((ev?: { code?: number }) => void) | null = null;
  autoRespond: ((action: string, payload: Record<string, unknown>) => unknown) | null = null;

  constructor() {
    MockCanvasSocket.instances.push(this);
  }

  send(raw: string) {
    const frame = JSON.parse(raw) as Record<string, unknown>;
    this.sent.push(frame);
    if (frame.type === "webui_request" && typeof frame.action === "string" && this.autoRespond) {
      const action = frame.action;
      const requestId = String(frame.request_id);
      const payload = (frame.payload as Record<string, unknown>) ?? {};
      if (action.startsWith("smartlight.canvas.")) {
        const result = this.autoRespond(action, payload);
        queueMicrotask(() => {
          this.push({
            event: "webui_response",
            request_id: requestId,
            ok: true,
            result,
          });
        });
      }
    }
  }

  push(payload: unknown) {
    this.onmessage?.({ data: JSON.stringify(payload) } as MessageEvent);
  }

  close() {
    this.readyState = 3;
    this.onclose?.();
  }
}

function fixtureNoiseGroups(applied = false, key = "dimming", count = 2) {
  const keys = { dimming: ["under05", "rating"], ledger: ["empty_circuit", "overcurrent_mismatch"],
    switch_window: ["contactor_timing", "timing"], lit_stale: ["lit_stale"],
    early_shutoff: ["early_shutoff"], sunrise_daylit: ["sunrise_daylit"], orphan_ledger: ["orphan_ledger"] };
  return Object.entries(keys).map(([group_key, rule_keys]) => {
    const total = group_key === key ? count : 0;
    const periodic = total > 1 && key === "dimming" ? 1 : 0;
    const keep_items = group_key === "dimming" ? [{ event_id: "LAMP-K", title: "建设路088 / 欠流报警",
      road: "建设路", pole_code: "建设路088", device_code: "建设路088", rtu_code: "07740028",
      evidence: "带电但实测功率为零", reason: "未通过亮灯核验，保留维修" }] : [];
    return { group_key, rule_keys, can_count: total, applied, applied_count: applied ? total : 0,
      pending_count: applied ? 0 : total, active_count: total - periodic, periodic_count: periodic,
      keep_count: keep_items.length, keep_items };
  });
}

function createFixtureRpcResponder() {
  let calibrated = false;
  let recoveredDisposed = false;
  let singleClusterDisposed = false;
  let revision = 0;
  let order: Record<string, unknown> | null = null;
  let memo: Record<string, unknown> | null = null;
  let configured = false;

  const buildAlarms = () => {
    const activeClusters = singleClusterDisposed ? 65 : 66;
    const isolatedFaults = 100;
    return {
      snapshot_id: "f".repeat(32),
      funnel: {
        raw_total: 1209,
        daytime_or_transient_filtered: 71,
        disabled_excluded: 22,
        recent_offline: 49,
        archived_active: singleClusterDisposed ? 53 : 0,
        chronic_comm_offline: 398,
        self_recovered: 120,
        clustered_lamp_alarms: singleClusterDisposed ? 400 : 452,
        plan_total: 2, plan_calibrated: calibrated ? 2 : 0, unrated_boxes: 127, unrated_disabled: 2,
        active_clusters: activeClusters,
        isolated_faults: isolatedFaults,
        actionable_events: activeClusters + isolatedFaults,
      },
      noise_groups: fixtureNoiseGroups(calibrated).map(g => ({ ...g, applied: g.group_key === "dimming" && calibrated })),
      plan_rules: [
        { rule_key: "under05", active: 1, periodic: 0, calibrated },
        { rule_key: "rating", active: 0, periodic: 1, calibrated },
        { rule_key: "timing", active: 0, periodic: 0, calibrated: false },
      ],
      clusters: [
        {
          event_id: "CAB-07740084",
          lng: 111.552, lat: 24.413,
          kind: "cabinet",
          severity: "critical",
          title: "桃源路1#箱 (RTU 07740084) 支路1-2回路欠电流致下游111盏连片未亮",
          road: "桃源路",
          focus_road: "桃源路",
          device_code: "07740084",
          rtu_code: "07740084",
          raw_count: 53,
          evidence: "三相电压228V正常，支路1/2 relay_enabled=0 且电流0.0A",
          sample_poles: ["桃源路001", "桃源路002"],
          recovered: false,
          disposed: singleClusterDisposed,
          disposed_at: singleClusterDisposed ? "2026-12-26T06:00:00Z" : null,
        },
        {
          event_id: "LAMP-AL001",
          kind: "lamp",
          severity: "high",
          title: "爱莲西路001 主道灯满亮功率严重衰减",
          road: "爱莲西路",
          focus_road: "爱莲西路",
          device_code: "爱莲西路001",
          raw_count: 1,
          evidence: "额定220W实测8.59W",
          sample_poles: ["爱莲西路001"],
          recovered: false,
          disposed: false,
          disposed_at: null,
        },
        {
          event_id: "REC-07740012",
          kind: "recovered",
          severity: "recovered",
          title: "八达路3#配电箱 疑似漏电",
          road: "八达路3#配电箱",
          focus_road: "八达路",
          device_code: "07740012",
          rtu_code: "07740012",
          raw_count: 12,
          evidence: "00:00后电压稳定恢复至229V",
          sample_poles: [],
          recovered: true,
          disposed: recoveredDisposed,
          disposed_at: recoveredDisposed ? "2026-12-26T06:01:00Z" : null,
        },
        { event_id: "PLAN-A", kind: "plan_false", rule_key: "under05", periodic: false, title: "测试路003 欠流报警",
          device_code: "测试路003", has_pole: true, sample_poles: ["测试路003"], evidence: "实测 33W" },
        { event_id: "PLAN-B", kind: "plan_false", rule_key: "rating", periodic: true, title: "桃源路 回路欠电流",
          device_code: "07740084", has_pole: false, rtu_code: "07740084" },
      ],
    };
  };

  return (action: string, payload: Record<string, unknown>): unknown => {
    switch (action) {
      case "smartlight.canvas.governance_act":
        configured = payload.action === "apply_all_recommended";
        return { changed: true };
      case "smartlight.canvas.governance_overview": {
        const counts = { original: 3, automatic: configured ? 0 : 2, applied: configured ? 2 : 0,
          manual: 1, saved: configured ? 2 : 0 };
        return { pending_noise: 0, domains: [{ ...counts, title: "灯杆坐标补录", domain: "coords", note: "需地图选点 1 杆" }],
          totals: counts, recent: [], comparisons: [{ title: "待定位灯杆", before: 3, after: configured ? 1 : 3 }] };
      }
      case "smartlight.canvas.coords_preview":
        return { items: [], roads: [], summary: { original: 0, filled: 0, suggested: 0, remaining: 0, manual: 0 } };
      case "smartlight.canvas.briefing": {
        const activeClusters = singleClusterDisposed ? 65 : 66;
        return {
          source_mode: "live",
          alarm_snapshot_id: "a".repeat(32),
          live_control: false,
          clock: {
            date: "2026-12-26",
            sunrise: "07:15",
            sunset: "17:53",
            is_daytime_cut: true,
          },
          scale: {
            roads: 96,
            registered_roads: 99,
            cabinets: 131,
            rtus_total: 131,
            rtus_online: 128,
            rtus_offline: 1,
            rtus_disabled: 2,
            poles: 6276,
            lamps: 11454,
            rated_kw: 1227.05,
            active_plans: 26,
            expiring_plans: 3,
          },
          kpis: {
            open_rate_pct: 98.52,
            online_rate_pct: 91.1,
            report_date: "2026-12-25",
            raw_alarms: 1209,
            root_cause_clusters: activeClusters,
            isolated_faults: 100,
            actionable_events: activeClusters + 100,
            noise_reduction_pct: 86.3,
            saving_potential_kwh_month: 4860,
          },
          health_summary: { score: 78, checked: 27, total: 28, grade: "良好",
            dimensions: [{ category: "safety", score: 78, checked: 6, total: 7 }] },
          insights: [
            {
              id: "ins-1",
              level: "critical",
              badge: "紧急根因",
              title: "桃源路 RTU 07740084 回路欠流致连片不亮",
              detail: "下游111盏灯同步未亮，根因锁定配电箱支路未吸合",
              target_tab: "topology",
              focus: { road: "桃源路", cabinet_code: "07740084" },
              ask_prompt: "帮我排查桃源路昨晚为什么大面积不亮",
            },
            {
              id: "ins-2",
              level: "saving",
              badge: "AI节能",
              title: "潇贺大道西段下半夜辅道可调光至40%",
              detail: "预计每晚省电 162 kWh",
              target_tab: "control",
              focus: { target_type: "street", target: "潇贺大道西段", main_dimming: 60, aux_dimming: 40 },
              ask_prompt: "帮我测算潇贺大道西段下半夜分臂调光节能收益",
            },
            {
              id: "ins-3",
              level: "subhealth",
              badge: "亚健康",
              title: "爱莲西路001 满亮实测功率严重衰减",
              detail: "额定220W实测8.59W，疑似驱动老化",
              target_tab: "audit",
              focus: { health_node: "power_deviation" },
              ask_prompt: "列出满亮有功功率严重偏离额定值的亚健康灯杆",
            },
          ],
        };
      }

      case "smartlight.canvas.topology": {
        const road = String(payload.road ?? "桃源路");
        return {
          window_mode: payload.window_mode ?? "realtime",
          replay_window_label: payload.window_mode === "last_night" ? "2026-12-29 20:00~22:30" : "",
          scope_mode: payload.scope_mode === "cabinet" ? "cabinet" : "road",
          streets: [
            {
              street_id: "s1",
              street_name: "桃源路",
              pole_count: 116,
              lamp_count: 232,
              open_rate_pct: 0.0,
              live_fault_poles: 1,
              live_lit_poles: 115,
            },
            {
              street_id: "s2",
              street_name: "景观大道",
              pole_count: 262,
              lamp_count: 578,
              open_rate_pct: 99.1,
              live_fault_poles: 2,
            },
            {
              street_id: "s3",
              street_name: "星光路",
              pole_count: 76,
              lamp_count: 124,
              open_rate_pct: 100.0,
              live_fault_poles: 7,
            },
          ],
          selected: {
            road,
            cabinet_code: String(payload.cabinet_code ?? "07740084"),
            search: String(payload.search ?? ""),
            scope_mode: payload.scope_mode === "cabinet" ? "cabinet" : "road",
          },
          cabinets: [
            {
              cabinet_id: "cab-84",
              cabinet_code: "0084",
              rtu_id: "rtu-84",
              rtu_code: "07740084",
              name: "桃源路1#配电箱",
              road,
              lng: 111.552,
              lat: 24.413,
              status: "alarm",
              u_a: 228.1,
              u_b: 229.0,
              u_c: 227.5,
              i_a: 0.0,
              i_b: 12.3,
              i_c: 11.8,
              alarm_count: 2,
              cop_date: "2026-12-25 23:45:00",
            },
          ],
          poles: [
            {
              pole_id: "p-al001",
              pole_code: "爱莲西路001",
              road,
              cabinet_code: "07740084",
              lng: 111.556,
              lat: 24.416,
              status: "lit_alarm",
              is_lit: true,
              voltage: 225.8,
              current_a: 0.04,
              power_w: 8.59,
              arms: [
                { effect: "主道灯", rated_w: 220, active_w: 8.59, restored: true, energized: true, switch_on: true, dimming: 100 },
                { effect: "辅道灯", rated_w: 90, active_w: 88.2, switch_on: true, dimming: 100 },
              ],
            },
          ],
          causal_chain: {
            verdict_level: "cabinet_root_cause",
            verdict_title: `AI 判定：${road} 0084箱支路1-2未吸合致连片失电`,
            verdict_detail: "三相进线228V正常，无需逐杆换灯，优先检修配电箱接触器",
            nodes: [
              { layer: "道路", title: road, subtitle: "116杆", status: "warn" },
              { layer: "配电箱", title: "0084 桃源路1#", subtitle: "进线228V正常", status: "ok" },
              { layer: "集中器RTU", title: "07740084", subtitle: "4G通信在线", status: "ok" },
              { layer: "继电器支路", title: "支路1 / 支路2", subtitle: "relay_enabled=0 欠流", status: "fault" },
              { layer: "支路开关", title: "交流接触器K1", subtitle: "未吸合反馈", status: "fault" },
              { layer: "出线回路", title: "回路1~4", subtitle: "全程0.0A", status: "fault" },
              { layer: "路灯杆", title: "桃源路001~116", subtitle: "111杆受影响", status: "warn" },
              { layer: "单灯控制器", title: "NB单灯终端", subtitle: "上线率95.08%", status: "ok" },
              { layer: "灯头光源", title: "双臂LED模组", subtitle: "灯具本体完好", status: "ok" },
            ],
          },
        };
      }

      case "smartlight.canvas.control_sim": {
        const target = String(payload.target ?? "景观大道");
        const targetType =
          payload.target_type === "pole" || payload.target_type === "cabinet"
            ? payload.target_type
            : "street";
        const mainDim = typeof payload.main_dimming === "number" ? payload.main_dimming : 100;
        const auxDim = typeof payload.aux_dimming === "number" ? payload.aux_dimming : 50;
        return {
          targets: [
            { target_type: "street", value: "景观大道", label: "景观大道（262杆 / 578灯）", poles: 262, lamps: 578 },
            { target_type: "street", value: "潇贺大道西段", label: "潇贺大道西段（452杆 / 769灯）", poles: 452, lamps: 769 },
          ],
          cabinets: [
            {
              target_type: "cabinet",
              value: "07740088",
              label: "0088 城东公园（29杆 / 58灯）",
              poles: 29,
              lamps: 58,
              road: "星光路",
            },
          ],
          selected_target: {
            target_type: targetType,
            target,
            poles: targetType === "pole" ? 1 : targetType === "cabinet" ? 29 : 262,
            main_lamps: targetType === "pole" ? 1 : targetType === "cabinet" ? 29 : 262,
            main_kw: targetType === "pole" ? 0.22 : targetType === "cabinet" ? 4.35 : 39.03,
            aux_lamps: targetType === "pole" ? 1 : targetType === "cabinet" ? 29 : 262,
            aux_kw: targetType === "pole" ? 0.09 : targetType === "cabinet" ? 2.61 : 38.97,
            other_lamps: 54,
            other_kw: 8.04,
          },
          relays: [
            { rtu_code: "07740002", relay_no: 1, name: "主道支路", state: "合闸", protected_24h: false },
            { rtu_code: "07740002", relay_no: 6, name: "公安监控外接电", state: "合闸", protected_24h: true },
          ],
          existing_plans: [
            { plan_name: "4景观大道22点关辅道", steps_summary: "22:00辅道50% -> 23:58关辅道" },
          ],
          simulation: {
            sunrise: "07:15",
            sunset: "17:53",
            is_daytime_cut: true,
            nightly_saved_kwh: 142.5,
            monthly_saved_kwh: 4275.0,
            monthly_saved_cny: 3334.5,
            incremental_saving_kwh_month: 1280.0,
            full_baseline_saving_kwh_month: 4275.0,
            curve: [
              { time: "17:53", main_pct: 100, aux_pct: 100 },
              { time: "22:30", main_pct: mainDim, aux_pct: auxDim },
              { time: "07:15", main_pct: 0, aux_pct: 0 },
            ],
          },
          live_control: false,
        };
      }

      case "smartlight.canvas.control_act": {
        const step = String(payload.step);
        if (step === "prepare") {
          return {
            stage: "prepared",
            proposal: {
              operation_id: "a".repeat(32),
              kind: "lamp.control",
              title: `${String(payload.target)} 分臂节能调光`,
              summary: "主道保持照明，辅道下半夜节能调光，支路6外接电已锁定保护",
              target_count: 524,
              risk: "medium",
              warnings: ["支路6 (24h外接监控电源) 已自动豁免"],
              targets: [{ label: String(payload.target), detail: "主道262盏 + 辅道262盏" }],
              source_mode: "live",
            },
          };
        }
        if (step === "confirm") {
          return {
            stage: "applied",
            rehearsal: true,
            result: {
              status: "applied",
              message: "模拟记录已生成（未开启现场控灯权限，未操作现场设备）",
              receipt_code: "HZ-REHEARSAL-8801",
              executed_at: 1_766_728_800,
              affected: 524,
            },
          };
        }
        return {
          stage: "reverted",
          message: "已取消临时调光，恢复按《4景观大道22点关辅道》自主运行",
        };
      }

      case "smartlight.canvas.work_orders":
        return { orders: order ? [order] : [], counts: { pending: Number(order?.status === "pending"),
          in_progress: Number(order?.status === "in_progress") }, notes: memo ? [memo] : [] };
      case "smartlight.canvas.work_order_act":
        order = { status: "pending", crew: "待指派", suggested_parts: "交流接触器", ...order, ...payload,
          order_id: "WO-20261228-001", revision: ++revision };
        return { order };
      case "smartlight.canvas.shift_note_act":
        memo = payload.action === "delete" ? null : payload.action === "toggle_pin"
          ? { ...memo, pinned: true } : { ...payload, note_id: "m1" };
        return { note: memo };
      case "smartlight.canvas.alarms":
        if (payload.accept_gzip) return { gzip_base64: gzipSync(JSON.stringify(buildAlarms())).toString("base64") };
        return buildAlarms();

      case "smartlight.canvas.alarms_calibrate":
        calibrated = payload.action === "calibrate";
        return buildAlarms();

      case "smartlight.canvas.alarms_dispose":
        if (payload.recovered_only) {
          recoveredDisposed = true;
          return { disposed_count: 1, raw_archived: 12, alarms: buildAlarms() };
        }
        singleClusterDisposed = true;
        return { disposed_count: 1, raw_archived: 53, alarms: buildAlarms() };

      case "smartlight.canvas.pole_patrol": {
        const p = { cop_date: "2026-12-29 00:10:14", switch_on: true, dimming: 50, voltage_v: 225.9,
          current_a: 0.15, active_w: 32.19, power_factor: 0.95, event_kind: "alarm", event_tag: "欠流报警触发" };
        const old = { ...p, cop_date: "2026-11-17 05:14:06" };
        return { ...payload, road: "测试路", cabinet_code: "0044", cabinet_name: "爱民南路", verdict_tone: "warn",
          verdict_text: "电流低于阈值，仍有亮灯记录。", past_alarms: [], alarms: singleClusterDisposed ? [] : [{
            alarm_id: "A", event_id: payload.pole_code === "测试路003" ? "PLAN-A" : "LAMP-AL001",
            name: "欠流报警", archivable: true, first_at: "2026-11-17 05:18:14", last_at: p.cop_date,
            alone_lamp_id: "second", effect: "辅道灯", trigger_points: [old], nearest_point_ts: p.cop_date,
            tag: "调光引起低电流", trigger_snapshot: "调光 50%", reason: "请核对阈值",
          }], arms: [{ alone_lamp_id: "first", effect: "主道灯", rated_w: 200, points: [] },
            { alone_lamp_id: "second", effect: "辅道灯", rated_w: 60,
              points: [p, { ...p, cop_date: "2026-12-29 00:25:14", event_kind: "normal", event_tag: "" }] }] };
      }

      case "smartlight.canvas.plans_overview":
        return {
          sunset: "18:00", sunrise: "06:30", disabled: 2, expired: 1,
          total_roads: 2, covered_roads: 1, total_lamps: 200, covered_lamps: 150, potential_kwh: 240,
          plans: [{ plan_id: "p", name: "双臂优化", roads: ["景观大道"], overlap_roads: ["景观大道"],
            days_left: 0, verification: { same: 60, different: 5, uncertain: 80 },
            end_date: "2026-12-31", expiring: true, effects: ["辅道灯"], lamps: 150, poles: 150,
            segments: [{ minutes: 240, brightness: 100 }, { minutes: 510, brightness: 0 }],
            steps: [{ time: "22:00", action: "关灯", effects: ["辅道灯"], sides: ["北侧"], lamps: 150 }] }],
          gaps: [{ road: "潇贺大道西段", unmatched: true, online: 25, controllers: 25, main_lamps: 25, aux_lamps: 25, poles: 25, kw: 4 }],
        };
      case "smartlight.canvas.cabinet_matrix":
      case "smartlight.canvas.global_search":
        return {
          window_mode: payload.window_mode ?? "realtime",
          replay_window_label: payload.window_mode === "last_night" ? "2026-12-29 20:00~22:30" : "",
          streets: [{ road: "桃源路", fault_poles: 3, pole_count: 110, open_rate_pct: 98 }],
          cabinets: [
            { cabinet_code: "0084", rtu_code: "07740084", name: "桃源路箱", status: "alarm", lng: 111.552, lat: 24.413, coord_valid: true, roads: ["宝泉巷"], alarm_count: 1,
              total_current_a: 0, outgoing_a: 35.56, imbalance_status: "进线为零，支路出线有电流" },
            { cabinet_code: "0031", rtu_code: "07740031", name: "城南箱", status: "healthy", total_current_a: 45 },
          ],
          poles: [
            { pole_code: "爱莲西路001", road: "爱莲西路", status: "lit_alarm" },
            { pole_code: "建设路009", road: "建设路", status: "unlit", sub_status: "off_with_power" },
            { pole_code: "光明大道030", road: "光明大道", status: "unlit", sub_status: "invalid_reading" },
            { pole_code: "永丰路001", road: "永丰路", status: "unmonitored" },
          ],
          alarms: buildAlarms().clusters.slice(0, 1),
        };
      case "smartlight.canvas.trends": {
        const days = Array.from({ length: 14 }, (_, i) => ({
          day: "2026-12-" + (i + 10), open_pct: 98, online_pct: 90 + i / 2, missing: 1,
          kwh: i === 12 ? null : i === 13 ? 0 : 12,
        }));
        return payload.cabinet_code ? {
          name: "前进路1#箱", rtu_code: payload.cabinet_code, days: days.slice(-7), baseline_kwh: 12, baseline_days: 7,
          hours: Array.from({ length: 48 }, (_, i) => ({
            hour: "2026-12-" + (21 + Math.floor(i / 24)) + " " + String(i % 24).padStart(2, "0") + ":00",
            a: i === 1 ? null : i, b: 2, c: 1, leak_ma: i === 0 ? null : 0, over_limit: i === 2,
          })),
          notes: ["A 相峰值 47 A"],
        } : { days, week_change: { open_pct: -0.5 } };
      }
      case "smartlight.canvas.audit":
        return {
          rate_ranking: [
            { road: "桃源路", poles: 116, open_rate_pct: 0.0, online_rate_pct: 95.08, unlit_count: 111, status: "critical" },
            { road: "景观大道", poles: 262, open_rate_pct: 99.1, online_rate_pct: 98.4, unlit_count: 2, status: "ok" },
          ],
          energy_anomalies: [
            {
              rtu_code: "07740046",
              name: "前进路1#箱",
              road: "前进路",
              prev_avg_kwh: 182.4,
              latest_kwh: 49.0,
              delta_pct: -73.1,
              flag: "drop",
            },
            {
              rtu_code: "07740117",
              name: "爱莲湖公园2#AL-Z2",
              road: "永丰路",
              target_date: "2026-12-24", prev_avg_kwh: 215.6,
              latest_kwh: 0.0,
              delta_pct: -100.0,
              flag: "MISSING_METER_UPLOAD",
              has_target_reading: false,
            },
          ],
          health_summary: {
            score: 78, grade: "良好", checked: 27, total: 28, rule: "四维等权平均",
            dimensions: ["safety", "hardware", "meter", "records"].map((category) => ({
              category, title: category === "safety" ? "安全与供电隐患" : category, score: 78, total: 7, checked: category === "safety" ? 6 : 7,
            })),
          },
          health_cards: [
            { node: "pole_coords", title: "灯杆坐标缺失", category: "records", count: configured ? 1 : 3,
              governance_domain: "coords", severity: "low", summary: "缺少坐标" },
            {
              node: "power_deviation", category: "hardware", advice: "核查灯珠模组", deduction: 24,
              title: "满亮有功功率严重偏离额定值",
              count: 1230,
              severity: "high",
              summary: "如爱莲西路001额定220W实测8.59W，疑似驱动老化",
            },
            {
              node: "dimming_zero", category: "safety", available: false,
              title: "关灯后仍有残留电流",
              count: 1611,
              severity: "medium",
              summary: "单灯控制器调光参数被置零",
            },
          ],
          health_detail:
            payload.health_node === "power_deviation"
              ? {
                  node: "power_deviation",
                  title: "满亮有功功率严重偏离额定值明细",
                  total_count: 1230,
                  columns: ["杆号", "道路", "额定功率W", "实测功率W"],
                  rows: [{ 杆号: "爱莲西路001", 道路: "爱莲西路", 额定功率W: 220, 实测功率W: 8.59 }],
                }
              : null,
        };

      case "smartlight.canvas.export_xlsx":
        return {
          filename:
            payload.kind === "subhealth_sheet"
              ? "照明设备隐患整改清单_2026-12-26.xlsx"
              : "照明现场抢修单_2026-12-26.xlsx",
          mime_type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
          base64: "UEsDBA==",
          row_count: 1230,
        };

      default:
        return {};
    }
  };
}

function setupLiveSmartLightClient(options?: { reconnect?: boolean }) {
  const responder = createFixtureRpcResponder();
  const client = new NanobotClient({
    url: "ws://smartlight-canvas-test",
    reconnect: options?.reconnect ?? false,
    socketFactory: () => {
      const sock = new MockCanvasSocket();
      sock.autoRespond = responder;
      return sock as unknown as WebSocket;
    },
  });
  client.connect();
  const socket = MockCanvasSocket.instances.at(-1)!;
  socket.onopen?.();
  socket.push({
    event: "ready",
    chat_id: "hz-chat-1",
    client_id: "browser-1",
    openui: {
      protocol: 1,
      library_hash: manifest.library_hash,
      modes: ["markdown", "auto", "openui"],
      default_mode: "auto",
      smartlight: {
        enabled: true,
        source_mode: "live",
        operations: true,
        canvas: true,
        live_control: false,
      },
    },
  });
  return { client, socket };
}

beforeEach(() => {
  MockCanvasSocket.instances = [];
  localStorage.clear();
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue({
      ok: false,
      status: 404,
      json: async () => ({}),
    }),
  );
  Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: 1440 });
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query.includes("min-width: 1024px"),
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
});

async function downloadCsv(button: HTMLElement, expectedName: string) {
  const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:monitor");
  const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  let filename = "";
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    filename = this.download;
  });
  fireEvent.click(button);
  expect(filename).toBe(expectedName);
  const blob = create.mock.calls[0][0] as Blob;
  expect(blob.type).toContain("text/csv");
  const bytes = await new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(blob);
  });
  expect([...new Uint8Array(bytes, 0, 3)]).toEqual([239, 187, 191]);
  await waitFor(() => expect(revoke).toHaveBeenCalledWith("blob:monitor"));
  return new TextDecoder().decode(bytes).trimEnd().split("\r\n");
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("SmartLight client-events & NanobotClient wire contract", () => {
  it("parses canvas & live_control capability flags and validates smartlight.canvas_focus frames", () => {
    const cap = openUICapability({
      protocol: 1,
      library_hash: manifest.library_hash,
      smartlight: {
        enabled: true,
        source_mode: "live",
        operations: true,
        canvas: true,
        live_control: false,
      },
    });
    expect(cap?.smartlight).toEqual({
      enabled: true,
      source_mode: "live",
      operations: true,
      canvas: true,
      live_control: false,
    });

    expect(
      parseSmartLightCanvasFocus({
        event: "smartlight.canvas_focus",
        chat_id: "chat-42",
        tab: "topology",
        focus: { road: "桃源路", cabinet_code: "07740084", pole_code: "桃源路001" },
        turn_id: "turn-9",
      }),
    ).toEqual({
      event: "smartlight.canvas_focus",
      chat_id: "chat-42",
      tab: "topology",
      focus: { road: "桃源路", cabinet_code: "07740084", pole_code: "桃源路001" },
      turn_id: "turn-9",
    });

    expect(parseSmartLightCanvasFocus({ event: "smartlight.canvas_focus", chat_id: "", tab: "topology" })).toBeNull();
    expect(parseSmartLightCanvasFocus({ event: "smartlight.canvas_focus", chat_id: "c", tab: "unknown" })).toBeNull();
  });

  it("intercepts smartlight.canvas_focus without polluting runObservation and never replays smartlight.* mutations on reconnect", async () => {
    const client = new NanobotClient({
      url: "ws://smartlight-wire",
      reconnect: true,
      socketFactory: () => new MockCanvasSocket() as unknown as WebSocket,
    });
    client.connect();
    const sock1 = MockCanvasSocket.instances.at(-1)!;
    sock1.onopen?.();

    const focusEvents: unknown[] = [];
    const chatEvents: unknown[] = [];
    client.onSmartLightCanvasFocus((ev) => focusEvents.push(ev));
    client.onChat("hz-chat", (ev) => chatEvents.push(ev));

    sock1.push({
      event: "smartlight.canvas_focus",
      chat_id: "hz-chat",
      tab: "alarms",
      focus: { road: "桃源路" },
      turn_id: "turn-1",
    });

    expect(focusEvents).toHaveLength(1);
    expect(chatEvents).toHaveLength(0);
    expect(client.hasUnsettledRun("hz-chat")).toBe(false);

    const pendingPromise = client.requestMutation("smartlight.canvas.control_act", { step: "confirm" });
    sock1.close();
    await expect(pendingPromise).rejects.toThrow(/Socket closed/);
    client.close();
  });
});

describe("SmartLightCanvasPane 5-Tab Split-Pane Workspace & Cross-Tab Invariants", () => {
  it("opens focused governance from audit, applies and restores locally, exports and opens coordinate details", async () => {
    const { client, socket } = setupLiveSmartLightClient();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:governance");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const download = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const session = { key: "websocket:hz-chat-1", channel: "websocket" as const, chatId: "hz-chat-1",
      createdAt: null, updatedAt: null, preview: "" };
    const view = render(<ClientProvider client={client} token="tok">
      <ThreadShell session={session} title="值班" onToggleSidebar={() => {}} />
    </ClientProvider>);
    try {
      expect(await screen.findByTestId("governance-summary")).toHaveTextContent("坐标可配 2");
      expect(screen.getByTestId("governance-open")).toHaveTextContent("2");
      fireEvent.click(screen.getByTestId("smartlight-tab-audit"));
      const card = await screen.findByTestId("health-card-pole_coords");
      fireEvent.click(within(card.parentElement!).getByText("去批量处理"));
      const drawer = within(await screen.findByTestId("governance-drawer"));
      expect(drawer.getByTestId("governance-coords")).toHaveAttribute("data-focused", "true");
      await waitFor(() => expect(drawer.getByText("本项一键配置")).toBeEnabled());
      fireEvent.click(drawer.getByText("本项一键配置"));
      await waitFor(() => expect(card).toHaveTextContent("1 条"));
      expect(socket.sent.find(f => f.action === "smartlight.canvas.governance_act")?.payload)
        .toEqual({ action: "apply_all_recommended", domain: "coords" });
      const copy = drawer.getByRole("button", { name: "复制治理汇总" });
      await waitFor(() => expect(copy).toBeEnabled());
      fireEvent.click(copy);
      await waitFor(() => expect(copy).toHaveTextContent("已复制"));
      expect(write).toHaveBeenCalledWith([
        "【智慧照明配置治理汇总】",
        "可一键配置 0 项，已生效 2 项，需人工 1 项",
        "待定位灯杆：原系统 3，工作台 1",
        "灯杆坐标补录：原有 3，待处理 1，可自动 0，已生效 2，需人工 1",
      ].join("\n"));
      fireEvent.click(drawer.getByText("导出配置治理清单 Excel"));
      await waitFor(() => expect(download).toHaveBeenCalledOnce());
      expect(socket.sent.find(f => f.action === "smartlight.canvas.export_xlsx")?.payload)
        .toEqual({ kind: "config_governance" });
      fireEvent.click(drawer.getByText("全部撤销恢复原值"));
      await waitFor(() => expect(card).toHaveTextContent("3 条"));
      fireEvent.click(drawer.getByText("打开专项明细配置 →"));
      expect(await screen.findByTestId("coord-drawer")).toBeVisible();
    } finally {
      view.unmount();
      client.close();
    }
  });

  it("keeps top alarm badge invariant across Tab 4 filter clicks (excluding recovered), consumes focusSeq once, renders all 5 tabs, and exports Excel", async () => {
    const { client, socket } = setupLiveSmartLightClient();
    const createObjectURL = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:smartlight-xlsx");
    const revokeObjectURL = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const anchorClick = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    const session = {
      key: "websocket:hz-chat-1",
      channel: "websocket" as const,
      chatId: "hz-chat-1",
      createdAt: null,
      updatedAt: null,
      preview: "",
    };

    function PanelState() {
      return <output data-testid="docked-state">{String(useHasOpenSidebarPanel())}</output>;
    }
    const view = render(
      <ClientProvider client={client} token="tok">
        <PanelState />
        <ThreadShell session={session} title="智慧照明值班" onToggleSidebar={() => {}} />
      </ClientProvider>,
    );

    try {
      const pane = await screen.findByTestId("smartlight-canvas-pane");
      expect(pane).toBeVisible();
      expect(screen.getByTestId("docked-state")).toHaveTextContent("true");
      const previewSection = view.container.querySelector(".thread-preview-layout");
      expect(previewSection).not.toHaveAttribute("data-preview-open");

      await waitFor(() =>
        expect(screen.getByTestId("smartlight-scale-badge")).toHaveTextContent("96路 / 131箱 / 6,276杆"),
      );
      expect(screen.getByTestId("smartlight-clock-badge")).toHaveTextContent("白天关灯时段");
      expect(screen.getByTestId("smartlight-mode-badge")).toHaveTextContent("真实数据（仅模拟控灯）");

      expect(pane).toHaveTextContent("小羲智慧照明工作台");
      expect(within(screen.getByRole("tablist", { name: "智慧照明工作台视图" })).getAllByRole("tab")
        .map(tab => tab.getAttribute("aria-label"))).toEqual([
        "AI 值班总览", "地图与故障定位", "智能控灯与调光方案", "告警筛查与处置", "用电核查与设备巡检",
      ]);
      expect(screen.getByTestId("governance-open")).toHaveTextContent("一键修正配置");
      expect(screen.getByTestId("window-realtime")).toHaveTextContent("当前实时");
      expect(screen.getByTestId("window-replay")).toHaveTextContent("昨夜回看");

      // S-01: Before Tab 4 loads, top alarm badge equals actionable_events = 66 + 100 = 166 (not bare 66, never counting REC-*)
      expect(screen.getByTestId("smartlight-alarms-badge")).toHaveTextContent("166");
      expect(screen.getByTestId("briefing-kpi-alarms")).toHaveTextContent("待处置 166 项");
      expect(screen.getByTestId("briefing-kpi-alarms")).toHaveTextContent("配电箱 66 项 + 独立单灯 100 项");

      // TAB 1 -> TAB 2 via critical insight
      const criticalInsight = await screen.findByTestId("briefing-insight-critical");
      fireEvent.click(within(criticalInsight).getByRole("button", { name: /让小羲分析/ }));
      await waitFor(() =>
        expect(
          socket.sent.some(
            (f) => f.type === "message" && String(f.content).includes("帮我排查桃源路昨晚为什么大面积不亮"),
          ),
        ).toBe(true),
      );

      expect(await screen.findByTestId("smartlight-view-topology")).toHaveClass("pb-20");
      await waitFor(() =>
        expect(screen.getByTestId("topology-causal-chain")).toHaveTextContent("桃源路 0084箱支路1-2未吸合"),
      );

      // S-02: User manually selects 景观大道 in Tab 2, switches to Tab 1, then clicks top Tab 2 button -> MUST NOT re-fire stale 桃源路 focus!
      const roadSelect = screen.getByLabelText("选择道路");
      expect(roadSelect).toHaveTextContent("星光路 (76杆 / 巡测异常7杆 / 最新日报100.0%)");
      fireEvent.change(roadSelect, { target: { value: "景观大道" } });
      await waitFor(() =>
        expect(screen.getByTestId("topology-causal-chain")).toHaveTextContent("景观大道 0084箱支路1-2未吸合"),
      );
      const topoReqCountBeforeSwitch = socket.sent.filter(
        (f) => f.action === "smartlight.canvas.topology",
      ).length;

      fireEvent.click(screen.getByTestId("smartlight-tab-briefing"));
      expect(await screen.findByTestId("smartlight-view-briefing")).toHaveClass("pb-20");
      fireEvent.click(screen.getByTestId("smartlight-tab-topology"));
      expect(screen.getByTestId("topology-causal-chain")).toHaveTextContent("景观大道 0084箱支路1-2未吸合");
      expect(
        socket.sent.filter((f) => f.action === "smartlight.canvas.topology").length,
      ).toBe(topoReqCountBeforeSwitch);

      // Click pole marker on Leaflet map -> 0ms local inspection in SpatialAssetDrawer
      const poleNode = await screen.findByTestId("map-pole-爱莲西路001");
      fireEvent.click(poleNode);
      const inspector = screen.getByTestId("topology-inspector-card");
      expect(inspector).toHaveTextContent("爱莲西路001");
      expect(inspector).toHaveTextContent("亮灯有告警");
      expect(inspector).toHaveTextContent("主道灯（额定 220W）");
      expect(inspector).toHaveTextContent("实测 8.6W");
      expect(inspector).toHaveTextContent("当前已离线，以下为离线前最后记录：带电");
      expect(screen.getByText(/日报按灯具数量统计。地图按灯杆数量统计/)).toBeVisible();

      // Jump from Pole Inspector -> TAB 3: ControlSimulatorView (zero duplicate control_sim mount RPC!)
      const ctrlReqBefore = socket.sent.filter((f) => f.action === "smartlight.canvas.control_sim").length;
      fireEvent.click(within(inspector).getByRole("button", { name: /去控灯页面测试/ }));
      expect(await screen.findByTestId("smartlight-view-control")).toHaveClass("pb-20");
      await waitFor(() =>
        expect(screen.getByTestId("relay-group-07740002")).toHaveTextContent("支路6（公安监控外接电）"),
      );
      expect(
        socket.sent.filter((f) => f.action === "smartlight.canvas.control_sim").length,
      ).toBe(ctrlReqBefore + 1);
      expect(screen.getByTestId("control-target-breakdown")).toHaveTextContent("其他灯臂54盏");
      expect(screen.getByTestId("control-savings-readout")).toHaveTextContent("142.5 kWh");

      const mainCheckbox = screen.getByRole("checkbox", { name: "勾选控制主道灯" });
      fireEvent.click(mainCheckbox);
      expect(mainCheckbox).not.toBeChecked();
      await waitFor(() => expect(screen.getByRole("button", { name: "① 预览影响范围" })).toBeEnabled());

      fireEvent.click(screen.getByRole("button", { name: "① 预览影响范围" }));
      const confirmBtn = await screen.findByRole("button", { name: "② 确认执行" });
      expect(screen.getByTestId("control-confirm-gate")).toHaveTextContent("524 项受控目标");

      fireEvent.click(confirmBtn);
      await waitFor(() =>
        expect(screen.getByTestId("control-confirm-gate")).toHaveTextContent(
          "模拟记录已生成（未开启现场控灯权限，未操作现场设备）",
        ),
      );
      expect(screen.getByTestId("control-confirm-gate")).toHaveTextContent("HZ-REHEARSAL-8801");

      fireEvent.click(screen.getByRole("button", { name: /取消临时调光/ }));
      await screen.findByRole("button", { name: "① 预览影响范围" });

      const controls = socket.sent.filter((frame) =>
        frame.action === "smartlight.canvas.control_sim" || frame.action === "smartlight.canvas.control_act",
      );
      for (const { payload } of controls) {
        expect(payload).not.toHaveProperty("road");
        expect(payload).not.toHaveProperty("cabinet_code");
      }
      expect(controls.at(-2)?.payload).toMatchObject({ step: "revert", operation_id: "a".repeat(32) });
      expect(controls.at(-1)?.action).toBe("smartlight.canvas.control_sim");

      // TAB 4: AlarmsFunnelView — badge invariance across filter pill clicks + top-2 collapse + disposal
      fireEvent.click(screen.getByTestId("smartlight-tab-alarms"));
      await screen.findByTestId("smartlight-view-alarms");
      await waitFor(() =>
        expect(screen.getByTestId("alarms-funnel-cards")).toHaveTextContent("1,209 条"),
      );
      const funnel = screen.getByTestId("alarms-funnel-cards");
      expect(funnel).toHaveTextContent("离线不足 72 小时 49 / 长期离线 398");
      expect(funnel).toHaveTextContent("已退出实时 120 / 停用 22 / 已归档 0");
      expect(funnel).toHaveTextContent("② 暂不派修与单独管理");
      expect(funnel).toHaveTextContent("③ 配电箱断电连带");
      expect(screen.getByText(/1209 - 589 - 452 - 2 = 166/)).toBeVisible();
      expect(funnel).not.toHaveTextContent(/-398|断电瞬态|自愈/);
      expect(screen.getByTestId("alarm-body-CAB-07740084")).toHaveTextContent("研判依据");
      expect(screen.getByTestId("smartlight-alarms-badge")).toHaveTextContent("166");

      // Default 全部待办 excludes REC-07740012; clicking filter pills runs in 0ms client-side and NEVER mutates top badge!
      const alarmsRpcCount = socket.sent.filter((f) => f.action === "smartlight.canvas.alarms").length;
      expect(screen.queryByTestId("alarm-cluster-REC-07740012")).toBeNull();
      fireEvent.click(screen.getByTestId("alarm-filter-cabinet"));
      expect(screen.getByTestId("smartlight-alarms-badge")).toHaveTextContent("166");
      fireEvent.change(screen.getByRole("searchbox", { name: "搜索告警" }), { target: { value: "07740084" } });
      expect(screen.getByTestId("alarm-cluster-CAB-07740084")).toBeVisible();
      fireEvent.click(screen.getByTestId("alarm-filter-lamp"));
      expect(screen.getByText("当前筛选条件下无告警记录。")).toBeVisible();
      expect(screen.getByTestId("smartlight-alarms-badge")).toHaveTextContent("166");
      fireEvent.change(screen.getByRole("searchbox"), { target: { value: "" } });
      fireEvent.click(screen.getByTestId("alarm-filter-recovered"));
      expect(screen.getByTestId("smartlight-alarms-badge")).toHaveTextContent("166");
      expect(screen.getByTestId("alarm-cluster-REC-07740012")).toHaveTextContent("涉漏电隐患仍建议现场复核安全");
      fireEvent.click(screen.getByTestId("alarm-filter-all"));
      expect(
        socket.sent.filter((f) => f.action === "smartlight.canvas.alarms").length,
      ).toBe(alarmsRpcCount);

      // A-01: Top-2 cards start expanded AND can be collapsed cleanly
      expect(screen.getByTestId("alarm-body-CAB-07740084")).toBeInTheDocument();
      fireEvent.click(screen.getByTestId("alarm-toggle-CAB-07740084"));
      expect(screen.queryByTestId("alarm-body-CAB-07740084")).toBeNull();
      fireEvent.click(screen.getByTestId("alarm-toggle-CAB-07740084"));
      expect(screen.getByTestId("alarm-body-CAB-07740084")).toBeInTheDocument();

      // Archived events must leave the current list immediately.
      const cabCluster = await screen.findByTestId("alarm-cluster-CAB-07740084");
      fireEvent.click(within(cabCluster).getByRole("button", { name: "标记已处置" }));
      await waitFor(() => expect(cabCluster).not.toBeInTheDocument());
      await waitFor(() => expect(screen.getByTestId("smartlight-alarms-badge")).toHaveTextContent("165"));

      // Recovered records appear only in the archived view after disposal.
      fireEvent.click(screen.getByRole("button", { name: /批量归档已退出实时的告警/ }));
      fireEvent.click(screen.getByTestId("alarm-filter-recovered"));
      await waitFor(() => expect(screen.queryByTestId("alarm-cluster-REC-07740012")).toBeNull());
      expect(screen.getByTestId("alarm-filter-recovered")).toHaveTextContent("(0)");
      fireEvent.click(screen.getByTestId("alarm-filter-disposed"));
      await waitFor(() =>
        expect(screen.getByTestId("alarm-cluster-REC-07740012")).toHaveTextContent("✓ 已归档（本地记录）"),
      );

      // Export repair sheet Excel
      fireEvent.click(screen.getByRole("button", { name: /导出 Excel 现场抢修单/ }));
      expect(socket.sent.filter(f => f.action === "smartlight.canvas.export_xlsx").at(-1)?.payload)
        .toMatchObject({ kind: "repair_sheet", snapshot_id: "f".repeat(32) });
      await waitFor(() => expect(createObjectURL).toHaveBeenCalledTimes(1));
      const downloadedBlob = createObjectURL.mock.calls[0]?.[0] as Blob;
      expect(downloadedBlob).toBeInstanceOf(Blob);
      expect(downloadedBlob.size).toBe(4);
      expect(anchorClick).toHaveBeenCalledTimes(1);

      fireEvent.click(screen.getByTestId("smartlight-tab-briefing"));
      fireEvent.click(await screen.findByRole("button", { name: "导出早班交接单" }));
      await waitFor(() => expect(anchorClick).toHaveBeenCalledTimes(2));
      expect(socket.sent.filter((f) => f.action === "smartlight.canvas.export_xlsx").at(-1)?.payload)
        .toEqual({ kind: "shift_handover" });

      // TAB 5: EnergyAuditView — MISSING_METER_UPLOAD + total_count + [定位地图]
      fireEvent.click(screen.getByTestId("smartlight-tab-audit"));
      expect(await screen.findByTestId("smartlight-view-audit")).toHaveClass("pb-20");
      await waitFor(() => expect(screen.getByText(/桃源路（116杆）/)).toBeInTheDocument());

      fireEvent.click(screen.getByRole("button", { name: "配电箱日用电异常排查" }));
      await waitFor(() => expect(screen.getByText(/07740046 前进路1#箱/)).toBeInTheDocument());
      expect(screen.getByText("未抄表，需补抄")).toBeVisible();
      expect(screen.getByTestId("energy-badge-07740117")).not.toHaveTextContent("-100.0%");

      const trend = within(await screen.findByRole("region", { name: "全城运行趋势" }));
      expect(trend.queryByRole("button", { name: /2026-12-10/ })).toBeNull();
      fireEvent.click(trend.getByRole("button", { name: "14日" }));
      fireEvent.mouseEnter(trend.getByRole("button", { name: /2026-12-10/ }));
      expect(trend.getByText("在线率 90%")).toBeVisible();
      fireEvent.click(trend.getByRole("button", { name: /2026-12-11/ }));
      expect(trend.getByText("在线率 90.5%")).toBeVisible();
      expect(socket.sent.filter((f) => f.action === "smartlight.canvas.trends")).toHaveLength(1);
      fireEvent.click(screen.getByRole("button", { name: /07740046 前进路1#箱/ }));
      const drawer = within(await screen.findByRole("dialog", { name: "配电箱历史用电与电流" }));
      await drawer.findByText("A 相峰值 47 A");
      expect(drawer.getByRole("button", { name: "2026-12-23 0 kWh" })).toBeVisible();
      fireEvent.click(drawer.getByRole("button", { name: "2026-12-22 未抄表" }));
      expect(drawer.getByText("2026-12-22 / 未抄表")).toBeVisible();
      fireEvent.change(drawer.getByLabelText("选择电流时段"), { target: { value: "1" } });
      expect(drawer.getByText("A 相 暂无")).toBeVisible();
      fireEvent.change(drawer.getByLabelText("选择漏电时段"), { target: { value: "2" } });
      expect(drawer.getByText(/此时段有支路漏电超限/)).toBeVisible();
      fireEvent.keyDown(document, { key: "Escape" });
      await waitFor(() => expect(screen.queryByText("配电箱历史用电与电流")).toBeNull());

      const healthCard = await screen.findByTestId("health-card-power_deviation");
      fireEvent.click(healthCard);
      const detailPanel = await screen.findByTestId("health-detail-panel");
      await waitFor(() => expect(detailPanel).toHaveTextContent("共检出 1,230 条，当前预览前 1 条"));
      expect(detailPanel).toHaveTextContent("爱莲西路001");

      fireEvent.click(within(detailPanel).getByRole("button", { name: "导出整改清单 Excel" }));
      await waitFor(() => expect(createObjectURL).toHaveBeenCalledTimes(3));
      expect(revokeObjectURL).not.toThrow();

      // E-03: Clicking [定位地图] inside health-detail-panel jumps straight to Tab 2 Topology!
      fireEvent.click(screen.getByTestId("health-locate-爱莲西路001"));
      await waitFor(() => expect(screen.getByTestId("smartlight-view-topology")).toBeVisible());
    } finally {
      view.unmount();
      client.close();
    }
  });

  it("auto-opens on smartlight.canvas_focus for active chatId and auto-closes mobile Sheet when onSendPrompt fires (<1024px)", async () => {
    Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: 390 });
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: () => {},
      removeEventListener: () => {},
      addListener: () => {},
      removeListener: () => {},
      dispatchEvent: () => false,
    }));

    const { client, socket } = setupLiveSmartLightClient();
    const session = {
      key: "websocket:hz-chat-1",
      channel: "websocket" as const,
      chatId: "hz-chat-1",
      createdAt: null,
      updatedAt: null,
      preview: "",
    };

    const view = render(
      <ClientProvider client={client} token="tok">
        <ThreadShell session={session} title="移动端值班" onToggleSidebar={() => {}} />
      </ClientProvider>,
    );

    try {
      expect(screen.queryByTestId("smartlight-canvas-pane")).toBeNull();
      const toggleBtn = await screen.findByTestId("smartlight-canvas-toggle");

      act(() => {
        socket.push({
          event: "smartlight.canvas_focus",
          chat_id: "hz-chat-1",
          tab: "alarms",
          focus: { road: "桃源路" },
        });
      });
      expect(await screen.findByTestId("smartlight-canvas-pulse")).toBeInTheDocument();

      fireEvent.click(toggleBtn);
      expect(await screen.findByTestId("smartlight-view-alarms")).toBeInTheDocument();

      // S-04: Clicking "让小羲生成抢修方案" sends message to chat AND auto-closes mobile modal Sheet!
      fireEvent.click(screen.getByRole("button", { name: /让小羲生成抢修方案/ }));
      await waitFor(() =>
        expect(
          socket.sent.some((f) => f.type === "message" && String(f.content).includes("只给方案，不派单、不消警")),
        ).toBe(true),
      );
      await waitFor(() => expect(screen.queryByTestId("smartlight-view-alarms")).toBeNull());
    } finally {
      view.unmount();
      client.close();
    }
  });
});

describe("LeafletMapCanvas Real GIS Engine & SpatialAssetDrawer Workbench", () => {
  function makeCorridorTopology(poleCount = 2): CanvasTopologyResponse {
    const poles: CanvasTopologyResponse["poles"] = Array.from({ length: poleCount }, (_, idx) => ({
      pole_id: `p-${idx + 1}`,
      pole_code: idx === 0 ? "爱莲西路001" : `潇贺大道西段${String(idx + 1).padStart(3, "0")}`,
      road: poleCount > 10 ? "潇贺大道西段" : "桃源路",
      cabinet_code: "07740084",
      lng: 111.52 + idx * 0.00012,
      lat: 24.405 + idx * 0.00005,
      status: idx === 0 ? "unlit" : "lit",
      voltage: 226.4,
      current_a: 0.68,
      power_w: idx === 0 ? 0.0 : 150.0,
      arms: [
        { effect: "主道灯", rated_w: 150, active_w: idx === 0 ? 0.0 : 148.5, switch_on: idx !== 0, dimming: 100 },
      ],
    }));

    return {
      streets: [
        { street_id: "s1", street_name: "桃源路", pole_count: 116, lamp_count: 232, open_rate_pct: 0.0 },
        { street_id: "s2", street_name: "潇贺大道西段", pole_count: 452, lamp_count: 769, open_rate_pct: 99.3 },
      ],
      selected: {
        road: poleCount > 10 ? "潇贺大道西段" : "桃源路",
        cabinet_code: "07740084",
        search: "",
      },
      cabinets: [
        {
          cabinet_id: "cab-84",
          cabinet_code: "0084",
          rtu_id: "rtu-84",
          rtu_code: "07740084",
          name: "桃源路1#配电箱",
          road: "桃源路",
          lng: 111.5201,
          lat: 24.4051,
          status: "alarm",
          u_a: 228.1,
          u_b: 229.0,
          u_c: 227.5,
          i_a: 0.0,
          i_b: 12.3,
          i_c: 11.8,
          alarm_count: 2,
          cop_date: "2026-12-25 23:45:00",
        },
        {
          cabinet_id: "cab-85",
          cabinet_code: "0085",
          rtu_id: "rtu-85",
          rtu_code: "07740085",
          name: "潇贺大道2#配电箱",
          road: "潇贺大道西段",
          lng: 111.5215,
          lat: 24.4058,
          status: "online",
          u_a: 230.2,
          u_b: 229.8,
          u_c: 230.0,
          i_a: 15.2,
          i_b: 14.9,
          i_c: 15.1,
          alarm_count: 0,
          cop_date: "2026-12-25 23:45:00",
        },
      ],
      poles,
      causal_chain: {
        verdict_level: "cabinet_root_cause",
        verdict_title: "AI 判定：0084箱支路未吸合",
        verdict_detail: "优先检修配电箱接触器",
        nodes: [{ layer: "道路", title: "桃源路", subtitle: "116杆", status: "warn" }],
      },
    };
  }

  it("distinguishes daylight reports, missing night samples and poles with no telemetry on the map and in the drawer", () => {
    const data = makeCorridorTopology(5);
    const cases = [
      ["daytime_energized", true, "白天通电"], ["daytime_off", true, "白天正常关灯"],
      ["daytime_lit", true, "白天正常关灯（昨晚亮灯记录）"], ["daytime_unmonitored", true, "昨夜无数据"],
      ["daytime_unmonitored", false, "未装单控或暂未上报"],
    ] as const;
    cases.forEach(([sub_status, has_coplog, label], i) => {
      const pole = data.poles[i];
      Object.assign(pole, { status: "daytime_off", sub_status, has_coplog,
        last_night_status: i < 3 ? "lit" : "unmonitored", historical_reading: i === 2 || i === 3 });
      expect(poleStatusLabel(pole)).toBe(label);
      expect(resolvePoleVisualKind(pole)).toBe(i < 3 ? "daytime_off" : "unmonitored");
      if (i < 2) expect(isUnmonitoredPole({ ...pole, last_night_status: "unmonitored" })).toBe(false);
    });
    expect(poleStatusLabel({ status: "unmonitored", has_coplog: true, sub_status: "patrol_pending" })).toBe("监测数据上报中");
    expect(poleStatusLabel({ status: "unmonitored" })).toBe("未装单控或暂未上报");
    render(<TopologySpatialView data={normalizeTopology(data)} loading={false} focus={null} focusSeq={0}
      onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    fireEvent.click(screen.getByTestId("drawer-tab-poles"));
    cases.forEach(([, , label], i) => {
      const code = data.poles[i].pole_code;
      const row = screen.getByTestId("drawer-pole-row-" + code);
      expect(row).toHaveTextContent(label);
      const marker = screen.getByTestId("map-pole-" + code);
      expect(marker).toHaveAttribute("data-pole-fill", i < 3 ? "#0ea5e9" : "#64748b");
      if (i === 0) {
        expect(within(row).getByText(label)).toHaveClass("bg-sky-500/15");
        fireEvent.mouseOver(marker);
        expect(screen.getByText(/\[白天通电\]/)).toBeInTheDocument();
        fireEvent.mouseOut(marker);
      }
    });
    expect(screen.getByTestId("pole-filter-normal")).toHaveTextContent("正常巡测记录 3");
    expect(screen.getByTestId("pole-filter-unmonitored")).toHaveTextContent("未接监测 / 昨夜无数据 2");
    fireEvent.click(screen.getByTestId("pole-filter-unmonitored"));
    expect(screen.getAllByTestId(/^drawer-pole-row-/)).toHaveLength(2);
  });

  it("separates interrupted patrols from offline poles and shows the recovered arm measurements", () => {
    const data = makeCorridorTopology(3);
    data.poles[0].sub_status = "controller_offline";
    const valid = "2026-12-31 21:00:00", first = "2027-01-01 00:00:00", last = "2027-01-01 01:00:00";
    Object.assign(data.poles[1], {
      status: "daytime_off", sub_status: "night_interrupted", last_night_status: "lit", historical_reading: true,
      non_current_alarm_names: ["不在线"], last_report_at: valid, voltage: 230, current_a: 0.87, power_w: 197.5,
      patrol_interruption: { last_valid_at: valid, first_missed_at: first, last_missed_at: last, missed_polls: 4 },
      arms: ["主道灯", "辅道灯"].map((effect, i) => ({
        effect, rated_w: i ? 60 : 150, active_w: i ? 54.1 : 143.4, voltage_v: 230, current_a: i ? 0.24 : 0.63,
        power_factor: 0.99, dimming: 80, restored: true, switch_on: true, last_lit_at: valid,
        first_missed_at: first, missed_poll_at: last, missed_polls: 4,
      })),
    });
    render(<TopologySpatialView data={normalizeTopology(data)} loading={false} focus={null} focusSeq={0}
      onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    fireEvent.click(screen.getByTestId("drawer-tab-poles"));
    const id = "drawer-pole-row-" + data.poles[1].pole_code;
    for (const filter of ["offline", "fault"]) {
      fireEvent.click(screen.getByTestId("pole-filter-" + filter));
      expect(screen.queryByTestId(id)).toBeNull();
    }
    const chip = screen.getByTestId("pole-filter-interrupted");
    expect(chip).toHaveTextContent("亮灯后半夜失联 1");
    fireEvent.click(chip);
    const row = screen.getByTestId(id);
    expect(screen.getAllByTestId(/^drawer-pole-row-/)).toHaveLength(1);
    expect(row).toHaveTextContent("历史 230V/198W");
    expect(row).toHaveTextContent("21:00 正常亮灯 → 01:00 查询无响应");
    fireEvent.click(row);
    const panel = screen.getByTestId("drawer-pinned-inspector");
    expect(panel).toHaveTextContent("亮灯后半夜失联");
    expect(panel).toHaveTextContent("末次有效 " + valid);
    expect(panel).toHaveTextContent("整杆 197.5 W");
    expect(screen.getByTestId("pole-interruption-banner")).toHaveTextContent(/21:00 正常亮灯，00:00.*01:00 连续 4 次查询无响应/);
    for (const text of ["230.0 V", "0.630 A", "0.99", "143.4W", "54.1W", "后半夜 01:00 查询无响应"]) {
      expect(panel).toHaveTextContent(text);
    }
    expect(panel).not.toHaveTextContent(/暂无有效电压电流读数|查历史巡测末次亮灯|当前离线/);
  });

  it("labels stale night readings as historical in the offline filter and pole inspector", () => {
    const data = makeCorridorTopology(3);
    const stamp = "2026-02-02 22:15:00";
    const [offline, old] = data.poles;
    for (const pole of [offline, old]) {
      Object.assign(pole, { status: "unlit", sub_status: pole === offline ? "controller_offline" : "old_record",
        historical_reading: true, last_report_at: stamp, has_coplog: true, power_w: 33, is_fault: true, is_lit: false });
      Object.assign(pole.arms[0], { active_w: 33, switch_on: true, voltage_v: 221, current_a: 0.16,
        energized: true, historical_at: stamp, last_lit_at: stamp, has_power_reading: true, power_deviation_pct: -78 });
    }
    render(<TopologySpatialView data={normalizeTopology(data)} loading={false} focus={null} focusSeq={0}
      onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    fireEvent.click(screen.getByTestId("drawer-tab-poles"));
    expect(screen.getByTestId("pole-filter-unlit")).toHaveTextContent("未亮或待核 2");
    expect(screen.getByTestId("pole-filter-offline")).toHaveTextContent("离线 1");
    expect(resolvePoleVisualKind(offline)).toBe("controller_offline");
    expect(poleStatusLabel(old)).toBe("仅有旧记录，亮灭待确认");
    expect(poleFillColor(old.status, old.sub_status)).toBe("#64748b");
    for (const pole of [old, offline]) {
      if (pole === offline) fireEvent.click(screen.getByTestId("pole-filter-offline"));
      const row = screen.getByTestId("drawer-pole-row-" + pole.pole_code);
      expect(row).toHaveTextContent(stamp);
      fireEvent.click(row);
      const panel = screen.getByTestId("drawer-pinned-inspector");
      expect(panel).toHaveTextContent(pole === offline ? "单灯控制器离线，以下为离线前最后记录" : "仅有旧记录，亮灭待确认");
      expect(panel).toHaveTextContent(stamp);
      expect(panel).toHaveTextContent("历史功率 33.0W");
      if (pole === offline) expect(panel).toHaveTextContent("离线前最后记录 " + stamp);
      expect(panel).not.toHaveTextContent(/实测 33|当前亮灯中|功率偏低|正常亮灯/);
      fireEvent.click(screen.getByTestId("drawer-tab-poles"));
    }
  });

  it("filters silent offline polls alongside current and non-current offline alarms without losing retained readings", () => {
    const data = makeCorridorTopology(5);
    const [silent, current, previous, missing, retained] = data.poles;
    Object.assign(silent, { sub_status: "controller_offline", historical_reading: true,
      last_report_at: "2027-01-01 01:00:07", voltage: 0, current_a: 0, arms: [] });
    Object.assign(current, { status: "lit_alarm", alarm_names: ["不在线"] });
    previous.non_current_alarm_names = ["不在线（连续）"];
    Object.assign(missing, { status: "unlit", sub_status: "invalid_reading" });
    Object.assign(retained, { status: "daytime_off", sub_status: "daytime_lit", historical_reading: true });
    render(<TopologySpatialView data={data} loading={false} focus={null} focusSeq={0}
      onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    fireEvent.click(screen.getByTestId("drawer-tab-poles"));
    const row = (pole: typeof silent) => screen.getByTestId("drawer-pole-row-" + pole.pole_code);
    expect(row(missing)).toHaveTextContent("数据无效待确认");
    expect(row(retained)).toHaveTextContent("历史 226V/150W");
    const chip = screen.getByTestId("pole-filter-offline");
    expect(chip).toHaveTextContent("离线 3");
    fireEvent.click(chip);
    expect(chip).toHaveAttribute("aria-pressed", "true");
    expect(screen.getAllByTestId(/^drawer-pole-row-/)).toHaveLength(3);
    expect(row(current)).toHaveTextContent("亮灯有告警");
    expect(row(current)).toHaveTextContent("不在线告警");
    expect(row(previous)).toHaveTextContent("正常亮灯");
    expect(row(previous)).toHaveTextContent("历史未消除的离线告警");
    expect(screen.queryByTestId("map-pole-" + retained.pole_code)).toBeNull();
    const offline = row(silent);
    fireEvent.click(offline);
    for (const panel of [offline, screen.getByTestId("drawer-pinned-inspector")]) {
      expect(panel).toHaveTextContent("单灯控制器离线");
      expect(panel).toHaveTextContent("最近一次查询（离线） 2027-01-01 01:00:07");
      expect(panel).not.toHaveTextContent(/历史读数|最近一次上报|缺少电压电流数据|0V\/0W|整杆 0/);
    }
  });

  it("exports matching cabinets with full downstream counts and measured zero current", async () => {
    const data = makeCorridorTopology();
    Object.assign(data.cabinets[0], { name: "东,箱", rtu_code: "01234567", registered_road: "东街",
      total_current_a: 0, total_poles: 42, total_fault_poles: 6, road_poles: 2, road_fault_poles: 1 });
    render(<TopologySpatialView data={data} loading={false} focus={null} focusSeq={0}
      onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    fireEvent.click(screen.getByTestId("drawer-tab-cabinets"));
    const search = screen.getByTestId("drawer-local-search");
    fireEvent.change(search, { target: { value: "01234567" } });
    const button = screen.getByTestId("spatial-cabinets-export-csv");
    expect(await downloadCsv(button, "当前视野配电箱清单.csv")).toEqual([
      "箱号,终端号,配电箱名称,所属道路,运行状态,进线电流(A),异常杆数,总杆数",
      '0084,01234567,"东,箱",东街,箱体告警 2 条,0,6,42',
    ]);
    fireEvent.change(search, { target: { value: "无匹配" } });
    expect(button).toBeDisabled();
    fireEvent.click(screen.getByTestId("drawer-tab-poles"));
    expect(screen.queryByTestId("spatial-cabinets-export-csv")).toBeNull();
  });

  it("copies cabinet identity, timestamped phase readings and full downstream counts", async () => {
    const data = makeCorridorTopology();
    const cabinet = data.cabinets[0]!;
    Object.assign(cabinet, { registered_road: "东街", total_poles: 42, total_fault_poles: 6, u_c: undefined });
    const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
    render(<ToastProvider><TopologySpatialView data={data} loading={false} focus={null} focusSeq={0}
      onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    fireEvent.click(screen.getByTestId("drawer-tab-detail"));
    const copy = screen.getByTestId("spatial-cabinet-copy-summary");
    expect(copy).toHaveTextContent("复制箱体摘要");
    fireEvent.click(copy);
    await waitFor(() => expect(copy).toHaveTextContent("已复制"));
    expect(write).toHaveBeenCalledWith([
      "【配电箱 0084】桃源路1#配电箱",
      `终端号：${cabinet.rtu_code}，所属道路：东街`,
      "运行状态：箱体告警 2 条，巡测时间：2026-12-25 23:45:00",
      "A相 228.1 V / 0.00 A，B相 229.0 V / 12.30 A，C相 暂无 / 11.80 A",
      "下游共 42 杆，异常 6 杆",
    ].join("\n"));
  });

  it("exports filtered poles in the selected order beyond the visible page", async () => {
    const data = makeCorridorTopology(84);
    data.poles.forEach((pole, i) => Object.assign(pole, {
      pole_code: "东段" + String(i + 1).padStart(3, "0"), road: "东路", cabinet_code: "0084",
      status: "lit_alarm", alarm_names: ["过流报警"], power_w: 92.5,
      lng: 112.12345, lat: 25.67891, last_report_at: "2027-01-02 01:20:00",
    }));
    Object.assign(data.poles[80], { status: "unlit", alarm_names: ["灯源故障", "超欠压故障"],
      power_w: 0, lng: 0, lat: 0 });
    data.poles[81].alarm_names = ["欠流报警"];
    Object.assign(data.poles[82], { status: "lit", alarm_names: [] });
    data.poles[83].pole_code = "西段084";
    render(<TopologySpatialView data={data} loading={false} focus={null} focusSeq={0}
      onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    fireEvent.click(screen.getByTestId("drawer-tab-poles"));
    fireEvent.click(screen.getByTestId("pole-filter-fault"));
    fireEvent.click(screen.getByTestId("toggle-hide-undercurrent"));
    const search = screen.getByTestId("drawer-local-search");
    fireEvent.change(search, { target: { value: "东段" } });
    expect(screen.getAllByTestId(/^drawer-pole-row-/)[0]).toHaveTextContent("东段081");
    fireEvent.click(screen.getByTestId("pole-sort-toggle"));
    expect(screen.queryByTestId("drawer-pole-row-东段081")).toBeNull();
    const button = screen.getByTestId("spatial-poles-export-csv");
    const csv = await downloadCsv(button, "当前视野单灯杆清单.csv");
    expect(csv).toHaveLength(82);
    expect(csv[0]).toBe("灯杆编号,所属道路,所属配电箱,运行状态,告警类型,功率(W),末次巡测时间,经度,纬度");
    expect(csv[1]).toBe("东段001,东路,0084,亮灯有告警,过流报警,92.5,2027-01-02 01:20:00,112.12345,25.67891");
    expect(csv.at(-1)).toBe("东段081,东路,0084,未亮或待核,灯源故障、超欠压故障,0,2027-01-02 01:20:00,,");
    fireEvent.change(search, { target: { value: "无匹配" } });
    expect(button).toBeDisabled();
  });

  it("ranks safety faults ahead of pure undercurrent and hides only pure undercurrent on the map and list", () => {
    const data = makeCorridorTopology(6);
    const [dark, dim, leak, partial, unknown, normal] = data.poles;
    for (const pole of [dim, leak, partial, unknown]) {
      pole.status = "lit_alarm";
      pole.alarm_names = ["欠流报警"];
    }
    leak.alarm_names = ["欠流报警", "灯杆漏电"];
    partial.sub_status = "partial_arm_dark";
    unknown.alarm_names = [];
    render(<TopologySpatialView data={data} loading={false} focus={null} focusSeq={0}
      onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    fireEvent.click(screen.getByTestId("drawer-tab-poles"));
    const rows = () => screen.getAllByTestId(/^drawer-pole-row-/).map((row) => row.dataset.testid);
    const ids = (...poles: typeof data.poles) => poles.map((pole) => "drawer-pole-row-" + pole.pole_code);
    expect(rows()).toEqual(ids(dark, leak, partial, unknown, dim, normal));
    expect(screen.queryByTestId("pole-filter-offline")).toBeNull();
    expect(screen.queryByTestId("pole-filter-interrupted")).toBeNull();
    expect(screen.getAllByText("仅调光欠流")).toHaveLength(1);
    const toggle = () => screen.getByTestId("toggle-hide-undercurrent");
    expect(toggle()).toHaveTextContent("隐藏调光欠流（1 杆）");
    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-pressed", "true");
    expect(rows()).toEqual(ids(dark, leak, partial, unknown, normal));
    expect(screen.queryByTestId("map-pole-" + dim.pole_code)).toBeNull();
    expect(screen.getByTestId("map-pole-" + leak.pole_code)).toBeInTheDocument();
    expect(screen.getByTestId("pole-filter-lit_alarm")).toHaveTextContent("亮灯有告警 4");
    fireEvent.click(screen.getByTestId("pole-filter-fault"));
    expect(rows()).toEqual(ids(dark, leak, partial, unknown));
    fireEvent.click(screen.getByTestId("pole-filter-unlit"));
    expect(rows()).toEqual(ids(dark));
    fireEvent.click(screen.getByTestId("pole-filter-normal"));
    expect(rows()).toEqual(ids(normal));
    fireEvent.click(screen.getByTestId("pole-filter-lit_alarm"));
    expect(rows()).toEqual(ids(leak, partial, unknown));
    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-pressed", "false");
    expect(rows()).toEqual(ids(leak, partial, unknown, dim));
    expect(screen.getByTestId("map-pole-" + dim.pole_code)).toBeInTheDocument();
  });

  it("restores hidden undercurrent locally and resets empty pole and cabinet filters", () => {
    const data = makeCorridorTopology();
    const dim = data.poles[1];
    dim.road = "测试支路";
    dim.status = "lit_alarm";
    dim.alarm_names = ["欠流报警"];
    const query = vi.fn();
    render(<TopologySpatialView data={data} loading={false} focus={null} focusSeq={0}
      onQuery={query} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    const drawer = within(screen.getByTestId("topology-inspector-card"));
    const click = (id: string) => fireEvent.click(drawer.getByTestId(id));
    const search = (value: string) => fireEvent.change(drawer.getByTestId("drawer-local-search"), { target: { value } });
    click("drawer-tab-poles");
    click("pole-road-chip-" + dim.road);
    click("pole-filter-lit_alarm");
    search(dim.pole_code);
    click("toggle-hide-undercurrent");
    expect(drawer.queryByTestId("drawer-pole-row-" + dim.pole_code)).toBeNull();
    click("drawer-restore-undercurrent-btn");
    expect(drawer.getByTestId("drawer-pole-row-" + dim.pole_code)).toBeVisible();
    expect(drawer.getByTestId("drawer-local-search")).toHaveValue(dim.pole_code);
    click("toggle-hide-undercurrent");
    search("无此杆");
    expect(drawer.getByTestId("drawer-global-search-btn")).toBeVisible();
    click("drawer-reset-filters-btn");
    expect(drawer.getByTestId("drawer-local-search")).toHaveValue("");
    expect(drawer.getByTestId("pole-filter-all")).toHaveAttribute("aria-pressed", "true");
    expect(drawer.getByTestId("pole-road-chip-all")).toHaveAttribute("aria-pressed", "true");
    expect(drawer.getByTestId("toggle-hide-undercurrent")).toHaveAttribute("aria-pressed", "false");
    expect(drawer.getAllByTestId(/^drawer-pole-row-/)).toHaveLength(data.poles.length);
    click("pole-filter-unmapped");
    expect(drawer.queryByTestId("drawer-global-search-btn")).toBeNull();
    click("drawer-reset-filters-btn");
    click("drawer-tab-cabinets");
    search("无此箱");
    click("drawer-reset-filters-btn");
    expect(drawer.getByTestId("drawer-local-search")).toHaveValue("");
    expect(drawer.getAllByTestId(/^drawer-cabinet-row-/)).toHaveLength(data.cabinets.length);
    expect(query).not.toHaveBeenCalled();
  });

  it("uses one full-height page and steps through the filtered poles and cabinets", () => {
    const data = makeCorridorTopology(4);
    const query = vi.fn();
    const view = render(<TopologySpatialView data={data} loading={false} focus={null} focusSeq={0}
      onQuery={query} onHistory={vi.fn()} onRepair={vi.fn()} onPatrol={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    try {
      const root = screen.getByTestId("topology-inspector-card");
      const drawer = within(root);
      const checkPage = (page: string) => {
        expect(drawer.getByTestId("drawer-tab-" + page)).toHaveAttribute("aria-pressed", "true");
        expect(root.querySelectorAll(".overflow-y-auto")).toHaveLength(1);
        expect(root.querySelector(".overflow-y-auto .overflow-y-auto")).toBeNull();
        expect(root.querySelector(".overscroll-contain")).toBeNull();
      };
      checkPage("poles");
      expect(drawer.queryByTestId("drawer-pinned-inspector")).toBeNull();
      fireEvent.change(drawer.getByTestId("drawer-local-search"), { target: { value: "潇贺" } });
      fireEvent.click(drawer.getByTestId("drawer-pole-row-潇贺大道西段002"));
      checkPage("detail");
      expect(drawer.queryByTestId("drawer-local-search")).toBeNull();
      expect(drawer.getByText("历史曲线与告警记录").closest(".overflow-y-auto")).toBeNull();
      fireEvent.click(drawer.getByText("‹ 上一个"));
      expect(drawer.getByTestId("drawer-pinned-inspector")).toHaveTextContent("潇贺大道西段004");
      fireEvent.click(drawer.getByText("下一个 ›"));
      expect(drawer.getByTestId("drawer-pinned-inspector")).toHaveTextContent("潇贺大道西段002");
      fireEvent.click(drawer.getByText("← 返回单灯杆清单"));
      checkPage("poles");
      expect(drawer.getByTestId("drawer-local-search")).toHaveValue("潇贺");
      fireEvent.change(drawer.getByTestId("drawer-local-search"), { target: { value: "" } });
      fireEvent.click(drawer.getByTestId("drawer-tab-cabinets"));
      checkPage("cabinets");
      expect(drawer.queryByTestId("pole-sort-toggle")).toBeNull();
      fireEvent.click(drawer.getByTestId("drawer-cabinet-row-07740084"));
      checkPage("detail");
      expect(drawer.getByTestId("drawer-pinned-inspector")).toHaveTextContent("桃源路1#配电箱");
      expect(drawer.getByTestId("cabinet-inspector-telemetry")).toHaveTextContent("A相");
      expect(drawer.getByTestId("cabinet-inspector-telemetry")).toHaveTextContent("B相");
      expect(drawer.getByTestId("cabinet-inspector-telemetry")).toHaveTextContent("C相");
      expect(drawer.getByTestId("cabinet-inspector-telemetry")).toHaveTextContent("进出线电流");
      expect(drawer.getByText("历史电流与用电曲线").closest(".overflow-y-auto")).toBeNull();
      fireEvent.click(drawer.getByText("下一个 ›"));
      expect(drawer.getByTestId("drawer-pinned-inspector")).toHaveTextContent("潇贺大道2#配电箱");
      expect(query).toHaveBeenLastCalledWith(expect.objectContaining({ cabinet_code: "07740085" }));
      fireEvent.click(drawer.getByText("← 返回配电箱清单"));
      checkPage("cabinets");
      fireEvent.click(screen.getByTestId("map-cabinet-07740084"));
      checkPage("detail");
      expect(drawer.getByTestId("drawer-pinned-inspector")).toHaveTextContent("07740084");
    } finally { view.unmount(); }
  });

  it("exports matching missing positions across collapsed roads with current and suggested coordinates separate", async () => {
    const counts = { original: 2, filled: 1, remaining: 1, manual: 1, suggested: 0 };
    const data = {
      summary: { original: 4, filled: 2, remaining: 2, manual: 1, suggested: 1 },
      roads: [{ ...counts, road: "东路" }, { ...counts, road: "西路", manual: 0, suggested: 1 }],
      items: [
        { road: "东路", pole_code: "A01", cabinet_code: "X1", basis: "现场,复核",
          current_source: "map_picked" as const, lng: 112.12, lat: 24.23, suggested_lng: 112.11, suggested_lat: 24.22 },
        { road: "东路", pole_code: "A02", cabinet_code: "X1", basis: "参照不足" },
        { road: "西路", pole_code: "A03", cabinet_code: "X2", basis: "同侧相邻灯杆", suggested_lng: 112.14, suggested_lat: 24.25 },
        { road: "西路", pole_code: "B01", cabinet_code: "X2", basis: "已复核",
          current_source: "interpolated" as const, lng: 112.16, lat: 24.26 },
      ],
    };
    render(<CoordGovernanceDrawer data={data} close={vi.fn()} message=""
      actions={{ open: vi.fn(), act: vi.fn(), pick: vi.fn(), busy: false }} />);
    const input = screen.getByTestId("coord-search");
    const button = screen.getByTestId("coord-export-csv");
    expect(input).toHaveAttribute("placeholder", "搜道路或杆号...");
    fireEvent.change(input, { target: { value: "东路" } });
    expect(screen.getAllByRole("article")).toHaveLength(2);
    fireEvent.change(input, { target: { value: "b01" } });
    expect(screen.getByRole("article")).toHaveTextContent("B01");
    fireEvent.change(input, { target: { value: " a0 " } });
    expect(screen.queryByRole("article")).toBeNull();
    expect(await downloadCsv(button, "缺位置灯杆清单.csv")).toEqual([
      "所属道路,灯杆编号,配电箱,补填状态,当前经度,当前纬度,建议经度,建议纬度,位置依据",
      '东路,A01,X1,已人工选点,112.12,24.23,112.11,24.22,"现场,复核"',
      "东路,A02,X1,需地图选点,,,,,参照不足",
      "西路,A03,X2,可估算,,,112.14,24.25,同侧相邻灯杆",
    ]);
    fireEvent.change(input, { target: { value: "北路" } });
    expect(button).toBeDisabled();
  });

  it("reviews, adopts, adjusts and restores missing positions without replacing existing pole pins", async () => {
    const fixture = makeCorridorTopology();
    const first = fixture.poles[0]!;
    const code = first.pole_code;
    Object.assign(first, { lng: 0, lat: 0, suggested_coord: { lng: 111.51, lat: 24.4 }, coord_basis: "按同路相邻灯杆位置估算" });
    const setup = vi.spyOn(L.Map.prototype, "setView");
    const requestMutation = vi.fn(async (_method: string, payload: CoordAction) => {
      const manual = payload.action === "set_point";
      const saved = manual || payload.action === "apply_suggested";
      const summary = { original: 1, filled: +saved, suggested: +!saved, manual: 0, remaining: +!saved };
      return { summary, roads: [{ road: first.road, ...summary }], changed: 1,
        items: [{ road: first.road, pole_code: code, cabinet_code: "0084", basis: "按同路相邻灯杆位置估算",
          current_source: manual ? "map_picked" : saved ? "interpolated" : null,
          lng: manual ? payload.lng : saved ? 111.51 : null, lat: manual ? payload.lat : saved ? 24.4 : null,
          suggested_lng: 111.51, suggested_lat: 24.4 }] };
    });
    function Workbench() {
      const [data, setData] = useState(normalizeTopology(fixture));
      return <TopologySpatialView data={data} loading={false} client={{ requestMutation } as unknown as NanobotClient}
        onCoordinates={next => setData(p => withCoordinates(p, next))} focus={null} focusSeq={0}
        onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />;
    }
    const view = render(<Workbench />);
    try {
      const map = setup.mock.instances[0] as L.Map;
      const existing = screen.getByTestId("map-pole-潇贺大道西段002");
      fireEvent.click(screen.getByTestId("drawer-pole-row-" + code));
      fireEvent.click(screen.getByText("一键采用估算位置"));
      expect(await screen.findByText(/估算位置/)).toBeInTheDocument();
      expect(screen.getByTestId("map-pole-" + code)).toBeInTheDocument();
      expect(screen.getByTestId("map-pole-潇贺大道西段002")).toBe(existing);
      fireEvent.click(screen.getByText("地图重新选点"));
      const sheetEscape = vi.fn();
      document.addEventListener("keydown", sheetEscape, true);
      fireEvent.keyDown(document.body, { key: "Escape" });
      document.removeEventListener("keydown", sheetEscape, true);
      expect(sheetEscape).not.toHaveBeenCalled();
      expect(screen.queryByTestId("map-picking")).toBeNull();
      fireEvent.click(screen.getByText("地图重新选点"));
      act(() => { map.fire("click", { latlng: L.latLng(22, 100) }); });
      expect(requestMutation).toHaveBeenCalledTimes(1);
      act(() => { map.fire("click", { latlng: L.latLng(24.42, 111.52) }); });
      expect(await screen.findByText(/手动标注位置 111.52, 24.42/)).toBeInTheDocument();
      expect(requestMutation).toHaveBeenLastCalledWith("smartlight.canvas.coords_act",
        { action: "set_point", pole_code: code, lng: 111.52, lat: 24.42 });
      fireEvent.click(screen.getByText("撤销补录"));
      await waitFor(() => expect(screen.queryByTestId("map-pole-" + code)).toBeNull());
      fireEvent.click(screen.getByTestId("coord-open"));
      fireEvent.click(await screen.findByText("一键补填所有可估算的灯杆位置"));
      fireEvent.click(await screen.findByText("撤销全部本地补录"));
      fireEvent.click(screen.getByText("确认撤销"));
      await waitFor(() => expect(screen.queryByText("确认撤销")).toBeNull());
      fireEvent.click(within(screen.getByTestId("coord-drawer")).getByText(first.road));
      fireEvent.click(screen.getByText("一键补填本路可估算的灯杆位置"));
      expect(requestMutation).toHaveBeenLastCalledWith("smartlight.canvas.coords_act",
        { action: "apply_suggested", scope: "road", road: first.road });
    } finally {
      view.unmount();
      setup.mockRestore();
    }
  });

  it("distinguishes five cabinet and seven pole symbols, including overrides of the base status", () => {
    const boxes = (["online", "downstream_warn", "alarm", "offline", "disabled"] as const).map(resolveCabinetVisualKind);
    expect(boxes).toEqual(["healthy", "downstream_warn", "alarm", "offline", "disabled"]);
    expect(resolveCabinetVisualKind("unmounted")).toBe("healthy");
    expect(new Set(boxes.map(k => cabinetIconSvg(k, 24))).size).toBe(5);
    const poles = [
      resolvePoleVisualKind({ status: "lit" }), resolvePoleVisualKind({ status: "alarm", is_lit: true }),
      resolvePoleVisualKind({ status: "unlit" }), resolvePoleVisualKind({ status: "unlit", sub_status: "controller_offline" }),
      resolvePoleVisualKind({ status: "lit_alarm", sub_status: "night_interrupted" }),
      resolvePoleVisualKind({ status: "daytime_off" }),
      resolvePoleVisualKind({ status: "daytime_off", last_night_status: "unmonitored" }),
    ];
    expect(poles).toEqual(["lit", "lit_alarm", "unlit", "controller_offline", "night_interrupted", "daytime_off", "unmonitored"]);
    for (const svg of [poleNearIconSvg, poleFarIconSvg]) {
      expect(new Set(poles.map(k => svg(k, 28))).size).toBe(7);
      expect(poles.map(k => svg(k, 28)).join("")).not.toContain("id=");
    }
  });

  it("clips the close-up layer, reuses icons on selection and matches the legend to zoom", () => {
    const data = makeCorridorTopology();
    data.poles[0].sub_status = "controller_offline";
    render(<TopologySpatialView data={data} loading={false} focus={null} focusSeq={0}
      onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    const zoom = () => Number(screen.getByTestId("slippy-map-viewport").dataset.mapZoom);
    for (let step = 0; step < 12 && zoom() < 16; step++) fireEvent.click(screen.getByTestId("map-zoom-in"));
    expect(zoom()).toBeGreaterThanOrEqual(16);
    const icon = screen.getByTestId("map-pole-icon-爱莲西路001");
    expect(icon).toHaveAttribute("data-pole-visual", "controller_offline");
    expect(icon.querySelector("svg")).toHaveAttribute("width", "28");
    expect(icon.closest<HTMLElement>('[data-pane="poleIconPane"]')?.style.pointerEvents).toBe("none");
    const pin = screen.getByTestId("map-pole-爱莲西路001");
    fireEvent.click(pin);
    expect(screen.getByTestId("map-pole-icon-爱莲西路001")).toBe(icon);
    expect(icon.querySelector("svg")).toHaveAttribute("width", "34");
    fireEvent.click(screen.getByTestId("map-legend-toggle"));
    const legend = screen.getByTestId("map-legend-popover");
    expect(legend).toHaveTextContent("单灯控制器离线");
    expect(legend).toHaveTextContent("亮灯后半夜失联");
    expect(legend.querySelectorAll("svg")).toHaveLength(12);
    expect(legend.querySelectorAll('svg[width="22"] rect')).toHaveLength(7);
    for (let step = 0; step < 12 && zoom() >= 16; step++) fireEvent.click(screen.getByTestId("map-zoom-out"));
    expect(zoom()).toBeLessThan(16);
    expect(screen.queryAllByTestId(/^map-pole-icon-/)).toHaveLength(0);
    expect(screen.getByTestId("map-pole-爱莲西路001")).toBe(pin);
    expect(legend.querySelectorAll('svg[width="22"]')).toHaveLength(7);
    expect(legend.querySelectorAll('svg[width="22"] rect')).toHaveLength(0);
  });

  it("falls back to the base markers when more than 160 poles share a near viewport", () => {
    const data = makeCorridorTopology(161);
    for (const pole of data.poles) Object.assign(pole, { lng: 111.52, lat: 24.405 });
    render(<TopologySpatialView data={data} loading={false} focus={null} focusSeq={0}
      onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    expect(Number(screen.getByTestId("slippy-map-viewport").dataset.mapZoom)).toBeGreaterThanOrEqual(16);
    expect(screen.queryAllByTestId(/^map-pole-icon-/)).toHaveLength(0);
    expect(screen.getByTestId("map-pole-潇贺大道西段161")).toBeInTheDocument();
  });

  it("keeps Leaflet layers and lazy tooltips across zoom, selection and refreshed diagnostic data", () => {
    const tips = vi.spyOn(L.Layer.prototype, "bindTooltip");
    const fixture = makeCorridorTopology(32);
    const onQuery = vi.fn();
    const show = (loading: boolean) => <TopologySpatialView data={normalizeTopology(fixture)} loading={loading}
      focus={null} focusSeq={0} onQuery={onQuery} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />;
    const view = render(show(false));
    try {
      const pole = screen.getByTestId("map-pole-爱莲西路001");
      const next = screen.getByTestId("map-pole-潇贺大道西段002");
      const box = screen.getByTestId("map-cabinet-07740084");
      expect(box.querySelector("svg")).toHaveAttribute("width", "20");
      const cable = screen.getAllByTestId("map-cable-polyline")[0]!;
      const original = pole.getAttribute("data-pole-r");
      const count = tips.mock.calls.length;
      expect(count).toBe(32 + fixture.cabinets.length);
      expect(tips.mock.calls.every(([content]) => typeof content === "function")).toBe(true);
      fireEvent.click(pole);
      expect(Number(pole.getAttribute("data-pole-r"))).toBeGreaterThan(Number(original));
      expect(box).toHaveAttribute("aria-pressed", "false");
      fireEvent.click(next);
      expect(pole).toHaveAttribute("data-pole-r", original);
      fireEvent.click(box);
      expect(box).toHaveAttribute("aria-pressed", "true");
      for (let i = 0; i < 5; i++) fireEvent.click(screen.getByTestId("map-zoom-out"));
      const z = Number(screen.getByTestId("slippy-map-viewport").dataset.mapZoom);
      expect(Number(next.getAttribute("data-pole-r"))).toBe(getPoleMarkerStyle(z).r);
      fixture.poles[0]!.voltage = 237;
      view.rerender(show(true));
      view.rerender(show(false));
      expect(screen.getByTestId("map-pole-爱莲西路001")).toBe(pole);
      expect(screen.getByTestId("map-cabinet-07740084")).toBe(box);
      expect(screen.getAllByTestId("map-cable-polyline")[0]).toBe(cable);
      expect(tips).toHaveBeenCalledTimes(count);
      fireEvent.mouseOver(pole);
      expect(screen.getByText(/237\.0V/).closest(".smartlight-gis-tooltip")).not.toBeNull();
    } finally {
      tips.mockRestore();
      view.unmount();
    }
  });

  it("keeps healthy and fault poles on one interactive canvas so neither blocks clicks", async () => {
    const ctx = new Proxy({}, { get: () => () => undefined }) as CanvasRenderingContext2D;
    const context = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx);
    const mapSetup = vi.spyOn(L.Map.prototype, "setView");
    try {
      const view = render(<TopologySpatialView data={makeCorridorTopology()} loading={false}
        focus={null} focusSeq={0} onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
      await act(async () => { await new Promise(requestAnimationFrame); });
      const map = mapSetup.mock.contexts[0] as L.Map;
      const poles = new Map<string, L.CircleMarker>();
      map.eachLayer((layer) => {
        if (layer instanceof L.CircleMarker && layer.options.interactive) poles.set(layer.options.pane!, layer);
      });
      const healthy = poles.get("healthyPolePane")!;
      const fault = poles.get("faultPolePane")!;
      expect(healthy.options.renderer).toBeInstanceOf(L.Canvas);
      expect(healthy.options.renderer?.options.tolerance).toBe(10);
      expect(fault.options.renderer).toBe(healthy.options.renderer);
      expect(map.getContainer().querySelectorAll('[data-pane$="PolePane"] canvas')).toHaveLength(1);
      view.unmount();
    } finally {
      mapSetup.mockRestore();
      context.mockRestore();
    }
  });

  it("coalesces pointer reads outside React and restores the center on leave and moveend", async () => {
    const commits = vi.fn();
    const mapSetup = vi.spyOn(L.Map.prototype, "setView");
    const view = render(<Profiler id="map" onRender={commits}>
      <TopologySpatialView data={makeCorridorTopology()} loading={false}
        focus={null} focusSeq={0} onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />
    </Profiler>);
    try {
      const map = mapSetup.mock.instances[0] as L.Map;
      const readout = screen.getByTestId("map-coord-readout");
      await waitFor(() => expect(readout).toHaveTextContent("GCJ-02"));
      const center = readout.textContent;
      commits.mockClear();
      act(() => {
        for (let i = 0; i < 100; i++) map.fire("mousemove", { latlng: L.latLng(24.1, 111 + i / 100) });
      });
      await waitFor(() => expect(readout).toHaveTextContent("111.99000°E, 24.10000°N"));
      expect(commits).not.toHaveBeenCalled();
      fireEvent.mouseLeave(map.getContainer());
      await waitFor(() => expect(readout.textContent).toBe(center));
      act(() => { map.fire("mousemove", { latlng: L.latLng(24, 111) }); });
      await waitFor(() => expect(readout).toHaveTextContent("111.00000°E"));
      act(() => { map.fire("moveend"); });
      await waitFor(() => expect(readout.textContent).toBe(center));
    } finally {
      mapSetup.mockRestore();
      view.unmount();
    }
  });

  it("checks adjacent label cells including negative coordinates and allows exactly 44 pixels", () => {
    const grid = createLabelGrid(44);
    grid.add({ x: -1, y: 43 });
    expect(grid.overlaps({ x: 1, y: 45 })).toBe(true);
    expect(grid.overlaps({ x: 43, y: 43 })).toBe(false);
    expect(grid.overlaps({ x: 31, y: 75 })).toBe(false);
  });

  it("fits only after local typing settles and keeps the drawer mounted", async () => {
    const setView = vi.spyOn(L.Map.prototype, "setView");
    const view = render(<TopologySpatialView data={makeCorridorTopology(30)} loading={false}
      focus={null} focusSeq={0} onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    try {
      const field = screen.getByTestId("drawer-local-search");
      setView.mockClear();
      for (const value of ["0", "00", "002"]) fireEvent.change(field, { target: { value } });
      expect(screen.getAllByTestId(/^drawer-pole-row-/)).toHaveLength(1);
      expect(screen.getByTestId("drawer-local-search")).toBe(field);
      expect(setView).not.toHaveBeenCalled();
      await waitFor(() => expect(setView).toHaveBeenCalledTimes(1));
    } finally {
      setView.mockRestore();
      view.unmount();
    }
  });

  it("filters circuit recommendations and loaded unregistered lines across the city and within a cabinet", async () => {
    const line = (addr: string) => ({ addr, rturoad_id: addr, current_a: 0, peak_a: 0, pole_count: 0, lamp_count: 0 });
    const requestMutation = vi.fn().mockResolvedValue({
      summary: { unbound: 0, automatic: 0, manual: 0 },
      boxes: [
        { rtu_code: "X1", name: "东箱", lamps: [], circuits: [
          { ...line("1-A-1"), mode: "mute_empty", recommended_a: 0 },
          { ...line("1-A-2"), mode: "tune_rating", recommended_a: 6, pole_count: 5, lamp_count: 5 },
          { ...line("1-A-3"), peak_a: 7, loaded_missing: true },
          { ...line("1-A-4"), mode: "mute_empty", saved: "mute_empty", applied: true },
        ] },
        { rtu_code: "X2", name: "西箱", lamps: [], circuits: [line("2-B-1")] },
      ],
    });
    render(<CircuitGovernanceDrawer client={{ requestMutation } as unknown as NanobotClient}
      initialBox="" road="" close={vi.fn()} />);
    const filters = within(await screen.findByTestId("circuit-gov-filter"));
    expect(filters.getByText("全部回路 (5)")).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(filters.getByText("有电流未挂杆 (1)"));
    expect(screen.queryByRole("button", { name: /西箱/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /东箱/ }));
    expect(screen.getByRole("article")).toHaveTextContent("1-A-3");
    expect(screen.queryByRole("button", { name: "屏蔽空载" })).toBeNull();
    fireEvent.click(filters.getByText("仅看待处理 (2)"));
    expect(screen.getAllByRole("article").map(card => card.querySelector("strong")?.textContent?.split(" ")[0]))
      .toEqual(["1-A-1", "1-A-2"]);
    fireEvent.click(filters.getByText("全部回路 (4)"));
    expect(screen.getAllByRole("article")).toHaveLength(4);
    fireEvent.click(screen.getByText("未绑回路灯具补绑"));
    expect(screen.queryByTestId("circuit-gov-filter")).toBeNull();
    expect(requestMutation).toHaveBeenCalledTimes(1);
  });

  it("folds only idle empty circuits and lets operators tune or bind within the selected cabinet", async () => {
    const fixture = makeCorridorTopology(3);
    const box = fixture.cabinets[0];
    const rtu_code = box.rtu_code;
    const pole_code = fixture.poles[0].pole_code;
    box.wiring = {
      status: "正常", phases: [], time_based_rating: false,
      relays: [{ relay_no: "1", name: "全夜", state: "合闸", protected_24h: false, enabled: true, alarm: false,
        circuits: [0.35, 0.36, 0, undefined, 0, 0].map((current_a, i) => ({
          current_a, peak_a: i === 5 ? 9 : undefined, circuit_no: String(i + 1), name: "照明", relay_no: "1", phase: "A", alarm: i === 2,
          rated_a: 2, pole_codes: i === 4 ? [pole_code] : [], pole_count: i === 4 ? 1 : 0,
        })) }],
    };
    const preview = {
      summary: { unbound: 3, automatic: 0, manual: 3 },
      boxes: [{ rtu_code, name: box.name,
        lamps: fixture.poles.map(p => ({ pole_code: p.pole_code, road: "桃源路", basis: "缺少可靠参照" })),
        circuits: [{ rturoad_id: "line", addr: "1-A-2", target: true, current_a: 10, peak_a: 10.2,
          mode: "tune_rating", rated_a: 1.93, recommended_a: 11.2, lamp_count: 0, pole_count: 0, basis: "稳态实测" }],
      }],
    };
    const requestMutation = vi.fn(async (method: string) => method.endsWith("preview") ? preview : { changed: 1 });
    const changed = vi.fn();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    const view = render(<TopologySpatialView data={normalizeTopology(fixture)} loading={false}
      client={{ requestMutation } as unknown as NanobotClient} onCircuitsChanged={changed}
      focus={null} focusSeq={0} onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    try {
      const diagram = within(screen.getByRole("region", { name: "配电箱模拟接线图" }));
      expect(diagram.getAllByRole("button", { name: /A 相 回路/ })).toHaveLength(5);
      fireEvent.click(diagram.getByText("展开其余 1 条 0 杆空载回路"));
      expect(diagram.getAllByRole("button", { name: /A 相 回路/ })).toHaveLength(6);
      fireEvent.click(screen.getByText("收起 逐级排查明细"));
      expect(screen.getByText("展开 逐级排查明细")).toBeVisible();
      fireEvent.click(screen.getByTestId("circuit-open"));
      const drawer = within(screen.getByTestId("circuit-drawer"));
      fireEvent.click(await drawer.findByText("调整额定电流"));
      expect(requestMutation).toHaveBeenCalledWith("smartlight.canvas.circuits_act", {
        action: "tune_rating", scope: "circuit", rturoad_id: "line", rtu_code,
      });
      await waitFor(() => expect(changed).toHaveBeenCalledTimes(1));
      fireEvent.click(await drawer.findByText("未绑回路灯具补绑"));
      fireEvent.change(drawer.getByLabelText("目标回路"), { target: { value: "line" } });
      fireEvent.change(drawer.getByLabelText("起始杆号"), { target: { value: pole_code } });
      fireEvent.change(drawer.getByLabelText("截止杆号"), { target: { value: fixture.poles[1].pole_code } });
      expect(drawer.getByText("指定绑定 2 杆")).toBeEnabled();
      fireEvent.click(drawer.getAllByRole("checkbox")[1]);
      fireEvent.click(drawer.getByText("指定绑定 1 杆"));
      expect(requestMutation).toHaveBeenCalledWith("smartlight.canvas.circuits_act", {
        action: "bind_manual", scope: "pole", rturoad_id: "line", rtu_code, pole_codes: [pole_code],
      });
      await waitFor(() => expect(changed).toHaveBeenCalledTimes(2));
    } finally {
      view.unmount();
      confirm.mockRestore();
    }
  });

  it("applies and restores the selected arm only, retaining its original wattage", async () => {
    const fixture = makeCorridorTopology(3);
    const pole = fixture.poles[0];
    const apply = vi.fn().mockResolvedValue(true);
    const panel = (applied: boolean) => {
      const config = { alone_lamp_id: "arm1", effect: "主道灯", pole_code: pole.pole_code, catalog_w: 150,
        calibrated_w: 60, basis: "三次巡测", applied };
      pole.arms = [{ ...pole.arms[0], ...config, power_config: config, rated_w: 150, active_w: 60,
        reference_w: applied ? 60 : undefined, dimming: 100, switch_on: true, power_deviation_pct: applied ? 0 : -60 }];
      return <TopologySpatialView data={normalizeTopology(fixture)} loading={false} power={{ apply }}
        focus={null} focusSeq={0} onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />;
    };
    const view = render(panel(false));
    fireEvent.click(screen.getByTestId("drawer-pole-row-" + pole.pole_code));
    expect(within(screen.getByTestId("drawer-pinned-inspector")).queryByRole("button", { name: "告警" })).toBeNull();
    fireEvent.click(screen.getByText(/一键按正常亮灯实测功率校准/));
    await waitFor(() => expect(apply).toHaveBeenCalledWith(expect.objectContaining({ alone_lamp_id: "arm1", applied: false })));
    view.rerender(panel(true));
    expect(screen.getByText(/已校准，原台账 150W/)).toBeVisible();
    fireEvent.click(screen.getByText("撤销校准"));
    await waitFor(() => expect(apply).toHaveBeenCalledWith(expect.objectContaining({ alone_lamp_id: "arm1", applied: true })));
    view.unmount();
  });

  it("links relay and circuit selections to map and drawer, and reverse highlights an inspected pole", async () => {
    const fixture = makeCorridorTopology(3);
    const [first, second, other] = fixture.poles;
    other.cabinet_code = "07740085";
    first.arms = [
      { effect: "主道灯", rated_w: 150, active_w: 60, power_deviation_pct: -60, switch_on: true, dimming: 100,
        voltage_v: 227, current_a: 0.28, power_factor: 0.95, energized: true, last_energized_at: "2026-12-27 21:00:00" },
      { effect: "辅道灯", rated_w: 60, active_w: 30, power_deviation_pct: -50, switch_on: true, dimming: 50,
        voltage_v: 221, current_a: 0.14, power_factor: 0.96, energized: true, alarm_names: "通信异常" },
    ];
    fixture.cabinets[0].wiring = {
      status: "偏高", imbalance_pct: 20, time_based_rating: true, outgoing_a: 5,
      rating_periods: [{ label: "20:56 至 00:00", matched: true, ratings: { "1": 4, "2": 4 } },
        { label: "00:00 至 关灯", matched: false, ratings: { "1": 2.75, "2": 0 } }],
      phases: ["A", "B", "C"].map((name) => ({
        name, voltage_v: 228, current_a: 10, power_factor: 0.95,
      })),
      relays: [{ relay_no: "1", name: "全夜", state: "分闸", protected_24h: true, enabled: true,
        current_a: 5, leak_ma: 0.15, alarm: true, alarm_labels: ["回路欠电流", "回路断路", "支路漏电报警"],
        circuits: [first, second].map((pole, i) => ({
          circuit_no: String(i + 1), name: "照明", relay_no: "1", phase: i ? "B" : "A", alarm: true,
          alarm_labels: i ? undefined : ["欠流（告警时 14.21A / 基准 24.68A）", "回路断路", "回路断路"],
          current_a: 2.5, rated_a: 4, pole_codes: [pole.pole_code, pole.pole_code], pole_count: 1,
        })) }],
    };
    fixture.cabinets[0].wiring.relays.push({
      relay_no: "2", name: "备用", state: "分闸", enabled: true, protected_24h: false, alarm: false, circuits: [],
    });
    const onQuery = vi.fn();
    const send = vi.fn();
    const navigate = vi.fn();
    const history = vi.fn();
    const patrol = vi.fn();
    const view = render(<TopologySpatialView onPatrol={patrol} onHistory={history} data={normalizeTopology(fixture)} loading={false}
      focus={null} focusSeq={0} onQuery={onQuery} onNavigateTab={navigate} onSendPrompt={send} />);
    try {
      const diagram = within(screen.getByRole("region", { name: "配电箱模拟接线图" }));
      fireEvent.click(screen.getByTestId("drawer-tab-detail"));
      fireEvent.click(screen.getByRole("button", { name: "历史电流与用电曲线" }));
      expect(history).toHaveBeenCalledWith(fixture.cabinets[0].rtu_code);
      expect(diagram.getByText(/不平衡度/)).toHaveTextContent("20.0% / 偏高");
      expect(diagram.getByText(/不平衡度/)).toHaveAttribute("title", "三相电流相差超过 15% 时提示负载不均衡");
      expect(diagram.getByText("24小时常通电保护")).toBeVisible();
      expect(diagram.getByRole("heading")).toHaveTextContent("0084 桃源路1#配电箱 / 单箱接线图（2 支路，2 回路）");
      expect(diagram.getByRole("button", { name: /支路 2/ })).toBeDisabled();
      const button = diagram.getByRole("button", { name: /A 相 回路 1/ });
      expect(button).toHaveTextContent("欠流（告警时 14.21A / 基准 24.68A）");
      expect(within(button).getByText("回路断路")).toBeVisible();
      const relay = diagram.getByRole("button", { name: /支路 1/ });
      expect(relay).toHaveTextContent("支路漏电报警");
      expect(relay).not.toHaveTextContent(/回路|欠流/);
      fireEvent.click(diagram.getByText("分时段额定电流标准").closest("summary")!);
      expect(diagram.getByText("本次巡测 20:56 至 00:00")).toBeVisible();
      expect(diagram.getByText("00:00 至 关灯")).toBeVisible();
      expect(diagram.getByText("2.75A")).toBeVisible();
      expect(relay).toHaveTextContent("已分闸");
      expect(relay).toHaveTextContent("有电流，核对开关反馈");
      expect(relay).not.toHaveTextContent("读数不符");
      expect(diagram.getByRole("button", { name: /B 相 回路 2/ })).toHaveTextContent("回路告警");
      const drawerBefore = screen.getByTestId("topology-inspector-card");
      fireEvent.click(diagram.getByRole("button", { name: /支路 1/ }));
      expect(screen.getByTestId("topology-inspector-card")).toBe(drawerBefore);
      expect(screen.getAllByTestId(/^drawer-pole-row-/)).toHaveLength(2);
      expect(screen.queryByTestId("map-pole-" + other.pole_code)).toBeNull();
      fireEvent.click(button);
      expect(screen.getAllByTestId(/^drawer-pole-row-/)).toHaveLength(1);
      expect(screen.getByText(/下方逐级排查仍按单箱显示/)).toHaveTextContent("回路 1 筛选（1 杆）");
      expect(screen.queryByTestId("map-pole-" + second.pole_code)).toBeNull();
      const marker = await screen.findByTestId("map-pole-" + first.pole_code);
      expect(marker).toHaveAttribute("data-wiring-focus", "true");
      fireEvent.click(marker);
      expect(button).toHaveAttribute("aria-current", "true");
      const panel = screen.getByTestId("drawer-pinned-inspector");
      expect(panel).toHaveTextContent("电流0.280 A功率因数0.95");
      expect(panel).toHaveTextContent("北京时间）2026-12-27 21:00:00");
      expect(panel).toHaveTextContent("通信异常");
      expect(panel).toHaveTextContent("按调光比例估算约 30W");
      expect(panel).not.toHaveTextContent("-50.0%");
      fireEvent.click(within(panel).getByText("历史曲线与告警记录"));
      expect(patrol).toHaveBeenCalledWith({ pole_code: first.pole_code });
      fireEvent.click(within(panel).getByText("告警 通信异常"));
      expect(patrol).toHaveBeenCalledWith({ pole_code: first.pole_code, effect: "辅道灯", event: "通信异常" });
      expect(within(panel).getAllByText(/调光 100% 时功率偏低/)).toHaveLength(1);
      fireEvent.click(within(panel).getByRole("button", { name: "问小羲诊断" }));
      expect(send).toHaveBeenCalledWith(expect.stringContaining("调光 50%"));
      fireEvent.click(within(panel).getByRole("button", { name: "去控灯页面测试" }));
      expect(navigate).toHaveBeenCalledWith("control", expect.objectContaining({ target: first.pole_code }));
      fireEvent.click(screen.getByRole("button", { name: "显示全部灯杆" }));
      expect(screen.getAllByTestId(/^drawer-pole-row-/)).toHaveLength(3);
      expect(screen.getByTestId("map-pole-" + second.pole_code)).toBeInTheDocument();
      expect(onQuery).not.toHaveBeenCalled();
    } finally {
      view.unmount();
    }
  });

  it("distinguishes old, pending, offline and measured pole readings in the nine-layer view", () => {
    const fixture = makeCorridorTopology();
    const pole = fixture.poles[0]!;
    Object.assign(pole, { sub_status: "box_offline", historical_reading: true, voltage: 219, power_w: 111,
      has_coplog: true, last_report_at: "2026-12-28 07:00:08" });
    expect(poleStatusLabel({ ...pole, sub_status: "coplog_off" })).toBe("只有历史记录，需确认");
    expect(poleStatusLabel({ ...pole, sub_status: "coplog_off", historical_reading: false })).toBe("实测关灯");
    for (const [reason, label] of Object.entries({
      controller_offline: "单灯控制器离线", invalid_reading: "数据无效待确认", off_with_power: "显示关灯但仍有功率", no_voltage: "未测到电压",
    })) {
      expect(poleStatusLabel({ ...pole, sub_status: reason, historical_reading: false })).toBe(label);
      expect(poleStatusLabel({ ...pole, sub_status: reason, historical_reading: true })).toBe(label);
    }
    expect(poleStatusLabel({ ...pole, sub_status: "night_off" })).toBe("昨晚回报关灯");
    expect(poleStatusLabel({ ...pole, status: "daytime_off", sub_status: "daytime_lit" }))
      .toBe("白天正常关灯（昨晚亮灯记录）");
    expect(poleStatusLabel({ ...pole, sub_status: "no_coplog_alarm" })).toBe("只有告警，亮灭待确认");
    expect(poleStatusLabel({ ...pole, status: "unmonitored", sub_status: "patrol_pending" })).toBe("监测数据上报中");
    expect(poleFillColor(pole.status, pole.sub_status)).not.toBe(poleFillColor("unlit"));
    pole.arms = [
      { effect: "主道灯", rated_w: 120, active_w: 35, dimming: 30, switch_on: true, energized: true, power_deviation_pct: -71 },
      { effect: "辅道灯", rated_w: 60, active_w: 0, dimming: 0, switch_on: false, scheduled_off: true },
    ];
    const view = render(<TopologySpatialView data={normalizeTopology(fixture)} loading={false}
      focus={null} focusSeq={0} onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />);
    try {
      expect(screen.getByTestId("topology-causal-chain")).toHaveTextContent(
        "供电逐级故障排查（道路 → 配电箱 → 终端 → 支路 → 出线开关 → 回路 → 灯杆 → 单灯控制器 → 灯头）",
      );
      const row = screen.getByTestId("drawer-pole-row-爱莲西路001");
      expect(row).toHaveTextContent("历史 219V/111W");
      expect(row).toHaveTextContent("配电箱离线，供电待确认");
      fireEvent.click(row);
      const inspector = screen.getByTestId("drawer-pinned-inspector");
      expect(inspector).toHaveTextContent("历史读数 2026-12-28 07:00:08");
      expect(inspector).toHaveTextContent("关灯与节能方案一致");
      expect(inspector).not.toHaveTextContent("调光 100% 时功率偏低");
    } finally { view.unmount(); }
  });

  it("computes exact Web Mercator EPSG:3857 tile coordinates and 5-state pole colors", () => {
    const wx = lngToWorldPx(111.552, 15);
    const wy = latToWorldPx(24.413, 15);
    expect(Math.floor(wx / TILE_SIZE)).toBe(26537);
    expect(Math.floor(wy / TILE_SIZE)).toBe(14091);
    expect(worldPxToLng(wx, 15)).toBeCloseTo(111.552, 6);
    expect(worldPxToLat(wy, 15)).toBeCloseTo(24.413, 6);

    expect(poleFillColor("lit")).toBe("#10b981");
    expect(poleFillColor("lit_alarm")).toBe("#f59e0b");
    expect(poleFillColor("unlit")).toBe("#ef4444");
    expect(poleFillColor("unmonitored", "no_controller")).toBe("#64748b");
    expect(poleFillColor("unmonitored", "patrol_pending")).toBe("#06b6d4");
    expect(poleFillColor("daytime_off")).toBe("#0ea5e9");

    const topo = makeCorridorTopology(2);
    const fit = computeAutoFitView(topo.cabinets, topo.poles, 680, 480);
    expect(fit.zoom).toBeGreaterThanOrEqual(12);
    expect(fit.zoom).toBeLessThanOrEqual(18);
  });

  it("switches the diagnostic box on patrol and pole selection and searches without the old road", () => {
    const data = makeCorridorTopology();
    const query = vi.fn();
    const renderScope = (next: CanvasTopologyResponse) => (
      <TopologySpatialView data={next} loading={false} focus={null} focusSeq={0} onQuery={query}
        onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />
    );
    const other = data.cabinets[1]!;
    Object.assign(other, { status: "alarm", alarm_count: 1 });
    Object.assign(data.poles[1]!, { cabinet_code: other.rtu_code, road: "潇贺大道西段" });
    const view = render(renderScope(data));
    fireEvent.click(screen.getByTestId("map-locate-fault"));
    expect(query).toHaveBeenLastCalledWith(expect.objectContaining({ cabinet_code: other.rtu_code }));
    fireEvent.click(screen.getByTestId("drawer-tab-poles"));
    fireEvent.click(screen.getByTestId("drawer-pole-row-爱莲西路001"));
    fireEvent.click(screen.getByText("← 返回单灯杆清单"));
    fireEvent.click(screen.getByTestId("drawer-pole-row-潇贺大道西段002"));
    expect(query).toHaveBeenCalledTimes(2);
    expect(query).toHaveBeenLastCalledWith({ road: "桃源路", cabinet_code: other.rtu_code, scope_mode: "road" });
    fireEvent.click(screen.getByRole("button", { name: /整条路汇总/ }));
    expect(query).toHaveBeenLastCalledWith({ road: "桃源路", scope_mode: "road" });
    view.rerender(renderScope({ ...data, selected: { ...data.selected, cabinet_code: "" } }));
    fireEvent.click(screen.getByRole("button", { name: /仅看当前箱/ }));
    expect(query).toHaveBeenLastCalledWith({ road: "桃源路", cabinet_code: "07740084" });
    fireEvent.click(screen.getByTestId("drawer-tab-poles"));
    fireEvent.click(screen.getByTestId("pole-filter-fault"));
    expect(screen.getByText(/仅看异常杆/)).toHaveAttribute("aria-pressed", "true");
    fireEvent.change(screen.getByTestId("drawer-local-search"), { target: { value: "不存在" } });
    expect(screen.queryByTestId("map-pole-爱莲西路001")).toBeNull();
    const input = screen.getByLabelText("搜索道路或设备编码");
    fireEvent.change(input, { target: { value: "潇贺大道西段002" } });
    fireEvent.submit(input.closest("form")!);
    expect(query).toHaveBeenLastCalledWith({ search: "潇贺大道西段002", road: undefined });
    view.rerender(renderScope({ ...data, poles: [data.poles[1]!], cabinets: [other],
      selected: { road: "潇贺大道西段", cabinet_code: other.rtu_code, search: "潇贺大道西段002" } }));
    expect(screen.getByLabelText("选择道路")).toHaveValue("潇贺大道西段");
    expect(screen.getByTestId("drawer-pinned-inspector")).toHaveTextContent("潇贺大道西段002");
    fireEvent.click(screen.getByText("← 返回单灯杆清单"));
    expect(screen.getByTestId("pole-filter-all")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("map-pole-潇贺大道西段002")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /查看整条路/ }));
    expect(query).toHaveBeenLastCalledWith({ road: "潇贺大道西段", scope_mode: "road" });
    view.unmount();
  });

  it("maps only valid city positions, patrols filtered risks and drills into one complete cabinet", async () => {
    const cabinets = Array.from({ length: 131 }, (_, i) => ({
      rtu_code: "R" + i, cabinet_code: "C" + i, name: "配电箱" + i, registered_road: "桃源路",
      status: ["downstream_warn", "alarm", "offline", "disabled"][i] ?? "healthy",
      downstream_poles: i === 4 ? 0 : 10,
      lng: i === 128 ? 0 : i === 129 ? 121.5 : 111.52 + i * 0.0001,
      lat: i === 128 ? 0 : 24.41, coord_valid: i !== 130, u_a: 221, total_current_a: 13.2, outgoing_a: 13,
    }));
    const requestMutation = vi.fn().mockResolvedValue({ cabinets });
    const navigate = vi.fn();
    const matrix = vi.fn();
    render(<TopologySpatialView data={makeCorridorTopology()} loading={false} focus={null} focusSeq={0}
      client={{ requestMutation } as unknown as NanobotClient} onMatrix={matrix} cabinetCount={131}
      onQuery={vi.fn()} onNavigateTab={navigate} onSendPrompt={vi.fn()} />);
    expect(requestMutation).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText(/全城总览/));
    await screen.findByTestId("city-box-R0");
    expect(screen.getByTestId("city-box-R0").querySelector("svg")).toHaveAttribute("width", "24");
    expect(screen.getByTestId("city-box-R1").querySelector("svg")).toHaveAttribute("width", "28");
    expect(screen.getByText("箱与下游无告警 123").querySelector("svg")).toHaveAttribute("width", "16");
    expect(screen.getAllByTestId(/^city-box-/)).toHaveLength(128);
    expect(screen.queryByTestId("city-box-R128")).toBeNull();
    expect(screen.getByText("箱与下游无告警 123")).toBeVisible();
    expect(screen.getByText("箱无告警（未挂杆） 1")).toBeVisible();
    expect(screen.getByTestId("city-box-R4")).toHaveAccessibleName(/未挂杆/);
    expect(screen.getByTestId("city-box-R5")).toHaveAccessibleName(/箱与下游无告警/);
    fireEvent.click(screen.getByText("缺坐标 3 箱"));
    expect(matrix).toHaveBeenCalledWith(true);
    fireEvent.click(screen.getByText("仅箱体告警"));
    expect(screen.getAllByTestId(/^city-box-/)).toHaveLength(1);
    fireEvent.click(screen.getByText("全部异常（含离线和灯杆异常）"));
    expect(screen.getAllByTestId(/^city-box-/)).toHaveLength(3);
    fireEvent.click(screen.getByTestId("map-locate-fault"));
    expect(screen.getByTestId("patrol-position")).toHaveTextContent("1/3");
    expect(screen.getByTestId("patrol-composition")).toHaveTextContent("含 3 箱");
    expect(screen.getByTestId("city-summary")).toHaveTextContent("配电箱1");
    fireEvent.click(screen.getByText("上一个"));
    expect(screen.getByTestId("patrol-position")).toHaveTextContent("3/3");
    expect(screen.getByTestId("city-summary")).toHaveTextContent("配电箱0");
    const oldBox = screen.getByTestId("city-box-R0");
    const newBox = screen.getByTestId("city-box-R2");
    fireEvent.click(newBox);
    expect(screen.getByTestId("city-box-R2")).toBe(newBox);
    expect(screen.getByTestId("city-box-R0")).toBe(oldBox);
    expect(oldBox).toHaveAttribute("aria-pressed", "false");
    expect(newBox).toHaveAttribute("data-selected", "true");
    expect(newBox.parentElement?.style.width).toBe("22px");
    expect(screen.getByTestId("city-summary")).toHaveTextContent("历史 进线 13.2 A / 出线 13 A");
    fireEvent.click(screen.getByText("查看供电范围与接线图"));
    expect(navigate).toHaveBeenCalledWith("topology", { scope_mode: "cabinet", cabinet_code: "R2" });
    expect(screen.getByTestId("topology-causal-chain")).toBeInTheDocument();
    expect(requestMutation).toHaveBeenCalledTimes(1);
  });

  it("steps between faults with brackets outside editors and copies the selected terminal or pole code", async () => {
    const data = makeCorridorTopology(2);
    const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
    const panel = (isActive: boolean) => <ToastProvider><TopologySpatialView data={data} loading={false}
      focus={null} isActive={isActive} focusSeq={0} onQuery={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />
      <textarea aria-label="备注" /><div contentEditable data-testid="editor" /></ToastProvider>;
    try {
      const view = render(panel(true));
      fireEvent.click(screen.getByTestId("drawer-tab-detail"));
      expect(screen.getByTitle("快捷键 [ / ]")).toHaveTextContent("异常逐个定位");
      const copyCode = () => fireEvent.click(screen.getByRole("button", { name: "复制编号" }));
      copyCode();
      expect(write).toHaveBeenLastCalledWith(data.cabinets[0]!.rtu_code);
      expect(await screen.findByText("已复制")).toBeVisible();
      fireEvent.keyDown(screen.getByLabelText("备注"), { key: "]" });
      expect(screen.getByTestId("patrol-position")).toHaveTextContent("1/2");
      fireEvent.keyDown(screen.getByTestId("editor"), { key: "]" });
      expect(screen.getByTestId("patrol-position")).toHaveTextContent("1/2");
      fireEvent.keyDown(window, { key: "]" });
      expect(screen.getByTestId("patrol-position")).toHaveTextContent("2/2");
      copyCode();
      expect(write).toHaveBeenLastCalledWith(data.poles[0]!.pole_code);
      expect(await screen.findByText("已复制")).toBeVisible();
      fireEvent.keyDown(window, { key: "[" });
      expect(screen.getByTestId("patrol-position")).toHaveTextContent("1/2");
      view.rerender(panel(false));
      fireEvent.keyDown(window, { key: "]" });
      expect(screen.getByTestId("patrol-position")).toHaveTextContent("1/2");
    } finally {
      write.mockRestore();
    }
  });

  it("cycles cabinet and pole faults locally, hides healthy markers and copies only dispatchable locations", async () => {
    const data = makeCorridorTopology(3);
    Object.assign(data.poles[2]!, { lng: 0, lat: 0, status: "unlit" });
    const query = vi.fn();
    const write = vi.fn().mockResolvedValue(undefined);
    const spy = vi.spyOn(navigator.clipboard, "writeText").mockImplementation(write);
    try {
      render(<ToastProvider><TopologySpatialView data={data} loading={false} focus={null}
        focusSeq={0} onQuery={query} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
      fireEvent.click(screen.getByTestId("drawer-tab-detail"));
      const copy = () => screen.getByRole("button", { name: /复制定位坐标/ });
      fireEvent.click(copy());
      expect(write).toHaveBeenCalledWith("桃源路1#配电箱 / 桃源路 / GCJ-02 111.520100,24.405100");
      await screen.findByText("已复制设备与定位坐标");
      fireEvent.click(screen.getByText(/仅看异常杆/));
      expect(screen.queryByTestId("map-pole-潇贺大道西段002")).toBeNull();
      expect(screen.getByText(/仅看异常杆/)).toHaveTextContent("显示 1 杆");
      expect(screen.getByTestId("pole-filter-fault")).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByText(/另 1 异常无坐标/)).toHaveTextContent("异常 1");
      expect(screen.getByTestId("drawer-tab-poles")).toHaveTextContent("异常2");
      fireEvent.click(screen.getByTestId("map-locate-fault"));
      expect(screen.getByTestId("patrol-position")).toHaveTextContent("2/2");
      expect(screen.getByTestId("patrol-composition")).toHaveTextContent("含 1 箱 + 1 杆");
      fireEvent.click(copy());
      expect(write).toHaveBeenCalledWith("爱莲西路001 / 桃源路 / GCJ-02 111.520000,24.405000");
      fireEvent.click(screen.getByText("上一个"));
      expect(screen.getByTestId("drawer-pinned-inspector")).toHaveTextContent("桃源路1#配电箱");
      expect(query).not.toHaveBeenCalled();
      fireEvent.click(screen.getByText(/仅看异常杆/));
      expect(screen.getByTestId("map-pole-潇贺大道西段002")).toBeInTheDocument();
      fireEvent.click(screen.getByTestId("drawer-pole-row-潇贺大道西段003"));
      expect(screen.getByRole("button", { name: "台账暂缺坐标" })).toBeDisabled();
    } finally {
      spy.mockRestore();
    }
  });

  it("mounts real Leaflet engine with dedicated panes, AutoNavi no-referrer tiles, fractional zoom & Z20 overzoom, and offline retry", async () => {
    const onQuery = vi.fn();
    const view = render(
      <TopologySpatialView
        data={makeCorridorTopology(2)}
        loading={false}
        focus={null}
        focusSeq={0}
        onQuery={onQuery}
        onNavigateTab={() => {}}
        onSendPrompt={() => {}}
      />,
    );

    try {
      const shell = screen.getByTestId("leaflet-map-shell");
      const viewport = screen.getByTestId("slippy-map-viewport");
      expect(shell.className).toContain("smartlight-leaflet-shell");
      expect(viewport.classList.contains("leaflet-container")).toBe(true);

      // Verify dedicated Leaflet panes & z-index layering (faultPolePane 460 > healthyPolePane 430 > cablePane 410)
      const cablePane = viewport.querySelector<HTMLElement>('[data-pane="cablePane"]')!;
      const healthyPane = viewport.querySelector<HTMLElement>('[data-pane="healthyPolePane"]')!;
      const faultPane = viewport.querySelector<HTMLElement>('[data-pane="faultPolePane"]')!;
      const labelPane = viewport.querySelector<HTMLElement>('[data-pane="poleLabelPane"]')!;
      const cabinetPane = viewport.querySelector<HTMLElement>('[data-pane="cabinetPane"]')!;
      expect(cablePane.style.zIndex).toBe("410");
      expect(healthyPane.style.zIndex).toBe("430");
      expect(faultPane.style.zIndex).toBe("460");
      expect(labelPane.style.zIndex).toBe("470");
      expect(cabinetPane.style.zIndex).toBe("620");

      // Fault pole is placed in faultPolePane while healthy pole is in healthyPolePane
      expect(faultPane.querySelector('[data-testid="map-pole-爱莲西路001"]')).not.toBeNull();
      expect(healthyPane.querySelector('[data-testid="map-pole-潇贺大道西段002"]')).not.toBeNull();

      // Default street basemap renders AutoNavi wprd0{1-4}&style=7 tiles with referrerpolicy="no-referrer"
      const streetTiles = viewport.querySelectorAll('img[data-tile-role="base"]');
      expect(streetTiles.length).toBeGreaterThan(1);
      expect(streetTiles[0]).toHaveAttribute("referrerpolicy", "no-referrer");
      expect(streetTiles[0]?.getAttribute("src")).toMatch(
        /wprd0[1-4]\.is\.autonavi\.com\/appmaptile\?lang=zh_cn&size=1&style=7/,
      );

      // Switch to 卫星图 -> renders satellite base (style=6) + road label overlay (style=8)
      fireEvent.click(screen.getByTestId("map-layer-satellite"));
      expect(viewport).toHaveAttribute("data-map-layer", "satellite");
      const satBaseTiles = viewport.querySelectorAll('img[data-tile-role="base"]');
      const satOverlayTiles = viewport.querySelectorAll('img[data-tile-role="overlay"]');
      expect(satBaseTiles.length).toBeGreaterThan(1);
      expect(satOverlayTiles.length).toBe(satBaseTiles.length);
      expect(satBaseTiles[0]).toHaveAttribute("referrerpolicy", "no-referrer");
      expect(satOverlayTiles[0]).toHaveAttribute("referrerpolicy", "no-referrer");
      expect(satBaseTiles[0]?.getAttribute("src")).toMatch(/webst0[1-4]\.is\.autonavi\.com\/appmaptile\?style=6/);
      expect(satOverlayTiles[0]?.getAttribute("src")).toMatch(/webst0[1-4]\.is\.autonavi\.com\/appmaptile\?style=8/);

      // Switch to 深色底图 (patrol) -> applies pane-level dark filter attribute
      fireEvent.click(screen.getByTestId("map-layer-patrol"));
      expect(shell).toHaveAttribute("data-basemap", "patrol");
      fireEvent.click(screen.getByTestId("map-layer-street"));

      // Expand / Collapse full-width container class
      const mapCard = screen.getByTestId("topology-map-card");
      const expandBtn = screen.getByTestId("map-expand-toggle");
      expect(mapCard.className).toContain("sl-workbench-map-col");
      fireEvent.click(expandBtn);
      expect(expandBtn).toHaveTextContent("收起");
      expect(mapCard.className).toContain("sl-workbench-full-col");
      fireEvent.click(expandBtn);

      // Fractional zoom (+0.5 steps) & digital overzoom past Z18 up to Z20.0!
      const zoomIndicator = screen.getByTestId("map-zoom-indicator");
      const initialZoom = Number(zoomIndicator.textContent?.replace("Z", ""));
      fireEvent.click(screen.getByTestId("map-zoom-in"));
      expect(Number(zoomIndicator.textContent?.replace("Z", ""))).toBeCloseTo(
        Math.min(20, initialZoom + 0.5),
        2,
      );
      for (let i = 0; i < 10; i += 1) {
        fireEvent.click(screen.getByTestId("map-zoom-in"));
      }
      expect(zoomIndicator).toHaveTextContent("Z20.0");

      fireEvent.click(screen.getByTestId("map-zoom-reset"));
      expect(Number(zoomIndicator.textContent?.replace("Z", ""))).toBeCloseTo(initialZoom, 2);

      // [定位异常] button selects fault pole and flies to >= Z18
      fireEvent.click(screen.getByTestId("map-locate-fault"));
      expect(screen.getByTestId("drawer-pinned-inspector")).toHaveTextContent("爱莲西路001");
      expect(Number(zoomIndicator.textContent?.replace("Z", ""))).toBeGreaterThanOrEqual(18);

      // Partial tile failure (1 tile) does NOT trigger offline fallback; full batch failure triggers fallback + [重试加载底图] recovers!
      const baseImgs = Array.from(viewport.querySelectorAll('img[data-tile-role="base"]'));
      expect(baseImgs.length).toBeGreaterThan(1);
      fireEvent.error(baseImgs[0]!);
      expect(screen.queryByTestId("map-offline-fallback-notice")).toBeNull();
      for (const img of baseImgs.slice(1)) {
        fireEvent.error(img);
      }
      await waitFor(() => expect(screen.getByTestId("map-offline-fallback-notice")).toBeInTheDocument());
      expect(viewport).toHaveAttribute("data-map-layer", "offline");

      fireEvent.click(screen.getByTestId("map-retry-tiles"));
      await waitFor(() => expect(screen.queryByTestId("map-offline-fallback-notice")).toBeNull());
      expect(viewport.querySelectorAll('img[data-tile-role="base"]').length).toBeGreaterThan(1);
    } finally {
      view.unmount();
    }
  });

  it("switches seamlessly between 宝泉巷 (5 poles) and 0079 万宝街全辖 (30 poles across 2 streets), filters by status/street, shows honest 0-match search, and inspects unmapped (0,0) poles", () => {
    const cab0079: CanvasTopologyResponse["cabinets"][number] = {
      cabinet_id: "cab-0079",
      cabinet_code: "0079",
      rtu_id: "rtu-0079",
      rtu_code: "07740079",
      name: "万宝街",
      road: "万宝街",
      registered_road: "万宝街",
      is_cross_street: true,
      lng: 111.551,
      lat: 24.412,
      status: "downstream_warn",
      u_a: 229.1,
      u_b: 228.6,
      u_c: 229.0,
      i_a: 8.4,
      i_b: 7.9,
      i_c: 8.1,
      alarm_count: 0,
      cop_date: "2026-12-26 18:35:00",
      downstream_poles: 30,
      downstream_faults: 4,
      total_poles: 30,
      total_fault_poles: 4,
      road_poles: 5,
      road_fault_poles: 0,
      street_breakdown: [
        { road: "万宝街", poles: 25, fault_poles: 4, unlit: 2, lit_alarm: 2, lit: 13, unmonitored: 8 },
        { road: "宝泉巷", poles: 5, fault_poles: 0, unlit: 0, lit_alarm: 0, lit: 5, unmonitored: 0 },
      ],
    };

    const baoquanPoles: CanvasTopologyResponse["poles"] = Array.from({ length: 5 }, (_, i) => ({
      pole_id: `bq-${i + 1}`,
      pole_code: `宝泉巷00${i + 1}`,
      road: "宝泉巷",
      cabinet_code: "07740079",
      lng: 111.5512 + i * 0.00015,
      lat: 24.4121 + i * 0.00008,
      status: "lit" as const,
      voltage: 228.5,
      current_a: 0.65,
      power_w: 148,
      arms: [{ effect: "主道灯", rated_w: 150, active_w: 148, switch_on: true, dimming: 100 }],
    }));

    const wanbaoPoles: CanvasTopologyResponse["poles"] = Array.from({ length: 25 }, (_, i) => ({
      pole_id: `wb-${i + 1}`,
      pole_code: `万宝街${String(i + 1).padStart(3, "0")}`,
      road: "万宝街",
      cabinet_code: "07740079",
      // Make 万宝街025 an unmapped (0, 0) pole to verify unmapped inspection!
      lng: i === 24 ? 0 : 111.5495 + i * 0.00012,
      lat: i === 24 ? 0 : 24.4112 + i * 0.00006,
      status:
        i < 2
          ? ("unlit" as const)
          : i < 4
            ? ("lit_alarm" as const)
            : i < 12 ? "daytime_off" : "lit",
      last_night_status: i < 4 ? undefined : i < 12 ? "unmonitored" : "lit",
      has_coplog: i < 4 || i >= 12,
      voltage: i < 2 ? 0 : 227.4,
      current_a: i < 2 ? 0 : 0.52,
      power_w: i < 2 ? 0 : i < 4 ? 19.5 : 120,
      arms: [{ effect: "主道灯", rated_w: 120, active_w: i < 2 ? 0 : i < 4 ? 19.5 : 120, switch_on: i >= 2, dimming: 100 }],
    }));

    const roadScopeData: CanvasTopologyResponse = {
      scope_mode: "road",
      streets: [
        { street_id: "st-bq", street_name: "宝泉巷", pole_count: 5, lamp_count: 5, open_rate_pct: 100, live_fault_poles: 0 },
        { street_id: "st-wb", street_name: "万宝街", pole_count: 25, lamp_count: 29, open_rate_pct: 100, live_fault_poles: 4 },
      ],
      selected: { road: "宝泉巷", cabinet_code: "07740079", search: "", scope_mode: "road" },
      cabinets: [cab0079],
      poles: baoquanPoles,
      causal_chain: {
        verdict_level: "healthy",
        verdict_title: "0079 万宝街：宝泉巷段 5 杆供电正常",
        verdict_detail: "当前仅展示宝泉巷 5 杆，另跨万宝街 25 杆（异常 4 杆）",
        cross_street_note: "该配电箱同时向万宝街供电 25 杆（检出 4 杆异常）",
        scope: "road",
        focus_cabinet_code: "07740079",
        nodes: [{ layer: "1. 道路走廊", title: "宝泉巷", subtitle: "5杆", status: "ok" }],
      },
    };

    const fullCabinetData: CanvasTopologyResponse = {
      ...roadScopeData,
      scope_mode: "cabinet",
      selected: {
        road: "万宝街",
        origin_road: "宝泉巷",
        cabinet_code: "07740079",
        search: "",
        scope_mode: "cabinet",
      },
      poles: [...wanbaoPoles, ...baoquanPoles],
      causal_chain: {
        verdict_level: "isolated_lamp",
        verdict_title: "0079 万宝街全辖 30 杆：检出 4 杆异常（未亮 2 杆 + 亮灯有告警 2 杆）",
        verdict_detail: "跨万宝街 25 杆 + 宝泉巷 5 杆，箱体供电正常",
        scope: "cabinet",
        focus_cabinet_code: "07740079",
        nodes: [{ layer: "7. 照明灯杆", title: "全辖 30 杆", subtitle: "未亮2 / 亮灯有告警2 / 无单控8", status: "warn" }],
      },
    };

    const onQuery = vi.fn();
    const onExecuteGlobalSearch = vi.fn();
    const view = render(
      <TopologySpatialView
        data={roadScopeData}
        loading={false}
        focus={null}
        focusSeq={0}
        onQuery={(params) => {
          onQuery(params);
          if (params.search) onExecuteGlobalSearch(params.search);
        }}
        onNavigateTab={() => {}}
        onSendPrompt={() => {}}
      />,
    );

    try {
      // 1) Road view on 宝泉巷 displays prominent Scope Switcher Bar & explicit cross-street breakdown (ZERO gaslighting!)
      expect(screen.getByTestId("map-cabinet-" + cab0079.rtu_code)).toHaveTextContent("本路异常0 全箱异常4");
      fireEvent.click(screen.getByTestId("drawer-tab-cabinets"));
      expect(screen.getByTestId("drawer-cabinet-row-" + cab0079.rtu_code)).toHaveTextContent("本路异常0 全箱异常4");
      fireEvent.click(screen.getByTestId("drawer-tab-poles"));
      const scopeBar = screen.getByTestId("topology-scope-switcher");
      expect(scopeBar).toHaveTextContent("按道路查看： 宝泉巷 (5杆 | 异常0)");
      expect(scopeBar).toHaveTextContent("看该箱全部供电范围： 0079 万宝街 (30杆 | 跨2条路 | 异常4杆)");
      fireEvent.click(screen.getByTestId("drawer-tab-detail"));
      expect(screen.getByTestId("drawer-pinned-inspector")).toHaveTextContent(
        "本路(宝泉巷)供电 5 杆(异常0) | 该箱共管灯杆 30 杆(异常4)",
      );

      // M-13: Typing "万宝" while viewing 宝泉巷's 5 poles shows honest 0-match state (NEVER falls back to showing 5 宝泉巷 poles!)
      fireEvent.click(screen.getByTestId("drawer-tab-poles"));
      const localSearch = screen.getByTestId("drawer-local-search");
      fireEvent.change(localSearch, { target: { value: "万宝" } });
      expect(screen.getByTestId("drawer-empty-search")).toHaveTextContent(
        "当前范围无匹配项，按回车执行全城检索",
      );
      expect(screen.queryByTestId("drawer-pole-row-宝泉巷001")).toBeNull();
      fireEvent.change(localSearch, { target: { value: "" } });
      expect(screen.getByTestId("drawer-pole-row-宝泉巷001")).toBeInTheDocument();

      // 2) Click [按配电箱全辖查看] -> fires onQuery({ road: "宝泉巷", cabinet_code: "07740079", scope_mode: "cabinet" })
      fireEvent.click(screen.getByTestId("scope-btn-cabinet"));
      expect(onQuery).toHaveBeenCalledWith({
        road: "宝泉巷",
        cabinet_code: "07740079",
        scope_mode: "cabinet",
      });

      // M-07: While loading single-cabinet / cross-street chain, causal chain displays loading shimmer instead of stale verdict!
      view.rerender(
        <TopologySpatialView
          data={roadScopeData}
          loading={true}
          focus={null}
          focusSeq={0}
          onQuery={onQuery}
          onNavigateTab={() => {}}
          onSendPrompt={() => {}}
        />,
      );
      expect(screen.getByTestId("topology-causal-loading")).toBeInTheDocument();

      // Full 30-pole cabinet payload arrives
      view.rerender(
        <TopologySpatialView
          data={fullCabinetData}
          loading={false}
          focus={null}
          focusSeq={0}
          onQuery={onQuery}
          onNavigateTab={() => {}}
          onSendPrompt={() => {}}
        />,
      );

      // Map, Drawer tab, Cabinet Card, and 9-Layer Causal Chain ALL reconcile to 30 poles & 4 faults!
      expect(screen.getByTestId("drawer-tab-poles")).toHaveTextContent("单灯杆 (30)");
      expect(screen.getByTestId("drawer-tab-poles")).toHaveTextContent("异常4");
      expect(screen.getByTestId("topology-causal-scope-pill")).toHaveTextContent(
        "当前诊断范围：0079 万宝街（该箱共管灯杆 30杆）",
      );

      expect(screen.getByTestId("pole-filter-normal")).toHaveTextContent("正常亮灯记录 18");
      expect(screen.getByTestId("pole-filter-unmapped")).toHaveTextContent("无坐标 1");
      const pending = screen.getByTestId("pole-filter-unmonitored");
      expect(pending).toHaveTextContent("未装单控或暂未上报 8");
      fireEvent.click(pending);
      expect(screen.getAllByTestId(/^drawer-pole-row-/)).toHaveLength(8);
      expect(screen.getByTestId("drawer-pole-row-万宝街005")).toHaveTextContent("暂无巡测");
      expect(screen.getByTestId("map-pole-万宝街005")).toHaveAttribute("data-pole-status", "unmonitored");
      fireEvent.click(screen.getByTestId("pole-filter-unmapped"));
      expect(screen.getAllByTestId(/^drawer-pole-row-/)).toHaveLength(1);
      expect(screen.getByTestId("drawer-pole-row-万宝街025")).toBeInTheDocument();
      fireEvent.click(screen.getByTestId("pole-filter-all"));

      // Cross-street filter chips & 5-state pole filter chips work in 0ms
      const streetFilters = screen.getByTestId("pole-street-filters");
      expect(streetFilters).toHaveTextContent("万宝街 25 (异常4)");
      expect(streetFilters).toHaveTextContent("宝泉巷 5");

      fireEvent.click(screen.getByTestId("pole-filter-lit_alarm"));
      expect(screen.getByTestId("drawer-pole-row-万宝街003")).toBeInTheDocument();
      expect(screen.queryByTestId("map-pole-万宝街001")).toBeNull();
      expect(screen.queryByTestId("drawer-pole-row-万宝街001")).toBeNull();

      fireEvent.click(screen.getByTestId("pole-filter-all"));
      fireEvent.click(screen.getByTestId("pole-road-chip-宝泉巷"));
      expect(screen.getByTestId("drawer-pole-row-宝泉巷001")).toBeInTheDocument();
      expect(screen.queryByTestId("drawer-pole-row-万宝街001")).toBeNull();
      expect(screen.queryByTestId("map-pole-万宝街001")).toBeNull();
      expect(screen.getByText(/仅看异常杆/)).toHaveTextContent("显示 5 杆");
      fireEvent.click(screen.getByTestId("pole-road-chip-all"));

      // Inspect unmapped (0, 0) pole 万宝街025 directly from SpatialAssetDrawer!
      expect(screen.queryByTestId("map-pole-万宝街025")).toBeNull();
      expect(screen.getByTestId("map-unmapped-poles-note")).toHaveTextContent("（另 1 杆未录入坐标）");
      fireEvent.click(screen.getByTestId("drawer-pole-row-万宝街025"));
      expect(screen.getByTestId("drawer-pinned-inspector")).toHaveTextContent("万宝街025");
      expect(screen.getByTestId("inspector-unmapped-pole-note")).toHaveTextContent("地图无法定位");

      // Switch to 配电箱 tab in drawer
      fireEvent.click(screen.getByTestId("drawer-tab-cabinets"));
      expect(screen.getByTestId("drawer-cabinet-row-07740079")).toBeInTheDocument();

      fireEvent.change(screen.getByTestId("drawer-local-search"), { target: { value: "万宝" } });
      const search = screen.getByLabelText("搜索道路或设备编码");
      fireEvent.change(search, { target: { value: "0079" } });
      fireEvent.submit(search.closest("form")!);
      expect(onQuery).toHaveBeenLastCalledWith({ road: undefined, search: "0079" });
      expect(screen.getByTestId("drawer-local-search")).toHaveValue("");

      // 3) 1-click return to 按道路查看： 宝泉巷
      fireEvent.click(screen.getByTestId("scope-btn-road"));
      expect(onQuery).toHaveBeenLastCalledWith({
        road: "宝泉巷",
        scope_mode: "road",
      });
    } finally {
      view.unmount();
    }
  });

  it("eliminates spiderweb lines on 永丰路 (132 poles + 3.9km cabinet 0117), renders non-overlapping >=44px labels at Z>=17, and jumps via distant cabinet chip", () => {
    const yongfengPoles: CanvasTopologyResponse["poles"] = Array.from({ length: 132 }, (_, idx) => {
      const pairIdx = Math.floor(idx / 2);
      const isNorthSide = idx % 2 === 0;
      return {
        pole_id: `yf-${idx + 1}`,
        pole_code: `永丰路${String(idx + 1).padStart(3, "0")}`,
        road: "永丰路",
        cabinet_code: "07740117",
        lng: 111.545018 - pairIdx * 0.000169,
        lat: (isNorthSide ? 24.430646 : 24.430334) + pairIdx * 0.000012,
        status: "unmonitored" as const,
        sub_status: "no_controller",
        voltage: 0,
        current_a: 0,
        power_w: 0,
        arms: [{ effect: "主道灯", rated_w: 120, active_w: 0, switch_on: false, dimming: 100 }],
      };
    });

    const yongfengData: CanvasTopologyResponse = {
      streets: [{ street_id: "st-yf", street_name: "永丰路", pole_count: 132, lamp_count: 264, open_rate_pct: 99.2 }],
      selected: { road: "永丰路", cabinet_code: "", search: "" },
      cabinets: [
        {
          cabinet_id: "cab-0117",
          cabinet_code: "0117",
          rtu_id: "rtu-0117",
          rtu_code: "07740117",
          name: "爱莲湖公园2#AL-Z2",
          road: "爱莲西路",
          registered_road: "爱莲西路",
          lng: 111.574886,
          lat: 24.408378,
          status: "online",
          u_a: 231.2,
          u_b: 230.8,
          u_c: 231.0,
          i_a: 24.8,
          i_b: 24.5,
          i_c: 24.7,
          alarm_count: 0,
          cop_date: "2026-12-26 18:30:00",
          downstream_poles: 132,
          downstream_faults: 0,
        },
      ],
      poles: yongfengPoles,
      causal_chain: {
        verdict_level: "healthy",
        verdict_title: "0117 箱变总电流 74.0A 正常带电运行（下游 132 杆为常规直供无单控远传）",
        verdict_detail: "上游回路合闸有流，无异常告警",
        scope: "road",
        focus_cabinet_code: "07740117",
        nodes: [{ layer: "1. 道路走廊", title: "永丰路", subtitle: "纳管 132 杆", status: "ok" }],
      },
    };

    const onQuery = vi.fn();
    const view = render(
      <TopologySpatialView
        data={yongfengData}
        loading={false}
        focus={null}
        focusSeq={0}
        onQuery={onQuery}
        onNavigateTab={() => {}}
        onSendPrompt={() => {}}
      />,
    );

    try {
      // Auto-fit ignores 3.9km cabinet 0117 (>800m) and fits 永丰路 corridor at Z >= 16!
      const zoomIndicator = screen.getByTestId("map-zoom-indicator");
      const initialCorridorZoom = Number(zoomIndicator.textContent?.replace("Z", ""));
      expect(initialCorridorZoom).toBeGreaterThanOrEqual(16);

      // Zero cross-city lead-in lines (>600m), while sequential street-following cable polylines are rendered!
      expect(screen.queryByTestId("map-leadin-07740117")).toBeNull();
      expect(screen.getAllByTestId("map-cable-polyline").length).toBeGreaterThanOrEqual(1);

      const distantChip = screen.getByTestId("map-distant-cabinet-chip");
      expect(distantChip).toHaveTextContent("关联配电箱 0117 距本路段 3.9km");

      // Toggle [走线] OFF & ON
      const cablesToggle = screen.getByTestId("map-cables-toggle");
      expect(cablesToggle).toHaveTextContent("隐藏连线");
      fireEvent.click(cablesToggle);
      expect(cablesToggle).toHaveTextContent("显示连线");
      expect(screen.queryAllByTestId("map-cable-polyline").length).toBe(0);
      fireEvent.click(cablesToggle);
      expect(screen.getAllByTestId("map-cable-polyline").length).toBeGreaterThanOrEqual(1);

      // Zoom to >= Z17 -> non-overlapping (>=44px) pole suffix labels render in poleLabelPane
      while (Number(zoomIndicator.textContent?.replace("Z", "")) < 17) {
        fireEvent.click(screen.getByTestId("map-zoom-in"));
      }
      const labelSpans = Array.from(
        document.querySelectorAll<HTMLElement>('[data-testid^="map-pole-label-"]'),
      );
      expect(labelSpans.length).toBeGreaterThan(0);
      expect(labelSpans.length).toBeLessThan(yongfengPoles.length);
      for (let i = 0; i < labelSpans.length; i += 1) {
        for (let j = i + 1; j < labelSpans.length; j += 1) {
          const xi = Number(labelSpans[i]!.dataset.labelX);
          const yi = Number(labelSpans[i]!.dataset.labelY);
          const xj = Number(labelSpans[j]!.dataset.labelX);
          const yj = Number(labelSpans[j]!.dataset.labelY);
          expect(Math.hypot(xi - xj, yi - yj)).toBeGreaterThanOrEqual(43.9);
        }
      }

      // Jump to 3.9km distant cabinet 0117 and jump back to corridor
      fireEvent.click(distantChip);
      expect(distantChip).toHaveTextContent("点此返回本路段灯杆");
      fireEvent.click(distantChip);
      expect(Number(zoomIndicator.textContent?.replace("Z", ""))).toBeCloseTo(initialCorridorZoom, 2);
    } finally {
      view.unmount();
    }
  });

  it("renders all 452 poles on long corridors, compact 3-tier cabinet pills, <=160m gap breaks, <=600m dashed lead-in, sibling dimming, and sends target_type='cabinet' to Tab 3", () => {
    expect(cabinetFillColor("online")).toBe("#2563eb");
    expect(cabinetFillColor("downstream_warn")).toBe("#d97706");
    expect(cabinetFillColor("alarm")).toBe("#dc2626");
    expect(getPoleMarkerStyle(12)).toEqual({ r: 3, strokeWidth: 0.7 });
    expect(getPoleMarkerStyle(16)).toEqual({ r: 5.5, strokeWidth: 1.3 });
    expect(getPoleMarkerStyle(17)).toEqual({ r: 6.5, strokeWidth: 1.5 });
    expect(getPoleMarkerStyle(19.5)).toEqual({ r: 7.5, strokeWidth: 1.7 });

    // Verify 452 poles render cleanly without 220 truncation
    const corridor452 = render(
      <TopologySpatialView
        data={makeCorridorTopology(452)}
        loading={false}
        focus={null}
        focusSeq={0}
        onQuery={() => {}}
        onNavigateTab={() => {}}
        onSendPrompt={() => {}}
      />,
    );
    expect(document.querySelectorAll('[data-testid^="map-pole-"]').length).toBe(452);
    expect(screen.getByTestId("map-pole-潇贺大道西段452")).toBeInTheDocument();
    corridor452.unmount();

    const xingguangData: CanvasTopologyResponse = {
      streets: [{ street_id: "st-xg", street_name: "星光路", pole_count: 29, lamp_count: 58, open_rate_pct: 100 }],
      selected: { road: "星光路", cabinet_code: "07740088", search: "" },
      cabinets: [
        {
          cabinet_id: "cab-0088",
          cabinet_code: "0088",
          rtu_id: "rtu-0088",
          rtu_code: "07740088",
          name: "城东公园",
          road: "建设路",
          registered_road: "建设路",
          lng: 111.5535,
          lat: 24.4132,
          status: "downstream_warn",
          u_a: 228.7,
          u_b: 228.5,
          u_c: 228.4,
          i_a: 5.1,
          i_b: 6.2,
          i_c: 5.4,
          alarm_count: 0,
          cop_date: "2026-12-26 18:33:00",
          downstream_poles: 29,
          downstream_faults: 5,
        },
        {
          cabinet_id: "cab-0037",
          cabinet_code: "0037",
          rtu_id: "rtu-0037",
          rtu_code: "07740037",
          name: "新风街",
          road: "新风街",
          lng: 111.556,
          lat: 24.414,
          status: "online",
          u_a: 229,
          u_b: 229,
          u_c: 229,
          i_a: 4,
          i_b: 4,
          i_c: 4,
          alarm_count: 0,
          cop_date: "2026-12-26 18:33:00",
        },
      ],
      poles: [
        {
          pole_id: "p1",
          pole_code: "星光路001",
          road: "星光路",
          cabinet_code: "07740088",
          lng: 111.5537,
          lat: 24.4133,
          status: "unlit",
          voltage: 0,
          current_a: 0,
          power_w: 0,
          arms: [],
        },
        {
          pole_id: "p2",
          pole_code: "星光路002",
          road: "星光路",
          cabinet_code: "07740088",
          lng: 111.55395,
          lat: 24.4134,
          status: "lit",
          voltage: 228,
          current_a: 0.5,
          power_w: 120,
          arms: [],
        },
        {
          pole_id: "p3",
          pole_code: "星光路050",
          road: "星光路",
          cabinet_code: "07740088",
          lng: 111.5572,
          lat: 24.4152,
          status: "lit",
          voltage: 228,
          current_a: 0.5,
          power_w: 120,
          arms: [],
        },
        {
          pole_id: "p4",
          pole_code: "星光路051",
          road: "星光路",
          cabinet_code: "07740088",
          lng: 111.55745,
          lat: 24.4153,
          status: "lit",
          voltage: 228,
          current_a: 0.5,
          power_w: 120,
          arms: [],
        },
        {
          pole_id: "p5",
          pole_code: "星光路101",
          road: "星光路",
          cabinet_code: "07740037",
          lng: 111.5562,
          lat: 24.4141,
          status: "lit",
          voltage: 228,
          current_a: 0.5,
          power_w: 110,
          arms: [],
        },
      ],
      causal_chain: {
        verdict_level: "isolated_lamp",
        verdict_title: "0088 下游零散异常",
        verdict_detail: "箱体供电正常",
        scope: "cabinet",
        focus_cabinet_code: "07740088",
        nodes: [{ layer: "1. 道路走廊", title: "星光路", subtitle: "单箱", status: "warn" }],
      },
    };

    const routes = buildSequentialCableRoutes(xingguangData.cabinets, xingguangData.poles);
    const group88 = routes.groups.find((g) => g.cabinetCode === "07740088")!;
    expect(group88.segments).toHaveLength(2);
    expect(group88.leadInPole?.pole_code).toBe("星光路001");

    const onNavigateTab = vi.fn();
    const view = render(
      <TopologySpatialView
        data={xingguangData}
        loading={false}
        focus={null}
        focusSeq={0}
        onQuery={() => {}}
        onNavigateTab={onNavigateTab}
        onSendPrompt={() => {}}
      />,
    );

    try {
      // Compact crisp pill badge (⚡0088 | 异常5) with status fill & selection ring attribute
      const cabPill88 = screen.getByTestId("map-cabinet-07740088");
      expect(cabPill88).toHaveTextContent("⚡0088 | 异常5");
      expect(cabPill88).toHaveAttribute("data-cabinet-fill", "#d97706");
      expect(cabPill88).toHaveAttribute("data-selected", "true");

      const leadIn88 = screen.getByTestId("map-leadin-07740088");
      expect(leadIn88).toHaveAttribute("stroke-dasharray", "5 4");

      // Focused cabinet 07740088 poles stay opacity="1", sibling 07740037 pole dimmed to "0.35"
      expect(screen.getByTestId("map-pole-星光路001")).toHaveAttribute("opacity", "1");
      expect(screen.getByTestId("map-pole-星光路101")).toHaveAttribute("opacity", "0.35");

      fireEvent.click(screen.getByTestId("drawer-tab-detail"));
      // C-01 & D-11: Clicking [去控灯页面测试] on 0088 (registered on 建设路, viewed on 星光路) passes target_type="cabinet", road="星光路"!
      fireEvent.click(
        within(screen.getByTestId("drawer-pinned-inspector")).getByRole("button", { name: /去控灯页面测试/ }),
      );
      expect(onNavigateTab).toHaveBeenCalledWith("control", {
        target_type: "cabinet",
        target: "07740088",
        cabinet_code: "07740088",
        road: "星光路",
      });
    } finally {
      view.unmount();
    }
  });
});

describe("Tabs 3, 4, 5 Safety & Consistency Unit Tests", () => {
  it("handles Tab 3 target_type='cabinet', >6 relay expansion, and conflict/failed live-control responses safely without green checkmark (C-02..C-04)", async () => {
    expect(
      normalizeControlAct({
        stage: "conflict",
        message: "CAS 版本号不匹配，其他值班员已更新该回路策略",
      }),
    ).toEqual({
      stage: "conflict",
      message: "CAS 版本号不匹配，其他值班员已更新该回路策略",
    });

    expect(
      normalizeControlAct({
        stage: "applied",
        result: { status: "failed", message: "RTU 07740088 通信超时未应答" },
      }),
    ).toMatchObject({
      stage: "failed",
      message: "RTU 07740088 通信超时未应答",
    });

    const onSimulate = vi.fn();
    const onControlAct = vi
      .fn()
      .mockResolvedValueOnce({
        stage: "prepared",
        proposal: {
          operation_id: "b".repeat(32),
          kind: "lamp.control",
          title: "0088 城东公园 单箱调光",
          summary: "仅控制 0088 下辖 29 杆",
          target_count: 58,
          risk: "low",
          warnings: [],
          targets: [{ label: "07740088", detail: "58盏" }],
          source_mode: "live",
        },
      })
      .mockResolvedValueOnce({
        stage: "conflict",
        message: "CAS 并发令牌已失效，请重新预览",
      });

    const relays = Array.from({ length: 8 }, (_, idx) => ({
      rtu_code: idx < 6 ? "07740088" : "07740089",
      relay_no: idx + 1,
      cabinet_code: idx < 6 ? "0088" : "0089",
      cabinet_name: idx < 6 ? "星光路东" : "星光路西",
      name: ["1", "支路2", "步道", "5", "5", "6", "7", "支路8（监控）"][idx]!,
      current_a: idx === 4 ? 2.65 : 0, target_lamps: 5,
      state: ["当前合闸", "当前分闸", "台账停用", "合闸启用", "分闸反馈待核"][idx] ?? "当前分闸",
      protected_24h: idx === 7,
    }));

    const view = render(
      <ToastProvider><ControlSimulatorView loadPlans={vi.fn()}
        data={{
          targets: [
            { target_type: "street", value: "星光路", label: "星光路（76杆）", poles: 76, lamps: 124 },
          ],
          cabinets: [
            {
              target_type: "cabinet",
              value: "07740088",
              label: "0088 城东公园（29杆 / 58灯）",
              poles: 29,
              lamps: 58,
              road: "星光路",
            },
          ],
          selected_target: {
            target_type: "street",
            target: "星光路",
            poles: 76,
            main_lamps: 0,
            main_kw: 0,
            aux_lamps: 0,
            aux_kw: 0,
            other_lamps: 68,
            other_kw: 8.16,
          },
          relays,
          existing_plans: [],
          simulation: {
            sunrise: "07:15",
            sunset: "17:53",
            is_daytime_cut: false,
            nightly_saved_kwh: 22.4,
            monthly_saved_kwh: 672,
            monthly_saved_cny: 524,
            curve: [],
          },
          live_control: true,
        }}
        loading={false}
        focus={null}
        focusSeq={0}
        onSimulate={onSimulate}
        onControlAct={onControlAct}
        onSendPrompt={() => {}}
      /></ToastProvider>,
    );

    try {
      // C-03: Unselected landscape lights must not be counted as main/aux targets.
      expect(screen.getByTestId("control-confirm-gate")).toHaveTextContent("该目标没有主道灯或辅道灯");
      expect(screen.getByLabelText("勾选控制主道灯")).toBeDisabled();
      expect(screen.getByLabelText("勾选控制辅道灯")).toBeDisabled();
      expect(screen.queryByRole("button", { name: "① 预览影响范围" })).toBeNull();
      expect(screen.getByText(/有电流 2.65 A，核对开关反馈/)).toHaveClass("text-orange-800");
      expect(screen.getByText("分闸反馈待核")).toBeVisible();
      expect(screen.getByText(/28 盏未匹配本箱支路/)).toBeVisible();

      const panel = screen.getByTestId("control-relay-panel");
      expect(panel).toHaveTextContent("共关联 2 座配电箱 / 8 路支路");
      expect(panel).toHaveTextContent("24小时常供电支路保护");
      expect(panel).not.toHaveTextContent(/excludeExtPower|合闸启用|支路1 1|支路2 支路2/);
      expect(within(panel).getByText("支路1")).toBeVisible();
      expect(within(panel).getByText("支路2")).toBeVisible();
      expect(within(panel).getByText("支路4")).toBeVisible();
      expect(within(panel).getByText("支路3（步道）")).toBeVisible();
      expect(within(panel).getByText("台账停用")).toBeVisible();
      expect(within(panel).getByText("状态待回传")).toBeVisible();
      expect(within(panel).getAllByTestId("relay-position")).toHaveLength(6);
      const west = screen.getByTestId("relay-group-0089");
      expect(west).toHaveTextContent("星光路西");
      expect(west).toHaveTextContent("分闸 2");
      expect(west).toHaveTextContent("支路8（监控）");
      expect(west).toHaveTextContent("🔒 24小时常供电保护（禁断电）");
      const expandRelaysBtn = screen.getByTestId("control-relays-expand");
      expect(expandRelaysBtn).toHaveTextContent("展开其余 2 路支路");
      fireEvent.click(expandRelaysBtn);
      expect(within(west).getByText("支路7")).toBeVisible();
      expect(within(panel).getAllByTestId("relay-position")).toHaveLength(8);
      fireEvent.click(expandRelaysBtn);
      expect(within(west).queryByText("支路7")).toBeNull();

      // Switch to 按配电箱控灯 -> selects 07740088
      fireEvent.click(screen.getByTestId("ctrl-mode-cabinet"));
      expect(onSimulate).toHaveBeenCalledWith(
        expect.objectContaining({ target_type: "cabinet", target: "07740088" }),
      );

      expect(screen.queryByRole("button", { name: "① 预览影响范围" })).toBeNull();
      expect(onControlAct).not.toHaveBeenCalled();
      const box = normalizeControlSim(createFixtureRpcResponder()("smartlight.canvas.control_sim",
        { target_type: "cabinet", target: "07740088" }));
      box.selected_target.aux_lamps = 0;
      view.rerender(<ToastProvider><ControlSimulatorView loadPlans={vi.fn()} data={box} loading={false}
        focus={null} focusSeq={0} onSimulate={onSimulate} onControlAct={onControlAct} onSendPrompt={vi.fn()} />
      </ToastProvider>);
      expect(screen.getByLabelText("勾选控制辅道灯")).not.toBeChecked();
      expect(screen.getByRole("button", { name: /仅调辅道/ })).toBeDisabled();
      // Prepare -> Confirm returns stage="conflict" -> resets to draft with error, NEVER shows green ✓!
      fireEvent.click(screen.getByRole("button", { name: "① 预览影响范围" }));
      const confirmBtn = await screen.findByRole("button", { name: "② 确认执行" });
      fireEvent.click(confirmBtn);

      await waitFor(() =>
        expect(screen.getByText(/CAS 并发令牌已失效/)).toBeInTheDocument(),
      );
      expect(screen.getByRole("button", { name: "① 预览影响范围" })).toBeInTheDocument();
      expect(screen.getByTestId("control-confirm-gate")).not.toHaveTextContent("实控回执");
    } finally {
      view.unmount();
    }
  });

  it("keeps smart lighting views city-neutral and free of amber utilities", () => {
    const sources = import.meta.glob<string>("../../smartlight/*.tsx", { eager: true, query: "?raw", import: "default" });
    expect(Object.keys(sources).length).toBeGreaterThan(0);
    for (const [file, source] of Object.entries(sources)) {
      expect(source.match(/贺州|(?:bg|border|text|ring)-amber-/g), file).toBeNull();
    }
  });

  it("exports all sorted alarm matches beyond the page after type, order and search filters", async () => {
    const base = { kind: "cabinet", severity: "critical", alarm_name: "支路漏电", road: "东街", rtu_code: "0012",
      sample_poles: ["东路001"], related_poles: ["东路001", "东路002"], evidence: "漏电,待核",
      alarm_last_at: "2027-02-01 06:00" };
    const data = normalizeAlarms({ clusters: [
      ...Array.from({ length: 31 }, (_, i) => ({ ...base, event_id: "C" + i, title: "箱" + i,
        alarm_first_at: "2027-01-" + String(i + 1).padStart(2, "0") + " 20:00" })),
      { ...base, event_id: "assigned" }, { ...base, event_id: "west", road: "西路" },
      { ...base, event_id: "other", alarm_name: "断路" }, { ...base, event_id: "lamp", kind: "lamp" },
    ] });
    const board = normalizeWorkBoard({ notes: [], orders: [
      { source_kind: "alarm_cluster", source_ref: "assigned", status: "in_progress" },
      { source_kind: "alarm_cluster", source_ref: "C0", status: "closed" },
    ] });
    const panel = (filter: CanvasAlarmFilter) => <ToastProvider>
      <AlarmsFunnelView data={data} board={board} filter={filter} loading={false} onFilterChange={vi.fn()}
        onDispose={vi.fn()} onNavigateTab={vi.fn()} onExportRepairXlsx={vi.fn()} onSendPrompt={vi.fn()} />
    </ToastProvider>;
    const view = render(panel("cabinet"));
    fireEvent.click(screen.getByTestId("alarms-unassigned-toggle"));
    fireEvent.click(within(screen.getByTestId("alarms-type-pills")).getByText(/支路漏电/));
    const search = screen.getByLabelText("搜索告警");
    fireEvent.change(search, { target: { value: "东街" } });
    fireEvent.change(screen.getByTestId("alarms-sort-select"), { target: { value: "newest" } });
    expect(screen.getAllByTestId(/^alarm-cluster-/)).toHaveLength(30);
    const button = screen.getByTestId("alarms-export-filtered-csv");
    const csv = await downloadCsv(button, "当前筛选告警清单.csv");
    expect(csv).toHaveLength(32);
    expect(csv[0]).toBe("优先级,分类,告警标题,告警类型,所属道路,配电箱,关联灯杆,首次告警时间,最近上报时间,核验依据,工单状态");
    expect(csv[1]).toBe('紧急,配电箱告警,箱30,支路漏电,东街,0012,东路001、东路002,2027-01-31 20:00,2027-02-01 06:00,"漏电,待核",未转工单');
    expect(csv.at(-1)).toContain('箱0,支路漏电,东街,0012,东路001、东路002,2027-01-01 20:00,2027-02-01 06:00,"漏电,待核",已关闭');
    fireEvent.change(search, { target: { value: "无匹配" } });
    expect(button).toBeDisabled();
    view.rerender(panel("plan_false"));
    expect(screen.queryByTestId("alarms-export-filtered-csv")).toBeNull();
  });

  it("filters only pending alarms with open linked orders and copies a verdict or raw evidence", async () => {
    const data = normalizeAlarms({ clusters: [
      { event_id: "A", kind: "cabinet", title: "甲箱停电" },
      { event_id: "B", kind: "lamp", title: "乙杆漏电" },
      { event_id: "C", kind: "lamp", title: "丙杆灭灯" },
      { event_id: "D", kind: "lamp", title: "丁杆灭灯", road: "东路", evidence: "有电无功率",
        evidence_detail: { verdict: "主道灯未亮" } },
      { event_id: "E", kind: "lamp", title: "戊杆离线", road: "西路", evidence: "连续离线" },
    ] });
    const board = normalizeWorkBoard({ notes: [], orders: [
      ...["pending", "in_progress", "verified", "closed"].map((status, i) => ({
        source_kind: "alarm_cluster", source_ref: "ABCD"[i], order_id: "R" + i, status,
      })),
      { source_kind: "pole", source_ref: "E", order_id: "R5", status: "pending" },
    ] });
    const panel = (filter: CanvasAlarmFilter, linked = true) => <ToastProvider>
      <AlarmsFunnelView data={data} board={linked ? board : undefined} filter={filter} loading={false}
        onFilterChange={vi.fn()} onDispose={vi.fn()} onNavigateTab={vi.fn()} onExportRepairXlsx={vi.fn()} onSendPrompt={vi.fn()} />
    </ToastProvider>;
    const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
    const view = render(panel("all"));
    const toggle = screen.getByTestId("alarms-unassigned-toggle");
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(screen.getAllByTestId(/^alarm-cluster-/)).toHaveLength(2);
    expect(screen.getByTestId("alarm-filter-all")).toHaveTextContent("(5)");
    const card = within(screen.getByTestId("alarm-cluster-D"));
    fireEvent.click(card.getByTestId("alarm-copy-summary"));
    expect(await card.findByText("已复制")).toBeVisible();
    expect(write).toHaveBeenCalledWith("【路灯故障】丁杆灭灯 / 道路：东路 / 结论：主道灯未亮");
    fireEvent.click(within(screen.getByTestId("alarm-cluster-E")).getByText("复制故障"));
    await waitFor(() => expect(write).toHaveBeenLastCalledWith("【路灯故障】戊杆离线 / 道路：西路 / 结论：连续离线"));
    fireEvent.click(toggle);
    expect(screen.getAllByTestId(/^alarm-cluster-/)).toHaveLength(5);
    for (const mode of ["disposed", "recovered", "plan_false", "all"] as const) {
      view.rerender(panel(mode, mode !== "all"));
      expect(screen.queryByTestId("alarms-unassigned-toggle")).toBeNull();
    }
  });

  it("sorts all pending faults before paging and combines the top seven exact types with search", () => {
    const data = normalizeAlarms({ clusters: [
      { event_id: "A", kind: "cabinet", title: "甲箱", alarm_name: "支路漏电", alarm_first_at: "2027-01-01 01:00:00" },
      { event_id: "B", kind: "lamp", title: "东杆", alarm_name: "灯杆漏电", alarm_first_at: "2026-12-01 23:00:00" },
      { event_id: "C", kind: "lamp", title: "东杆副臂", alarm_name: "灯杆漏电预警", alarm_last_at: "2027-01-02 20:00:00" },
      ...Array.from({ length: 30 }, (_, i) => ({ event_id: "X" + i, kind: "lamp", title: "杆" + i, alarm_name: "其他" + i })),
      { event_id: "D", kind: "lamp", title: "西杆", alarm_name: "灯杆漏电", alarm_first_at: "2027-01-02 22:00:00" },
      { event_id: "E", kind: "lamp", title: "已处理", alarm_name: "灯杆漏电", disposed: true },
    ] });
    function Panel() {
      const [filter, setFilter] = useState<CanvasAlarmFilter>("all");
      return <ToastProvider><AlarmsFunnelView data={data} filter={filter} onFilterChange={setFilter}
        loading={false} onDispose={vi.fn()} onExportRepairXlsx={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />
      </ToastProvider>;
    }
    render(<Panel />);
    const sort = screen.getByTestId("alarms-sort-select");
    const first = () => screen.getAllByTestId(/^alarm-cluster-/)[0]?.dataset.testid;
    expect(sort).toHaveValue("priority");
    expect(first()).toBe("alarm-cluster-A");
    for (const [value, id] of [["newest", "D"], ["oldest", "B"], ["priority", "A"]]) {
      fireEvent.change(sort, { target: { value } });
      expect(first()).toBe("alarm-cluster-" + id);
      if (value === "newest") expect(screen.getAllByTestId(/^alarm-cluster-/)[1]?.dataset.testid).toBe("alarm-cluster-C");
    }
    const pills = within(screen.getByTestId("alarms-type-pills"));
    expect(pills.getAllByRole("button")).toHaveLength(8);
    const leak = pills.getByRole("button", { name: /灯杆漏电\s*\(2\)/ });
    fireEvent.click(leak);
    expect(screen.getAllByTestId(/^alarm-cluster-/)).toHaveLength(2);
    fireEvent.change(screen.getByLabelText("搜索告警"), { target: { value: "东杆" } });
    expect(screen.getAllByTestId(/^alarm-cluster-/)).toHaveLength(1);
    expect(first()).toBe("alarm-cluster-B");
    fireEvent.click(leak);
    expect(screen.getAllByTestId(/^alarm-cluster-/)).toHaveLength(2);
    fireEvent.click(leak);
    fireEvent.click(screen.getByTestId("alarm-filter-lamp"));
    expect(pills.getByRole("button", { name: /全部类型/ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getAllByTestId(/^alarm-cluster-/)).toHaveLength(2);
  });

  it("filters exact raw types across active, noise and recovered lists and clears the previous focus", async () => {
    const data = normalizeAlarms({
      funnel: { raw_total: 6, active_clusters: 1, isolated_faults: 3, self_recovered: 1, plan_total: 1,
        raw_breakdown: {
          lamp_total: 5, cabinet_total: 1,
          lamp_types: ["不在线", "不在线（连续）", "灯杆漏电", "欠流报警", "灯源故障"].map(name => ({ name, count: 1 })),
          cabinet_types: [{ name: "回路断路", count: 1 }],
        } },
      noise_groups: fixtureNoiseGroups(false, "dimming", 1),
      clusters: [
        { event_id: "PLAN-A", kind: "plan_false", title: "甲杆 / 欠流报警", rule_key: "under05", alarm_name: "欠流报警" },
        { event_id: "LAMP-B", kind: "lamp", title: "乙杆 / 不在线" },
        { event_id: "LAMP-C", kind: "lamp", title: "丙杆 不在线（连续）" },
        { event_id: "LAMP-D", kind: "lamp", title: "丁杆 / 灯杆漏电", evidence: "此前不在线，仍需复核" },
        { event_id: "CAB-E", kind: "cabinet", title: "甲箱 支路回路断路致下游连片未亮" },
        { event_id: "REC-F", kind: "recovered", title: "戊杆 / 灯源故障" },
      ],
    });
    function Panel() {
      const [filter, setFilter] = useState<CanvasAlarmFilter>("plan_false");
      const [keyword, setKeyword] = useState("");
      return <ToastProvider><AlarmsFunnelView data={data} filter={filter} onFilterChange={setFilter}
        initialEvent="PLAN-A" initialKeyword="甲杆" keyword={keyword} onKeyword={setKeyword}
        loading={false} onDispose={vi.fn()} onExportRepairXlsx={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />
      </ToastProvider>;
    }
    render(<Panel />);
    expect(screen.getByText("当前仅查看指定告警")).toBeVisible();
    async function pick(name: string, id: string) {
      fireEvent.click(screen.getByTestId("alarm-funnel-raw-card"));
      const popup = await screen.findByTestId("raw-alarm-breakdown-popover");
      expect(popup).toHaveTextContent("点击任一告警类型可直接筛选明细");
      fireEvent.click(within(popup).getByText(name).closest("button")!);
      await waitFor(() => expect(popup).not.toBeInTheDocument());
      expect(screen.getByLabelText("搜索告警")).toHaveValue(name);
      expect(screen.queryByText("当前仅查看指定告警")).toBeNull();
      expect(screen.getAllByTestId(/^alarm-cluster-/)).toHaveLength(1);
      expect(screen.getByTestId("alarm-cluster-" + id)).toBeVisible();
    }
    await pick("不在线", "LAMP-B");
    expect(screen.getByTestId("alarm-filter-all")).toHaveAttribute("aria-pressed", "true");
    await pick("欠流报警", "PLAN-A");
    await pick("回路断路", "CAB-E");
    expect(screen.getByTestId("alarm-filter-cabinet")).toHaveAttribute("aria-pressed", "true");
    await pick("灯源故障", "REC-F");
    expect(screen.getByTestId("alarm-filter-recovered")).toHaveAttribute("aria-pressed", "true");
    await pick("不在线", "LAMP-B");
    fireEvent.change(screen.getByLabelText("搜索告警"), { target: { value: "此前" } });
    expect(screen.getByTestId("alarm-cluster-LAMP-D")).toBeVisible();
  });

  it("opens the raw alarm breakdown on hover, click and focus without exposing source codes", async () => {
    const raw = {
      lamp_total: "1859", cabinet_total: 43,
      lamp_types: [{ name: "欠流报警（htch003）", count: "1858" }, { name: "不在线", count: 1 }],
      cabinet_types: [{ name: "回路欠电流", count: 41 }, { name: "回路断路", count: 2 }],
    };
    const panel = (breakdown?: typeof raw, active = true) => <ToastProvider><AlarmsFunnelView
      data={normalizeAlarms({ funnel: { raw_total: 1902, raw_breakdown: breakdown } })}
      isActive={active} loading={false} filter="all" onFilterChange={vi.fn()} onDispose={vi.fn()}
      onExportRepairXlsx={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>;
    const view = render(panel(raw));
    try {
      const card = screen.getByTestId("alarm-funnel-raw-card");
      const closed = () => expect(screen.queryByTestId("raw-alarm-breakdown-popover")).toBeNull();
      expect(card).toHaveTextContent("已按灯杆、灯臂和告警类型合并重复记录，不重不漏。");
      closed();
      fireEvent.mouseEnter(card);
      const popup = await screen.findByTestId("raw-alarm-breakdown-popover");
      expect(popup).toHaveTextContent("原始告警类型明细");
      expect(popup).toHaveTextContent("共 1,902 条");
      expect(popup).toHaveTextContent("单灯告警（共 1,859 条）");
      expect(popup).toHaveTextContent("配电箱告警（共 43 条）");
      expect(popup).not.toHaveTextContent(/htch|sl\.|alarm_state|报表|非当前/i);
      for (const [name, count] of [["欠流报警", "1,858"], ["不在线", "1"], ["回路欠电流", "41"], ["回路断路", "2"]]) {
        expect(within(popup).getByText(name).closest("li")).toHaveTextContent(count);
      }
      fireEvent.mouseLeave(card);
      fireEvent.mouseEnter(popup);
      expect(popup).toBeVisible();
      fireEvent.mouseLeave(popup);
      await waitFor(closed);
      fireEvent.click(card);
      expect(await screen.findByTestId("raw-alarm-breakdown-popover")).toBeVisible();
      fireEvent.click(card);
      await waitFor(closed);
      act(() => card.focus());
      expect(await screen.findByTestId("raw-alarm-breakdown-popover")).toBeVisible();
      fireEvent.keyDown(card, { key: "Escape" });
      await waitFor(closed);
      expect(card).toHaveFocus();
      fireEvent.click(card);
      view.rerender(panel(raw, false));
      await waitFor(closed);
      view.rerender(panel());
      expect(normalizeAlarms({ funnel: { raw_total: 10 } }).funnel.raw_breakdown).toBeUndefined();
      expect(normalizeAlarms({ funnel: { raw_total: 10, raw_breakdown: raw } }).funnel.raw_breakdown).toBeUndefined();
      expect(normalizeAlarms({ funnel: { raw_total: 1902, raw_breakdown: { ...raw, lamp_types: [] } } })
        .funnel.raw_breakdown).toBeUndefined();
      fireEvent.mouseEnter(screen.getByTestId("alarm-funnel-raw-card"));
      closed();
      expect(screen.queryByText(/悬停查看/)).toBeNull();
    } finally { view.unmount(); }
  });

  it("navigates REC-* RTU and CAB-* clusters to scope_mode='cabinet' and paginates >30 alarms (A-02, A-03)", () => {
    const clusters = Array.from({ length: 35 }, (_, idx) => ({
      event_id: idx === 0 ? "REC-07740012" : `CAB-0774${String(idx + 1).padStart(4, "0")}`,
      kind: idx === 0 ? ("recovered" as const) : ("cabinet" as const),
      severity: idx === 0 ? ("recovered" as const) : ("high" as const),
      title: `告警事件 #${idx + 1}`,
      road: idx === 0 ? "八达路3#配电箱" : "平安西路",
      focus_road: idx === 0 ? "" : "平安西路",
      device_code: idx === 0 ? "07740012" : `0774${String(idx + 1).padStart(4, "0")}`,
      raw_count: 3,
      evidence: "测试证据",
      sample_poles: [],
      recovered: idx === 0,
      disposed: false,
      disposed_at: null,
    }));

    const onNavigateTab = vi.fn();
    const view = render(
      <AlarmsFunnelView
        data={{
          funnel: {
            raw_total: 200,
            daytime_or_transient_filtered: 20,
            chronic_comm_offline: 30,
            self_recovered: 1,
            clustered_lamp_alarms: 100,
            active_clusters: 34,
            isolated_faults: 0,
          },
          clusters,
        }}
        loading={false}
        filter="all"
        onFilterChange={() => {}}
        onDispose={async () => ({ rehearsal: true, disposed_count: 0, raw_archived: 0, alarms: { funnel: {} as never, clusters: [] } })}
        onExportRepairXlsx={async () => ({ filename: "a.xlsx", mime_type: "", base64: "UEsDBA==", row_count: 0 })}
        onNavigateTab={onNavigateTab}
        onSendPrompt={() => {}}
      />,
    );

    try {
      // 34 active cabinet items paginated at 30 with [加载更多（剩余 4 项）]
      expect(screen.getByTestId("alarms-load-more")).toHaveTextContent("加载更多（剩余 4 项）");
      fireEvent.click(screen.getByTestId("alarms-load-more"));
      expect(screen.queryByTestId("alarms-load-more")).toBeNull();

      // Clicking [查看地图位置] on a cabinet passes scope_mode="cabinet"
      fireEvent.click(screen.getByTestId("alarm-locate-CAB-07740002"));
      expect(onNavigateTab).toHaveBeenCalledWith("topology", {
        road: "平安西路",
        cabinet_code: "07740002",
        scope_mode: "cabinet",
      });
    } finally {
      view.unmount();
    }

    // Also test REC-07740012 in recovered filter: passes cabinet_code (NOT pole_code) and drops invalid cabinet-name road!
    const recView = render(
      <AlarmsFunnelView
        data={{
          funnel: {
            raw_total: 10,
            daytime_or_transient_filtered: 0,
            chronic_comm_offline: 0,
            self_recovered: 1,
            clustered_lamp_alarms: 0,
            active_clusters: 0,
            isolated_faults: 0,
          },
          clusters: [clusters[0]!,
            { ...clusters[0]!, event_id: "REC-X", device_code: "X-42", rtu_code: " X-42 ", sample_poles: ["关联杆"] }],
        }}
        loading={false}
        filter="recovered"
        onFilterChange={() => {}}
        onDispose={async () => ({ rehearsal: true, disposed_count: 0, raw_archived: 0, alarms: { funnel: {} as never, clusters: [] } })}
        onExportRepairXlsx={async () => ({ filename: "a.xlsx", mime_type: "", base64: "UEsDBA==", row_count: 0 })}
        onNavigateTab={onNavigateTab}
        onSendPrompt={() => {}}
      />,
    );
    try {
      fireEvent.click(screen.getByTestId("alarm-locate-REC-X"));
      expect(onNavigateTab).toHaveBeenLastCalledWith("topology", { cabinet_code: "X-42", scope_mode: "cabinet" });
      fireEvent.click(screen.getByTestId("alarm-locate-REC-07740012"));
      expect(onNavigateTab).toHaveBeenLastCalledWith("topology", {
        cabinet_code: "07740012",
        scope_mode: "cabinet",
      });
    } finally {
      recView.unmount();
    }
  });

  it("expands >10 audit rows, searches locally, and prevents dual-selected :5100 health cards & stale detail tables during loading (E-01, E-02)", () => {
    const auditPayload = normalizeAudit({
      rate_ranking: Array.from({ length: 15 }, (_, idx) => ({
        road: `测试道路${idx + 1}`,
        poles: 50,
        open_rate_pct: 98,
        online_rate_pct: 95,
        unlit_count: 1,
        status: "ok",
      })),
      energy_anomalies: [
        {
          rtu_code: "07740116",
          name: "测试箱变",
          road: "永丰路",
          prev_avg_kwh: 120,
          latest_kwh: 0,
          delta_pct: -100,
          status: "MISSING_METER_UPLOAD",
        },
      ],
      health_cards: [
        { node: "power_deviation", title: "功率偏离", count: 1230, severity: "high", summary: "偏离" },
        { node: "dimming_zero", title: "调光为0%", count: 1611, severity: "medium", summary: "调光0" },
      ],
      health_detail: {
        node: "power_deviation",
        title: "功率偏离明细",
        total_count: 1230,
        columns: ["RTU编号", "道路"],
        rows: [{ RTU编号: "07740085", 道路: "江北路" }],
      },
    });

    expect(auditPayload.energy_anomalies[0]?.flag).toBe("missing_upload");

    // While loading newly clicked dimming_zero (selectedHealthNode="dimming_zero") when data.health_detail is still power_deviation:
    const view = render(
      <EnergyAuditView
        data={auditPayload}
        loading={true}
        chartMode="rate"
        selectedHealthNode="dimming_zero"
        onSelectChartMode={() => {}}
        onSelectHealthNode={() => {}}
        onExportXlsx={async () => ({ filename: "a.xlsx", mime_type: "", base64: "UEsDBA==", row_count: 0 })}
        onNavigateTab={() => {}}
        onSendPrompt={() => {}}
      />,
    );

    try {
      // ONLY dimming_zero is aria-pressed="true" (power_deviation is NOT dual-selected!) and stale rows are hidden behind loading indicator!
      expect(screen.getByTestId("health-card-dimming_zero")).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByTestId("health-card-power_deviation")).toHaveAttribute("aria-pressed", "false");
      expect(screen.getByTestId("health-detail-loading")).toBeInTheDocument();
      expect(screen.queryByText("07740085")).toBeNull();

      // Expand >10 rate rows & filter via search input
      const expandBtn = screen.getByTestId("audit-expand-toggle");
      expect(expandBtn).toHaveTextContent("展开全部 15 条");
      fireEvent.click(expandBtn);
      expect(screen.getByText(/测试道路15/)).toBeInTheDocument();

      fireEvent.change(screen.getByTestId("audit-search-input"), { target: { value: "测试道路15" } });
      expect(screen.getByText(/测试道路15/)).toBeInTheDocument();
      expect(screen.queryByText(/测试道路1（/)).toBeNull();
    } finally {
      view.unmount();
    }
  });
});


describe("SmartLight shift operations", () => {
  it("separates alarm rule counts from pending events in governance and audit", () => {
    const data: GovernanceOverview = {
      pending_noise: 1556, comparisons: [], recent: [],
      totals: { original: 14, automatic: 10, applied: 2, manual: 2, saved: 2 },
      domains: [
        { domain: "alarms", title: "告警误报筛选规则", original: 11, automatic: 9, applied: 1, manual: 1, saved: 1, note: "" },
        { domain: "coords", title: "灯杆坐标补录", original: 3, automatic: 1, applied: 1, manual: 1, saved: 1, note: "" },
      ],
    };
    const drawer = render(<GovernanceCenterDrawer data={data} loading={false} error={false} reload={vi.fn()}
      close={vi.fn()} act={vi.fn()} details={vi.fn()} download={vi.fn()} />);
    const alarms = screen.getByTestId("governance-alarms");
    expect(alarms).toHaveTextContent("按规则计");
    expect(alarms).toHaveTextContent("待处理误报 " + (1556).toLocaleString() + " 条");
    expect(alarms).toHaveTextContent(/总规则\s*11\s*可自动\s*9\s*已启用\s*1\s*需手动选择\s*1/);
    expect(screen.getByTestId("governance-coords")).toHaveTextContent("待处理总数");
    drawer.unmount();
    render(<ToastProvider><EnergyAuditView data={normalizeAudit({})} governance={data} chartMode="rate"
      loading={false} selectedHealthNode={null} onSelectChartMode={vi.fn()} onSelectHealthNode={vi.fn()}
      onExportXlsx={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    expect(screen.getByText("用电异常排查与设备隐患巡检")).toBeVisible();
    expect(screen.getByTestId("audit-governance-alarms")).toHaveTextContent("原系统已有 11 类规则，本地新增启用 1 类");
    expect(screen.getByTestId("audit-governance-coords")).toHaveTextContent("原系统有 3 项，工作台已配置 1 项");
    expect(screen.queryByTestId("energy-filter-group")).toBeNull();
  });

  it("filters abnormal energy including zero and missing readings before paging and searching", () => {
    const rows = [
      { rtu_code: "ok", flag: "normal" }, { rtu_code: "zero", flag: "normal", status_code: "ZERO_METER_READING" },
      { rtu_code: "missing", flag: "normal", status_code: "MISSING_METER_UPLOAD" },
      { rtu_code: "drop", flag: "drop" },
      ...Array.from({ length: 8 }, (_, i) => ({ rtu_code: "spike" + i, flag: "spike" })),
    ];
    const audit = (energy_anomalies: typeof rows) => <ToastProvider>
      <EnergyAuditView data={normalizeAudit({ energy_anomalies })} chartMode="energy" loading={false}
        selectedHealthNode={null} onSelectChartMode={vi.fn()} onSelectHealthNode={vi.fn()}
        onExportXlsx={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />
    </ToastProvider>;
    const view = render(audit(rows));
    const filters = within(screen.getByTestId("energy-filter-group"));
    expect(filters.getByText("全部 (12)")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("audit-expand-toggle")).toHaveTextContent("展开全部 12 条");
    fireEvent.click(filters.getByText("仅看异常与未抄表 (11)"));
    expect(screen.queryByTestId("energy-row-ok")).toBeNull();
    expect(screen.getByTestId("energy-row-zero")).toBeVisible();
    expect(screen.getByTestId("energy-row-missing")).toBeVisible();
    expect(screen.getByTestId("energy-row-drop")).toBeVisible();
    fireEvent.click(screen.getByText("展开全部 11 条"));
    expect(screen.getAllByTestId(/^energy-row-/)).toHaveLength(11);
    const search = screen.getByTestId("audit-search-input");
    fireEvent.change(search, { target: { value: "spike" } });
    expect(screen.getAllByTestId(/^energy-row-/)).toHaveLength(8);
    fireEvent.change(search, { target: { value: "" } });
    view.rerender(audit(rows.slice(0, 1)));
    expect(screen.getByText("当前没有用电异常或未抄表的配电箱")).toBeVisible();
    fireEvent.click(filters.getByText("全部 (1)"));
    expect(screen.getByTestId("energy-row-ok")).toBeVisible();
  });

  it("exports the full filtered energy list with measured zeroes and no fictitious readouts", async () => {
    const base = { name: "南,箱", road: "东路", target_date: "2027-01-02", prev_avg_kwh: 12, latest_kwh: 0 };
    const data = normalizeAudit({ energy_anomalies: [
      { ...base, rtu_code: "A", status_code: "MISSING_METER_UPLOAD" },
      { ...base, rtu_code: "B", status_code: "INVALID_METER_READING", prior_days: 0 },
      { ...base, rtu_code: "C", status_code: "ZERO_METER_READING", comparable: false },
      { ...base, rtu_code: "D", flag: "normal" },
      { ...base, rtu_code: "E", flag: "drop", road: "西路" },
      ...Array.from({ length: 9 }, (_, i) => ({ ...base, rtu_code: "R" + i, latest_kwh: 21, flag: "spike",
        delta_pct: 75, status_label: "电量激增（≥50%）" })),
    ] });
    render(<ToastProvider><EnergyAuditView data={data} chartMode="energy" loading={false}
      selectedHealthNode={null} onSelectChartMode={vi.fn()} onSelectHealthNode={vi.fn()}
      onExportXlsx={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    fireEvent.change(screen.getByTestId("audit-search-input"), { target: { value: "东路" } });
    fireEvent.click(screen.getByText("仅看异常与未抄表 (12)"));
    expect(screen.queryByTestId("energy-row-R8")).toBeNull();
    const rows = await downloadCsv(screen.getByTestId("audit-export-energy-csv"), "配电箱日用电异常清单.csv");
    expect(rows).toEqual([
      "终端编号,配电箱名称,所属道路,抄表日期,前7天日均(kWh),最新日电量(kWh),变化率(%),状态说明",
      'A,"南,箱",东路,2027-01-02,12,,,未抄表，需补抄',
      'B,"南,箱",东路,2027-01-02,,,,电表读数异常，需现场核实',
      'C,"南,箱",东路,2027-01-02,12,0,,回传零电量',
      ...Array.from({ length: 9 }, (_, i) => 'R' + i + ',"南,箱",东路,2027-01-02,12,21,75,电量激增（≥50%）'),
    ]);
    fireEvent.change(screen.getByTestId("audit-search-input"), { target: { value: "北路" } });
    expect(screen.queryByTestId("audit-export-energy-csv")).toBeNull();
  });

  it("keeps invalid readings in meter issues without presenting them as measured zeroes", () => {
    const data = normalizeAudit({ energy_anomalies: [
      { rtu_code: "invalid", status_code: "INVALID_METER_READING", flag: "normal" },
      { rtu_code: "zero", status_code: "ZERO_METER_READING" },
      { rtu_code: "missing", status_code: "MISSING_METER_UPLOAD" },
      { rtu_code: "low", flag: "drop" }, { rtu_code: "high", flag: "spike" }, { rtu_code: "ok" },
    ] });
    render(<ToastProvider><EnergyAuditView data={data} chartMode="energy" loading={false}
      selectedHealthNode={null} onSelectChartMode={vi.fn()} onSelectHealthNode={vi.fn()}
      onExportXlsx={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    const filters = within(screen.getByTestId("energy-filter-group"));
    fireEvent.click(filters.getByText("仅看异常与未抄表 (5)"));
    expect(screen.getByTestId("energy-badge-invalid")).toHaveTextContent("电表读数异常，需现场核实");
    expect(screen.getByTestId("energy-badge-invalid")).toHaveClass("bg-orange-500/20");
    expect(screen.getByTestId("energy-row-invalid")).not.toHaveTextContent("当日 0 kWh");
    fireEvent.click(filters.getByText("剧烈波动 ≥50% (2)"));
    expect(screen.getAllByTestId(/^energy-row-/).map(r => r.dataset.testid)).toEqual(["energy-row-low", "energy-row-high"]);
    fireEvent.click(filters.getByText("未抄表与读数异常 (2)"));
    expect(screen.getAllByTestId(/^energy-row-/).map(r => r.dataset.testid)).toEqual(["energy-row-invalid", "energy-row-missing"]);
    fireEvent.change(screen.getByTestId("audit-search-input"), { target: { value: "invalid" } });
    expect(filters.getByText("未抄表与读数异常 (1)")).toHaveAttribute("aria-pressed", "true");
  });

  it("exports filtered road rates beyond the first ten in display order with blanks for missing readings", async () => {
    const data = normalizeAudit({ rate_ranking: [
      { road: "南路", poles: 23, unlit_count: 1, open_rate_pct: 92, online_rate_pct: 90 },
      { road: "东路", poles: 12, unlit_count: 0, open_rate_pct: 100, online_rate_pct: 99 },
      ...Array.from({ length: 11 }, (_, i) => ({
        road: "东区" + i, report_date: "2027-01-01", poles: 15, lamp_count: 30, unlit_count: 2,
        open_rate_pct: 93.33, online_rate_pct: 95 - i,
      })),
      { road: "东,街", poles: 17, unlit_count: 1, online_rate_pct: 0 },
    ] });
    render(<ToastProvider><EnergyAuditView data={data} chartMode="rate" loading={false}
      selectedHealthNode={null} onSelectChartMode={vi.fn()} onSelectHealthNode={vi.fn()}
      onExportXlsx={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    fireEvent.change(screen.getByTestId("audit-search-input"), { target: { value: "东" } });
    fireEvent.click(screen.getByText("存在未亮 (12)"));
    fireEvent.change(screen.getByLabelText("道路排行排序"), { target: { value: "online" } });
    expect(screen.queryByText("东区0（15杆）")).toBeNull();
    const csv = await downloadCsv(screen.getByTestId("audit-export-rates-csv"), "道路亮灯率与在线率排名.csv");
    expect(csv).toEqual([
      "道路名称,日报日期,亮灯率(%),在线率(%),未亮盏数,总盏数",
      '"东,街",,,0,1,',
      ...Array.from({ length: 11 }, (_, i) => "东区" + (10 - i) + ",2027-01-01,93.33," + (85 + i) + ",2,30"),
    ]);
    fireEvent.change(screen.getByTestId("audit-search-input"), { target: { value: "西路" } });
    expect(screen.queryByTestId("audit-export-rates-csv")).toBeNull();
  });

  it("sorts and filters road rates independently of the default unlit ranking", () => {
    const data = normalizeAudit({ rate_ranking: [
      { road: "甲路", unlit_count: 8, open_rate_pct: 96, online_rate_pct: 95 },
      { road: "乙路", unlit_count: 4, open_rate_pct: 86, online_rate_pct: 97 },
      { road: "丙路", unlit_count: 0, open_rate_pct: 100, online_rate_pct: 88.55 },
    ] });
    render(<ToastProvider><EnergyAuditView data={data} chartMode="rate" loading={false}
      selectedHealthNode={null} onSelectChartMode={vi.fn()} onSelectHealthNode={vi.fn()}
      onExportXlsx={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    const filters = within(screen.getByRole("group", { name: "道路亮灯状态筛选" }));
    const sort = screen.getByLabelText("道路排行排序");
    const roads = () => screen.getAllByText(/路（0杆）/).map(r => r.textContent?.slice(0, 2));
    expect(roads()).toEqual(["甲路", "乙路", "丙路"]);
    fireEvent.change(sort, { target: { value: "online" } });
    expect(roads()).toEqual(["丙路", "甲路", "乙路"]);
    fireEvent.click(filters.getByText("在线率 < 95% (1)"));
    expect(roads()).toEqual(["丙路"]);
    fireEvent.change(sort, { target: { value: "open" } });
    fireEvent.click(filters.getByText("存在未亮 (2)"));
    expect(roads()).toEqual(["乙路", "甲路"]);
    fireEvent.click(filters.getByText("全部 (3)"));
    fireEvent.change(sort, { target: { value: "unlit" } });
    expect(roads()).toEqual(["甲路", "乙路", "丙路"]);
  });

  it("opens the matching monitoring drawer and formats health detail labels and percentages", () => {
    const patrol = vi.fn(), history = vi.fn(), jump = vi.fn(), send = vi.fn();
    const node = "electric_mutation";
    const data = normalizeAudit({ health_cards: [{ node, title: "回路电流变化", count: 3 }],
      health_detail: { node, title: "回路电流变化", total_count: 3,
        columns: ["RTU编号", "RTU名称", "巡测日期", "巡测时间", "突变比例", "灯杆编号", "实测功率(W)"],
        rows: [
          { RTU编号: "0012", RTU名称: "东路配电箱", 巡测日期: "2027-01-01", 巡测时间: "22:10", 突变比例: "20.2128" },
          { RTU编号: "0013", 灯杆编号: "西路001", 突变比例: -8.349, "实测功率(W)": 33.127 },
          { RTU编号: "0014", 突变比例: "无法比较" },
        ] } });
    render(<ToastProvider><EnergyAuditView data={data} selectedHealthNode={node} chartMode="energy" loading={false}
      onPatrol={patrol} onHistory={history} onSelectHealthNode={vi.fn()} onSelectChartMode={vi.fn()}
      onExportXlsx={vi.fn()} onNavigateTab={jump} onSendPrompt={send} /></ToastProvider>);
    const panel = within(screen.getByTestId("health-detail-panel"));
    expect(panel.getAllByRole("columnheader").map(cell => cell.textContent)).toEqual([
      "终端编号", "配电箱名称", "监测日期", "监测时间", "突变比例", "灯杆编号", "实测功率(W)", "操作",
    ]);
    expect(panel.getByText("东路配电箱")).toHaveAttribute("data-column", "配电箱名称");
    expect(panel.getByText("22:10")).toHaveAttribute("data-column", "监测时间");
    expect(panel.getByText("20.2%")).toBeVisible();
    expect(panel.getByText("-8.3%")).toBeVisible();
    expect(panel.getByText("33.13")).toBeVisible();
    expect(panel.getByText("无法比较")).toBeVisible();
    const pole = within(panel.getByText("西路001").closest("tr")!);
    expect(pole.queryByText("查用电")).toBeNull();
    fireEvent.click(pole.getByText("查监测"));
    expect(patrol).toHaveBeenCalledWith({ pole_code: "西路001" });
    fireEvent.click(within(panel.getByText("0012").closest("tr")!).getByText("查用电"));
    expect(history).toHaveBeenCalledWith("0012");
    expect(jump).not.toHaveBeenCalled();
    fireEvent.click(panel.getByText("让小羲生成整改建议"));
    expect(send).toHaveBeenCalledWith(expect.stringContaining("监测时间 22:10，突变比例 20.2%"));
    const input = panel.getByRole("searchbox");
    fireEvent.change(input, { target: { value: "20.2%" } });
    expect(panel.getByText("匹配 1 条")).toBeVisible();
    fireEvent.change(input, { target: { value: "未匹配" } });
    expect(panel.getByText("前 50 条预览中未找到匹配记录，可导出完整清单核对。")).toBeVisible();
  });

  it("exports visible health checks for the chosen dimension without counting unavailable checks as clean", async () => {
    const data = normalizeAudit({
      health_summary: { dimensions: [{ category: "safety", title: "安全与供电隐患" }, { category: "meter", title: "计量与电表健康" }] },
      health_cards: [
        { node: "ok", category: "safety", title: "正常", count: 0 },
        { node: "leak", category: "safety", title: "漏电", severity: "high", count: 3, summary: "支路漏电", advice: "检查绝缘" },
        { node: "unknown", category: "safety", title: "缺相", severity: "medium", available: false },
        { node: "other", category: "records", title: "缺位置", count: 2 },
      ],
    });
    render(<ToastProvider><EnergyAuditView data={data} chartMode="rate" loading={false}
      selectedHealthNode={null} onSelectHealthNode={vi.fn()} onSelectChartMode={vi.fn()}
      onExportXlsx={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    fireEvent.click(screen.getByText("安全与供电"));
    const button = screen.getByTestId("audit-health-export-csv");
    expect(await downloadCsv(button, "照明健康体检清单.csv")).toEqual([
      "分类,检查项名称,风险等级,异常数量,说明,处理建议",
      "安全与供电隐患,漏电,高,3,支路漏电,检查绝缘",
      "安全与供电隐患,缺相,中,获取失败,,",
    ]);
    fireEvent.click(screen.getByText("计量电表"));
    expect(button).toBeDisabled();
  });

  it("keeps unavailable and focused checks visible and searches only the current health preview", () => {
    const jump = vi.fn();
    const audit = (node: string | null, allClear = false) => <ToastProvider><EnergyAuditView
      data={normalizeAudit({ plan_checks: { expired: 31 }, health_cards: [
        { node: "power", title: "偏离", count: allClear ? 0 : 1250 },
        { node: "ok", title: "无异常", count: 0 }, { node: "unknown", title: "待核", available: allClear, count: 0 },
      ], health_detail: node ? { node, total_count: 1250, columns: ["杆号", "道路", "箱号"],
        rows: [{ 杆号: "A01", 道路: "甲路", 箱号: "K1" }, { 杆号: "B02", 道路: "乙路", 箱号: "K2" }] } : null })}
      selectedHealthNode={node} chartMode="rate" loading={false} onSelectHealthNode={vi.fn()}
      onSelectChartMode={vi.fn()} onExportXlsx={vi.fn()} onNavigateTab={jump} onSendPrompt={vi.fn()} /></ToastProvider>;
    const view = render(audit("power"));
    fireEvent.click(screen.getByText("已过期 31 套"));
    expect(jump).toHaveBeenCalledWith("control", { category: "expired_plans" });
    expect(screen.getByTestId("health-card-unknown")).toBeVisible();
    expect(screen.queryByTestId("health-card-ok")).toBeNull();
    fireEvent.click(screen.getByText("全部检查项 (3)"));
    expect(screen.getByTestId("health-card-ok")).toBeVisible();
    fireEvent.click(screen.getByText("仅看有异常项 (2)"));
    const input = screen.getByTestId("health-detail-search");
    for (const value of ["a01", "甲路", "k1"]) {
      fireEvent.change(input, { target: { value } });
      expect(screen.getByText("匹配 1 条")).toBeVisible();
      expect(screen.queryByText("B02")).toBeNull();
    }
    fireEvent.click(screen.getByText("清空"));
    expect(screen.getByText("B02")).toBeVisible();
    fireEvent.change(input, { target: { value: "K2" } });
    view.rerender(audit("ok"));
    expect(screen.getByTestId("health-detail-search")).toHaveValue("");
    expect(screen.getByTestId("health-card-ok")).toHaveAttribute("aria-pressed", "true");
    view.rerender(audit(null, true));
    expect(screen.getAllByTestId(/^health-card-/)).toHaveLength(3);
  });

  it("copies the duty summary with both report dates, pending noise and only the first reminder", async () => {
    const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
    const data = normalizeBriefing({
      kpis: { report_date: "2027-01-01", online_report_date: "2026-12-31", open_rate_pct: 97.52,
        online_rate_pct: 98, root_cause_clusters: 3, isolated_faults: 9 },
      scale: { active_plans: 15, expired_plans: 4, expiring_plans: 0 },
      insights: [{ title: "箱体告警", detail: "请核查东路供电" }, { title: "节电建议" }],
    });
    const governance: GovernanceOverview = { pending_noise: 29, domains: [], comparisons: [], recent: [],
      totals: { original: 10, automatic: 5, applied: 2, manual: 3, saved: 2 } };
    render(<ToastProvider><BriefingView data={data} loading={false} governance={governance}
      onSendPrompt={vi.fn()} onNavigateTab={vi.fn()} onExportHandover={vi.fn()} /></ToastProvider>);
    const copy = screen.getByTestId("briefing-copy-summary");
    expect(copy).toHaveTextContent("复制值班速报");
    fireEvent.click(copy);
    await waitFor(() => expect(copy).toHaveTextContent("已复制"));
    expect(write).toHaveBeenCalledWith([
      "【智慧照明值班速报】",
      "日报亮灯率（2027-01-01）97.52%，在线率（2026-12-31）98.00%",
      "待处置真故障 12 项（配电箱 3 项，独立单灯 9 项），疑似误报待处理 29 条",
      "节能方案：在运行 15 套，已到期 4 套，即将到期 0 套",
      "重点提醒：箱体告警，请核查东路供电",
    ].join("\n"));
  });

  it("links four morning questions to the matching views and sends each once", () => {
    const send = vi.fn();
    const navigate = vi.fn();
    const rpc = createFixtureRpcResponder();
    const data = normalizeBriefing(rpc("smartlight.canvas.briefing", {}));
    const view = render(<ToastProvider><BriefingView data={data} loading={false}
      onSendPrompt={send} onNavigateTab={navigate} onExportHandover={vi.fn()} /></ToastProvider>);
    const chips = within(screen.getByRole("region", { name: "小羲 AI 快捷提问" })).getAllByRole("button");
    expect(chips).toHaveLength(4);
    for (const chip of chips) fireEvent.click(chip);
    expect(send.mock.calls).toEqual(chips.map((chip) => [chip.textContent]));
    expect(send).toHaveBeenLastCalledWith("列出 3 套即将到期的节能方案续期清单");
    expect(navigate.mock.calls).toEqual([
      ["audit", { chart_mode: "rate" }], ["alarms", { category: "cabinet" }],
      ["control", { category: "plan_gaps" }], ["control", { category: "plans_overview" }],
    ]);
    view.unmount();
  });

  it("requests a handover report and uses operator-facing copy", () => {
    const send = vi.fn();
    const rpc = createFixtureRpcResponder();
    const view = render(
      <ToastProvider>
        <BriefingView data={normalizeBriefing(rpc("smartlight.canvas.briefing", {}))} loading={false}
          onSendPrompt={send} onNavigateTab={vi.fn()} onExportHandover={vi.fn()} />
      </ToastProvider>,
    );
    expect(view.container).not.toHaveTextContent(/sl\.|:5100/);
    expect(screen.getByTestId("briefing-kpi-rate")).toHaveTextContent("12-25");
    expect(screen.getByTestId("briefing-kpi-rtu")).toHaveTextContent("全部清单");
    expect(screen.getByText("小羲 AI 重点提醒")).toBeVisible();
    expect(screen.getByText("地图定位查看")).toBeVisible();
    expect(screen.getByTestId("briefing-kpi-rate")).not.toHaveTextContent("昨夜");
    fireEvent.click(screen.getByRole("button", { name: "让小羲生成早班交接汇报" }));
    expect(send).toHaveBeenCalledWith(expect.stringContaining("早班交接汇报"));
    view.unmount();
  });

  it("preserves the expired list destination when normalizing the priority reminder", () => {
    const jump = vi.fn();
    const data = normalizeBriefing({ insights: [{ id: "insight-plans-expired", badge: "方案已全到期",
      level: "critical", title: "全城方案到期", target_tab: "control", focus: { category: "expired_plans" } }] });
    render(<ToastProvider><BriefingView data={data} loading={false} onSendPrompt={vi.fn()}
      onNavigateTab={jump} onExportHandover={vi.fn()} /></ToastProvider>);
    fireEvent.click(screen.getByRole("button", { name: "查看已过期方案" }));
    expect(jump).toHaveBeenCalledWith("control", { category: "expired_plans" });
  });

  it("shows zero active coverage for expired plans and opens renewal from both briefing actions", () => {
    const jump = vi.fn(), send = vi.fn();
    const report = (active: number) => <ToastProvider><BriefingView data={normalizeBriefing({
      scale: { active_plans: active, expired_plans: 31, expiring_plans: 0 },
    })} loading={false} onSendPrompt={send} onNavigateTab={jump} onExportHandover={vi.fn()} /></ToastProvider>;
    const view = render(report(0));
    const card = screen.getByTestId("briefing-kpi-plans");
    expect(card).toHaveTextContent("已过期 31 套，待续期");
    expect(card).toHaveTextContent("无即将到期的方案");
    expect(card.querySelectorAll(".bg-destructive")).toHaveLength(3);
    expect(card.querySelector(".h-full")).toHaveStyle({ width: "8%" });
    const question = "列出 31 套已过期节能方案续期清单与影响道路";
    fireEvent.click(card);
    fireEvent.click(screen.getByText(question));
    expect(send).toHaveBeenCalledWith(question);
    expect(jump.mock.calls).toEqual(Array(2).fill(["control", { category: "expired_plans" }]));
    view.rerender(report(31));
    expect(card.querySelector(".h-full")).toHaveStyle({ width: "50%" });
    fireEvent.click(card);
    expect(jump).toHaveBeenLastCalledWith("control", { category: "plans_overview" });
  });

  it("switches to night handover and keeps expired plans visible after midnight", () => {
    const send = vi.fn();
    const raw = createFixtureRpcResponder()("smartlight.canvas.briefing", {}) as { clock: object; scale: object };
    const report = (today: number, expired: number) => <ToastProvider><BriefingView
      data={normalizeBriefing({ ...raw, clock: { ...raw.clock, is_daytime_cut: false },
        scale: { ...raw.scale, expiring_plans: today, expiring_today: today, expired_plans: expired } })}
      loading={false} onSendPrompt={send} onNavigateTab={vi.fn()} onExportHandover={vi.fn()} /></ToastProvider>;
    const view = render(report(3, 1));
    fireEvent.click(screen.getByRole("button", { name: "让小羲生成值班交接汇报" }));
    expect(send).toHaveBeenCalledWith(expect.stringContaining("夜间值班交接汇报"));
    expect(screen.getByRole("button", { name: "导出值班交接单" })).toBeVisible();
    const plans = screen.getByTestId("briefing-kpi-plans");
    expect(plans).toHaveTextContent("7 天内到期 3 套（含今日到期 3 套）");
    expect(within(plans).getByText("已过期 1 套，请及时续期")).toHaveClass("text-destructive");
    view.rerender(report(0, 4));
    expect(plans).toHaveTextContent("7 天内无到期方案");
    expect(plans).not.toHaveTextContent("含今日到期");
    expect(plans).toHaveTextContent("已过期 4 套，请及时续期");
    view.unmount();
  });

  it("distinguishes higher, lower and unchanged consumption against the current plan", () => {
    const data = normalizeControlSim(createFixtureRpcResponder()("smartlight.canvas.control_sim", {}));
    const preview = (amount: number) => <ToastProvider><ControlSimulatorView
      data={{ ...data, simulation: { ...data.simulation, incremental_saving_kwh_month: amount } }}
      loading={false} focus={null} focusSeq={0} loadPlans={vi.fn()} onSimulate={vi.fn()}
      onControlAct={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>;
    const view = render(preview(-9215.6));
    expect(screen.getByText("较现行方案预计每月增耗 " + (9215.6).toLocaleString() + " kWh（现行方案均亮更低）"))
      .toHaveClass("bg-orange-500/10", "text-orange-800", "dark:text-orange-200");
    view.rerender(preview(32));
    expect(screen.getByText("较现行方案每月多省 32 kWh")).toHaveClass("text-emerald-700", "dark:text-emerald-300");
    view.rerender(preview(0));
    expect(screen.getByText("与现行方案月耗电基本持平")).toBeVisible();
    expect(screen.queryByText(/预计每月增耗/)).toBeNull();
    view.unmount();
  });

  it("drops a previous cabinet road when the target or control mode changes", () => {
    const data = normalizeControlSim(createFixtureRpcResponder()("smartlight.canvas.control_sim", {}));
    data.cabinets = ["07740088", "07740089"].map((value) => ({
      value, target_type: "cabinet", label: value, poles: 2, lamps: 4,
    }));
    const renderTarget = (seq: number) => <ToastProvider><ControlSimulatorView loadPlans={vi.fn()}
      focusSeq={seq} data={data} loading={false} focus={{ target_type: "cabinet", target: "07740088", road: "旧路" }}
      onSimulate={vi.fn()} onControlAct={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>;
    const view = render(renderTarget(1));
    expect(screen.getByText(/来源道路：旧路/)).toBeVisible();
    fireEvent.change(screen.getByLabelText("控制目标范围"), { target: { value: "cabinet:07740089" } });
    expect(screen.queryByText(/来源道路：旧路/)).toBeNull();
    view.rerender(renderTarget(2));
    fireEvent.click(screen.getByTestId("ctrl-mode-street"));
    fireEvent.click(screen.getByTestId("ctrl-mode-cabinet"));
    expect(screen.queryByText(/来源道路：旧路/)).toBeNull();
    view.unmount();
  });

  it("filters targets locally without changing selection, then focuses expired plans and eligible gaps", async () => {
    const simulate = vi.fn();
    const loadPlans = vi.fn().mockResolvedValue({
      sunset: "18:00", sunrise: "06:00", plans: [{ name: "在用方案", plan_id: "current" }], expired: 1,
      expired_plans: [{ name: "旧方案", plan_id: "old", days_expired: 5 }],
      gaps: [{ road: "甲路", online: 1, eligible: true }, { road: "乙路", online: 0, eligible: false }],
    });
    const data = normalizeControlSim({ selected_target: { target_type: "street", target: "甲路" },
      targets: ["甲路", "乙路", "丙路"].map(value => ({ target_type: "street", value })),
      cabinets: [{ value: "B1", label: "东箱" }, { value: "B2", label: "西箱", road: "乙路" }, { value: "B3", label: "南箱" }],
    });
    const panel = (seq: number) => <ToastProvider><ControlSimulatorView data={data} loading={false}
      focus={seq ? { category: "expired_plans" } : null} focusSeq={seq} loadPlans={loadPlans}
      onSimulate={simulate} onControlAct={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>;
    const view = render(panel(0));
    const filter = screen.getByTestId("ctrl-target-filter");
    const select = screen.getByLabelText("控制目标范围");
    fireEvent.change(filter, { target: { value: "乙" } });
    expect(select).toHaveValue("street:甲路");
    expect(within(select).getAllByRole("option")).toHaveLength(2);
    expect(screen.getByText("匹配 1 项")).toBeVisible();
    expect(simulate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("ctrl-mode-cabinet"));
    expect(filter).toHaveValue("");
    for (const value of ["乙路", "西箱", "b2"]) {
      fireEvent.change(filter, { target: { value } });
      expect(within(select).getAllByRole("option").map(o => o.textContent)).toEqual(["东箱", "西箱"]);
    }
    view.rerender(panel(1));
    expect(await screen.findByText("已过期可续期 (1)")).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByText("未配方案路段 (2)"));
    fireEvent.click(screen.getByText("可配单灯调光（控制器在线） (1)"));
    expect(screen.getByText("甲路")).toBeVisible();
    expect(screen.queryByText("乙路")).toBeNull();
    fireEvent.click(screen.getByText("全部未配方案路段 (2)"));
    expect(screen.getByText("乙路")).toBeVisible();
  });

  it("simulates four presets without dispatch and releases the original receipt after switching roads", async () => {
    const simulate = vi.fn();
    const actControl = vi.fn().mockResolvedValue({ stage: "reverted", message: "已解除预演" });
    const receipt = {
      target_type: "cabinet", target: "07740088", operation_id: "b".repeat(32), status: "applied",
      title: "城东公园 辅道灯50%", rehearsal: true, can_revert: true, receipt_code: "TEST-01",
    };
    const data = normalizeControlSim({
      ...createFixtureRpcResponder()("smartlight.canvas.control_sim", { target: "景观大道" }) as object,
      recent_operations: [
        receipt, { ...receipt, operation_id: "c".repeat(32), status: "reverted" },
        { ...receipt, operation_id: "d".repeat(32), rehearsal: false },
      ],
    });
    const view = render(
      <ToastProvider>
        <ControlSimulatorView loadPlans={vi.fn()} data={data} loading={false} focus={null} focusSeq={0}
          onSimulate={simulate} onControlAct={actControl} onSendPrompt={vi.fn()} />
      </ToastProvider>,
    );
    for (const [name, main, aux] of [
      ["下半夜节能", 100, 50], ["迎检全亮", 100, 100], ["深夜极限省电", 70, 0], ["仅调辅道", null, 50],
    ] as const) {
      fireEvent.click(screen.getByRole("button", { name: new RegExp(name) }));
      expect(simulate).toHaveBeenLastCalledWith(expect.objectContaining({
        target: "景观大道", main_enabled: main !== null, ...(main === null ? {} : { main_dimming: main }),
        aux_enabled: true, aux_dimming: aux,
      }));
    }
    expect(simulate).toHaveBeenCalledTimes(4);
    expect(actControl).not.toHaveBeenCalled();
    expect(screen.getByLabelText("勾选控制主道灯")).not.toBeChecked();
    const ledger = screen.getByRole("region", { name: "近期控灯操作台账与一键恢复" });
    expect(ledger).toHaveTextContent("已解除");
    expect(ledger).toHaveTextContent("实控");
    fireEvent.click(within(ledger).getByRole("button", { name: /取消临时调光/ }));
    await waitFor(() => expect(actControl).toHaveBeenCalledWith(expect.objectContaining({
      target_type: "cabinet", target: "07740088", operation_id: receipt.operation_id, step: "revert",
    })));
    view.unmount();
  });

  it("renders structured alarm evidence and preserves the plain text fallback and repair context", () => {
    const detail = { timeline: "首次告警 06:24", telemetry: "同臂 228V / 1.23A", verdict: "存在触电风险", advice: "断电隔离" };
    const data = normalizeAlarms({ funnel: { raw_total: 2, isolated_faults: 2 }, clusters: [
      { event_id: "LAMP-A", kind: "lamp", title: "北路 / 灯杆漏电", severity: "high", evidence_detail: detail,
        evidence: Object.values(detail).join("。") },
      { event_id: "LAMP-B", kind: "lamp", title: "南路 / 灯源故障", evidence: "上次巡测断电" },
    ] });
    const create = vi.fn(), send = vi.fn();
    render(<ToastProvider><AlarmsFunnelView data={data} loading={false} filter="all" onFilterChange={vi.fn()}
      onRepair={create} onDispose={vi.fn()} onExportRepairXlsx={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={send} />
    </ToastProvider>);
    const body = screen.getByTestId("alarm-body-LAMP-A");
    for (const text of ["告警时间", "现场读数", "分析结论", "处理建议", ...Object.values(detail)]) {
      expect(body).toHaveTextContent(text);
    }
    expect(within(body).getByText(detail.verdict)).toHaveClass("text-destructive");
    expect(screen.getByTestId("alarm-body-LAMP-B")).toHaveTextContent("研判依据：上次巡测断电");
    fireEvent.click(within(screen.getByTestId("alarm-cluster-LAMP-A")).getByText("一键转抢修工单"));
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ diagnosis: data.clusters[0].evidence }));
    fireEvent.click(screen.getByRole("button", { name: "让小羲生成抢修方案" }));
    expect(send).toHaveBeenCalledWith(expect.stringContaining(data.clusters[0].evidence));
  });

  it("searches the offline ledger and exports only matching maintenance rows", async () => {
    const data = normalizeAlarms(createFixtureRpcResponder()("smartlight.canvas.alarms", {}));
    data.funnel.maintenance_enabled = true;
    const row = { road: "东路", cabinet: "BX1", effect: "主道灯", name: "不在线", since: "2027-01-01 03:00:00" };
    data.offline_ledger = [
      { ...row, id: "1", pole: "A01", hours: 180, moved: true, movable: true },
      { ...row, id: "2", pole: "A02", hours: 110 },
      { ...row, id: "3", pole: "A03", road: "南路", cabinet: "BX2", effect: "辅道灯", moved: true },
    ];
    render(<ToastProvider><AlarmsFunnelView data={data} loading={false} filter="all" onFilterChange={vi.fn()}
      onDispose={vi.fn()} onExportRepairXlsx={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    fireEvent.click(screen.getByText("查看长期离线台账"));
    const ledger = within(screen.getByRole("region", { name: "长期离线台账" }));
    const input = ledger.getByTestId("offline-ledger-search");
    const button = ledger.getByTestId("offline-ledger-export-csv");
    expect(input).toHaveAttribute("placeholder", "搜道路、杆号或箱号...");
    for (const keyword of ["南路", " a03 ", "bx2", "辅道灯"]) {
      fireEvent.change(input, { target: { value: keyword } });
      expect(ledger.getByRole("listitem")).toHaveTextContent("A03");
    }
    fireEvent.change(input, { target: { value: "主道灯" } });
    expect(ledger.getAllByRole("listitem")).toHaveLength(2);
    fireEvent.click(ledger.getByLabelText("仅看已转维保"));
    expect(ledger.getByRole("listitem")).toHaveTextContent("A01");
    expect(await downloadCsv(button, "长期离线灯杆清单.csv")).toEqual([
      "灯杆编号,所属道路,配电箱,灯臂,告警类型,离线起始时间,持续小时,归类状态",
      "A01,东路,BX1,主道灯,不在线,2027-01-01 03:00:00,180,已转维保",
    ]);
    fireEvent.change(input, { target: { value: "A02" } });
    expect(button).toBeDisabled();
  });

  it("labels unmatched poles, opens the registered box and filters offline rows by missing code", () => {
    const data = normalizeAlarms(createFixtureRpcResponder()("smartlight.canvas.alarms", {}));
    const jump = vi.fn(), create = vi.fn(), patrol = vi.fn();
    data.offline_ledger = [{ id: "a", pole: "工农南路001", cabinet: "", effect: "主道灯", road: "工农南路",
      since: "2026-12-22 00:00:00", hours: 73, name: "不在线" },
      { id: "b", pole: "", cabinet: "B2", road: "东路", effect: "", since: "", name: "不在线" }];
    const lamp = data.clusters[1]!;
    Object.assign(lamp, { has_pole: false, sample_poles: [], rtu_code: "07740009" });
    const view = render(<ToastProvider>
      <AlarmsFunnelView data={data} loading={false} filter="all" onFilterChange={vi.fn()} onRepair={create} onPatrol={patrol}
        onDispose={vi.fn()} onExportRepairXlsx={vi.fn()} onNavigateTab={jump} onSendPrompt={vi.fn()} />
    </ToastProvider>);
    fireEvent.click(screen.getByText("查看长期离线台账"));
    const ledger = within(screen.getByRole("region", { name: "长期离线台账" }));
    fireEvent.click(ledger.getByText("查看监测记录"));
    expect(patrol).toHaveBeenCalledWith({ pole_code: "工农南路001" });
    const links = ledger.getAllByText("查看地图位置");
    fireEvent.click(links[0]);
    expect(jump).toHaveBeenLastCalledWith("topology", { road: "工农南路", pole_code: "工农南路001" });
    fireEvent.click(links[1]);
    expect(jump).toHaveBeenLastCalledWith("topology", { road: "东路", cabinet_code: "B2", scope_mode: "cabinet" });
    expect(screen.getByText(/3天1小时/)).toBeVisible();
    const search = screen.getByLabelText("筛选离线台账");
    fireEvent.change(search, { target: { value: "0085" } });
    expect(screen.getByText("没有匹配的离线记录。")).toBeVisible();
    fireEvent.change(search, { target: { value: "箱号待核" } });
    expect(screen.getByText(/工农南路001/)).toBeVisible();
    fireEvent.click(screen.getByText("定位配电箱"));
    expect(jump).toHaveBeenCalledWith("topology", expect.objectContaining({ cabinet_code: "07740009", scope_mode: "cabinet" }));
    fireEvent.click(within(screen.getByTestId("alarm-cluster-LAMP-AL001")).getByText(/一键转抢修工单/));
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ cabinet_code: "07740009", pole_code: undefined }));
    fireEvent.click(screen.getByText("桃源路001"));
    expect(jump).toHaveBeenLastCalledWith("topology", { pole_code: "桃源路001" });
    view.unmount();
  });

  it("selects only visible pending alarms, drops hidden selections and searches beyond sample poles", async () => {
    const data = normalizeAlarms(createFixtureRpcResponder()("smartlight.canvas.alarms", {}));
    data.clusters[0]!.related_poles = ["桃源路006"];
    data.clusters.push({ ...data.clusters[1]!, event_id: "LAMP-ARCHIVED", disposed: true });
    const dispose = vi.fn().mockResolvedValue({ disposed_count: 2, raw_archived: 54, rehearsal: true, alarms: data });
    const view = render(
      <ToastProvider>
        <AlarmsFunnelView data={data} loading={false} filter="all" onFilterChange={vi.fn()}
          onDispose={dispose} onExportRepairXlsx={vi.fn()} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} />
      </ToastProvider>,
    );
    const search = screen.getByRole("searchbox");
    fireEvent.click(screen.getByLabelText("本页全选"));
    expect(screen.getByRole("button", { name: /批量标记已处置/ })).toHaveTextContent("已选 2 项");
    for (const term of ["桃源路006", "07740084", "欠电流", "rtu"]) {
      fireEvent.change(search, { target: { value: term } });
      expect(screen.getByTestId("alarm-cluster-CAB-07740084")).toBeVisible();
      expect(screen.queryByTestId("alarm-cluster-LAMP-AL001")).toBeNull();
      expect(screen.getByRole("button", { name: /批量标记已处置/ })).toBeDisabled();
    }
    fireEvent.change(search, { target: { value: "路" } });
    fireEvent.click(screen.getByLabelText("本页全选"));
    fireEvent.click(screen.getByRole("button", { name: /批量标记已处置/ }));
    await waitFor(() => expect(dispose).toHaveBeenCalledWith({ event_ids: ["CAB-07740084", "LAMP-AL001"] }));
    expect(dispose).toHaveBeenCalledTimes(1);
    view.unmount();
  });
});

describe("Cabinet trend analysis", () => {
  it("distinguishes inconsistent readings, missing uploads and disabled cabinets", () => {
    const rows = normalizeAudit({ energy_anomalies: [
      { status_code: "INVALID_METER_READING", has_target_reading: false },
      { status_code: "DISABLED", has_target_reading: false },
      { status_code: "MISSING_METER_UPLOAD", has_target_reading: false },
      { status_code: "LOW_BASELINE", has_target_reading: true, comparable: false, nonzero_prior_days: 3 },
    ] }).energy_anomalies;
    expect(rows.map((row) => row.flag)).toEqual(["normal", "normal", "missing_upload", "normal"]);
    expect(rows[3]).toMatchObject({ comparable: false, nonzero_prior_days: 3 });
  });

  it("clamps shortened history and resets both selections to the latest readings on cabinet changes", () => {
    const history = (code: string, length: number) => {
      const days = Array.from({ length }, (_, i) => ({ day: "2027-01-" + (i + 1).toString().padStart(2, "0"), kwh: i + 1 }));
      const hours = days.map(({ day }, i) => ({ hour: day + " 00:00", total: i + 1, leak_ma: i }));
      return <CabinetHistoryDrawer code={code} data={normalizeTrends({ days, hours })} onClose={vi.fn()} onSendPrompt={vi.fn()} />;
    };
    const view = render(history("A", 14));
    try {
      expect(screen.getByText("每条曲线取每小时最高值，曲线中断表示该时段无数据；漏电取各支路最大值。")).toBeVisible();
      fireEvent.click(screen.getByLabelText("2027-01-10 10 kWh"));
      fireEvent.change(screen.getByLabelText("选择电流时段"), { target: { value: "9" } });
      expect(screen.getByText("2027-01-10 00:00（北京时间）")).toBeVisible();
      view.rerender(history("A", 3));
      expect(screen.getByText("2027-01-03 / 3 kWh")).toBeVisible();
      expect(screen.getByText("进线合计 3 A")).toBeVisible();
      view.rerender(history("A", 14));
      view.rerender(history("B", 3));
      expect(screen.getByText("2027-01-03 / 3 kWh")).toBeVisible();
      expect(screen.getByLabelText("选择漏电时段")).toHaveValue("2");
      fireEvent.click(screen.getByLabelText("2027-01-01 1 kWh"));
      fireEvent.change(screen.getByLabelText("选择漏电时段"), { target: { value: "0" } });
      view.rerender(history("C", 4));
      expect(screen.getByText("2027-01-04 / 4 kWh")).toBeVisible();
      expect(screen.getByText("2027-01-04 00:00（北京时间）")).toBeVisible();
      view.rerender(history("D", 0));
      expect(screen.getByText("暂无每日用电记录")).toBeVisible();
      expect(screen.queryByRole("slider")).toBeNull();
    } finally { view.unmount(); }
  });

  it("copies cabinet history for the selected day and hour, distinguishing zero from missing leakage", async () => {
    const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
    const data = normalizeTrends({
      name: "东路箱", baseline_kwh: 32.15, cabinet_state: "offline", notes: ["请复核采集时间。"],
      days: [{ day: "2027-01-01", kwh: 0 }, { day: "2027-01-02", invalid: 1 }],
      hours: [
        { hour: "2027-01-02 18:00", a: 0, b: 8, c: 4.5, total: 11, outgoing: 10, leak_ma: 0 },
        { hour: "2027-01-02 19:00", total: 2 },
      ],
    });
    render(<CabinetHistoryDrawer data={data} code="0012" onClose={vi.fn()} onSendPrompt={vi.fn()} />);
    const copy = screen.getByTestId("cabinet-history-copy-summary");
    expect(copy).toHaveTextContent("复制用电摘要");
    fireEvent.click(copy);
    await waitFor(() => expect(copy).toHaveTextContent("已复制"));
    expect(write.mock.calls[0][0]).toContain("2027-01-02 日用电：读数异常待查");
    expect(write.mock.calls[0][0]).not.toContain("漏电");
    fireEvent.click(screen.getByLabelText("2027-01-01 0 kWh"));
    fireEvent.change(screen.getByLabelText("选择电流时段"), { target: { value: "0" } });
    expect(copy).toHaveTextContent("复制用电摘要");
    fireEvent.click(copy);
    await waitFor(() => expect(copy).toHaveTextContent("已复制"));
    expect(write).toHaveBeenLastCalledWith([
      "【配电箱用电核查】东路箱（0012）",
      "近 7 日日均基准：32.15 kWh；2027-01-01 日用电：0 kWh",
      "2027-01-02 18:00：A相 0A / B相 8A / C相 4.5A / 进线合计 11A / 出线合计 10A / 漏电 0mA",
      "提示：终端离线，没有数据不代表停电。请复核采集时间。",
    ].join("\n"));
  });

  it("exports cabinet history with zeroes, missing readings and independent hourly peaks", async () => {
    const days = [{ day: "2027-01-01", kwh: 0 }, { day: "2027-01-02" }, { day: "2027-01-03", invalid: 1 }];
    const hours = [{ hour: "2027-01-03 18:00", a: 0, b: 8, c: 4.5, total: 11, outgoing: 10, leak_ma: 21 }];
    const drawer = (data: unknown) => <CabinetHistoryDrawer data={normalizeTrends(data)} code="0012"
      onClose={vi.fn()} onSendPrompt={vi.fn()} />;
    const view = render(drawer({}));
    expect(screen.queryByTestId("cabinet-history-export-csv")).toBeNull();
    view.rerender(drawer({ hours }));
    expect(screen.getByTestId("cabinet-history-export-csv")).toBeVisible();
    view.rerender(drawer({ days }));
    expect(screen.getByTestId("cabinet-history-export-csv")).toBeVisible();
    view.rerender(drawer({ days, hours }));
    expect(await downloadCsv(screen.getByTestId("cabinet-history-export-csv"), "0012_历史用电与电流.csv")).toEqual([
      "日期,日用电量(kWh),状态", "2027-01-01,0,已抄表", "2027-01-02,,未抄表", "2027-01-03,,读数异常待查", "",
      "小时,A相(A),B相(A),C相(A),总进线(A),总出线(A),最大漏电(mA)", "2027-01-03 18:00,0,8,4.5,11,10,21",
    ]);
  });

  it("shows independent outgoing readings, sampling conflicts and invalid settlements", () => {
    const data = normalizeTrends({ days: [{ day: "2026-12-22", invalid: 1 }], hours: [
      { hour: "2026-12-23 10:00", total: 0, outgoing: 16.2, feedback_mismatch: true },
    ] });
    const view = render(<CabinetHistoryDrawer data={data} code="0004" onClose={vi.fn()} onSendPrompt={vi.fn()} />);
    expect(screen.getByText("进线合计 0 A")).toBeVisible();
    expect(screen.getByText("出线合计 16.2 A")).toBeVisible();
    expect(screen.getByText(/支路出线有电流，请检查采集模块/)).toBeVisible();
    expect(screen.getByText("2026-12-22 / 读数异常待查")).toBeVisible();
    view.unmount();
  });

  it("carries measured zeroes, gaps and peaks into the analysis prompt", () => {
    const send = vi.fn();
    const close = vi.fn();
    const code = "0046";
    const data = normalizeTrends(createFixtureRpcResponder()("smartlight.canvas.trends", { cabinet_code: code }));
    const view = render(<CabinetHistoryDrawer data={data} code={code} onClose={close} onSendPrompt={send} />);
    fireEvent.click(screen.getByRole("button", { name: "让小羲分析该箱近期波动" }));
    expect(send).toHaveBeenCalledWith(expect.stringContaining(code));
    expect(send).toHaveBeenCalledWith(expect.stringMatching(/2026-12-22 未抄表.*2026-12-23 0 kWh.*A 相峰值 47 A/));
    expect(close).toHaveBeenCalledOnce();
    view.unmount();
  });

  it("shows an empty patrol window without plotting fabricated current", () => {
    const data = normalizeTrends({ cabinet_state: "disabled", days: [{ day: "2026-12-22", kwh: null }], hours: [{ hour: "2026-12-23 10:00" }] });
    const view = render(<CabinetHistoryDrawer data={data} code="0013" onClose={vi.fn()} onSendPrompt={vi.fn()} />);
    expect(screen.getByText(/近 48 小时暂无有效监测记录/)).toBeVisible();
    expect(screen.getByText(/台账停用/)).toBeVisible();
    expect(screen.getByRole("button", { name: "2026-12-22 无记录" })).toBeVisible();
    expect(screen.queryByText(/未抄表/)).toBeNull();
    expect(screen.queryByRole("slider")).toBeNull();
    expect(screen.queryByText(/0 kWh/)).toBeNull();
    view.unmount();
  });
});

describe("Lighting asset shortcuts", () => {
  function workspace() {
    const { client, socket } = setupLiveSmartLightClient();
    const session = { key: "websocket:hz-chat-1", channel: "websocket" as const, chatId: "hz-chat-1",
      createdAt: null, updatedAt: null, preview: "" };
    const view = render(<ClientProvider client={client} token="tok">
      <ThreadShell session={session} title="照明值班" onToggleSidebar={() => {}} />
    </ClientProvider>);
    return { socket, close: () => { view.unmount(); client.close(); } };
  }

  it("shows local update times only for successful loads of the selected tab", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2027, 0, 2, 2, 3, 4));
    const { socket, close } = workspace();
    try {
      const refresh = await screen.findByLabelText("刷新照明工作台数据");
      expect(await screen.findByText("更新于 02:03:04")).toHaveClass("tabular-nums", "hidden");
      expect(refresh.title).toContain("02:03:04");
      vi.setSystemTime(new Date(2027, 0, 2, 2, 5, 6));
      fireEvent.click(screen.getByTestId("smartlight-tab-alarms"));
      expect(await screen.findByText("更新于 02:05:06")).toBeInTheDocument();
      fireEvent.click(screen.getByTestId("smartlight-tab-briefing"));
      expect(refresh.title).toContain("02:03:04");
      vi.setSystemTime(new Date(2027, 0, 2, 2, 7, 8));
      fireEvent.click(refresh);
      expect(await screen.findByText("更新于 02:07:08")).toBeInTheDocument();
      expect(refresh.title).toContain("02:07:08");
      socket.autoRespond = null;
      vi.setSystemTime(new Date(2027, 0, 2, 2, 9, 10));
      fireEvent.click(refresh);
      const request = socket.sent.filter(r => r.action === "smartlight.canvas.briefing").at(-1)!;
      await act(async () => socket.push({ event: "webui_response", request_id: request.request_id, ok: false, error: "刷新失败" }));
      expect(refresh.title).toContain("02:07:08");
    } finally { close(); vi.useRealTimers(); }
  });

  it("fills the desktop, preserves the conversation and draft, and remembers the split preference", async () => {
    const { close } = workspace();
    try {
      const pane = await screen.findByTestId("smartlight-canvas-pane");
      expect(pane).toHaveAttribute("data-fullscreen", "true");
      expect(screen.queryByLabelText("调整照明工作台宽度")).toBeNull();
      fireEvent.click(screen.getByTestId("lighting-chat-launcher"));
      const conversation = screen.getByTestId("lighting-chat");
      const input = within(conversation).getByRole("textbox");
      fireEvent.change(input, { target: { value: "核实这条回路" } });
      fireEvent.click(within(conversation).getByLabelText("收起对话"));
      expect(conversation).toHaveAttribute("aria-hidden", "true");
      fireEvent.click(screen.getByTestId("lighting-chat-toggle"));
      expect(screen.getByTestId("lighting-chat")).toBe(conversation);
      fireEvent.click(within(conversation).getByText("切换左右分栏"));
      expect(screen.getByLabelText("调整照明工作台宽度")).toBeVisible();
      expect(input).toHaveValue("核实这条回路");
      expect(input.closest(".thread-conversation")).toBe(conversation);
      expect(screen.getByTestId("smartlight-canvas-pane")).toBe(pane);
    } finally { close(); }
    const restored = workspace();
    try {
      expect(await screen.findByLabelText("调整照明工作台宽度")).toBeVisible();
      fireEvent.click(screen.getByText("全屏显示"));
      expect(screen.getByTestId("lighting-chat-launcher")).toBeVisible();
      const insight = await screen.findByTestId("briefing-insight-critical");
      fireEvent.click(within(insight).getByRole("button", { name: /让小羲分析/ }));
      const panel = screen.getByTestId("lighting-chat");
      expect(panel).not.toHaveAttribute("aria-hidden");
      await waitFor(() => expect(restored.socket.sent.some(r => r.type === "message")).toBe(true));
      act(() => restored.socket.push({ event: "smartlight.canvas_focus", chat_id: "hz-chat-1",
        tab: "alarms", focus: { category: "urgent" } }));
      await screen.findByTestId("alarm-filter-urgent");
      expect(screen.getByTestId("lighting-chat")).toBe(panel);
      expect(panel).not.toHaveAttribute("aria-hidden");
    } finally { restored.close(); }
  });

  it("opens the matching arm from a threshold alarm, views its original trigger and archives only this pole", async () => {
    const { socket, close } = workspace();
    try {
      fireEvent.click(await screen.findByTestId("smartlight-tab-alarms"));
      expect(within(await screen.findByTestId("alarm-cluster-LAMP-AL001")).getByText("查看监测记录")).toBeEnabled();
      fireEvent.click(screen.getByTestId("alarm-filter-plan_false"));
      fireEvent.click(screen.getByTestId("noise-group-dimming"));
      expect(within(screen.getByTestId("alarm-cluster-PLAN-B")).queryByText("查看监测记录")).toBeNull();
      fireEvent.click(within(screen.getByTestId("alarm-cluster-PLAN-A")).getByText("查看监测记录"));
      expect(await screen.findByTestId("patrol-cursor")).toHaveTextContent("00:10:14");
      const drawer = within(screen.getByTestId("pole-patrol-drawer"));
      expect(drawer.getByText("辅道灯", { selector: "button" })).toHaveAttribute("aria-pressed", "true");
      const timeline = within(drawer.getByTestId("patrol-event-timeline"));
      fireEvent.click(timeline.getByRole("button", { name: /欠流报警触发/ }));
      expect(drawer.getByTestId("patrol-cursor")).toHaveTextContent("2026-11-17 05:14:06");
      fireEvent.click(timeline.getByRole("button", { name: /末次巡测/ }));
      expect(drawer.getByTestId("patrol-cursor")).toHaveTextContent("2026-12-29 00:25:14");
      fireEvent.click(drawer.getByText("调光引起低电流"));
      expect(drawer.getByTestId("patrol-cursor")).toHaveTextContent("00:10:14");
      fireEvent.change(drawer.getByLabelText("逐点查看巡测"), { target: { value: "1" } });
      expect(drawer.getByTestId("patrol-cursor")).toHaveTextContent("00:25:14");
      fireEvent.click(drawer.getByText("仅调光切换与告警点"));
      expect(drawer.getAllByRole("row")).toHaveLength(2);
      fireEvent.click(drawer.getByText(/查看首次触发/));
      expect(drawer.getByTestId("patrol-cursor")).toHaveTextContent("05:14:06");
      fireEvent.click(drawer.getByText("主道灯"));
      expect(drawer.getByText("暂无对应巡测记录")).toBeVisible();
      fireEvent.click(drawer.getByText("调光引起低电流"));
      expect(drawer.getByTestId("patrol-cursor")).toHaveTextContent("00:10:14");
      fireEvent.click(drawer.getByText("48 小时"));
      await drawer.findByText(/48 小时分臂巡测曲线/);
      expect(socket.sent).toContainEqual(expect.objectContaining({ action: "smartlight.canvas.pole_patrol",
        payload: { pole_code: "测试路003", hours: 48 } }));
      fireEvent.click(drawer.getByText("确认误报并在本页归档隐藏（不影响原平台）"));
      fireEvent.click(drawer.getByText("确认归档隐藏"));
      await drawer.findByText("该杆暂无未消告警");
      expect(socket.sent).toContainEqual(expect.objectContaining({ action: "smartlight.canvas.alarms_dispose",
        payload: { local_pole: "测试路003", event_ids: ["PLAN-A"] } }));
    } finally { close(); }
  });

  it("jumps to matching noise groups and either detail page without losing the search", () => {
    const data = normalizeAlarms({
      noise_groups: fixtureNoiseGroups(false, "ledger", 1).map(group => group.group_key === "dimming"
        ? { ...group, can_count: 1, pending_count: 1, active_count: 1,
          keep_items: [{ event_id: "KEEP", title: "甲段 / 需维修" }] } : group),
      clusters: [
        { kind: "plan_false", event_id: "PLAN-A", rule_key: "rating", title: "乙段 / 调光" },
        { kind: "plan_false", event_id: "PLAN-B", rule_key: "empty_circuit", title: "甲段 / 空载" },
      ],
    });
    function Panel() {
      const [keyword, setKeyword] = useState("");
      return <ToastProvider><NoiseGovernancePanel data={data} keyword={keyword} onKeywordChange={setKeyword}
        busy={false} canApply apply={vi.fn()} locate={vi.fn()} /></ToastProvider>;
    }
    render(<Panel />);
    const input = screen.getByLabelText("搜索告警");
    const search = (value: string) => fireEvent.change(input, { target: { value } });
    const hint = () => screen.getByTestId("noise-search-cross-hits");
    fireEvent.click(screen.getByTestId("noise-group-lit_stale"));
    fireEvent.click(screen.getByText(/^消不掉，留真故障/));
    search("甲段");
    expect(hint()).toHaveTextContent("当前类别无匹配，其它类别共匹配 2 条：");
    expect(within(hint()).getByText("1. 半夜调光欠流 (1)")).toBeVisible();
    fireEvent.click(within(hint()).getByText("2. 空回路与瓦数台账 (1)"));
    expect(input).toHaveValue("甲段");
    expect(screen.getByTestId("alarm-cluster-PLAN-B")).toBeVisible();
    expect(screen.queryByTestId("noise-search-cross-hits")).toBeNull();
    fireEvent.click(screen.getByTestId("noise-group-dimming"));
    fireEvent.click(within(hint()).getByText("匹配项在「消不掉，留真故障」（1 条），立即查看"));
    expect(screen.getByTestId("alarm-cluster-KEEP")).toBeVisible();
    search("乙段");
    fireEvent.click(within(hint()).getByText("匹配项在「可消除明细」（1 条），立即查看"));
    expect(screen.getByTestId("alarm-cluster-PLAN-A")).toBeVisible();
    search("无此设备");
    expect(hint()).toHaveTextContent("全部类别均无匹配记录");
    fireEvent.click(within(hint()).getByText("清空搜索"));
    expect(input).toHaveValue("");
    expect(screen.queryByTestId("noise-search-cross-hits")).toBeNull();
  });

  it("switches between the compact noise workspace and all nine repair filters without losing the maintenance ledger", () => {
    const data = normalizeAlarms({
      funnel: { raw_total: 2, plan_total: 1, isolated_faults: 1, actionable_events: 1,
        maintenance_eligible: 1, maintenance_count: 0, maintenance_enabled: false },
      noise_groups: fixtureNoiseGroups(false, "ledger", 1).map(group => ({
        ...group, keep_items: group.keep_items.map(row => ({ ...row, evidence_detail: {
          timeline: "首次告警 06:24", telemetry: "同臂 228V / 0W", verdict: row.evidence,
        } })),
      })),
      clusters: [{ kind: "plan_false", rule_key: "empty_circuit", event_id: "PLAN-C", title: "南路空回路" },
        { kind: "lamp", event_id: "LAMP-K", title: "建设路088 / 欠流报警" }],
    });
    const change = vi.fn();
    const panel = (filter: "plan_false" | "all" | "disposed" | "recovered") =>
      <ToastProvider><AlarmsFunnelView data={data} loading={false} filter={filter} onFilterChange={change}
        onDispose={vi.fn()} onCalibrate={vi.fn()} onExportRepairXlsx={vi.fn()}
        onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>;
    const view = render(panel("plan_false"));
    expect(screen.getByTestId("smartlight-view-alarms")).toHaveClass("pb-20");
    expect(screen.getByTestId("alarms-funnel-cards").parentElement).toHaveTextContent("全城条数核对");
    expect(screen.queryAllByTestId(/^alarm-filter-/)).toHaveLength(0);
    expect(screen.queryByText("长期离线单独跟进")).toBeNull();
    expect(screen.getByTestId("noise-group-ledger")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("alarm-cluster-PLAN-C")).toBeVisible();
    expect(screen.getByTestId("alarm-body-PLAN-C")).toHaveTextContent("处置结论");
    const empty = screen.getByTestId("noise-group-dimming");
    expect(empty).toHaveClass("opacity-[0.65]");
    const search = screen.getByLabelText("搜索告警");
    fireEvent.change(search, { target: { value: "建设路" } });
    expect(screen.queryByTestId("alarm-cluster-PLAN-C")).toBeNull();
    expect(empty).toHaveTextContent("匹配 1");
    fireEvent.click(empty);
    expect(empty).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("本类当前无待消除误报")).toBeVisible();
    expect(screen.getByTestId("noise-actions")).toBeEmptyDOMElement();
    fireEvent.click(within(screen.getByRole("group", { name: "明细类型" })).getByRole("button", { name: /消不掉，留真故障/ }));
    expect(screen.getByTestId("alarm-body-LAMP-K")).toBeVisible();
    expect(screen.getByTestId("alarm-body-LAMP-K")).toHaveTextContent("同臂 228V / 0W");
    expect(screen.getByTestId("alarm-body-LAMP-K")).toHaveTextContent("保留原因");
    fireEvent.change(search, { target: { value: "" } });
    fireEvent.click(screen.getByText("⑤ 真故障待处置"));
    expect(change).toHaveBeenCalledWith("all");
    for (const filter of ["all", "recovered", "disposed"] as const) {
      view.rerender(panel(filter));
      expect(screen.getByText("长期离线单独跟进")).toBeVisible();
      expect(screen.getAllByTestId(/^alarm-filter-/).map(el => el.dataset.testid)).toEqual(
        ["all", "urgent", "hardware", "communication", "cabinet", "lamp", "plan_false", "recovered", "disposed"]
          .map(id => "alarm-filter-" + id));
      expect(screen.getByLabelText("搜索告警")).toBeVisible();
      expect(screen.queryByTestId("noise-workspace")).toBeNull();
      if (filter === "all") expect(screen.getByText("本页全选")).toBeVisible();
    }
    fireEvent.click(screen.getByTestId("alarm-filter-plan_false"));
    expect(change).toHaveBeenLastCalledWith("plan_false");
    view.unmount();
  });

  it("separates communication, box and electrical calls and explicitly opts into maintenance", async () => {
    const calibrate = vi.fn().mockResolvedValue(undefined);
    const data = normalizeAlarms({
      funnel: { maintenance_enabled: false, maintenance_count: 0, maintenance_eligible: 1 },
      clusters: ["urgent", "communication", "hardware"].map(nature => ({
        event_id: nature, nature, kind: "lamp", title: nature, raw_count: 1,
      })).concat([{ kind: "cabinet", event_id: "box", title: "箱", nature: "", raw_count: 1 }]),
    });
    const view = render(<ToastProvider><AlarmsFunnelView data={data} loading={false} filter="communication"
      onFilterChange={vi.fn()} onDispose={vi.fn()} onCalibrate={calibrate} onExportRepairXlsx={vi.fn()}
      onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    expect(screen.getByTestId("alarm-filter-urgent")).toHaveTextContent("(2)");
    expect(screen.getByTestId("alarm-filter-hardware")).toHaveTextContent("(1)");
    expect(screen.getByTestId("alarm-cluster-communication")).toBeVisible();
    expect(screen.queryByTestId("alarm-cluster-urgent")).toBeNull();
    fireEvent.click(screen.getByText("开启长期离线单独跟进"));
    await waitFor(() => expect(calibrate).toHaveBeenCalledWith({ rule_key: "chronic_offline_ledger", action: "calibrate" }));
    view.unmount();
  });

  it.each([
    ["early_shutoff", "校时与计划同步", "进缆无电故障", "同箱清晨 05:34 同步失电", "晚间 20:30 连片失电"],
    ["sunrise_daylit", "设置延时与关灯前后免报时段", "灯源异常亮灯", "07:20 报警", "11:00 仍然亮灯"],
    ["orphan_ledger", "清理设备台账", "不在线", "单控未找到灯杆", "无台账灯杆漏电"],
  ])("reviews, exports and calibrates %s without losing retained alarms", async (key, label, name, evidence, risk) => {
    const calibrate = vi.fn().mockResolvedValue(undefined);
    const download = vi.fn().mockResolvedValue({ filename: "清单.xlsx", row_count: 1, base64: "YQ==" });
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:noise");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const orphan = key === "orphan_ledger";
    const pole = orphan ? "" : "东路001";
    const box = orphan ? "" : "07740076";
    const groups = fixtureNoiseGroups(false, key, 1).map(g => {
      const keep_items = g.group_key === key ? [{ event_id: "LAMP-R", pole_code: pole,
        rtu_code: box, title: risk, evidence: risk, reason: "保留维修" }] : [];
      return { ...g, keep_count: keep_items.length, keep_items };
    });
    const data = normalizeAlarms({
      funnel: { raw_total: 2, plan_total: 1, isolated_faults: 1, actionable_events: 1,
        grey_zone_min: 0, daylit_delay_min: 8, daylit_delay_enabled: false },
      noise_groups: groups,
      plan_rules: [{ rule_key: key, active: 1, calibrated: false }],
      clusters: [{ kind: "plan_false", event_id: "PLAN-D", rule_key: key, has_pole: !orphan,
        device_code: pole || "已拆旧杆", rtu_code: box, title: name, evidence }],
    });
    render(<ToastProvider><AlarmsFunnelView data={data} loading={false} filter="plan_false" onFilterChange={vi.fn()}
      onDispose={vi.fn()} onCalibrate={calibrate} onPatrol={vi.fn()} onExportRepairXlsx={vi.fn()}
      onExportNoiseXlsx={download} onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    const card = within(screen.getByTestId("noise-group-" + key));
    expect(card.getByText(label)).toBeVisible();
    expect(within(screen.getByTestId("noise-actions")).getAllByRole("button")).toHaveLength(2);
    fireEvent.click(screen.getByTestId("noise-group-sunrise_daylit"));
    expect(screen.getByTestId("noise-workspace")).toHaveTextContent("关灯前后免报时段 0 分钟，异常亮灯延时 8 分钟（未启用）");
    fireEvent.click(screen.getByTestId("noise-group-" + key));
    expect(screen.getByTestId("alarm-body-PLAN-D")).toHaveTextContent(evidence);
    if (orphan) {
      expect(screen.getByText("无关联设备")).toBeDisabled();
      expect(screen.queryByText("查看监测记录")).toBeNull();
    } else {
      expect(screen.getByText("定位")).toBeEnabled();
      expect(screen.getByText("查看监测记录")).toBeEnabled();
    }
    fireEvent.click(screen.getByText("消不掉，留真故障（共 1 条）"));
    expect(screen.getByTestId("alarm-body-LAMP-R")).toHaveTextContent(risk);
    fireEvent.click(screen.getByText(key === "early_shutoff" ? "下载配电箱校时清单" : "下载原系统修改清单"));
    expect(download).toHaveBeenCalledWith(key);
    expect(await screen.findByText(/已下载《清单/)).toBeVisible();
    fireEvent.click(screen.getByText(key === "early_shutoff" ? "确认全部箱体" : "确认整项处理"));
    await waitFor(() => expect(calibrate).toHaveBeenCalledWith({ action: "calibrate", rule_key: key }));
    expect(await screen.findByText(/本次消除 1 条误报，保留 1 条真故障/)).toBeVisible();
  });

  it("keeps all ten rules auditable and the five stages balanced after applying or restoring every rule", async () => {
    const calibrate = vi.fn().mockResolvedValue(undefined);
    const verify = vi.fn();
    const renderPanel = (enabled: boolean) => {
      const data = normalizeAlarms({
        funnel: { raw_total: 150, non_dispatch: 90, clustered_lamp_alarms: 3, plan_total: 20,
          active_clusters: 7, isolated_faults: 30, actionable_events: 37, plan_calibrated: enabled ? 20 : 0 },
        noise_groups: fixtureNoiseGroups(enabled, "ledger", 20),
        plan_rules: ["under05", "rating", "timing", "lit_stale", "overcurrent_mismatch", "empty_circuit", "contactor_timing",
          "early_shutoff", "sunrise_daylit", "orphan_ledger"]
          .map((rule_key) => ({ rule_key, active: rule_key === "overcurrent_mismatch" ? 20 : 0, calibrated: enabled })),
        clusters: [{ kind: "plan_false", event_id: "PLAN-O", rule_key: "overcurrent_mismatch", has_pole: true,
          device_code: "城西路三G001", title: "城西路三G001 过流报警", evidence: "推荐参考功率 360W" }],
      });
      return <ToastProvider><AlarmsFunnelView data={data} loading={false} filter="plan_false" onFilterChange={vi.fn()}
        onDispose={vi.fn()} onCalibrate={calibrate} onPatrol={verify} onExportRepairXlsx={vi.fn()}
        onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>;
    };
    const view = render(renderPanel(false));
    expect(screen.getByText(/150 - 90 - 3 - 20 = 37/)).toBeVisible();
    expect(screen.getAllByTestId(/^noise-group-/)).toHaveLength(7);
    expect(screen.getByText("确认整项处理")).toBeVisible();
    fireEvent.click(screen.getByTestId("noise-group-sunrise_daylit"));
    expect(screen.getByTestId("noise-workspace")).toHaveTextContent("关灯前后免报时段待核实，异常亮灯延时待核实");
    expect(within(screen.getByLabelText("误报类别导航")).getAllByRole("button")).toHaveLength(7);
    expect(screen.queryByText("全部恢复原状")).toBeNull();
    fireEvent.click(screen.getByTestId("noise-group-lit_stale"));
    expect(screen.queryByText("下载原系统修改清单")).toBeNull();
    expect(screen.getByText("本类当前无待消除误报")).toBeVisible();
    fireEvent.click(screen.getByTestId("noise-group-ledger"));
    expect(screen.getByText(/推荐参考功率 360W/)).toBeVisible();
    fireEvent.click(screen.getByText("查看监测记录"));
    expect(verify).toHaveBeenCalledWith({ pole_code: "城西路三G001", event: "PLAN-O" });
    fireEvent.click(screen.getByText("一键按推荐全部处理"));
    await waitFor(() => expect(calibrate).toHaveBeenCalledWith({ rule_key: "all", action: "calibrate" }));
    view.rerender(renderPanel(true));
    expect(screen.getByText(/150 - 90 - 3 - 20 = 37/)).toBeVisible();
    expect(screen.getByTestId("alarms-funnel-cards")).toHaveTextContent("待处理 0 / 已处理");
    expect(screen.getByText("当前仍在报警 / 已处理")).toBeVisible();
    expect(screen.getByText("撤销整项处理")).toBeVisible();
    expect(await screen.findByText(/已按推荐处理「全部 7 项」/)).toBeVisible();
    expect(screen.getByTestId("alarm-cluster-PLAN-O")).toBeVisible();
    for (const entry of screen.getAllByTestId(/^noise-group-/)) {
      fireEvent.click(entry);
      expect(screen.getByText("撤销整项处理")).toBeVisible();
    }
    fireEvent.click(screen.getByText("全部恢复原状"));
    await waitFor(() => expect(calibrate).toHaveBeenCalledWith({ rule_key: "all", action: "restore", noise_only: true }));
    view.unmount();
  });

  it("restores a noise card, retained page, search and scroll on shortcut and tab returns without reloading alarms", async () => {
    const { socket, close } = workspace();
    try {
      const respond = socket.autoRespond!;
      socket.autoRespond = (action, payload) => {
        const result = respond(action, payload);
        if (action === "smartlight.canvas.topology" && payload.search === "建设路088") {
          const topology = result as CanvasTopologyResponse;
          topology.poles[0]!.pole_code = "建设路088";
          topology.selected.pole_code = "建设路088";
        }
        return result;
      };
      fireEvent.click(await screen.findByTestId("smartlight-tab-alarms"));
      fireEvent.click(await screen.findByTestId("alarm-filter-plan_false"));
      const alarmView = screen.getByTestId("smartlight-view-alarms");
      const scroll = alarmView.closest<HTMLElement>(".smartlight-canvas-scroll")!;
      const group = await screen.findByTestId("noise-group-dimming");
      fireEvent.click(group);
      const retained = screen.getByText("消不掉，留真故障（共 1 条）");
      fireEvent.click(retained);
      fireEvent.change(screen.getByLabelText("搜索告警"), { target: { value: "建设路" } });
      const requests = () => socket.sent.filter(frame => frame.action === "smartlight.canvas.alarms").length;
      const before = requests();
      for (const shortcut of [true, false]) {
        scroll.scrollTop = 732;
        fireEvent.scroll(scroll);
        fireEvent.click(screen.getByTestId("alarm-locate-LAMP-K"));
        const back = await screen.findByText("← 返回告警列表");
        expect(back).toBeVisible();
        expect(screen.getByText(/从告警列表跳转/)).toHaveTextContent("建设路088");
        await waitFor(() => expect(screen.getByTestId("drawer-pinned-inspector")).toHaveTextContent("建设路088"));
        expect(alarmView.parentElement).toHaveClass("hidden");
        expect(scroll.scrollTop).toBe(0);
        expect(screen.getByTestId("drawer-tab-detail")).toHaveAttribute("aria-pressed", "true");
        scroll.scrollTop = 91;
        fireEvent.scroll(scroll);
        fireEvent.click(shortcut ? back : screen.getByTestId("smartlight-tab-alarms"));
        await act(async () => { await new Promise(requestAnimationFrame); });
        expect(scroll.scrollTop).toBe(732);
        expect(screen.getByTestId("smartlight-view-alarms")).toBe(alarmView);
        expect(screen.getByText("④ 疑似误报筛选").closest("button")).toHaveAttribute("aria-pressed", "true");
        expect(group).toHaveAttribute("aria-pressed", "true");
        expect(retained).toHaveAttribute("aria-pressed", "true");
        expect(screen.getByLabelText("搜索告警")).toHaveValue("建设路");
        expect(screen.getByTestId("alarm-body-LAMP-K")).toBeVisible();
        expect(requests()).toBe(before);
      }
      fireEvent.click(screen.getByTestId("smartlight-tab-topology"));
      expect(screen.queryByText("← 返回告警列表")).toBeNull();
      expect(scroll.scrollTop).toBe(91);
    } finally { close(); }
  });

  it("separates threshold records, calibrates and restores without changing true fault counts", async () => {
    const { socket, close } = workspace();
    try {
      fireEvent.click(await screen.findByTestId("smartlight-tab-alarms"));
      await screen.findByTestId("alarm-cluster-CAB-07740084");
      expect(screen.queryByTestId("alarm-cluster-PLAN-A")).toBeNull();
      expect(screen.getByTestId("alarms-funnel-cards").children).toHaveLength(5);
      fireEvent.click(screen.getByText("④ 疑似误报筛选"));
      expect(screen.getByTestId("alarms-funnel-cards")).toHaveTextContent("待处理 2 / 已处理 0");
      const dimming = within(screen.getByTestId("noise-workspace"));
      expect(dimming.getByText(/127 座配电箱/)).toHaveTextContent("含停用 2 座");
      expect(dimming.getByText(/给在用的 125 座配电箱/)).toBeVisible();
      expect(dimming.getByText("消不掉，留真故障（共 1 条）")).toBeVisible();
      expect(screen.queryByText("本页全选")).toBeNull();
      const search = screen.getByLabelText("搜索告警");
      fireEvent.change(search, { target: { value: "测试路" } });
      expect(screen.queryByTestId("alarm-cluster-PLAN-B")).toBeNull();
      expect(screen.getByTestId("alarm-body-PLAN-A")).toHaveTextContent("实测 33W");
      fireEvent.change(search, { target: { value: "" } });
      fireEvent.click(screen.getByTestId("noise-group-dimming"));
      expect(screen.getByText(/夜间反复出现 1 条/)).toBeVisible();
      fireEvent.click(screen.getByText("消不掉，留真故障（共 1 条）"));
      expect(screen.queryByTestId("alarm-cluster-PLAN-A")).toBeNull();
      expect(screen.getByTestId("alarm-body-LAMP-K")).toHaveTextContent("带电但实测功率为零");
      expect(screen.getByText("未通过亮灯核验，保留维修")).toBeVisible();
      fireEvent.click(screen.getByText("可消除明细（已处理 0 / 共 2 条）"));
      expect(screen.queryByTestId("alarm-cluster-LAMP-K")).toBeNull();
      vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:noise");
      vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
      const download = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
      fireEvent.click(screen.getByText("下载原系统修改清单"));
      await waitFor(() => expect(download).toHaveBeenCalledOnce());
      expect(socket.sent.find(r => r.action === "smartlight.canvas.export_xlsx")?.payload)
        .toEqual({ kind: "noise_fix_sheet", node: "dimming", snapshot_id: "f".repeat(32) });
      fireEvent.click(screen.getByText("确认整项处理"));
      await dimming.findByText("撤销整项处理");
      expect(await screen.findByText(/已按推荐处理/)).toHaveTextContent("本次消除 2 条误报，保留 1 条真故障");
      expect(screen.getByTestId("alarms-funnel-cards")).toHaveTextContent("待处理 0 / 已处理");
      expect(screen.getByTestId("smartlight-alarms-badge")).toHaveTextContent("166");
      expect(screen.getByTestId("alarm-locate-PLAN-A")).toBeEnabled();
      expect(screen.getByText("夜间反复出现 / 已处理")).toBeVisible();
      fireEvent.click(dimming.getByText("撤销整项处理"));
      await waitFor(() => expect(screen.getByTestId("alarms-funnel-cards")).toHaveTextContent("待处理 2 / 已处理 0"));
      expect(socket.sent.filter((r) => r.action === "smartlight.canvas.alarms_calibrate").map((r) => r.payload))
        .toEqual([{ action: "calibrate", rule_key: "dimming" }, { action: "restore", rule_key: "dimming" }]);
      fireEvent.click(screen.getByText("⑤ 真故障待处置"));
      expect(screen.queryByTestId("alarm-cluster-PLAN-A")).toBeNull();
      fireEvent.click(screen.getByTestId("alarm-filter-plan_false"));
      fireEvent.click(screen.getByTestId("noise-group-dimming"));
      fireEvent.click(screen.getByTestId("alarm-locate-PLAN-B"));
      await waitFor(() => expect(socket.sent.find((r) => r.action === "smartlight.canvas.topology")?.payload)
        .toMatchObject({ cabinet_code: "07740084", scope_mode: "cabinet" }));
    } finally { close(); }
  });

  it("opens the requested governance, graded queue and patrol views from AI results", async () => {
    const { socket, close } = workspace();
    const push = (tab: string, category: string, extra = {}) => act(() => socket.push({
      event: "smartlight.canvas_focus", chat_id: "hz-chat-1", tab, focus: { category, ...extra }, turn_id: category,
    }));
    try {
      await screen.findByTestId("governance-summary");
      push("briefing", "governance");
      expect(await screen.findByTestId("governance-details-coords")).toBeVisible();
      push("alarms", "urgent");
      await waitFor(() => expect(screen.getByTestId("alarm-filter-urgent")).toHaveAttribute("aria-pressed", "true"));
      expect(screen.queryByTestId("governance-drawer")).not.toBeInTheDocument();
      push("topology", "pole_patrol_48", { pole_code: "测试路003" });
      await screen.findByText(/48 小时分臂巡测曲线/);
      expect(socket.sent).toContainEqual(expect.objectContaining({ action: "smartlight.canvas.topology",
        payload: { accept_gzip: true, search: "测试路003" } }));
      push("topology", "pole_patrol", { pole_code: "测试路003" });
      await screen.findByText(/24 小时分臂巡测曲线/);
    } finally { close(); }
  });

  it("keeps precise AI focus across refresh and ignores broad follow-ups or locked turns", async () => {
    const { socket, close } = workspace();
    const push = (tab: string, focus: object, turn_id = "one") => act(() => socket.push({
      event: "smartlight.canvas_focus", chat_id: "hz-chat-1", tab, focus, turn_id,
    }));
    const topo = () => socket.sent.filter((r) => r.action === "smartlight.canvas.topology");
    try {
      await screen.findByTestId("briefing-kpi-health");
      push("topology", { road: "桃源路", cabinet_code: "07740084", scope_mode: "cabinet" });
      await waitFor(() => expect(topo().at(-1)?.payload).toEqual({
        accept_gzip: true, road: "桃源路", cabinet_code: "07740084", scope_mode: "cabinet",
      }));
      push("briefing", {});
      expect(screen.getByTestId("smartlight-view-topology")).toBeVisible();
      push("topology", { pole_code: "建设路009" });
      await waitFor(() => expect(topo().at(-1)?.payload).toEqual({ accept_gzip: true, search: "建设路009" }));
      const count = topo().length;
      fireEvent.click(screen.getByLabelText("刷新照明工作台数据"));
      await waitFor(() => expect(topo()).toHaveLength(count + 1));
      expect(topo().at(-1)?.payload).toEqual({ accept_gzip: true, search: "建设路009", force_refresh: true });
      fireEvent.click(screen.getByTestId("window-replay"));
      expect(await screen.findByTestId("topology-replay")).toHaveTextContent("2026-12-29 20:00~22:30");
      expect(topo().at(-1)?.payload).toEqual({ accept_gzip: true, search: "建设路009", window_mode: "last_night" });
      fireEvent.click(screen.getByText("配电箱状态总表"));
      expect(await screen.findByText(/昨夜回看 2026-12-29 20:00~22:30，电压/)).toBeInTheDocument();
      expect(socket.sent.filter(r => r.action === "smartlight.canvas.cabinet_matrix").at(-1)?.payload)
        .toEqual({ window_mode: "last_night" });
      fireEvent.keyDown(document, { key: "Escape" });
      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      fireEvent.click(screen.getByText("切回当前实时"));
      await waitFor(() => expect(screen.queryByTestId("topology-replay")).not.toBeInTheDocument());
      expect(topo().at(-1)?.payload).toEqual({ accept_gzip: true, search: "建设路009" });
      fireEvent.click(screen.getByTestId("smartlight-tab-briefing"));
      push("control", { category: "plans_overview" });
      expect(screen.getByTestId("smartlight-view-briefing")).toBeVisible();
      push("alarms", { category: "cabinet", cabinet_code: "07740084", alarm_type: "欠电流" }, "two");
      await screen.findByTestId("alarm-cluster-CAB-07740084");
      expect(screen.getByLabelText("搜索告警")).toHaveValue("07740084 欠电流");
      fireEvent.click(screen.getByLabelText("刷新照明工作台数据"));
      fireEvent.click(screen.getByTestId("smartlight-tab-control"));
      fireEvent.click(screen.getByTestId("smartlight-tab-alarms"));
      expect(screen.getByLabelText("搜索告警")).toHaveValue("07740084 欠电流");
      expect(screen.getByTestId("alarm-cluster-CAB-07740084")).toBeVisible();
    } finally { close(); }
  });

  it("distinguishes failed city reads from zero cabinets and retries the same map", async () => {
    const { socket, close } = workspace();
    try {
      await screen.findByTestId("briefing-kpi-scale");
      const send = socket.send.bind(socket);
      socket.send = (raw) => {
        const frame = JSON.parse(raw);
        if (frame.action !== "smartlight.canvas.cabinet_matrix") return send(raw);
        queueMicrotask(() => socket.push({ event: "webui_response", request_id: frame.request_id, ok: false, error: "busy" }));
      };
      fireEvent.click(screen.getByTestId("briefing-kpi-scale"));
      const retry = await screen.findByText("全城配电箱数据暂不可用，点击重试");
      expect(screen.queryByText("缺坐标 0 箱")).toBeNull();
      socket.send = send;
      fireEvent.click(retry);
      expect(await screen.findByRole("region", { name: "全城配电箱分布" })).toBeVisible();
    } finally { close(); }
  });

  it("jumps from audit into the renewal list even when the city has active plans", async () => {
    const { socket, close } = workspace();
    try {
      const base = socket.autoRespond!;
      socket.autoRespond = (action, payload) => {
        const result = base(action, payload) as object;
        if (action === "smartlight.canvas.audit") return { ...result, plan_checks: { expired: 1 } };
        if (action === "smartlight.canvas.plans_overview") return {
          ...result, expired: 1, expired_plans: [{ plan_id: "old", name: "待续期方案", days_expired: 4 }],
        };
        return result;
      };
      await screen.findByTestId("briefing-kpi-plans");
      fireEvent.click(screen.getByTestId("smartlight-tab-audit"));
      fireEvent.click(await screen.findByText("已过期 1 套"));
      expect(await screen.findByText("已过期可续期 (1)")).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByText("待续期方案")).toBeVisible();
      expect(socket.sent.some(r => r.action === "smartlight.canvas.plans_act")).toBe(false);
    } finally { close(); }
  });

  it("refreshes the active timeline without discarding the local query", async () => {
    const { socket, close } = workspace();
    try {
      fireEvent.click(await screen.findByTestId("briefing-kpi-plans"));
      await screen.findByText("双臂优化");
      fireEvent.change(screen.getByLabelText("筛选节能方案或道路"), { target: { value: "景观" } });
      fireEvent.click(screen.getByLabelText("刷新照明工作台数据"));
      await waitFor(() => expect(socket.sent.filter((r) => r.action === "smartlight.canvas.plans_overview")).toHaveLength(2));
      expect(await screen.findByLabelText("筛选节能方案或道路")).toHaveValue("景观");
      expect(await screen.findByText("双臂优化")).toBeVisible();
    } finally { close(); }
  });

  it("opens the city map, timeline, orders and four-dimensional assessment from one briefing", async () => {
    const { socket, close } = workspace();
    try {
      expect(await screen.findByTestId("briefing-kpi-health")).toHaveTextContent("已查 27/28");
      expect(screen.getByTestId("briefing-kpi-plans")).toHaveTextContent("7 天内到期 3 套");
      expect(socket.sent.filter((x) => x.action === "smartlight.canvas.briefing")).toHaveLength(1);
      fireEvent.click(screen.getByTestId("briefing-kpi-orders"));
      await screen.findByRole("dialog", { name: "抢修工单看板" });
      fireEvent.keyDown(document, { key: "Escape" });
      fireEvent.click(screen.getByTestId("briefing-kpi-scale"));
      await waitFor(() => expect(socket.sent.some((x) => x.action === "smartlight.canvas.cabinet_matrix")).toBe(true));
      fireEvent.click(screen.getByTestId("smartlight-tab-briefing"));
      fireEvent.click(screen.getByTestId("briefing-kpi-plans"));
      await screen.findByText("双臂优化");
      fireEvent.click(screen.getByTestId("smartlight-tab-briefing"));
      fireEvent.click(screen.getByTestId("smartlight-tab-control"));
      expect(await screen.findByLabelText("控制目标范围")).toBeVisible();
      expect(screen.queryByText("双臂优化")).toBeNull();
      fireEvent.click(screen.getByTestId("smartlight-tab-briefing"));
      fireEvent.click(screen.getByTestId("briefing-kpi-health"));
      await screen.findByRole("region", { name: "全城照明健康综合评分" });
      expect(socket.sent.some((x) => x.action === "smartlight.canvas.control_act")).toBe(false);
    } finally { close(); }
  });

  it("remembers six confirmed searches, repeats a recent keyword and clears local history", async () => {
    const key = "smartlight_recent_searches";
    localStorage.setItem(key, JSON.stringify(["甲路", "乙路", "丙路", "丁路", "戊路", "己路"]));
    const { socket, close } = workspace();
    const search = async () => {
      fireEvent.click(await screen.findByRole("button", { name: /搜索道路、配电箱、灯杆或告警/ }));
      return within(await screen.findByRole("dialog", { name: "全局搜索" }));
    };
    try {
      const first = await search();
      const input = first.getByRole("searchbox");
      fireEvent.change(input, { target: { value: "  测试路  " } });
      await first.findByText(/53 条告警/);
      expect(localStorage.getItem(key)).not.toContain("测试路");
      fireEvent.click(first.getByText(/53 条告警/));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      const second = await search();
      const recent = within(second.getByTestId("global-search-recent"));
      expect(recent.getByText("最近搜索")).toBeVisible();
      expect(recent.queryByText("己路")).toBeNull();
      fireEvent.click(recent.getByText("丙路"));
      expect(second.getByRole("searchbox")).toHaveValue("丙路");
      await second.findByText(/53 条告警/);
      expect(socket.sent.filter(r => r.action === "smartlight.canvas.global_search").at(-1)?.payload).toMatchObject({ query: "丙路" });
      fireEvent.keyDown(second.getByRole("searchbox"), { key: "Enter" });
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(JSON.parse(localStorage.getItem(key)!)).toEqual(["丙路", "测试路", "甲路", "乙路", "丁路", "戊路"]);
      const third = await search();
      fireEvent.click(within(third.getByTestId("global-search-recent")).getByText("清空"));
      expect(third.queryByTestId("global-search-recent")).toBeNull();
      expect(localStorage.getItem(key)).toBeNull();
      expect(third.getByTestId("search-quick-chips")).toBeVisible();
    } finally { close(); }
  });

  it("offers city-neutral quick searches and clears results when the search is emptied", async () => {
    const { socket, close } = workspace();
    try {
      fireEvent.click(await screen.findByRole("button", { name: /搜索道路、配电箱、灯杆或告警/ }));
      const dialog = within(await screen.findByRole("dialog", { name: "全局搜索" }));
      const field = dialog.getByRole("searchbox");
      expect(field).toHaveAttribute("placeholder", "输入道路、箱号、灯杆号或告警类型（如 0085、漏电、过流）");
      const chips = within(dialog.getByTestId("search-quick-chips"));
      expect(chips.getAllByRole("button").map(b => b.textContent)).toEqual(["漏电", "过流", "灯源异常灭灯", "灯源异常亮灯", "不在线"]);
      fireEvent.click(chips.getByText("漏电"));
      expect(field).toHaveValue("漏电");
      expect(dialog.queryByTestId("search-quick-chips")).toBeNull();
      await dialog.findByText(/53 条告警/);
      fireEvent.change(field, { target: { value: "  " } });
      expect(dialog.getByTestId("search-quick-chips")).toBeVisible();
      expect(dialog.queryByText(/53 条告警/)).toBeNull();
      expect(dialog.queryByRole("status")).toBeNull();
      expect(socket.sent.filter(f => f.action === "smartlight.canvas.global_search").map(f => f.payload))
        .toEqual([expect.objectContaining({ query: "漏电" })]);
    } finally { close(); }
  });

  it("distinguishes interrupted patrols from offline controllers and shows map icons in search", async () => {
    const { socket, close } = workspace();
    const states = [
      ["unlit", "controller_offline", "单灯控制器离线"],
      ["unlit", "old_record", "仅有旧记录，亮灭待确认"],
      ["daytime_off", "night_interrupted", "亮灯后半夜失联"],
      ["lit_alarm", "night_interrupted", "亮灯后半夜失联"],
      ["daytime_off", "daytime_lit", "白天正常关灯"],
      ["daytime_off", "daytime_energized", "白天通电"],
      ["daytime_off", "daytime_unmonitored", "昨夜无数据"],
      ["unmonitored", "no_controller", "未装单控或暂未上报"],
      ["unlit", "", "未亮或待核"],
      ["lit_alarm", "hw_alarm", "亮灯有告警"],
      ["lit", "normal", "正常亮灯"],
    ];
    try {
      const base = socket.autoRespond!;
      socket.autoRespond = (action, payload) => action === "smartlight.canvas.global_search" ? {
        cabinets: [{ cabinet_code: "A1", name: "测试箱", status: "offline" }],
        poles: states.map(([status, sub_status], i) => ({ pole_code: "测试杆" + i, status, sub_status,
          has_coplog: sub_status !== "no_controller" })),
      } : base(action, payload);
      fireEvent.keyDown(await screen.findByTestId("briefing-kpi-rtu"), { key: "k", ctrlKey: true });
      fireEvent.change(await screen.findByLabelText("搜索道路、配电箱、灯杆或告警"), { target: { value: "测试" } });
      const dialog = within(screen.getByRole("dialog", { name: "全局搜索" }));
      const box = await dialog.findByText("A1 测试箱");
      expect(box.closest("button")?.querySelector('svg[width="16"] rect')).toHaveAttribute("fill", "#334155");
      states.forEach(([, subStatus, label], i) => {
        const row = dialog.getByText("测试杆" + i).closest("button")!;
        const badge = within(row).getByText(new RegExp(label));
        expect(badge).toHaveClass("rounded-full");
        if (subStatus === "daytime_energized") expect(badge).toHaveClass("bg-blue-500/10");
        if (subStatus === "daytime_unmonitored") expect(badge).toHaveClass("bg-muted");
      });
    } finally { close(); }
  });

  it("debounces global search, handles keyboard navigation and locates the exact alarm", async () => {
    const sessionSearch = vi.fn();
    const appKey = (event: KeyboardEvent) => {
      if (event.ctrlKey && event.key === "k" && !event.defaultPrevented) sessionSearch();
    };
    window.addEventListener("keydown", appKey);
    const { socket, close } = workspace();
    try {
      const workspaceButton = await screen.findByTestId("briefing-kpi-rtu");
      expect(workspaceButton).toHaveTextContent("128 / 129 台");
      expect(workspaceButton).toHaveTextContent("99.2%");
      const composer = document.createElement("textarea");
      document.body.append(composer);
      fireEvent.keyDown(composer, { key: "k", ctrlKey: true });
      composer.remove();
      expect(sessionSearch).toHaveBeenCalledTimes(1);
      fireEvent.keyDown(workspaceButton, { key: "k", ctrlKey: true });
      expect(sessionSearch).toHaveBeenCalledTimes(1);
      const field = await screen.findByLabelText("搜索道路、配电箱、灯杆或告警");
      fireEvent.change(field, { target: { value: "欠" } });
      fireEvent.change(field, { target: { value: "欠流" } });
      await within(screen.getByRole("dialog", { name: "全局搜索" })).findByText(/53 条告警/);
      const palette = screen.getByRole("dialog", { name: "全局搜索" });
      for (const label of ["进线 0 A / 出线 35.56 A", "进线为零，支路出线有电流", "显示关灯但仍有功率", "数据无效待确认", "未装单控或暂未上报"]) {
        expect(palette).toHaveTextContent(label);
      }
      expect(socket.sent.filter((f) => f.action === "smartlight.canvas.global_search")).toHaveLength(1);
      fireEvent.keyDown(field, { key: "ArrowUp" });
      fireEvent.keyDown(field, { key: "Enter" });
      await screen.findByTestId("alarm-cluster-CAB-07740084");
      expect(screen.queryByTestId("alarm-cluster-LAMP-AL001")).toBeNull();
      expect((screen.getByLabelText("搜索告警") as HTMLInputElement).value).toContain("欠电流");
      expect(socket.sent.find((x) => x.action === "smartlight.canvas.alarms")?.payload)
        .toEqual({ accept_gzip: true, filter: "all", snapshot_id: "a".repeat(32) });
      expect(screen.getByText("当前仅查看指定告警")).toBeVisible();
      fireEvent.click(screen.getByText("显示全部待办"));
      expect(screen.getByLabelText("搜索告警")).toHaveValue("");
      expect(screen.getByTestId("alarm-cluster-LAMP-AL001")).toBeVisible();
      fireEvent.keyDown(window, { key: "k", metaKey: true });
      await screen.findByText("全局搜索");
      fireEvent.keyDown(document, { key: "Escape" });
      await waitFor(() => expect(screen.queryByText("全局搜索")).toBeNull());
      fireEvent.click(screen.getByRole("button", { name: /搜索道路、配电箱、灯杆或告警/ }));
      const next = await screen.findByLabelText("搜索道路、配电箱、灯杆或告警");
      fireEvent.change(next, { target: { value: "0084" } });
      await within(screen.getByRole("dialog", { name: "全局搜索" })).findByText(/53 条告警/);
      fireEvent.keyDown(next, { key: "ArrowDown" });
      fireEvent.keyDown(next, { key: "Enter" });
      await screen.findByTestId("smartlight-view-topology");
      await waitFor(() => expect(socket.sent.find((f) => f.action === "smartlight.canvas.topology")?.payload)
        .toMatchObject({ cabinet_code: "07740084", scope_mode: "cabinet" }));
      act(() => socket.push({ event: "smartlight.canvas_focus", chat_id: "hz-chat-1", tab: "topology",
        focus: { pole_code: "建设路033", cabinet_code: "07740084", road: "桃源路" }, turn_id: "pole-1" }));
      await waitFor(() => expect(socket.sent.filter((x) => x.action === "smartlight.canvas.topology").at(-1)?.payload)
        .toEqual({ accept_gzip: true, search: "建设路033" }));
    } finally {
      window.removeEventListener("keydown", appKey);
      close();
    }
  });

  it("filters checks locally and opens the existing corrective order without recreating it", async () => {
    const { socket, close } = workspace();
    try {
      await screen.findByTestId("briefing-kpi-rtu");
      fireEvent.click(screen.getByTestId("smartlight-tab-audit"));
      const score = within(await screen.findByRole("region", { name: "全城照明健康综合评分" }));
      expect(score.getByText("78")).toBeVisible();
      expect(score.getByText(/部分评分/)).toBeVisible();
      const safety = score.getByRole("button", { name: /安全与供电隐患/ });
      expect(safety).toHaveAttribute("aria-pressed", "false");
      fireEvent.click(safety);
      expect(safety).toHaveAttribute("aria-pressed", "true");
      expect(screen.queryByTestId("health-card-power_deviation")).toBeNull();
      expect(screen.getByTestId("health-card-dimming_zero")).toBeVisible();
      fireEvent.click(safety);
      expect(safety).toHaveAttribute("aria-pressed", "false");
      expect(score.getByText("全部检查项")).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByTestId("health-card-power_deviation")).toBeVisible();
      fireEvent.click(score.getByText("安全与供电"));
      expect(screen.queryByTestId("health-card-power_deviation")).toBeNull();
      expect(screen.getByTestId("health-card-dimming_zero")).toHaveTextContent("获取失败");
      fireEvent.click(score.getByText("光源衰减"));
      expect(screen.queryByTestId("health-card-dimming_zero")).toBeNull();
      expect(socket.sent.filter((x) => x.action === "smartlight.canvas.audit")).toHaveLength(1);
      fireEvent.click(screen.getByText("核查灯珠模组"));
      await screen.findByTestId("health-detail-panel");
      fireEvent.click(score.getByText("安全与供电"));
      fireEvent.click(score.getByText("全部检查项"));
      expect(screen.queryByTestId("health-detail-panel")).toBeNull();
      fireEvent.click(screen.getByText("核查灯珠模组"));
      fireEvent.click(await screen.findByText(/转整改工单/));
      await screen.findByRole("dialog", { name: "抢修工单看板" });
      const writes = () => socket.sent.filter((x) => x.action === "smartlight.canvas.work_order_act");
      expect(writes()[0]?.payload).toMatchObject({ action: "create", source_kind: "subhealth",
        source_ref: "power_deviation/爱莲西路001", pole_code: "爱莲西路001", road: "爱莲西路",
        diagnosis: expect.stringContaining("8.59"), suggested_parts: expect.stringContaining("驱动") });
      fireEvent.keyDown(document, { key: "Escape" });
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      fireEvent.click(within(screen.getByTestId("health-detail-panel")).getByText(/WO-20261228-001/));
      await screen.findByRole("dialog", { name: "抢修工单看板" });
      expect(writes()).toHaveLength(1);
    } finally { close(); }
  });

  it("uses the same meter source key for the missing report and never writes false zero consumption", async () => {
    const { socket, close } = workspace();
    try {
      await screen.findByTestId("briefing-kpi-rtu");
      fireEvent.click(screen.getByTestId("smartlight-tab-audit"));
      fireEvent.click(await screen.findByRole("button", { name: "配电箱日用电异常排查" }));
      const row = within(await screen.findByTestId("energy-row-07740117"));
      expect(row.getByText("12-24")).toBeVisible();
      expect(row.getByText("问小羲")).toHaveClass("z-10");
      fireEvent.click(row.getByText(/建表计核查单/));
      await screen.findByRole("dialog", { name: "抢修工单看板" });
      const payload = socket.sent.find((x) => x.action === "smartlight.canvas.work_order_act")?.payload;
      expect(payload).toMatchObject({ source_ref: "missing_upload/07740117", road: "永丰路",
        cabinet_code: "07740117", diagnosis: expect.stringContaining("抄表缺失"),
        suggested_parts: expect.stringContaining("电表") });
      expect(JSON.stringify(payload)).not.toMatch(/实测 0 kWh|-100%/);
    } finally { close(); }
  });

  it("opens missing coordinates in the matrix and sends one cabinet-only query on city drill", async () => {
    const { socket, close } = workspace();
    try {
      await screen.findByTestId("briefing-kpi-rtu");
      fireEvent.click(screen.getByTestId("smartlight-tab-topology"));
      fireEvent.click(await screen.findByText(/全城总览/));
      fireEvent.click(await screen.findByText("缺坐标 1 箱"));
      const dialog = within(await screen.findByRole("dialog", { name: "全城配电箱运行总表" }));
      await dialog.findByText(/城南箱/);
      expect(dialog.queryByText(/桃源路箱/)).toBeNull();
      fireEvent.keyDown(document, { key: "Escape" });
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      fireEvent.click(screen.getByTestId("city-box-07740084"));
      const requests = () => socket.sent.filter((frame) => frame.action === "smartlight.canvas.topology");
      const before = requests().length;
      fireEvent.click(screen.getByText("查看供电范围与接线图"));
      await waitFor(() => expect(requests()).toHaveLength(before + 1));
      expect(requests().at(-1)?.payload).toEqual({ accept_gzip: true, cabinet_code: "07740084", scope_mode: "cabinet" });
      await screen.findByTestId("topology-causal-chain");
    } finally { close(); }
  });

  it("turns an active cluster into one local repair, assigns, verifies and opens the device", async () => {
    const { socket, close } = workspace();
    try {
      await screen.findByTestId("briefing-kpi-rtu");
      fireEvent.click(screen.getByTestId("smartlight-tab-alarms"));
      const cluster = await screen.findByTestId("alarm-cluster-CAB-07740084");
      fireEvent.click(within(cluster).getByText(/一键转抢修工单/));
      const drawer = within(await screen.findByRole("dialog", { name: "抢修工单看板" }));
      await drawer.findByText("WO-20261228-001");
      const button = drawer.getByRole("button", { name: /复制定位坐标/ });
      const clipboard = vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("HTTP"));
      const legacy = Object.getOwnPropertyDescriptor(document, "execCommand");
      let copied = "";
      Object.defineProperty(document, "execCommand", { configurable: true, value: () => {
        const textarea = document.activeElement;
        if (textarea instanceof HTMLTextAreaElement && textarea.closest('[role="dialog"]')) copied = textarea.value;
        return true;
      } });
      try {
        button.focus();
        fireEvent.click(button);
        await waitFor(() => expect(copied).toBe("07740084 / 桃源路 / GCJ-02 111.552000,24.413000"));
        expect(document.activeElement).toBe(button);
        expect(await drawer.findByText("已复制设备与定位坐标")).toBeVisible();
      } finally {
        clipboard.mockRestore();
        if (legacy) Object.defineProperty(document, "execCommand", legacy);
        else Reflect.deleteProperty(document, "execCommand");
      }
      expect(drawer.getByText(/建议备件/)).toHaveTextContent("交流接触器");
      expect(drawer.getByText("指派并开始抢修")).toBeDisabled();
      fireEvent.change(drawer.getByLabelText("班组"), { target: { value: "二班" } });
      fireEvent.click(drawer.getByText("指派并开始抢修"));
      expect(await drawer.findByText("确认复亮验收")).toBeDisabled();
      fireEvent.change(drawer.getByLabelText("现场备注与复亮验收说明"), { target: { value: "现场复测已复亮" } });
      fireEvent.click(drawer.getByText("确认复亮验收"));
      fireEvent.click(await drawer.findByText("关闭工单"));
      await drawer.findByText("已关闭");
      expect(within(cluster).getByText(/WO-20261228-001/)).toHaveTextContent("已关闭");
      expect(within(cluster).queryByText(/一键转抢修工单/)).toBeNull();
      const writes = socket.sent.filter((f) => f.action === "smartlight.canvas.work_order_act");
      expect(writes).toHaveLength(4);
      expect(writes[0].payload).toMatchObject({ action: "create", source_ref: "CAB-07740084",
        cabinet_code: "07740084", diagnosis: expect.stringContaining("桃源路001") });
      fireEvent.click(drawer.getByText(/查看地图位置/));
      await waitFor(() => expect(socket.sent.find((f) => f.action === "smartlight.canvas.topology")?.payload)
        .toMatchObject({ cabinet_code: "07740084", scope_mode: "cabinet" }));
      expect(socket.sent.some((f) => f.action === "smartlight.canvas.control_act" || f.action === "smartlight.canvas.alarms_dispose")).toBe(false);
    } finally { close(); }
  });

  it("replaces handover presets without duplicating tags, losing the draft or submitting it", async () => {
    const { close } = workspace();
    try {
      const presets = within(await screen.findByTestId("shift-note-presets"));
      const input = screen.getByLabelText("备忘正文");
      fireEvent.click(presets.getByText("已通知班组"));
      expect(input).toHaveValue("【已通知班组】");
      expect(input).toHaveFocus();
      fireEvent.change(input, { target: { value: "【已通知班组】东路复查\n保留记录" } });
      for (const tag of ["已通知班组", "待白班跟进", "已复核正常"]) {
        fireEvent.click(presets.getByText(tag));
        expect(input).toHaveValue("【" + tag + "】东路复查\n保留记录");
        expect(input).toHaveFocus();
      }
      fireEvent.change(input, { target: { value: "【东路】检查电流" } });
      fireEvent.click(presets.getByText("已复核正常"));
      expect(input).toHaveValue("【已复核正常】【东路】检查电流");
    } finally { close(); }
  });

  it("adds, pins and confirms deletion of a handover note and opens the board from AI focus", async () => {
    const { socket, close } = workspace();
    try {
      const notes = within(await screen.findByRole("region", { name: "值班交接备忘录" }));
      expect(notes.getByText("自动汇入交接单")).toBeVisible();
      expect(notes.getByText("近 7 天及置顶事项将自动汇总进值班交接单 Excel")).toBeVisible();
      fireEvent.change(notes.getByLabelText("备忘正文"), { target: { value: "夜间复查" } });
      fireEvent.click(notes.getByText("新增备忘"));
      fireEvent.click(await notes.findByText("置顶"));
      await notes.findByText("取消置顶");
      fireEvent.click(notes.getByText("删除"));
      fireEvent.click(notes.getByText("确认删除"));
      await notes.findByText("暂无交接备忘");
      act(() => socket.push({ event: "smartlight.canvas_focus", chat_id: "hz-chat-1", tab: "alarms",
        focus: { category: "work_orders", target: "桃源路", source: "pending" }, turn_id: "work-1" }));
      expect(await screen.findByLabelText("筛选抢修工单")).toHaveValue("桃源路");
      expect(screen.getByText("待指派 (0)")).toHaveAttribute("aria-pressed", "true");
    } finally { close(); }
  });

  it("shows scheduling errors from the strategy service and masks unrelated errors", async () => {
    const sun = { sunset: "18:00", sunrise: "06:00" };
    let message = "";
    const strategy = async <T,>(payload: Record<string, unknown>) => {
      if (payload.action === "catalog") return { solar: { today: sun, summer: sun, winter: sun }, saved: [],
        roads: [{ road: "示例路", plans: [], count: 1, online: 1, effects: ["主道灯"] }] } as T;
      throw new Error(message);
    };
    const view = render(<ToastProvider><ControlSimulatorView data={null} loading={false}
      focus={{ category: "strategy_studio" }} focusSeq={1} strategy={strategy}
      loadPlans={vi.fn()} onSimulate={vi.fn()} onControlAct={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    try {
      const input = await screen.findByLabelText("控灯需求描述");
      fireEvent.change(input, { target: { value: "日落全亮，日出关灯" } });
      const generate = screen.getByRole("button", { name: "生成控灯方案" });
      for (const reason of [
        "生效期内的日出日落时间与固定时段冲突，请调整时段。",
        "生效期内的日出日落时间不完整，请缩短日期范围。",
        "相对日出或日落的提前和推迟时间不能超过 3 小时。",
        "请补充开关灯时间或亮度。",
        "结束日期已经过去，请调整。",
        "请选择台账中的道路或输入完整道路名。",
        "内部异常",
      ]) {
        message = reason;
        await waitFor(() => expect(generate).toBeEnabled());
        fireEvent.click(generate);
        expect(await screen.findByText(reason === "内部异常"
          ? "操作未完成，请核对道路、时段和灯具范围后重试。" : reason)).toBeVisible();
      }
      expect(screen.queryByText("内部异常")).toBeNull();
    } finally { view.unmount(); }
  });

  it("opens a focused strategy, previews seasonal per-arm loads and checks telemetry without sending controls", async () => {
    const sun = { sunset: "18:00", sunrise: "06:00" };
    const unit = { side: "", effect: "", mode: "all", pct: 100, branch: "" };
    const spec = { name: "江北路节能", roads: ["江北路"], start: "2026-12-30", end: "2027-12-31",
      channel: "lamp", protect: true, cycle: 3, sync_relay: true, sync_rating: true, stagger: true, holiday: false,
      nodes: [{ kind: "sunset", offset: 0, units: [unit] }, { kind: "sunrise", offset: 0, units: [{ ...unit, mode: "off" }] }] };
    const actions: Record<string, unknown>[] = [];
    const rpc = async <T,>(payload: Record<string, unknown>) => {
      actions.push(payload);
      if (payload.action === "catalog") return { solar: { today: sun, summer: sun, winter: sun }, saved: [],
        roads: [{ road: "江北路", plans: [], count: 1, online: 1, effects: ["主道灯"] }] } as T;
      if (payload.action === "draft") return { spec, notes: [] } as T;
      if (payload.action === "verify") return { rows: [
        { pole: "江北路001", controller: "控制器一", state: "有差异", target: 100, pct: 60, watts: 36 },
        { pole: "乙杆", controller: null, state: "有差异" },
        { pole: "丙杆", controller: "控制器三", state: "相符" },
        { pole: "丁杆", controller: null, state: "待核实" },
      ] } as T;
      return { errors: [], silent: [], conflicts: [], ratings: [], branches: [], targets: [], skipped: 1, blocked: 0,
        rated: 0.06, curve: [{ time: "18:00", minute: 360, kw: 0.06 }, { time: "06:00", minute: 1080, kw: 0 }],
        arms: payload.season === "summer" ? [] : [
          { id: "1", pole: "江北路001", road: "江北路", side: "东侧", effect: "主道灯", watts: 60, online: true, values: [100,0] },
          { id: "2", pole: "乙杆", watts: 0, online: true, values: [70,0] },
          { id: "3", pole: "丙杆", watts: 0, online: true, values: [0,0] },
          { id: "4", pole: "丁杆", watts: 0, online: false, values: [null,null] },
        ] } as T;
    };
    const control = vi.fn();
    const view = render(<ToastProvider><ControlSimulatorView data={null} loading={false}
      focus={{ category: "strategy_studio", road: "江北路" }} focusSeq={1} strategy={rpc}
      loadPlans={vi.fn()} onSimulate={vi.fn()} onControlAct={control} onSendPrompt={vi.fn()} /></ToastProvider>);
    try {
      const matrix = await screen.findByTestId("studio-poles");
      expect(screen.getByText("AI 智能定制控灯方案")).toBeVisible();
      const presets = within(screen.getByTestId("ai-strategy-presets"));
      const intent = screen.getByLabelText("控灯需求描述");
      const before = actions.length;
      for (const [label, text] of [
        ["迎检保障（整夜全亮）", "重大活动迎检保障：日落全亮保持 100% 至日出关灯"],
        ["常规节能（两段调光）", "常规夜间节能：日落全亮，22:00 调至 70%，00:00 调至 50%，日出关灯"],
        ["深夜关辅灯（保主道）", "深夜省电：日落全亮，23:00 辅道灯关闭、主道灯调至 70%，日出关灯"],
      ] as const) {
        fireEvent.click(presets.getByRole("button", { name: label }));
        expect(intent).toHaveValue(spec.roads[0] + " " + text);
      }
      fireEvent.change(intent, { target: { value: "改为日落后开启" } });
      expect(intent).toHaveValue("改为日落后开启");
      expect(actions).toHaveLength(before);
      expect(screen.getByText("按参与调光灯具的额定功率和亮度比例计算，以相同时长整夜全亮为对比。电价按 0.78 元/度，按每月 30 晚、每年 365 晚推算，未参与调光的灯具不计入。")).toBeVisible();
      expect(screen.getByText("冲突与联动检查")).toBeVisible();
      expect(screen.getByText(/请按傍晚到次日清晨的顺序排列/)).toBeVisible();
      expect(screen.getAllByText("＋ 添加灯具规则")).toHaveLength(2);
      expect(screen.getByTestId("smartlight-view-control")).toHaveClass("pb-20");
      expect(matrix).toHaveTextContent("江北路001");
      expect(matrix).toHaveTextContent("100%");
      expect(screen.getByText(/近 48 小时应答 75.0%/)).toBeVisible();
      const summary = screen.getByTestId("studio-pole-slot-summary");
      expect(summary).toHaveTextContent("亮灯 2 盏 / 关灯 1 盏 / 跳过 1 盏");
      fireEvent.change(screen.getByLabelText("查找灯杆"), { target: { value: "001" } });
      fireEvent.click(screen.getByRole("button", { name: "06:00" }));
      expect(matrix).toHaveTextContent("0%");
      expect(summary).toHaveTextContent("亮灯 0 盏 / 关灯 3 盏 / 跳过 1 盏");
      fireEvent.click(screen.getByRole("button", { name: "夏至" }));
      await waitFor(() => expect(actions.at(-1)?.season).toBe("summer"));
      expect(await screen.findByText(/近 48 小时应答 暂无/)).toBeVisible();
      expect(screen.getByTestId("strategy-studio")).not.toHaveTextContent("NaN%");
      expect(screen.getByText("保存并启用工作台方案")).toBeDisabled();
      fireEvent.click(screen.getByRole("button", { name: "当前" }));
      await waitFor(() => expect(screen.getByText("昨夜实际亮灯核对")).toBeEnabled());
      fireEvent.click(screen.getByText("昨夜实际亮灯核对"));
      const sheet = within(await screen.findByRole("dialog"));
      expect(sheet.getByText("共 4 盏（相符 1 / 有差异 2 / 待核 1）")).toBeVisible();
      expect(sheet.getByText("模拟补发差异灯具（1 盏）")).toBeVisible();
      const filter = within(sheet.getByTestId("studio-verify-filter"));
      expect(filter.getByText("全部 (4)")).toHaveAttribute("aria-pressed", "true");
      fireEvent.click(filter.getByText("仅看有差异 (2)"));
      expect(sheet.getAllByText("有差异")).toHaveLength(2);
      expect(sheet.queryByText("相符")).toBeNull();
      expect(sheet.queryByText("待核实")).toBeNull();
      fireEvent.change(sheet.getByLabelText("筛选核验记录"), { target: { value: "丙杆" } });
      expect(sheet.getByText("当前无差异记录")).toBeVisible();
      fireEvent.click(filter.getByText("全部 (4)"));
      expect(sheet.getByText("相符")).toBeVisible();
      expect(actions.map(r => r.action)).not.toContain("save");
      expect(control).not.toHaveBeenCalled();
    } finally { view.unmount(); }
  });

  it("checks small registered loads against their rating and respects dimmed and idle references", () => {
    const cabinet = normalizeTopology({ cabinets: [{ rtu_code: "A", wiring: { phases: [], relays: [
      { relay_no: "1", state: "合闸", circuits: [
        { circuit_no: "1", current_a: 0.31, rated_a: 0.2, pole_codes: ["A1"] },
        { circuit_no: "2", current_a: 4, rated_a: 10, dimmed_a: 4, pole_codes: ["A2"] },
        { circuit_no: "3", current_a: 0.31, rated_a: 0, pole_codes: [] },
        { circuit_no: "4", current_a: 0, peak_a: 2, pole_codes: [] },
      ] },
    ] } }] }).cabinets[0]!;
    render(<CabinetWiringDiagram cabinet={cabinet} selection={null} loading={false} onSelect={vi.fn()} />);
    fireEvent.click(screen.getByTestId("wiring-abnormal-only"));
    expect(screen.getByText("回路 1")).toBeVisible();
    expect(screen.queryByText("回路 2")).toBeNull();
    expect(screen.queryByText("回路 3")).toBeNull();
    expect(screen.getByText("回路 4")).toBeVisible();
  });

  it("filters abnormal circuits using full branch totals, keeps idle folding and resets between cabinets", () => {
    const circuit = (no: string, current_a: number, rated_a = current_a) =>
      ({ circuit_no: no, current_a, rated_a, pole_codes: [no] });
    const healthy = { relay_no: "1", state: "分闸", current_a: 0, circuits: [circuit("11", 0, 10)] };
    function diagram(code: string, normal = false) {
      const cabinet = normalizeTopology({ cabinets: [{ rtu_code: code, wiring: { phases: [], relays: normal ? [healthy] : [
        healthy,
        { relay_no: "2", state: "合闸", current_a: 26, circuits: [
          circuit("21", 8), { ...circuit("22", 1), alarm: true }, { ...circuit("23", 2), pole_codes: [] },
          circuit("24", 12, 8), circuit("25", 3, 10), { ...circuit("26", 0), pole_codes: [] },
        ] },
        { relay_no: "3", state: "分闸", current_a: 1, circuits: [circuit("31", 1)] },
        { relay_no: "4", state: "合闸", current_a: 5, circuits: [circuit("41", 3)] },
      ] } }] }).cabinets[0]!;
      return <CabinetWiringDiagram cabinet={cabinet} selection={null} loading={false} onSelect={vi.fn()} />;
    }
    const view = render(diagram("A"));
    const toggle = screen.getByTestId("wiring-abnormal-only");
    expect(toggle).toHaveTextContent("只看异常回路（6）");
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByText("支路 1")).toBeNull();
    expect(screen.queryByText("回路 21")).toBeNull();
    expect(screen.queryByText("回路 26")).toBeNull();
    for (const no of ["22", "23", "24", "25", "31", "41"]) expect(screen.getByText("回路 " + no)).toBeVisible();
    expect(screen.getAllByText(/读数不符/)).toHaveLength(1);
    fireEvent.click(toggle);
    expect(screen.getByText("回路 21")).toBeVisible();
    fireEvent.click(screen.getByText("展开其余 1 条 0 杆空载回路"));
    fireEvent.click(toggle);
    expect(screen.queryByText("回路 26")).toBeNull();
    fireEvent.click(screen.getByTestId("wiring-alarm-only"));
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByText("回路 24")).toBeNull();
    fireEvent.click(toggle);
    view.rerender(diagram("B"));
    expect(screen.getByTestId("wiring-abnormal-only")).toHaveAttribute("aria-pressed", "false");
    view.rerender(diagram("B", true));
    expect(screen.queryByTestId("wiring-abnormal-only")).toBeNull();
  });

  it("focuses alarming relays and individual circuits without changing totals or carrying focus to another cabinet", () => {
    const circuit = (no: string, alarm = false) => ({ circuit_no: no, pole_codes: [no], alarm, current_a: 1 });
    function diagram(code: string, alarm = true) {
      const cabinet = normalizeTopology({ cabinets: [{ rtu_code: code, wiring: { phases: [], relays: [
        { relay_no: "1", alarm, circuits: [circuit("11")] },
        { relay_no: "2", current_a: 2, circuits: [circuit("21"), circuit("22", alarm)] },
        { relay_no: "3", protected_24h: true, circuits: [circuit("31")] },
      ] } }] }).cabinets[0]!;
      return <CabinetWiringDiagram cabinet={cabinet} selection={null} loading={false} onSelect={vi.fn()} />;
    }
    const view = render(diagram("A"));
    const toggle = screen.getByTestId("wiring-alarm-only");
    expect(toggle).toHaveTextContent("仅看告警支路/回路 (2 支路)");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("含 1 路 24小时常通电保护")).toBeVisible();
    expect(screen.getByText("回路 11")).toBeVisible();
    expect(screen.getByText("回路 22")).toBeVisible();
    expect(screen.queryByText("回路 21")).toBeNull();
    expect(screen.queryByText("支路 3")).toBeNull();
    expect(screen.queryByText(/读数不符/)).toBeNull();
    fireEvent.click(toggle);
    expect(screen.getByText("回路 21")).toBeVisible();
    fireEvent.click(toggle);
    view.rerender(diagram("B"));
    expect(screen.getByTestId("wiring-alarm-only")).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByText("支路 3")).toBeVisible();
    view.rerender(diagram("A"));
    expect(screen.getByText("回路 31")).toBeVisible();
    fireEvent.click(screen.getByTestId("wiring-alarm-only"));
    view.rerender(diagram("A", false));
    expect(screen.queryByTestId("wiring-alarm-only")).toBeNull();
    expect(screen.getByText("回路 31")).toBeVisible();
  });

  it("copies the current savings estimate with unchanged arms and hides invalid estimates", async () => {
    const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
    const data = normalizeControlSim(createFixtureRpcResponder()("smartlight.canvas.control_sim", {}));
    data.selected_target.label = "东路";
    const renderSim = (loading: boolean) => <ToastProvider><ControlSimulatorView data={data} loading={loading}
      focus={null} focusSeq={0} loadPlans={vi.fn()} onSimulate={vi.fn()} onControlAct={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>;
    const view = render(renderSim(true));
    expect(screen.queryByTestId("control-copy-sim")).toBeNull();
    view.rerender(renderSim(false));
    const copy = screen.getByTestId("control-copy-sim");
    expect(copy).toHaveTextContent("复制测算摘要");
    fireEvent.click(copy);
    await waitFor(() => expect(copy).toHaveTextContent("已复制"));
    expect(write).toHaveBeenCalledWith("【照明节电测算】目标：东路（262 杆） / 调光设置：主道 100%、辅道 50% / 预计每晚省电 142.5 度，每月省电 4275 度（约省电费 3334.5 元）");
    fireEvent.click(screen.getByLabelText("勾选控制主道灯"));
    expect(copy).toHaveTextContent("复制测算摘要");
    fireEvent.click(copy);
    await waitFor(() => expect(write).toHaveBeenLastCalledWith(expect.stringContaining("主道 保持不变、辅道 50%")));
    fireEvent.change(screen.getByLabelText("调光结束时间"), { target: { value: "20:00" } });
    expect(screen.queryByTestId("control-copy-sim")).toBeNull();
  });

  it("keeps the custom window in simulation only and collapses uncomplicated relay feedback", () => {
    const data = normalizeControlSim(createFixtureRpcResponder()("smartlight.canvas.control_sim", { target: "景观大道" }));
    data.relays = data.relays.filter(r => !r.protected_24h);
    const simulate = vi.fn();
    const control = vi.fn();
    const view = render(<ToastProvider><ControlSimulatorView data={data} loading={false} focus={null} focusSeq={0}
      loadPlans={vi.fn()} onSimulate={simulate} onControlAct={control} onSendPrompt={vi.fn()} /></ToastProvider>);
    try {
      expect(screen.getByText("50%（降亮节能）")).toBeVisible();
      expect(screen.getByText("夜间临时调光与节电试算")).toBeVisible();
      expect(screen.getByRole("button", { name: /AI 定制调光方案/ })).toBeVisible();
      expect(screen.getByRole("button", { name: /临时调光与节电测算/ })).toBeVisible();
      const toggle = screen.getByTestId("control-relays-expand");
      expect(toggle).toHaveTextContent("合闸 1 / 分闸 0");
      expect(screen.queryByTestId("relay-position")).toBeNull();
      fireEvent.click(toggle);
      expect(screen.getByTestId("relay-position")).toHaveTextContent("当前合闸");
      fireEvent.change(screen.getByLabelText("调光开始时间"), { target: { value: "00:00" } });
      fireEvent.change(screen.getByLabelText("调光结束时间"), { target: { value: "04:30" } });
      expect(simulate).toHaveBeenLastCalledWith(expect.objectContaining({ dim_start: "00:00", dim_end: "04:30" }), true);
      expect(screen.getByText(/每晚 4.5 小时/)).toBeVisible();
      fireEvent.change(screen.getByLabelText("调光结束时间"), { target: { value: "23:00" } });
      expect(screen.getByTestId("control-savings-readout")).toHaveTextContent("时段无效");
      expect(simulate).toHaveBeenCalledTimes(2);
      expect(control).not.toHaveBeenCalled();
    } finally { view.unmount(); }
  });

  it("shows expired plans after New Year and returns to the timeline after single or confirmed batch renewal", async () => {
    const expired = Array.from({ length: 26 }, (_, i) => ({
      plan_id: String(i), name: "节能方案" + i, roads: ["覆盖路段" + i], end_date: "2026-12-31", days_expired: 1, recent: true,
    }));
    const initial = { sunset: "18:00", sunrise: "06:00", plans: [], gaps: [], expired: 26, expired_plans: expired,
      plan_checks: { active: 0, expired_renewable: 26, recent_expired: 26, renew_target: "2027-12-31" } };
    const renewed = expired.map(p => ({ ...p, renewed: true, end_date: "2027-12-31" }));
    const act = vi.fn().mockResolvedValueOnce({ ...initial, plans: renewed.slice(-1), expired_plans: expired.slice(0, -1),
      expired: 25, plan_checks: { ...initial.plan_checks, expired_renewable: 25, recent_expired: 25 } })
      .mockResolvedValue({ ...initial, expired: 0, plans: renewed, expired_plans: [], plan_checks: { renewed: 26 } });
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
    const view = render(<ToastProvider><CityPlansTimelinePanel load={vi.fn().mockResolvedValue(initial)} act={act}
      onImport={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    try {
      expect(await screen.findByText("全城原有 26 套方案均已到期，当前无在运行方案")).toBeVisible();
      expect(screen.getByText("已过期可续期 (26)")).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByText("批量续期全部已过期方案")).toBeVisible();
      fireEvent.click(screen.getByText("批量续期全部已过期方案"));
      expect(confirm).toHaveBeenCalledWith(expect.stringContaining("26 套已过期方案续期至 2027-12-31"));
      expect(act).not.toHaveBeenCalled();
      confirm.mockReturnValueOnce(false);
      fireEvent.click(screen.getByText("现行控灯方案 (0)"));
      expect(screen.getByText("现行控灯方案 (0)")).toHaveAttribute("aria-pressed", "true");
      fireEvent.click(screen.getByText("查看已过期方案"));
      expect(screen.queryByText("未来 7 天无到期方案")).toBeNull();
      expect(screen.getByText("已过期可续期 (26)")).toHaveAttribute("aria-pressed", "true");
      expect(screen.getAllByText("已过期 1 天")).toHaveLength(26);
      fireEvent.change(screen.getByLabelText("筛选节能方案或道路"), { target: { value: "覆盖路段25" } });
      fireEvent.click(screen.getByText("一键续期"));
      expect(act).toHaveBeenCalledWith({ action: "renew", plan_id: "25" });
      expect(await screen.findByText("现行控灯方案 (1)")).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByText("节能方案25")).toBeVisible();
      expect(screen.queryByText(/当前无在运行方案/)).toBeNull();
      fireEvent.click(screen.getByText("已过期可续期 (25)"));
      const batch = screen.getByText("一键续期已过期方案至 2027-12-31");
      fireEvent.click(batch);
      expect(act).toHaveBeenCalledTimes(1);
      fireEvent.click(batch);
      expect(act).toHaveBeenLastCalledWith({ action: "renew", scope: "all_expired" });
      expect(await screen.findByText("现行控灯方案 (26)")).toHaveAttribute("aria-pressed", "true");
      expect(screen.queryByText(/已过期可续期/)).toBeNull();
    } finally { confirm.mockRestore(); view.unmount(); }
  });

  it("renews locally, resolves a conflicting command and limits road configuration to online controls", async () => {
    const plan = { plan_id: "test", name: "景观节能", end_date: "2026-12-31", conflicts: true,
      resolution_preview: "23:58 保留调光 50%", expiring: true };
    const initial = { sunset: "18:00", sunrise: "06:00", plans: [plan], plan_checks: { expiring: 1, eligible: 1 },
      gaps: [{ road: "江北路", online: 2, controllers: 3, eligible: true }, { road: "离线路", online: 0 }] };
    const renewed = { ...plan, expiring: false, renewed: true, end_date: "2027-12-31" };
    const act = vi.fn().mockResolvedValueOnce({ ...initial, plans: [renewed] }).mockResolvedValueOnce({ ...initial,
      plans: [{ ...renewed, conflicts: false, resolution: plan.resolution_preview, monthly_kwh: 99, monthly_cny: 77 }] })
      .mockResolvedValue(initial);
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    const view = render(<ToastProvider><CityPlansTimelinePanel load={vi.fn().mockResolvedValue(initial)} act={act}
      onImport={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    try {
      fireEvent.click(await screen.findByText(/一键批量续期/));
      expect(act).toHaveBeenCalledWith({ action: "renew", scope: "all_expiring" });
      expect(await screen.findByText(/2027-12-31 到期（工作台已续期）/)).toBeVisible();
      fireEvent.click(screen.getByText("一键解决时间冲突"));
      expect(act).toHaveBeenCalledWith({ action: "resolve_conflict", plan_id: "test" });
      expect(await screen.findByText(/月省 99 kWh/)).toBeVisible();
      fireEvent.click(screen.getByText(/未配方案路段/));
      expect(screen.getByText(/近 48 小时没有单灯控制器在线回复/)).toBeVisible();
      expect(screen.getByText(/只估算近 48 小时内控制器有在线回复的灯具/)).toBeVisible();
      fireEvent.click(screen.getByText("自定义时段配置"));
      fireEvent.change(screen.getByLabelText("动作亮度1"), { target: { value: "65" } });
      fireEvent.click(screen.getByText("保存到工作台"));
      await waitFor(() => expect(act).toHaveBeenLastCalledWith({ action: "configure_road_plan", road: "江北路",
        template_key: "custom", sync_dimming_rating: true, steps: [{ time: "22:00", brightness: 65 }, { time: "00:00", brightness: 50 }] }));
    } finally { confirm.mockRestore(); view.unmount(); }
  });

  it("loads the city timeline on demand, filters by coverage and imports only a simulation", async () => {
    const { socket, close } = workspace();
    try {
      await screen.findByTestId("briefing-kpi-rtu");
      fireEvent.click(screen.getByTestId("smartlight-tab-control"));
      const toggle = await screen.findByRole("button", { name: /全城现行控灯方案/ });
      expect(socket.sent.some((f) => f.action === "smartlight.canvas.plans_overview")).toBe(false);
      fireEvent.click(toggle);
      await screen.findByText("双臂优化");
      expect(screen.getByTestId("smartlight-view-control")).toHaveClass("pb-20");
      expect(screen.getByText("75%")).toBeVisible();
      expect(screen.getByText(/到期（今天）/)).toBeVisible();
      expect(screen.getByText("亮度一致 60 盏")).toBeVisible();
      expect(screen.getByText("暂无可比巡测 5 盏")).toBeVisible();
      expect(screen.getByText(/同一路段有多套方案/)).toBeVisible();
      const search = screen.getByLabelText("筛选节能方案或道路");
      fireEvent.change(search, { target: { value: "其他" } });
      expect(screen.queryByText("双臂优化")).toBeNull();
      fireEvent.change(search, { target: { value: "景观" } });
      fireEvent.click(screen.getByText(/分时动作与适用范围/));
      expect(screen.getByText(/北侧/)).toBeVisible();
      expect(screen.getByText(/辅道灯.*关灯/, { selector: "li" })).toBeVisible();
      fireEvent.click(screen.getByRole("button", { name: /未配方案路段/ }));
      expect(screen.getByText(/方案已选该路/)).toBeVisible();
      expect(screen.getByText("让小羲定制节能草案")).toBeVisible();
      const sims = () => socket.sent.filter((f) => f.action === "smartlight.canvas.control_sim");
      const before = sims().length;
      fireEvent.click(screen.getByText("导入调光试算"));
      await waitFor(() => expect(sims()).toHaveLength(before + 1));
      expect(sims().at(-1)?.payload).toMatchObject({ target_type: "street", target: "潇贺大道西段",
        main_enabled: true, aux_enabled: true, main_dimming: 100, aux_dimming: 50 });
      expect(screen.getByLabelText("控制目标范围")).toHaveValue("street:潇贺大道西段");
      expect(socket.sent.some((f) => f.action === "smartlight.canvas.control_act")).toBe(false);
      expect(socket.sent.filter((f) => f.action === "smartlight.canvas.plans_overview")).toHaveLength(1);
      fireEvent.change(screen.getByLabelText("辅道灯调光百分比"), { target: { value: "30" } });
      fireEvent.click(screen.getByTestId("smartlight-tab-briefing"));
      fireEvent.click(screen.getByTestId("smartlight-tab-control"));
      expect(screen.getByLabelText("控制目标范围")).toHaveValue("street:潇贺大道西段");
      expect(screen.getByLabelText("辅道灯调光百分比")).toHaveValue("30");
      await waitFor(() => expect(sims().at(-1)?.payload).toMatchObject({ aux_dimming: 30 }));
    } finally { close(); }
  });

  it("exports only the searched and filtered matrix rows in display order", async () => {
    const { socket, close } = workspace();
    try {
      const base = socket.autoRespond!;
      socket.autoRespond = (action, payload) => action === "smartlight.canvas.cabinet_matrix" ? {
        cabinets: ["offline", "offline", "offline", "alarm"].map((status, i) => ({
          cabinet_code: "C" + i, rtu_code: "R" + i, name: "箱," + i, status, total_current_a: i,
          registered_road: i === 2 ? "北路" : "南路", downstream_poles: 8, downstream_faults: 1, cop_date: "2027-01-03 10:00",
        })),
      } : base(action, payload);
      fireEvent.click(await screen.findByTestId("briefing-kpi-rtu"));
      const modal = within(await screen.findByRole("dialog", { name: "全城配电箱运行总表" }));
      const filters = within(await modal.findByTestId("matrix-health-filters"));
      fireEvent.click(filters.getByRole("button", { name: "通信离线 (3)" }));
      expect(modal.getAllByRole("article")).toHaveLength(3);
      fireEvent.change(modal.getByLabelText("筛选配电箱"), { target: { value: "南路" } });
      fireEvent.change(modal.getByLabelText("配电箱排序"), { target: { value: "current" } });
      expect(modal.getAllByRole("article")).toHaveLength(2);
      const button = modal.getByTestId("matrix-export-csv");
      expect(await downloadCsv(button, "全城配电箱运行总表.csv")).toEqual([
        "箱号,终端编号,名称,所属路段,状态,总电流(A),下挂灯杆,异常灯杆,最新采集时间",
        'C1,R1,"箱,1",南路,通信离线,1,8,1,2027-01-03 10:00',
        'C0,R0,"箱,0",南路,通信离线,0,8,1,2027-01-03 10:00',
      ]);
      fireEvent.change(modal.getByLabelText("筛选配电箱"), { target: { value: "西路" } });
      expect(button).toBeDisabled();
    } finally { close(); }
  });

  it("matches matrix filters and cabinet badges to the five map icons and distinguishes unmounted boxes", async () => {
    const { socket, close } = workspace();
    const groups = [
      ["alarm", "箱体告警", "bg-destructive/10"],
      ["offline", "离线", "bg-slate-700"],
      ["downstream_warn", "箱体正常，灯杆有异常", "bg-orange-500/15"],
      ["healthy", "箱与下游无告警", "bg-emerald-500/15"],
      ["unmounted", "箱无告警（未挂杆）", "bg-blue-500/10"],
      ["disabled", "停用", "bg-slate-100"],
    ] as const;
    try {
      const base = socket.autoRespond!;
      socket.autoRespond = (action, payload) => action === "smartlight.canvas.cabinet_matrix" ? {
        cabinets: groups.map(([group], i) => ({ cabinet_code: "C" + i, name: "测试箱", rtu_code: "R" + i,
          status: group === "unmounted" ? "healthy" : group, downstream_poles: group === "unmounted" ? 0 : 2 })),
      } : base(action, payload);
      fireEvent.click(await screen.findByTestId("briefing-kpi-rtu"));
      const modal = within(await screen.findByRole("dialog", { name: "全城配电箱运行总表" }));
      await modal.findByText("C0 测试箱");
      groups.forEach(([group, label, tone], i) => {
        const expected = document.createElement("span");
        expected.innerHTML = cabinetIconSvg(resolveCabinetVisualKind(group), 16);
        const filterName = ["箱体告警", "通信离线", "灯杆异常", "运行正常", "箱无告警（未挂杆）", "已停用"][i];
        const filter = modal.getByRole("button", { name: filterName + " (1)" });
        const card = modal.getByText("C" + i + " 测试箱").closest("article")!;
        expect(filter.querySelector("svg")).toEqual(expected.firstElementChild);
        expect(card.querySelector("svg")).toEqual(expected.firstElementChild);
        expect(within(card).getByText(text => text.startsWith(label))).toHaveClass(tone);
      });
    } finally { close(); }
  });

  it("filters and sorts cached cabinets locally and opens history from either matrix entry", async () => {
    const { socket, close } = workspace();
    try {
      fireEvent.click(await screen.findByTestId("briefing-kpi-rtu"));
      const modal = within(await screen.findByRole("dialog", { name: "全城配电箱运行总表" }));
      await modal.findByText("0084 桃源路箱");
      expect(modal.getAllByRole("article")[0]).toHaveTextContent("0084");
      expect(modal.getAllByRole("article")[0]).toHaveTextContent("进线 0 A / 出线 35.56 A");
      expect(modal.getAllByRole("article")[0]).toHaveTextContent("进线为零，支路出线有电流");
      fireEvent.change(modal.getByLabelText("配电箱排序"), { target: { value: "current" } });
      expect(modal.getAllByRole("article")[0]).toHaveTextContent("0031");
      fireEvent.click(modal.getByRole("button", { name: "箱无告警（未挂杆） (1)" }));
      expect(modal.getByText("箱无告警（未挂杆）")).toHaveClass("bg-blue-500/10");
      expect(modal.getByRole("article").parentElement).toHaveClass("pb-4");
      expect(modal.getAllByRole("article")).toHaveLength(1);
      expect(modal.getByText("运行正常 (0)")).toBeVisible();
      fireEvent.change(modal.getByLabelText("筛选配电箱"), { target: { value: "宝泉巷" } });
      fireEvent.click(modal.getByRole("button", { name: "箱体告警 (1)" }));
      expect(modal.getAllByRole("article")).toHaveLength(1);
      expect(modal.getByText("全部 (2)")).toBeVisible();
      expect(socket.sent.filter((f) => f.action === "smartlight.canvas.cabinet_matrix")).toHaveLength(1);
      fireEvent.click(modal.getByText("历史曲线"));
      await screen.findByText("配电箱历史用电与电流");
      expect(socket.sent.find((f) => f.action === "smartlight.canvas.trends")?.payload).toEqual({ cabinet_code: "07740084" });
      fireEvent.keyDown(document, { key: "Escape" });
      fireEvent.click(screen.getByTestId("smartlight-tab-topology"));
      fireEvent.click(await screen.findByRole("button", { name: "配电箱状态总表" }));
      await screen.findByText("0084 桃源路箱");
      fireEvent.click(screen.getAllByText("去控灯")[0]);
      await waitFor(() => expect(socket.sent.find((f) => f.action === "smartlight.canvas.control_sim")?.payload)
        .toMatchObject({ target_type: "cabinet", target: "07740084" }));
      expect(socket.sent.some((f) => f.action === "smartlight.canvas.control_act")).toBe(false);
    } finally { close(); }
  });

  it("shows current-road vs full-circuit pole counts on cross-street wiring diagrams and switches scope on other-road circuits", () => {
    const baoquanCodes = ["宝泉巷001", "宝泉巷002", "宝泉巷003", "宝泉巷004", "宝泉巷005"];
    const wanbaoC1 = Array.from({ length: 23 }, (_, i) => `万宝街${String(i + 1).padStart(3, "0")}`);
    const wanbaoC3 = ["万宝街三G006", "万宝街三G007"];
    const queries: Record<string, unknown>[] = [];
    const crossData: CanvasTopologyResponse = {
      scope_mode: "road",
      streets: [{ street_id: "st-bq", street_name: "宝泉巷", pole_count: 5, lamp_count: 5, open_rate_pct: 100 }],
      selected: { road: "宝泉巷", cabinet_code: "", search: "", scope_mode: "road" },
      cabinets: [
        {
          cabinet_id: "cab-0079",
          cabinet_code: "0079",
          rtu_id: "rtu-0079",
          rtu_code: "07740079",
          name: "万宝街",
          road: "万宝街",
          registered_road: "万宝街",
          is_cross_street: true,
          lng: 111.54815,
          lat: 24.41746,
          status: "online",
          u_a: 226.5,
          u_b: 0,
          u_c: 0,
          alarm_count: 0,
          cop_date: "2026-12-30 09:45:01",
          total_poles: 30,
          total_fault_poles: 2,
          road_poles: 5,
          road_fault_poles: 0,
          street_breakdown: [
            { road: "万宝街", poles: 25, fault_poles: 2, unlit: 0, lit_alarm: 2, lit: 23, unmonitored: 0 },
            { road: "宝泉巷", poles: 5, fault_poles: 0, unlit: 0, lit_alarm: 0, lit: 5, unmonitored: 0 },
          ],
          wiring: {
            status: "单相供电",
            phases: [
              { name: "A", voltage_v: 226.5, current_a: 0, power_factor: 0 },
              { name: "B", voltage_v: 0, current_a: 0, power_factor: 0 },
              { name: "C", voltage_v: 0, current_a: 0, power_factor: 0 },
            ],
            relays: [
              {
                relay_no: "1",
                name: "1",
                state: "分闸",
                enabled: true,
                protected_24h: false,
                alarm: false,
                current_a: 0,
                leak_ma: 0,
                circuits: [
                  {
                    circuit_no: "1",
                    name: "1",
                    phase: "A",
                    relay_no: "1",
                    current_a: 0,
                    rated_a: 13.59,
                    lamp_count: 28,
                    pole_lamps: Object.fromEntries([...baoquanCodes, ...wanbaoC1].map((p) => [p, 1])),
                    alarm: false,
                    pole_count: 28,
                    pole_codes: [...baoquanCodes, ...wanbaoC1],
                  },
                  {
                    circuit_no: "2",
                    name: "2",
                    phase: "A",
                    relay_no: "1",
                    current_a: 0,
                    peak_a: 1.83,
                    rated_a: 1.6,
                    lamp_count: 0,
                    alarm: false,
                    pole_count: 0,
                    pole_codes: [],
                  },
                  {
                    circuit_no: "3",
                    name: "3",
                    phase: "A",
                    relay_no: "1",
                    current_a: 0,
                    rated_a: 0,
                    lamp_count: 2,
                    pole_lamps: { 万宝街三G006: 1, 万宝街三G007: 1 },
                    alarm: false,
                    pole_count: 2,
                    pole_codes: wanbaoC3,
                  },
                ],
              },
            ],
          },
        },
      ],
      poles: baoquanCodes.map((code, idx) => ({
        pole_id: `bq-${idx}`,
        pole_code: code,
        road: "宝泉巷",
        cabinet_code: "07740079",
        lng: 111.548 + idx * 0.0002,
        lat: 24.4174,
        status: "lit",
        is_lit: true,
        historical_reading: true,
        voltage: 225,
        current_a: 0.27,
        power_w: 61,
        arms: [{ effect: "主道灯", rated_w: 60, active_w: 61, switch_on: true, dimming: 100 }],
      })),
      causal_chain: {
        verdict_level: "healthy",
        verdict_title: "0079 万宝街，下游 5 杆有正常亮灯记录",
        verdict_detail: "白天显示末次巡测记录。",
        nodes: [
          { layer: "6. 供电回路", title: "共 3 条回路", subtitle: "本路 1 条挂灯（全箱 2 条）", status: "ok" },
          { layer: "7. 照明灯杆", title: "下游灯杆 5 杆", subtitle: "正常亮灯记录 5 杆 / 异常 0 杆", status: "ok" },
        ],
      },
    };

    const view = render(
      <TopologySpatialView
        data={crossData}
        loading={false}
        focus={null}
        focusSeq={0}
        onQuery={(params) => queries.push(params as Record<string, unknown>)}
        onNavigateTab={() => {}}
        onSendPrompt={() => {}}
      />,
    );
    try {
      const wiringSection = within(screen.getByRole("region", { name: "配电箱模拟接线图" }));
      expect(wiringSection.getByTestId("wiring-cross-street-note")).toHaveTextContent("本箱回路在本路挂接 5 杆");
      expect(wiringSection.getByTestId("wiring-cross-street-note")).toHaveTextContent("全箱物理回路共 30 杆，另含万宝街 25 杆");
      expect(wiringSection.getByText("本路 5 杆")).toBeInTheDocument();
      expect(wiringSection.getByText("（全回路 28 杆）")).toBeInTheDocument();
      expect(wiringSection.getByText("本路 5 盏 / 全回路 28 盏")).toBeInTheDocument();
      expect(wiringSection.getByText("本路 0 杆（其他路段 2 杆）")).toBeInTheDocument();
      expect(wiringSection.getByText("其他路段 2 盏")).toBeInTheDocument();
      expect(wiringSection.getByTestId("wiring-switch-full-cabinet")).toHaveTextContent("切换全箱 30 杆视角 →");
      expect(wiringSection.getByText("灯杆在其他路段，点击查看全箱 →")).toBeVisible();

      // Clicking other-road circuit 3 switches directly to full-cabinet scope instead of filtering road list to 0 poles
      fireEvent.click(wiringSection.getByRole("button", { name: /A 相 回路 3/ }));
      expect(queries.at(-1)).toEqual({
        road: "宝泉巷",
        cabinet_code: "07740079",
        scope_mode: "cabinet",
      });
    } finally {
      view.unmount();
    }
  });

  it("uses a city-neutral export filename only when the server omits it", () => {
    expect(normalizeExportXlsx({}).filename).toBe("智慧照明现场导出单.xlsx");
    expect(normalizeExportXlsx({ filename: "本地报表.xlsx" }).filename).toBe("本地报表.xlsx");
  });

  it.each([7, 14])("exports the displayed %i days of trends with blanks distinct from zero", async (span) => {
    const days = Array.from({ length: 14 }, (_, i) => ({
      day: "2027-01-" + String(i + 1).padStart(2, "0"), open_pct: 97.5, online_pct: 98,
      kwh: i === 13 ? null : i, missing: 0, invalid: i === 13 ? 1 : 0,
    }));
    render(<TrendChartsPanel data={normalizeTrends({ days })} />);
    if (span === 14) fireEvent.click(screen.getByRole("button", { name: "14日" }));
    const rows = await downloadCsv(screen.getByRole("button", { name: "导出趋势 CSV" }), `全城运行趋势-近${span}日.csv`);
    expect(rows).toHaveLength(span + 1);
    expect(rows[0]).toBe("日期,亮灯率(%),在线率(%),已抄电量(kWh),未抄表箱数,读数异常待查箱数");
    expect(rows[1]).toBe(span === 7 ? "2027-01-08,97.5,98,7,0,0" : "2027-01-01,97.5,98,0,0,0");
    expect(rows.at(-1)).toBe("2027-01-14,97.5,98,,0,1");
  });

  it("shows the month at the start of the trend and across New Year", () => {
    const dates = ["2026-12-30", "2026-12-31", "2027-01-01", "2027-01-02"];
    render(<TrendChartsPanel data={normalizeTrends({ days: dates.map(day => ({ day, kwh: 1 })) })} />);
    for (const label of ["12-30", "31", "01-01", "02"]) expect(screen.getByText(label)).toBeVisible();
    expect(screen.getByText("01-01")).toHaveAttribute("title", dates[2]);
  });

  it.each([
    ["timeline", "现行控灯方案清单.csv", "方案名称,覆盖道路,灯杆数,灯具数,灯具用途,到期日期,月省电量(kWh),月省电费(元),亮度一致(盏),亮度不一致(盏)",
      "常规,东路、北路,9,18,主道灯、辅道灯,2027-12-31,100,78,15,3"],
    ["expired", "已过期节能方案清单.csv", "方案名称,覆盖道路,到期日期,已过期天数",
      "旧方案,东路、南路,2026-12-31,2"],
    ["gaps", "未配方案路段清单.csv", "道路名称,灯杆数,总灯数,主道灯,辅道灯,额定功率(kW),近48小时在线回复率,支持单灯调光,月可省电量(kWh),月可省电费(元)",
      "东路,10,16,10,6,1.8,75%,是,50,39"],
  ] as const)("exports only matching %s rows from the current plans view", async (initialView, filename, header, row) => {
    const load = vi.fn().mockResolvedValue({
      sunset: "18:00", sunrise: "06:00",
      plans: [{ name: "常规", plan_id: "a", roads: ["东路", "北路"], poles: 9, lamps: 18, effects: ["主道灯", "辅道灯"],
        end_date: "2027-12-31", monthly_kwh: 100, monthly_cny: 78, verification: { same: 15, different: 3 } },
        { name: "其他", plan_id: "b", roads: ["西路"] }],
      expired_plans: [{ name: "旧方案", plan_id: "c", roads: ["东路", "南路"], end_date: "2026-12-31", days_expired: 2 },
        { name: "其他", plan_id: "d", roads: ["西路"] }],
      gaps: [{ road: "东路", poles: 10, lamps: 16, main_lamps: 10, aux_lamps: 6, kw: 1.8,
        controllers: 8, online: 6, eligible: true, monthly_kwh: 50, monthly_cny: 39 },
        { road: "东路支线", eligible: false }, { road: "西路", eligible: true, online: 1 }],
    });
    render(<ToastProvider><CityPlansTimelinePanel load={load} initialView={initialView}
      onImport={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    const search = await screen.findByLabelText("筛选节能方案或道路");
    fireEvent.change(search, { target: { value: "东路" } });
    if (initialView === "gaps") fireEvent.click(screen.getByText("可配单灯调光（控制器在线） (1)"));
    const button = screen.getByTestId("plans-export-csv");
    expect(await downloadCsv(button, filename)).toEqual([header, row]);
    fireEvent.change(search, { target: { value: "无匹配" } });
    expect(button).toBeDisabled();
  });

  it("exports saved orders matching both status and search with safe CSV text", async () => {
    const board = normalizeWorkBoard({ notes: [], orders: [
      { order_id: "R1", title: "检查供电", status: "pending", road: "东路" },
      { order_id: "R2", title: "更换灯具", status: "in_progress", road: "西路" },
      { order_id: "R3", title: "检查,供电", status: "in_progress", road: "东路", cabinet_code: "0012",
        pole_code: "东路003", severity: "critical", crew: "甲班", diagnosis: "支路断电", suggested_parts: "接触器",
        note: "=1+1", created_at: "2027-01-01 23:00", updated_at: "2027-01-02 01:00" },
    ] });
    render(<WorkOrderDrawer board={board} busy={false} query="" onClose={vi.fn()} onLocate={vi.fn()} changeOrder={vi.fn()} />);
    fireEvent.click(screen.getByText("抢修中 (2)"));
    const search = screen.getByLabelText("筛选抢修工单");
    fireEvent.change(search, { target: { value: "东路" } });
    const button = screen.getByTestId("work-orders-export-csv");
    expect(await downloadCsv(button, "抢修工单清单.csv")).toEqual([
      "工单号,状态,优先级,标题,道路,配电箱,灯杆,班组,诊断说明,建议备件,现场备注,创建时间,更新时间",
      `R3,抢修中,紧急,"检查,供电",东路,0012,东路003,甲班,支路断电,接触器,'=1+1,2027-01-01 23:00,2027-01-02 01:00`,
    ]);
    fireEvent.change(search, { target: { value: "无匹配" } });
    expect(button).toBeDisabled();
  });

  it("groups finished repairs and copies dispatch details without changing the order", async () => {
    const board = normalizeWorkBoard({ notes: [], orders: [
      { order_id: "R1", title: "检查供电", status: "pending", road: "东路", cabinet_code: "0012",
        severity: "critical", crew: "待指派", diagnosis: "支路断电", suggested_parts: "接触器" },
      { order_id: "R2", title: "更换灯具", status: "in_progress", crew: "乙班", pole_code: "西路003", severity: "high" },
      { order_id: "R3", title: "现场复亮", status: "verified" },
      { order_id: "R4", title: "完成复查", status: "closed" },
    ] });
    const change = vi.fn();
    const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
    render(<WorkOrderDrawer board={board} busy={false} query="" onClose={vi.fn()} onLocate={vi.fn()} changeOrder={change} />);
    const filters = within(screen.getByTestId("work-order-status-filter"));
    expect(filters.getByText("全部 (4)")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getAllByTestId("work-order-copy")).toHaveLength(4);
    fireEvent.click(filters.getByText("已办结 (2)"));
    expect(screen.getAllByRole("article")).toHaveLength(2);
    expect(screen.getByText("已复亮验收")).toBeVisible();
    expect(screen.getByText("已关闭")).toBeVisible();
    fireEvent.click(filters.getByText("抢修中 (1)"));
    fireEvent.click(screen.getByTestId("work-order-copy"));
    expect(write).toHaveBeenCalledWith(expect.stringContaining("灯杆 西路003"));
    expect(await screen.findByText("已复制")).toBeVisible();
    fireEvent.click(filters.getByText("待指派 (1)"));
    fireEvent.change(screen.getByLabelText("班组"), { target: { value: "甲班" } });
    const copy = screen.getByTestId("work-order-copy");
    expect(copy).toHaveTextContent("复制派单信息");
    fireEvent.click(copy);
    expect(await screen.findByText("已复制")).toBeVisible();
    expect(write).toHaveBeenLastCalledWith([
      "【路灯抢修】检查供电", "工单号：R1", "地点：东路 / 配电箱 0012", "级别：紧急", "班组：甲班",
      "诊断：支路断电", "建议备件：接触器",
    ].join("\n"));
    expect(change).not.toHaveBeenCalled();
  });

  it("clears both work order filters only when there are orders to restore", () => {
    const orders = [
      { order_id: "R1", title: "核查线路", status: "pending", crew: "待指派" },
      { order_id: "R2", title: "灯具复亮", status: "closed", crew: "甲班" },
    ];
    const drawer = (list: typeof orders) => <WorkOrderDrawer board={normalizeWorkBoard({ orders: list, notes: [] })}
      busy={false} query="甲班" status="pending" onClose={vi.fn()} onLocate={vi.fn()} changeOrder={vi.fn()} />;
    const view = render(drawer([]));
    expect(screen.queryByText("清空筛选")).toBeNull();
    view.rerender(drawer(orders));
    expect(screen.getByText("没有匹配工单")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "清空筛选" }));
    expect(screen.getByLabelText("筛选抢修工单")).toHaveValue("");
    expect(screen.getByText("全部 (2)")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getAllByRole("article")).toHaveLength(2);
    expect(screen.queryByText("清空筛选")).toBeNull();
  });

  it("pages ledger groups independently while applying the full group and resets on card changes", () => {
    const change = vi.fn().mockResolvedValue(true);
    const { clusters } = normalizeAlarms({ clusters: Array.from({ length: 72 }, (_, i) => ({
      event_id: "PLAN-" + i, kind: "plan_false", ledger_sub: i < 51 ? "2A" : "2B", orphan_sub: "7A",
    })) });
    const props = { rows: clusters, disabled: false, change, locate: vi.fn() };
    const totals = { total_count: clusters.length, done_count: 0 };
    const view = render(<NoiseCardDetails {...props} data={{ ...totals, kind: "ledger", sub_2a_count: 51,
      sub_2b_count: 21, sub_2c_count: 0, wiring_count: 0, done_2a: 0, done_2b: 0, done_2c: 0 }} />);
    const first = within(screen.getByTestId("noise-sub-2A"));
    const second = within(screen.getByTestId("noise-sub-2B"));
    expect(first.getByText("单灯瓦数登记偏小")).toBeVisible();
    expect(second.getByText("未接灯的备用空回路")).toBeVisible();
    expect(view.container).not.toHaveTextContent(/2[ABC]/);
    expect(first.getAllByRole("article")).toHaveLength(20);
    fireEvent.click(first.getByText("本组全部按建议更新（仅工作台）（51 条）"));
    expect(change).toHaveBeenCalledWith(false, { event_ids: clusters.slice(0, 51).map(r => r.event_id) });
    fireEvent.click(first.getByText("展开本组更多（剩余 31 条）"));
    expect(first.getAllByRole("article")).toHaveLength(50);
    expect(second.getAllByRole("article")).toHaveLength(20);
    fireEvent.click(first.getByText("展开本组更多（剩余 1 条）"));
    expect(first.getAllByRole("article")).toHaveLength(51);
    expect(first.queryByText(/展开本组更多/)).toBeNull();
    fireEvent.click(screen.getByLabelText("只看待处理"));
    view.rerender(<NoiseCardDetails {...props} data={{ ...totals, kind: "orphan_ledger",
      sub_7a_count: 72, sub_7b_count: 0, done_7a: 0, done_7b: 0 }} />);
    expect(screen.getByText("疑似已拆除待注销")).toBeVisible();
    expect(view.container).not.toHaveTextContent(/7[AB]/);
    expect(screen.getByLabelText("只看待处理")).not.toBeChecked();
    expect(screen.getAllByRole("article")).toHaveLength(20);
    fireEvent.click(screen.getByText("本组一键标记（72 条）"));
    expect(change).toHaveBeenLastCalledWith(false, { event_ids: clusters.map(r => r.event_id) });
  });

  it("synchronizes the selected buffer on refresh without discarding an unchanged trial", () => {
    const rows = normalizeAlarms({ clusters: [{ kind: "plan_false", diff_min: 12 }] }).clusters;
    const panel = (selected: 15 | 25) => <NoiseCardDetails disabled={false} change={vi.fn()} locate={vi.fn()}
      rows={rows} data={{ kind: "switch_window", total_count: 1, done_count: 0, selected_buffer_min: selected,
        boxes: [], presets: [10, 15, 25] }} />;
    const view = render(panel(25));
    fireEvent.click(screen.getByText("±10 分钟"));
    view.rerender(panel(25));
    expect(screen.getByText("±10 分钟")).toHaveAttribute("aria-pressed", "true");
    view.rerender(panel(15));
    expect(screen.getByText("±15 分钟")).toHaveAttribute("aria-pressed", "true");
  });

  it("renders noise cards 2 to 7 and sends scoped operations with precise status", async () => {
    const calibrate = vi.fn().mockResolvedValue(undefined);
    const base = { rtu_code: "81", road: "南路", title: "南路灯具", kind: "plan_false", has_pole: true,
      device_code: "南路09", evidence: "额定与实测比对", event_id: "PLAN-a" };
    function panel(key: string, detail: object, samples: object[], done = 0) {
      const groups = fixtureNoiseGroups(false, key, samples.length);
      const rules = groups.find(g => g.group_key === key)!.rule_keys;
      const data = normalizeAlarms({
        funnel: { plan_total: samples.length, plan_calibrated: done },
        plan_rules: rules.map(rule_key => ({ rule_key, calibrated: !!done })),
        noise_groups: groups.map(g => g.group_key !== key ? g : { ...g, applied_count: done,
          pending_count: samples.length - done, applied: done === samples.length,
          card_analysis: { kind: key, total_count: samples.length, done_count: done, ...detail } }),
        clusters: samples.map((row, i) => ({ ...base, rule_key: rules[0], resolved: i < done, ...row })),
      });
      return <ToastProvider><AlarmsFunnelView data={data} loading={false} filter="plan_false" onFilterChange={vi.fn()}
        onDispose={vi.fn()} onCalibrate={calibrate} onExportRepairXlsx={vi.fn()} onPatrol={vi.fn()}
        onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>;
    }
    const open = (key: string) => fireEvent.click(screen.getByTestId("noise-group-" + key));
    const click = async (name: RegExp, rule_key: string, rule_config?: object, action = "calibrate") => {
      await act(async () => { fireEvent.click(screen.getByRole("button", { name })); });
      expect(calibrate).toHaveBeenLastCalledWith({ rule_key, action, ...(rule_config && { rule_config }) });
    };
    const ledger = (n: number) => panel("ledger", { sub_2c_count: 2, wiring_count: 1 }, [
      { ledger_sub: "2C", ledger_kind: "wiring", action_label: "标记已核查", recommendation: "不关闭电流保护" },
      { event_id: "PLAN-b", ledger_sub: "2C", ledger_kind: "tune", action_label: "确认调整额定电流" },
    ], n);
    const view = render(ledger(0));
    try {
      open("ledger");
      expect(screen.queryByTestId("noise-sub-2A")).toBeNull();
      expect(screen.getByText("回路额定值偏小或接线待核")).toBeVisible();
      expect(screen.getByText(/不关闭电流保护/)).toBeVisible();
      await click(/本组全部按建议更新/, "ledger", { event_ids: ["PLAN-a", "PLAN-b"] });
      await click(/标记已核查/, "ledger", { event_ids: ["PLAN-a"] });
      view.rerender(ledger(1));
      expect(screen.getByTestId("noise-group-ledger")).toHaveTextContent("已处理 1/2");
      expect(screen.getByTestId("noise-sub-2C")).toHaveTextContent("已处理 1 条 / 剩余 1 条");
      await click(/撤销此台/, "ledger", { event_ids: ["PLAN-a"] }, "restore");
      fireEvent.click(screen.getByText("只看待处理"));
      expect(screen.queryByTestId("alarm-cluster-PLAN-a")).toBeNull();
      fireEvent.change(screen.getByLabelText("搜索告警"), { target: { value: "不存在" } });
      expect(screen.queryByTestId("alarm-cluster-PLAN-b")).toBeNull();
      fireEvent.change(screen.getByLabelText("搜索告警"), { target: { value: "" } });
      const box = { rtu_code: "81", cabinet_name: "南路箱", event_ids: ["PLAN-a"], alarm_count: 1,
        resolved_count: 0, applied: false, road: "南路" };
      view.rerender(panel("switch_window", { presets: [10, 15, 25], selected_buffer_min: 25,
        boxes: [{ ...box, window_label: "清晨关灯", min_diff_min: 12, max_diff_min: 12 }] }, [{ diff_min: 12 }]));
      open("switch_window");
      expect(screen.getAllByText(/下载.*清单/)).toHaveLength(1);
      expect(screen.getByText("下载配电箱校时清单")).toBeVisible();
      fireEvent.click(screen.getByText("±10 分钟"));
      expect(screen.getByRole("button", { name: /确认过滤/ })).toBeDisabled();
      fireEvent.click(screen.getByText("±15 分钟"));
      await click(/确认过滤/, "switch_window", { box_codes: ["81"], buffer_min: 15 });
      await click(/一键处理缓冲时间内的全部告警/, "switch_window", { buffer_min: 15 });
      view.rerender(panel("lit_stale", { alarm_types: [{ name: "灯源故障", count: 1 }] },
        [{ alarm_type: "灯源故障", lit_v: 228, lit_w: 82 }]));
      open("lit_stale");
      expect(screen.getByText("不改报警设置")).toBeVisible();
      expect(screen.getByText(/228V/)).toHaveTextContent("82W");
      await click(/关闭此旧告警/, "lit_stale", { event_ids: ["PLAN-a"] });
      view.rerender(panel("early_shutoff", { boxes: [{ ...box, early_min: 38, lamp_count: 1, shutoff_time: "05:51" }] }, [{}]));
      open("early_shutoff");
      expect(screen.getAllByText(/下载.*清单/)).toHaveLength(1);
      expect(screen.getByText(/提前 38 分钟/)).toBeVisible();
      fireEvent.click(screen.getByText(/展开 1 盏灯明细/));
      expect(screen.getByText("查看监测记录")).toBeVisible();
      await click(/确认此箱提前拉闸/, "early_shutoff", { box_codes: ["81"] });
      const sun = (saved?: number) => panel("sunrise_daylit", {
        presets: [10, 15, 20, 25], default_delay_min: 20, applied_delay_min: saved,
        preset_counts: [10, 15, 20, 25].map(delay_min => ({ delay_min, can_count: Number(delay_min >= 15),
          over_count: Number(delay_min < 15) })),
      }, [{ after_off_min: 13 }], saved ? 1 : 0);
      view.rerender(sun());
      open("sunrise_daylit");
      fireEvent.click(screen.getByRole("button", { name: "10 分钟" }));
      expect(screen.getByText(/关灯后.*超过延时，保留人工核查/)).toBeVisible();
      await click(/按延时 10 分钟应用/, "sunrise_daylit", { delay_min: 10 });
      view.rerender(sun(15));
      expect(screen.getByText("15 分钟")).toHaveAttribute("aria-pressed", "true");
      await click(/撤销延时设置/, "sunrise_daylit", undefined, "restore");
      view.rerender(sun());
      expect(screen.getByText("20 分钟（推荐）")).toHaveAttribute("aria-pressed", "true");
      view.rerender(panel("orphan_ledger", { sub_7b_count: 1 },
        [{ orphan_sub: "7B", controller_code: "L050", orphan_action_label: "标为待补绑" }]));
      open("orphan_ledger");
      expect(screen.queryByTestId("noise-sub-7A")).toBeNull();
      expect(screen.getByText("疑似在用待补绑灯杆")).toBeVisible();
      expect(screen.getByTestId("noise-sub-7B")).toHaveTextContent("切勿删除");
      await click(/标为待补绑/, "orphan_ledger", { event_ids: ["PLAN-a"] });
      expect(view.container).not.toHaveTextContent(/htch|orphan_ledger|empty_circuit/);
    } finally { view.unmount(); }
  });

  function dimmingFixture() {
    const groups = fixtureNoiseGroups(false, "dimming", 4);
    const box = { event_id: "PLAN-box", title: "沿江路2号箱 / 回路欠电流", rtu_code: "9082", road: "沿江路",
      original_setting: "第2支路B相第1回路 告警时8.1A，基准12.2A。", recommendation: "按调光时段复核基准。",
      evidence: "夜间仍有负载。", periodic: false };
    const analysis = {
      single_lamp_count: 3, cabinet_rating_count: 1, unrated_boxes: 9, unrated_disabled: 2, unrated_active_boxes: 7,
      bands: [
        { band_key: "ledHid-1", label: "LED ≤130W", family: "ledHid", threshold_a: 0.18, reserve_pct: 36,
          hit_count: 2, share_pct: 66.7, is_primary: true, wattage_buckets: [{ label: "55W", watts: 55, count: 2 }] },
        { band_key: "sodium-1", label: "钠灯 ≤280W", family: "sodium", threshold_a: null, reserve_pct: null,
          hit_count: 1, share_pct: 33.3, is_primary: false, wattage_buckets: [{ label: "210W", watts: 210, count: 1 }] },
        ...["白钠灯", "其他灯种"].map(label => ({ band_key: label, label, threshold_a: null, reserve_pct: null,
          hit_count: 0, share_pct: 0, is_primary: false, wattage_buckets: [] })),
      ],
      primary_band_key: "ledHid-1", primary_top2_wattages: ["55W"], primary_top2_share_pct: 100,
      wattage_filters: [{ key: "55", label: "55W", count: 2 }, { key: "210", label: "210W", count: 1 }],
      threshold_simulation: { direct_low_count: 1, default_candidate_a: 0.12, basis_note: "1 条实测电流偏低，直接比对。",
        candidates: [
          { threshold_a: 0.18, estimated_cleared: 0, estimated_remain: 2, direct_cleared: 0, direct_remain: 1,
            safety_level: "current", safety_label: "现行设置", safety_note: "保持下限。" },
          { threshold_a: 0.12, estimated_cleared: 2, estimated_remain: 0, direct_cleared: 1, direct_remain: 0,
            safety_level: "recommended", safety_label: "推荐试算", safety_note: "核查部分损坏。" },
        ] },
      pct_mode: { configured: true, reserve_pct: 36, estimated_cleared: 2, estimated_remain: 0, examples: [
        { watts: 55, count: 2, pct_limit_a: 0.09, dim50_a: 0.13, safe_at_dim50: true }] },
      dim_floor_mode: { covered_count: 2, clearable_count: 2, items: [
        { watts: 55, count: 2, min_dimming_pct: 75, current_a: 0.1875, above_threshold: true }] },
      cabinet_items: [box],
    };
    return {
      funnel: { raw_total: 4, plan_total: 4, actionable_events: 0 },
      noise_groups: [{ ...groups[0], dimming_analysis: analysis }, ...groups.slice(1)] as const,
      clusters: [...[0.13, 0.24, 0.39].map((measured_a, i) => ({
        kind: "plan_false", event_id: "PLAN-" + i, rule_key: "under05", band_key: i === 2 ? "sodium-1" : "ledHid-1",
        title: "沿江路00" + i, rated_w: i === 2 ? 210 : 55, measured_a, measured_w: 28, measured_v: 224,
        threshold_a: i === 2 ? null : 0.18, dimming_pct: 52, periodic: i === 1,
      })), { ...box, kind: "plan_false", rule_key: "rating" }],
    };
  }

  it("copies the noise summary including retained-only groups and separate evening clearances", async () => {
    const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
    const fixture = dimmingFixture();
    const first = fixture.noise_groups[0];
    const panel = (phase: string) => {
      const data = normalizeAlarms({ ...fixture, noise_groups: [
        { ...first, applied_count: 2, pending_count: 2, dimming_analysis: { ...first.dimming_analysis,
          cycle_context: { phase, evening_cleared_arms: 31 } } },
        { ...fixture.noise_groups[1], keep_count: 3 }, ...fixture.noise_groups.slice(2),
      ] });
      return <ToastProvider><NoiseGovernancePanel data={data} keyword="东路" onKeywordChange={vi.fn()}
        apply={vi.fn()} locate={vi.fn()} canApply busy={false} /></ToastProvider>;
    };
    const view = render(panel("evening_full"));
    const button = screen.getByTestId("noise-copy-summary");
    expect(button).toHaveTextContent("复制汇总");
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveTextContent("已复制"));
    const lines = [
      "【告警误报筛选汇总】可安全消除 4 条（已处理 2 条），保留真故障 4 条：",
      "1. 半夜调光欠流：可消 4 条 / 留真故障 1 条",
      "2. 空回路与瓦数台账：可消 0 条 / 留真故障 3 条",
    ];
    expect(write).toHaveBeenCalledWith([...lines, "晚间满亮后自动消警 31 盏，未计入上述条数。"].join("\n"));
    view.rerender(panel("daytime"));
    expect(button).toHaveTextContent("复制汇总");
    fireEvent.click(button);
    await waitFor(() => expect(write).toHaveBeenLastCalledWith(lines.join("\n")));
  });

  it("flags the dimming card only for an explicit zero running plans and shows the server notice", () => {
    const fixture = dimmingFixture();
    const [group, ...others] = fixture.noise_groups;
    const panel = (active: number | null, notice: string) => {
      const data = normalizeAlarms({ ...fixture, noise_groups: [{ ...group, dimming_analysis: {
        ...group.dimming_analysis, cycle_context: { phase: "evening_full", evening_cleared_arms: 12,
          active_plans: active, expired_plans: "31", notice },
      } }, ...others] });
      expect(data.noise_groups?.[0].dimming_analysis?.cycle_context).toMatchObject({
        active_plans: active ?? undefined, expired_plans: 31,
      });
      return <ToastProvider><AlarmsFunnelView data={data} loading={false} filter="plan_false" onFilterChange={vi.fn()}
        onDispose={vi.fn()} onCalibrate={vi.fn()} onExportRepairXlsx={vi.fn()}
        onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>;
    };
    const notice = "当前全城无在运行调光方案（原有 31 套均已到期）；今晚满亮后原系统已自动消除 12 盏灯的欠流误报。";
    const view = render(panel(0, notice));
    const card = screen.getByTestId("noise-group-dimming");
    expect(within(card).getByText("无在运行调光方案")).toBeVisible();
    expect(card).toHaveTextContent("开灯后自动消警 12 盏");
    expect(screen.getByText(notice)).toHaveClass("bg-orange-500/10", "dark:text-orange-200");
    for (const active of [5, null]) {
      view.rerender(panel(active, "满亮后已消警"));
      expect(card).not.toHaveTextContent("无在运行调光方案");
      expect(screen.getByText("满亮后已消警")).toHaveClass("bg-blue-500/10");
    }
  });

  it("shows the dimming cycle without adding evening clearances to live or empty counts", () => {
    const fixture = dimmingFixture();
    const panel = (phase: string, cleared: number, notice: string, empty = false) => {
      const count = empty ? 0 : 4;
      const group = fixture.noise_groups[0];
      const data = normalizeAlarms({ ...fixture, clusters: empty ? [] : fixture.clusters,
        funnel: { raw_total: count, plan_total: count, actionable_events: 0 },
        noise_groups: [{ ...group, can_count: count, pending_count: count, dimming_analysis: {
          ...group.dimming_analysis, single_lamp_count: empty ? 0 : 3, cabinet_rating_count: empty ? 0 : 1,
          cycle_context: { phase, sunrise: "06:23", sunset: "18:42", dimming_start: "22:00",
            evening_cleared_arms: cleared, notice },
        } }, ...fixture.noise_groups.slice(1)] });
      return <ToastProvider><AlarmsFunnelView data={data} loading={false} filter="plan_false" onFilterChange={vi.fn()}
        onDispose={vi.fn()} onCalibrate={vi.fn()} onExportRepairXlsx={vi.fn()}
        onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>;
    };
    const view = render(panel("evening_full", 1733, "满亮后已消警，不计入当前待办"));
    const rail = screen.getByTestId("noise-group-dimming");
    expect(rail).toHaveTextContent("4 条");
    expect(rail).toHaveTextContent("开灯后自动消警 1,733 盏");
    expect(screen.getByText("满亮后已消警，不计入当前待办")).toHaveClass("bg-blue-500/10");
    expect(screen.getByTestId("alarms-funnel-cards")).not.toHaveTextContent("1,733");
    for (const [phase, notice] of [["daytime", "这些是昨夜半夜调光留下的误报"], ["midnight_dimming", "半夜调光持续上报"]]) {
      view.rerender(panel(phase, 1733, notice));
      expect(screen.getByText(notice)).toHaveClass("bg-muted/60");
      expect(rail).not.toHaveTextContent("开灯后自动消警");
    }
    view.rerender(panel("evening_full", 0, "当前处于开灯满亮时段"));
    expect(rail).not.toHaveTextContent("开灯后自动消警");
    view.rerender(panel("evening_full", 1733, "满亮后已消警", true));
    expect(rail).toHaveTextContent("0 条");
    expect(screen.getByText("本类当前无待消除误报").parentElement).toHaveTextContent("满亮后已消警");
    expect(screen.getAllByText("满亮后已消警")).toHaveLength(1);
    view.unmount();
  });

  it("applies dimming analysis modes and restores each section without changing the other", async () => {
    const fixture = dimmingFixture();
    const calibrate = vi.fn().mockResolvedValue(undefined);
    const renderPanel = (mode = "", box = false) => {
      const count = (mode ? 2 : 0) + Number(box);
      const group = fixture.noise_groups[0];
      const analysis = { ...group.dimming_analysis,
        applied_1a: mode ? { mode, band_key: "ledHid-1", threshold_a: mode === "global" ? 0.12 : null,
          summary: mode === "global" ? "方案一：LED ≤130W 电流下限调至 0.12A" : "方案二：LED ≤130W 按额定电流的 36%",
          resolved_count: 2, remaining_count: 1 } : null,
        applied_1b: { applied: box, resolved_count: Number(box), remaining_count: Number(!box) } };
      const data = normalizeAlarms({ ...fixture, snapshot_id: mode + String(box),
        plan_rules: [{ rule_key: "under05", calibrated: !!mode }, { rule_key: "rating", calibrated: box }],
        clusters: fixture.clusters.map((r, i) => ({ ...r, resolved: i < 2 ? !!mode : i === 3 && box })),
        noise_groups: [{ ...group, applied_count: count, pending_count: 4 - count, dimming_analysis: analysis },
          ...fixture.noise_groups.slice(1)] });
      return <ToastProvider><AlarmsFunnelView data={data} loading={false} filter="plan_false" onFilterChange={vi.fn()}
        onDispose={vi.fn()} onCalibrate={calibrate} onExportRepairXlsx={vi.fn()}
        onNavigateTab={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>;
    };
    const view = render(renderPanel());
    const click = async (name: RegExp, payload: object) => {
      await act(async () => { fireEvent.click(screen.getByRole("button", { name })); });
      expect(calibrate).toHaveBeenLastCalledWith(payload);
    };
    const cfg = { action: "calibrate", rule_key: "under05" };
    const band_key = "ledHid-1";
    try {
      fireEvent.click(screen.getByTestId("noise-group-dimming"));
      expect(screen.getByText("确认整项处理")).toBeVisible();
      fireEvent.click(screen.getByRole("button", { name: /0.18A.*现行/ }));
      expect(within(screen.getByTestId("dimming-1a-actions")).getByRole("button")).toBeDisabled();
      fireEvent.click(screen.getByRole("button", { name: /0.12A.*推荐/ }));
      await click(/将单灯电流下限调至 0.12A/, { ...cfg, dimming_config: { mode: "global", band_key, threshold_a: 0.12 } });
      view.rerender(renderPanel("global"));
      expect(screen.getByText(/已生效：方案一.*已处理 2 条/)).toBeVisible();
      expect(screen.getByText("当前选择已生效，无需重复应用")).toBeDisabled();
      expect(screen.getByText(/其他档位 1 条不受影响/)).toBeVisible();
      expect(screen.getByTestId("alarm-cluster-PLAN-0")).toHaveTextContent("已处理");
      expect(screen.getByTestId("alarm-cluster-PLAN-2")).toHaveTextContent("仍需核查");
      expect(screen.getByText("一键处理剩余项（2 条）")).toBeVisible();
      expect(screen.getByText("撤销整项")).toBeVisible();
      await click(/单独处理配电箱回路欠流/, { action: "calibrate", rule_key: "rating" });
      view.rerender(renderPanel("global", true));
      expect(screen.getByTestId("dimming-1b-actions")).toHaveTextContent("配电箱回路欠流已处理");
      await click(/撤销配电箱回路欠流处理/, { action: "restore", rule_key: "rating" });
      fireEvent.click(screen.getByRole("tab", { name: /方案二/ }));
      await click(/按额定电流的 36% 报警/, { ...cfg, dimming_config: { mode: "pct", band_key } });
      view.rerender(renderPanel("pct"));
      expect(screen.getByRole("tab", { name: /方案二/ })).toHaveAttribute("aria-selected", "true");
      fireEvent.click(screen.getByRole("tab", { name: /方案三/ }));
      await click(/提高小瓦数灯最低亮度/, { ...cfg, dimming_config: { mode: "dim_floor", band_key } });
      await click(/撤销单灯调光欠流设置/, { action: "restore", rule_key: "under05" });
      await click(/一键处理剩余项/, { action: "calibrate", rule_key: "dimming" });
      await click(/撤销整项/, { action: "restore", rule_key: "dimming" });
    } finally { view.unmount(); }
  });

  it("switches the simulated band in all three modes and applies only the selected band", async () => {
    const fixture = dimmingFixture();
    const group = fixture.noise_groups[0];
    const main = group.dimming_analysis;
    const other = { ...main.bands[1], band_key: "other", label: "其他灯种", family: "other",
      threshold_a: 0.2, reserve_pct: 32, wattage_buckets: [{ label: "80W", watts: 80, count: 1 }] };
    const simulation = {
      threshold_simulation: { ...main.threshold_simulation, default_candidate_a: 0.14, candidates: [
        { ...main.threshold_simulation.candidates[0], threshold_a: 0.2, estimated_remain: 1 },
        { ...main.threshold_simulation.candidates[1], threshold_a: 0.14, estimated_cleared: 1 },
        { ...main.threshold_simulation.candidates[1], threshold_a: 0.18, safety_level: "conservative",
          estimated_cleared: 0, estimated_remain: 1, direct_cleared: 0, direct_remain: 1 },
      ] },
      pct_mode: { configured: true, reserve_pct: 32, estimated_cleared: 1, estimated_remain: 0, examples: [
        { watts: 80, count: 1, pct_limit_a: 0.12, dim50_a: 0.18, safe_at_dim50: true }] },
      dim_floor_mode: { covered_count: 1, clearable_count: 1, items: [
        { watts: 80, count: 1, min_dimming_pct: 60, current_a: 0.2182, above_threshold: true }] },
    };
    const apply = vi.fn().mockResolvedValue(true);
    const panel = (saved = false) => {
      const data = normalizeAlarms({ ...fixture,
        clusters: fixture.clusters.map((row, i) => i === 2 ? { ...row, band_key: "other", threshold_a: 0.2,
          rated_w: 80, measured_a: 0.16, resolved: saved } : row),
        noise_groups: [{ ...group, dimming_analysis: { ...main, bands: [main.bands[0], other],
          wattage_filters: [main.wattage_filters[0], { key: "80", label: "80W", count: 1 }],
          band_simulations: { "ledHid-1": main, other: simulation },
          applied_1a: saved ? { mode: "global", band_key: "other", band_label: "其他灯种", threshold_a: 0.14,
            summary: "其他灯种电流下限调至 0.14A", resolved_count: 1, remaining_count: 2 } : null,
        } }, ...fixture.noise_groups.slice(1)] });
      return <ToastProvider><NoiseGovernancePanel data={data} keyword="" onKeywordChange={vi.fn()} canApply busy={false}
        apply={apply} locate={vi.fn()} /></ToastProvider>;
    };
    const view = render(panel());
    const switcher = () => within(screen.getByRole("group", { name: "试算档位" }));
    const applyChoice = async (config: object) => {
      await act(async () => { fireEvent.click(within(screen.getByTestId("dimming-1a-actions")).getByRole("button")); });
      expect(apply).toHaveBeenLastCalledWith("under05", false, { ...config, band_key: "other" });
    };
    try {
      fireEvent.click(screen.getByTestId("noise-group-dimming"));
      expect(switcher().getByRole("button", { name: /LED.*2 条/ })).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByTestId("alarm-cluster-PLAN-2")).toHaveTextContent("本次不调整");
      fireEvent.click(screen.getByRole("button", { name: /0.18A.*现行/ }));
      fireEvent.click(within(screen.getByTestId("dimming-filters")).getByText(/55W/));
      fireEvent.click(within(screen.getByTestId("dimming-param-table")).getByText("切到此档试算"));
      expect(switcher().getByRole("button", { name: /其他灯种.*1 条/ })).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByTestId("alarm-cluster-PLAN-2")).toHaveTextContent("实测 0.16A > 0.14A 可消");
      expect(screen.getByTestId("alarm-cluster-PLAN-0")).toHaveTextContent("本次不调整");
      expect(screen.getByTestId("dimming-estimate")).toHaveTextContent("预计可消除1 条");
      await applyChoice({ mode: "global", threshold_a: 0.14 });
      fireEvent.click(screen.getByRole("tab", { name: /方案二/ }));
      expect(screen.getByText(/下限 0.12A/)).toBeVisible();
      await applyChoice({ mode: "pct" });
      fireEvent.click(screen.getByRole("tab", { name: /方案三/ }));
      expect(screen.getByText("最低调光 60%")).toBeVisible();
      await applyChoice({ mode: "dim_floor" });
      fireEvent.click(switcher().getByRole("button", { name: /LED/ }));
      expect(screen.getByText("最低调光 75%")).toBeVisible();
      view.rerender(panel(true));
      expect(switcher().getByRole("button", { name: /其他灯种/ })).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByText("当前选择已生效，无需重复应用")).toBeDisabled();
      fireEvent.click(switcher().getByRole("button", { name: /LED/ }));
      expect(screen.getByText(/会替换已生效的「其他灯种」设置/)).toBeVisible();
    } finally { view.unmount(); }
  });

  it("renders live dimming analysis, compares candidates and filters lamp and cabinet samples", () => {
    const data = normalizeAlarms(dimmingFixture());
    const locate = vi.fn();
    const panel = () => <ToastProvider><NoiseGovernancePanel data={data} keyword="" onKeywordChange={vi.fn()} canApply busy={false}
      apply={vi.fn()} locate={locate} /></ToastProvider>;
    const view = render(panel());
    try {
      const group = screen.getByTestId("noise-workspace");
      expect(group).toHaveTextContent("单灯调光欠流（3 条）");
      expect(group).toHaveTextContent("配电箱回路欠流（1 条）");
      fireEvent.click(screen.getByTestId("noise-group-dimming"));
      expect(screen.getAllByRole("tab").map(tab => tab.textContent)).toEqual([
        "方案一：调低该档电流下限", "方案二：改按额定电流百分比报警", "方案三：提高小瓦数灯最低亮度",
      ]);
      expect(group).not.toHaveTextContent(/方式 [ABC]|(?:^|[^.\d])1[AB]\b/);
      const table = within(screen.getByTestId("dimming-param-table"));
      expect(screen.queryByRole("group", { name: "试算档位" })).toBeNull();
      expect(table.getAllByRole("columnheader")).toHaveLength(5);
      expect(table.getByText("误报最多").closest("tr")).toHaveTextContent("LED ≤130W");
      const sodium = within(table.getByText("钠灯 ≤280W").closest("tr")!);
      expect(sodium.getByText("未配置")).toBeVisible();
      expect(sodium.getByText("-")).toBeVisible();
      expect(table.getAllByRole("row")).toHaveLength(4);
      const analysis = data.noise_groups![0].dimming_analysis!;
      const { threshold_simulation, pct_mode, dim_floor_mode } = analysis;
      analysis.band_simulations = { "ledHid-1": { threshold_simulation, pct_mode, dim_floor_mode } };
      view.rerender(panel());
      expect(screen.getByRole("button", { name: /钠灯.*暂不能试算/ })).toBeDisabled();
      analysis.bands[1].hit_count = 0;
      view.rerender(panel());
      expect(screen.queryByRole("group", { name: "试算档位" })).toBeNull();
      expect(screen.queryByText("正在试算")).toBeNull();
      analysis.bands[1].hit_count = 1;
      delete analysis.band_simulations;
      view.rerender(panel());
      expect(screen.getByTestId("dimming-estimate")).toHaveTextContent("预计可消除2 条");
      const first = screen.getByTestId("alarm-cluster-PLAN-0");
      expect(first).toHaveTextContent("实测 0.13A > 0.12A 可消");
      expect(first).toHaveTextContent("末次调光 52%");
      expect(screen.getByTestId("alarm-cluster-PLAN-1")).toHaveTextContent("末次已回升");
      const other = screen.getByTestId("alarm-cluster-PLAN-2");
      expect(other).not.toHaveTextContent("0.12A");
      expect(other).toHaveTextContent("调低下限试算：本灯属「钠灯 ≤280W，当前下限 未配置」，上方方案一仅试算「LED ≤130W」，本次不调整");
      const lamp = data.clusters.find(row => row.event_id === "PLAN-2")!;
      lamp.threshold_a = 0.32;
      view.rerender(panel());
      expect(other).toHaveTextContent("本灯属「钠灯 ≤280W，当前下限 0.32A」，上方方案一仅试算「LED ≤130W」，本次不调整");
      lamp.band_key = null;
      view.rerender(panel());
      expect(other).toHaveTextContent("属于其他功率档位，上方方案一本次不调整");
      fireEvent.click(screen.getByRole("button", { name: /0.18A.*现行/ }));
      expect(screen.getByTestId("dimming-estimate")).toHaveTextContent("预计可消除0 条");
      expect(first).toHaveTextContent("实测 0.13A ≤ 0.18A 仍需核查");
      fireEvent.click(screen.getByRole("tab", { name: /方案二/ }));
      expect(screen.getByText(/下限 0.09A/)).toBeVisible();
      fireEvent.click(screen.getByRole("tab", { name: /方案三/ }));
      expect(screen.getByText(/最低调光 75%/)).toBeVisible();
      fireEvent.click(screen.getByRole("tab", { name: /方案一/ }));
      const cabinets = screen.getByTestId("dimming-cabinets");
      expect(cabinets).toHaveTextContent("7 座");
      expect(cabinets).toHaveTextContent("告警时8.1A，基准12.2A");
      fireEvent.click(within(cabinets).getByText("定位"));
      expect(locate).toHaveBeenCalledWith(expect.objectContaining({ cabinet_code: "9082", scope_mode: "cabinet" }));
      const filters = within(screen.getByTestId("dimming-filters"));
      fireEvent.click(filters.getByRole("button", { name: /55W/ }));
      expect(screen.queryByTestId("alarm-cluster-PLAN-2")).toBeNull();
      expect(screen.getByTestId("alarm-cluster-PLAN-1")).toBeVisible();
      fireEvent.click(filters.getByRole("button", { name: /配电箱回路欠流/ }));
      expect(screen.queryByTestId("alarm-cluster-PLAN-1")).toBeNull();
      expect(screen.getByTestId("alarm-cluster-PLAN-box")).toBeVisible();
      fireEvent.click(screen.getByText(/消不掉，留真故障/));
      expect(screen.queryByTestId("dimming-param-table")).toBeNull();
      expect(screen.getByTestId("alarm-cluster-LAMP-K")).toBeVisible();
      data.noise_groups![0].dimming_analysis!.pct_mode = { configured: false, reserve_pct: null, estimated_cleared: 0, estimated_remain: 2, examples: [] };
      view.rerender(panel());
      fireEvent.click(screen.getByText(/可消除明细/));
      fireEvent.click(screen.getByRole("tab", { name: /方案二/ }));
      expect(screen.getByText(/当前档位未配置百分比参数/)).toBeVisible();
      expect(view.container).not.toHaveTextContent(/htch|under05|lamp_isp|ledHid|sodium/);
    } finally { view.unmount(); }
  });

  it("renders dynamic undercurrent thresholds and historical auto-clear snapshots without hardcoded 0.5A", async () => {
    const data = normalizeAlarms({
      funnel: { raw_total: 10, non_dispatch: 0, clustered_lamp_alarms: 0, plan_total: 1,
        active_clusters: 0, isolated_faults: 9, actionable_events: 9, plan_calibrated: 0 },
      noise_groups: fixtureNoiseGroups(false, "dimming", 1),
      plan_rules: [{
        rule_key: "under05",
        active: 1,
        periodic: 0,
        calibrated: false,
        threshold_note: "当前欠流告警阈值：LED ≤100W 为 0.15A、>100W 为 0.2A，其他灯种 0.2A。",
      }],
      clusters: [{
        kind: "plan_false",
        event_id: "PLAN-611",
        rule_key: "under05",
        has_pole: true,
        device_code: "潇贺大道611",
        title: "潇贺大道611 辅道灯 / 欠流报警",
        evidence: "额定 90W，末次巡测 2026-12-30 03:52:51，237.3V、26.91W、0.14A，触发现行欠流阈值 0.15A 且正常带载。",
      }],
    });

    const funnelView = render(
      <ToastProvider>
        <AlarmsFunnelView
          data={data}
          loading={false}
          filter="plan_false"
          onFilterChange={vi.fn()}
          onDispose={vi.fn()}
          onCalibrate={vi.fn()}
          onExportRepairXlsx={vi.fn()}
          onNavigateTab={vi.fn()}
          onSendPrompt={vi.fn()}
        />
      </ToastProvider>,
    );
    expect(screen.getByTestId("noise-workspace")).toHaveTextContent("LED ≤100W 为 0.15A、>100W 为 0.2A");
    expect(screen.getByTestId("noise-workspace").textContent).not.toContain("0.5A");
    fireEvent.click(screen.getByTestId("noise-group-dimming"));
    expect(screen.queryByTestId("dimming-param-table")).toBeNull();
    expect(screen.getByTestId("alarm-cluster-PLAN-611")).toBeVisible();
    funnelView.unmount();

    const patrolView = render(
      <ToastProvider>
        <PolePatrolDrawer
          target={{ pole_code: "潇贺大道611", hours: 24 }}
          onLoad={vi.fn().mockResolvedValue({
            pole_code: "潇贺大道611",
            road: "潇贺大道",
            cabinet_code: "0075",
            cabinet_name: "潇贺大道8#南粤家具广场",
            rtu_code: "07740075",
            hours: 24,
            verdict_tone: "ok",
            verdict_text: "辅道灯 12-29 18:12 至 12-30 05:25，54 次巡测均有亮灯记录。00:10 历史欠流报警，额定 90W，调光 30% 时实测 0.14A，触发现行欠流阈值 0.15A（仍有 26.79W 功率）。04:00 调光至 50% 后电流回升至 0.16A（高于阈值 0.15A），已自动消警。",
            arms: [{
              alone_lamp_id: "aux",
              effect: "辅道灯",
              rated_w: 90,
              lamp_type_name: "LED灯",
              undercurrent_a: 0.15,
              points: [
                { cop_date: "2026-12-30 00:10:35", switch_on: true, dimming: 30, voltage_v: 236.2, current_a: 0.14, active_w: 26.79, power_factor: 0.81, event_kind: "alarm", event_tag: "欠流报警触发" },
                { cop_date: "2026-12-30 04:00:07", switch_on: true, dimming: 50, voltage_v: 237.2, current_a: 0.16, active_w: 32.64, power_factor: 0.86, event_kind: "switch", event_tag: "调光至 50%、欠流报警解除" },
              ],
            }],
            alarms: [],
            past_alarms: [{
              alarm_id: "07d6360a",
              event_id: null,
              archivable: false,
              alone_lamp_id: "aux",
              name: "欠流报警",
              effect: "辅道灯",
              historical: true,
              first_at: "2026-12-30 00:10:35",
              last_at: "2026-12-30 03:52:51",
              cleared_at: "2026-12-30 04:00:07",
              pending_days: null,
              trigger_snapshot: "12-30 00:10:35 / 236.2V / 0.14A / 26.79W / 调光 30%",
              refresh_snapshot: "12-30 03:52:51 / 237.3V / 0.14A / 26.91W / 调光 30%",
              clear_snapshot: "12-30 04:00:07 / 237.2V / 0.16A / 32.64W / 调光 50%",
              threshold_a: 0.15,
              nearest_point_ts: "2026-12-30 00:10:35",
              tag: "调光引起低电流",
              reason: "额定 90W，调光 30% 时实测 0.14A，触发现行欠流阈值 0.15A（仍有 26.79W 功率）。04:00 调光至 50% 后电流回升至 0.16A（高于阈值 0.15A），已自动消警。",
              trigger_points: [],
            }],
          })}
          onClose={vi.fn()}
          onSendPrompt={vi.fn()}
          onArchive={vi.fn()}
          onRepair={vi.fn()}
        />
      </ToastProvider>,
    );
    const drawer = within(await screen.findByTestId("pole-patrol-drawer"));
    await drawer.findByText(/解除 2026-12-30 04:00:07/);
    expect(drawer.getByText(/解除时附近 12-30 04:00:07 \/ 237\.2V \/ 0\.16A \/ 32\.64W \/ 调光 50%/)).toBeVisible();
    expect(drawer.getByText("绿线 自动消警")).toBeVisible();
    expect(screen.getByTestId("pole-patrol-drawer").textContent).not.toContain("0.5A");
    patrolView.unmount();
  });

  it("shows one merged patrol card per arm with live trigger and original report dates", async () => {
    const point = { cop_date: "2026-12-15 18:08:44", switch_on: false, dimming: 50, voltage_v: 231, current_a: 0.2,
      active_w: 21.8, power_factor: 0.43, event_kind: "alarm", event_tag: "灯源异常灭灯触发" };
    const main = {
      alarm_id: "r1", event_id: "LAMP-r1", live_event_id: "REC-l1", name: "灯源异常灭灯", effect: "主道灯",
      alone_lamp_id: "main", tag: "功率因数偏低", source_mode: "both", live_state: "non_current", non_current: false,
      first_at: "2026-12-15 18:08:45", last_at: "2026-12-31 06:38:05", pending_days: 16,
      report_first_at: "2026-12-01 18:00:02", report_pending_days: 30, trigger_points: [point],
      trigger_snapshot: "12-15 18:08:44 / 231V / 0.2A / 21.8W / 功率因数 0.43", reason: "请核对亮灯情况。",
    };
    const side = { ...main, alarm_id: "r2", event_id: "LAMP-r2", live_event_id: "REC-l2", effect: "辅道灯",
      alone_lamp_id: "side", first_at: "2026-12-31 04:00:09", pending_days: 0, report_first_at: "2026-12-07 04:00:27",
      report_pending_days: 24, trigger_points: [], trigger_snapshot: "12-31 04:00:10 / 0W", tag: "有电但无电流" };
    const view = render(<ToastProvider><PolePatrolDrawer target={{ pole_code: "江北路206", event: "REC-l2" }}
      onLoad={vi.fn().mockResolvedValue({
        pole_code: "江北路206", hours: 24, verdict_tone: "warn", verdict_text: "请核对灯臂",
        arms: [{ alone_lamp_id: "main", effect: "主道灯", points: [] },
          { alone_lamp_id: "side", effect: "辅道灯", points: [{ ...point, active_w: 0, cop_date: "2026-12-31 04:00:10" }] }],
        alarms: [main, side], past_alarms: [],
      })} onClose={vi.fn()} onArchive={vi.fn()} onRepair={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    try {
      const summary = within(await screen.findByTestId("patrol-visual-summary"));
      expect(summary.getByText("未解除 2（其中无新上报 2）")).toBeVisible();
      expect(screen.getByText(/关联配电箱或不可直接消警的告警/)).toBeVisible();
      const cards = screen.getAllByRole("article");
      expect(cards).toHaveLength(2);
      expect(within(cards[1]).getByRole("button")).toHaveAttribute("aria-pressed", "true");
      expect(screen.getAllByText("当前无新上报（仍未解除）")).toHaveLength(2);
      expect(cards[0]).toHaveTextContent("本轮首次 2026-12-15 18:08:45 / 刷新 2026-12-31 06:38:05");
      expect(cards[0]).toHaveTextContent("最早告警时间 2026-12-01 18:00:02（报表一直未解除，累计 30 天）");
      expect(cards[0]).toHaveTextContent("本轮持续 16 天");
      expect(cards[1]).toHaveTextContent("本轮首次 2026-12-31 04:00:09");
      expect(cards[1]).toHaveTextContent("最早告警时间 2026-12-07 04:00:27（报表一直未解除，累计 24 天）");
      expect(cards[1]).toHaveTextContent("不足 1 天");
      const timeline = within(summary.getByTestId("patrol-event-timeline"));
      expect(timeline.getAllByRole("button", { name: /灯源异常灭灯触发/ })).toHaveLength(2);
      const mainLine = timeline.getByTestId("patrol-arm-timeline-main");
      const sideLine = timeline.getByTestId("patrol-arm-timeline-side");
      const trigger = within(mainLine).getByRole("button", { name: /12-15 18:08.*最早记录于 12-01/ });
      expect(trigger).toHaveTextContent("功率因数 0.43");
      expect(mainLine).not.toHaveTextContent("最早记录于 12-07");
      expect(sideLine).not.toHaveTextContent("最早记录于 12-01");
      expect(within(sideLine).getByRole("button", { name: /12-31 04:00.*最早记录于 12-07/ })).toBeVisible();
      fireEvent.click(trigger);
      expect(screen.getByTestId("patrol-cursor")).toHaveTextContent(point.cop_date);
    } finally { view.unmount(); }
  });

  it("links the patrol timeline to each arm, trigger, refresh and clearance while keeping the full verdict available", async () => {
    const point = (cop_date: string, dimming: number, active_w: number) => ({
      cop_date, dimming, active_w, switch_on: true, voltage_v: 228, current_a: 0.1, power_factor: 0.91,
      event_kind: "normal", event_tag: "",
    });
    const main = [point("2026-12-30 18:01:00", 80, 171), point("2026-12-31 01:10:05", 80, 169),
      point("2026-12-31 06:29:06", 80, 170), point("2026-12-31 07:00:00", 80, 171.7)];
    const side = [point("2026-12-30 18:06:00", 80, 72), point("2026-12-30 22:01:02", 30, 21.6),
      point("2026-12-31 03:56:00", 30, 22), point("2026-12-31 04:00:07", 50, 36),
      point("2026-12-31 06:59:00", 80, 71)];
    const verdict = "完整核验记录，供值班人员复制汇报。";
    const send = vi.fn();
    const view = render(<ToastProvider><PolePatrolDrawer target={{ pole_code: "潇贺大道561" }}
      onLoad={vi.fn().mockResolvedValue({
        pole_code: "潇贺大道561", hours: 24, verdict_tone: "err", verdict_text: verdict,
        arms: [{ alone_lamp_id: "main", effect: "主道灯", rated_w: 220, points: main },
          { alone_lamp_id: "side", effect: "辅道灯", rated_w: 90, points: side }],
        alarms: [{ alarm_id: "safety", name: "灯杆漏电", tag: "安全隐患", effect: "主道灯", alone_lamp_id: "main",
          first_at: "2026-12-31 01:10:00", last_at: "2026-12-31 06:29:00", trigger_points: [],
          nearest_point_ts: main[1].cop_date, reason: "请现场复核线路安全。", trigger_snapshot: "01:10:05 / 169W",
          refresh_snapshot: "06:29:06 / 170W" }],
        past_alarms: [{ alarm_id: "past", name: "欠流报警", tag: "调光引起低电流", effect: "辅道灯", alone_lamp_id: "side",
          historical: true, first_at: "2026-12-30 22:01:00", last_at: "2026-12-31 03:56:00",
          cleared_at: "2026-12-31 04:00:00", nearest_point_ts: side[1].cop_date, trigger_points: [],
          trigger_snapshot: "12-30 22:01:02 / 228V / 0.1A / 21.6W / 调光 30%",
          clear_snapshot: "12-31 04:00:07 / 228V / 0.16A / 36W / 调光 50%",
          trigger_rule: "LED 90W 电流 ≤ 0.15A，告警时附近实测 0.1A。",
          reason: "额定 90W，调光 30% 时实测 0.1A，触发现行欠流阈值 0.15A。04:00 电流回升，已自动消警。" }],
      })} onClose={vi.fn()} onArchive={vi.fn()} onRepair={vi.fn()} onSendPrompt={send} /></ToastProvider>);
    try {
      const summary = within(await screen.findByTestId("patrol-visual-summary"));
      const timeline = within(summary.getByTestId("patrol-event-timeline"));
      expect(summary.getByText(/优先现场排查/)).toHaveTextContent("灯杆漏电");
      expect(summary.getByText("亮灯 4 / 共 4 次巡测")).toBeVisible();
      expect(summary.getByText("点击灯臂或时间节点可联动下方曲线")).toBeVisible();
      const mainLine = timeline.getByTestId("patrol-arm-timeline-main");
      const sideLine = timeline.getByTestId("patrol-arm-timeline-side");
      expect(mainLine).toHaveTextContent("灯杆漏电触发");
      expect(mainLine).not.toHaveTextContent("欠流报警");
      expect(sideLine).toHaveTextContent("欠流报警触发");
      expect(sideLine).not.toHaveTextContent("灯杆漏电");
      for (const line of [mainLine, sideLine]) {
        expect(line).not.toHaveTextContent(/主道灯|辅道灯/);
        const times = within(line).getAllByRole("listitem").map(row => row.querySelector("time")!.dateTime);
        expect(times).toHaveLength(4);
        expect(times).toEqual([...times].sort());
      }
      expect(summary.getByText("恒定 80%")).toBeVisible();
      const sideButton = summary.getByRole("button", { name: /辅道灯.*90W/ });
      expect(sideButton.textContent).toContain("80%→30%→50%→80%");
      expect(sideButton.parentElement).toContainElement(sideLine);
      expect(sideButton.parentElement).not.toContainElement(mainLine);
      expect(summary.getByTestId("patrol-event-timeline").querySelector("button button")).toBeNull();
      expect(screen.queryByText(verdict)).toBeNull();
      expect(screen.queryByText(/触发现行欠流阈值/)).toBeNull();
      expect(screen.getByText(/04:00 电流回升/)).toBeVisible();
      fireEvent.click(summary.getByText("查看文字版结论"));
      expect(summary.getByText(verdict)).toBeVisible();
      fireEvent.click(summary.getByText("收起文字版结论"));
      expect(summary.queryByText(verdict)).toBeNull();
      fireEvent.click(sideButton);
      expect(sideButton).toHaveAttribute("aria-pressed", "true");
      const cursor = () => screen.getByTestId("patrol-cursor");
      expect(cursor()).toHaveTextContent("06:59:00");
      fireEvent.click(within(mainLine).getByRole("button", { name: /开灯记录/ }));
      expect(cursor()).toHaveTextContent("18:01:00");
      expect(sideButton).toHaveAttribute("aria-pressed", "false");
      fireEvent.click(within(sideLine).getByRole("button", { name: /欠流报警.*触发/ }));
      expect(sideButton).toHaveAttribute("aria-pressed", "true");
      expect(cursor()).toHaveTextContent("22:01:02");
      expect(cursor()).toHaveTextContent("21.6W");
      fireEvent.click(within(sideLine).getByRole("button", { name: /欠流报警.*自动消警/ }));
      expect(cursor()).toHaveTextContent("04:00:07");
      fireEvent.click(within(mainLine).getByRole("button", { name: /灯杆漏电.*刷新/ }));
      expect(cursor()).toHaveTextContent("06:29:06");
      expect(sideButton).toHaveAttribute("aria-pressed", "false");
      fireEvent.click(screen.getByText("让小羲深度诊断此杆巡测"));
      expect(send).toHaveBeenCalledWith(expect.stringContaining(verdict));
    } finally { view.unmount(); }
  });

  it("copies patrol readings for the selected arm and sample with only unresolved alarms", async () => {
    const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
    const point = { cop_date: "2027-01-01 21:10:03", switch_on: true, voltage_v: 232.1, current_a: 0.19,
      active_w: 42.13, power_factor: 0.96, dimming: 70, event_kind: "normal" };
    const alarm = { alarm_id: "one", name: "灯杆漏电", tag: "安全隐患", effect: "主道灯", alone_lamp_id: "main",
      first_at: point.cop_date, last_at: point.cop_date, trigger_points: [], nearest_point_ts: point.cop_date };
    render(<ToastProvider><PolePatrolDrawer target={{ pole_code: "东路01" }} onLoad={vi.fn().mockResolvedValue({
      pole_code: "东路01", road: "东路", cabinet_code: "0012", hours: 24, verdict_tone: "err", verdict_text: "请检查线路。",
      alarms: [alarm], past_alarms: [{ ...alarm, alarm_id: "past", historical: true, name: "欠流报警" }],
      arms: [{ alone_lamp_id: "main", effect: "主道灯", rated_w: 120, points: [point] },
        { alone_lamp_id: "side", effect: "辅道灯", rated_w: 60, points: [point,
          { ...point, cop_date: "2027-01-01 21:20:03", switch_on: false, current_a: 0, active_w: 0, dimming: 0 }] }],
    })} onArchive={vi.fn()} onRepair={vi.fn()} onClose={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    const copy = await screen.findByTestId("patrol-copy-summary");
    expect(copy).toHaveTextContent("复制核查摘要");
    fireEvent.click(screen.getByRole("button", { name: "辅道灯" }));
    fireEvent.click(copy);
    await waitFor(() => expect(copy).toHaveTextContent("已复制"));
    expect(write.mock.calls[0][0]).toContain("21:20:03 状态关，232.1V / 0A / 0W");
    fireEvent.change(screen.getByLabelText("逐点查看巡测"), { target: { value: "0" } });
    expect(copy).toHaveTextContent("复制核查摘要");
    fireEvent.click(copy);
    await waitFor(() => expect(copy).toHaveTextContent("已复制"));
    expect(write).toHaveBeenLastCalledWith([
      "【单灯巡测核查】东路01（东路 / 配电箱 0012）",
      "结论：请检查线路。",
      "辅道灯（额定 60W）：2027-01-01 21:10:03 状态开，232.1V / 0.19A / 42.13W / PF 0.96 / 调光 70%",
      "当前告警：灯杆漏电",
    ].join("\n"));
  });

  it("downloads the selected arm's complete monitoring period as UTF-8 CSV with safe names and missing values", async () => {
    const code = '东路/1,"甲"';
    render(<ToastProvider><PolePatrolDrawer target={{ pole_code: code }} onLoad={vi.fn().mockResolvedValue({
      pole_code: code, hours: 24, alarms: [], past_alarms: [], verdict_tone: "ok", verdict_text: "监测正常",
      arms: [{ alone_lamp_id: "main", effect: "主道灯", points: [
        { cop_date: "2027-01-01 21:10:03", switch_on: true, voltage_v: 232.1, current_a: 0.19,
          active_w: 42.13, power_factor: 0.957, dimming: 70, event_kind: "normal" },
        { cop_date: "2027-01-01 21:20:03", switch_on: false, voltage_v: null, current_a: 0,
          active_w: 0, power_factor: null, dimming: 0, event_kind: "switch" },
      ] }, { alone_lamp_id: "side", effect: "辅道灯", points: [] }],
    })} onArchive={vi.fn()} onRepair={vi.fn()} onClose={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    fireEvent.click(await screen.findByText("仅调光切换与告警点"));
    expect(await downloadCsv(screen.getByTestId("patrol-export-csv"), "东路_1,_甲__监测记录.csv")).toEqual([
      "灯杆编号,灯臂,监测时间,状态,电压(V),电流(A),功率(W),功率因数,调光(%)",
      '"东路/1,""甲""",主道灯,2027-01-01 21:10:03,开,232.1,0.19,42.13,0.957,70',
      '"东路/1,""甲""",主道灯,2027-01-01 21:20:03,关,,0,0,,0',
    ]);
    fireEvent.click(screen.getByRole("button", { name: "辅道灯" }));
    expect(screen.queryByTestId("patrol-export-csv")).toBeNull();
  });

  it("expands arm timelines independently and keeps ambiguous alarms off both curves", async () => {
    const points = ["18:01", "20:10", "21:20", "22:30", "23:40"].map(at => ({
      cop_date: "2026-12-30 " + at + ":00", switch_on: true, voltage_v: 230, active_w: 72, dimming: 80,
    }));
    const alarm = { alone_lamp_id: null, effect: "辅道灯", tag: "安全隐患", name: "灯杆漏电",
      first_at: points[1].cop_date, last_at: points[3].cop_date, trigger_points: [], nearest_point_ts: points[1].cop_date };
    const view = render(<ToastProvider><PolePatrolDrawer target={{ pole_code: "双臂路001" }}
      onLoad={vi.fn().mockResolvedValue({
        pole_code: "双臂路001", hours: 24, verdict_tone: "err", verdict_text: "请核实安全告警。",
        arms: [{ alone_lamp_id: "main", effect: "主道灯", points },
          { alone_lamp_id: "side", effect: "辅道灯", points: points.map(p => ({ ...p, active_w: 36 })) },
          { alone_lamp_id: "extra", effect: "主道灯", points: [] }],
        alarms: [{ ...alarm, alarm_id: "unique" }, { ...alarm, alarm_id: "exact", alone_lamp_id: "main", effect: "主道灯" },
          { ...alarm, alarm_id: "ambiguous", effect: "主道灯", name: "进缆无电故障" }],
        past_alarms: ["main", "side"].map(id => ({ ...alarm, alarm_id: id, alone_lamp_id: id, historical: true,
          effect: id === "main" ? "主道灯" : "辅道灯", tag: "调光引起低电流", name: "欠流报警",
          first_at: points[2].cop_date, cleared_at: "2026-12-30 21:25:00" })),
      })} onClose={vi.fn()} onArchive={vi.fn()} onRepair={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    try {
      const timeline = within(await screen.findByTestId("patrol-event-timeline"));
      const main = within(timeline.getByTestId("patrol-arm-timeline-main"));
      const side = within(timeline.getByTestId("patrol-arm-timeline-side"));
      expect(timeline.getByTestId("patrol-arm-timeline-extra")).toHaveTextContent("暂无可核验的时间节点");
      expect(screen.getByTestId("patrol-cursor")).toHaveTextContent("36W");
      for (const line of [main, side]) {
        expect(line.getAllByRole("listitem")).toHaveLength(4);
        expect(line.getByText("安全隐患")).toBeVisible();
        expect(line.queryByText(/进缆无电/)).toBeNull();
      }
      fireEvent.click(main.getByText("展开全部 6 个节点"));
      expect(main.getAllByRole("listitem")).toHaveLength(6);
      expect(side.getAllByRole("listitem")).toHaveLength(4);
      fireEvent.click(main.getByText("灯杆漏电刷新"));
      expect(screen.getByTestId("patrol-cursor")).toHaveTextContent("72W");
      fireEvent.click(side.getByText("展开全部 6 个节点"));
      fireEvent.click(main.getByText("收起"));
      expect(main.getAllByRole("listitem")).toHaveLength(4);
      expect(side.getAllByRole("listitem")).toHaveLength(6);
      fireEvent.click(side.getByText("灯杆漏电刷新"));
      expect(screen.getByTestId("patrol-cursor")).toHaveTextContent(points[3].cop_date);
      expect(screen.getByTestId("patrol-cursor")).toHaveTextContent("36W");
      const other = within(timeline.getByTestId("patrol-arm-timeline-unmatched"));
      expect(timeline.getByText("其他未匹配灯臂事件")).toBeVisible();
      fireEvent.click(other.getByText("进缆无电故障触发"));
      expect(screen.queryByTestId("patrol-cursor")).toBeNull();
      expect(screen.getByText(/未匹配到对应采样/)).toBeVisible();
    } finally { view.unmount(); }
  });

  it("compares the trigger rule with the selected arm and shows the power factor without adding a sixth column", async () => {
    const stamp = "2026-12-31 06:36:57";
    const point = { cop_date: stamp, switch_on: false, dimming: 50, voltage_v: 226.5, current_a: 0.22,
      active_w: 23.92, power_factor: 0.48, event_kind: "alarm", event_tag: "灯源异常灭灯触发" };
    const alarm = { alarm_id: "first", alone_lamp_id: "aux", effect: "辅道灯", first_at: stamp, last_at: stamp,
      name: "灯源异常灭灯", tag: "功率因数偏低", reason: "请核对现场亮灯情况。", nearest_point_ts: stamp,
      trigger_snapshot: "12-31 06:36:57 / 226.5V / 0.22A / 23.92W / 功率因数 0.48 / 调光 50%", trigger_points: [] };
    const rule = "LED 亮灯判定要求电压 > 80V、电流 ≥ 0.05A、功率因数 ≥ 0.50，告警时附近实测功率因数 0.48 低于 0.50。";
    const view = render(<ToastProvider><PolePatrolDrawer target={{ pole_code: "贺州大道134", hours: 24 }}
      onLoad={vi.fn().mockResolvedValue({
        pole_code: "贺州大道134", hours: 24, verdict_tone: "warn", verdict_text: "请核验灯臂",
        arms: [{ alone_lamp_id: "aux", effect: "辅道灯", rated_w: 50, points: [
          point, { ...point, cop_date: "2026-12-31 06:38:57", power_factor: null },
          { ...point, cop_date: "2026-12-31 06:39:57", power_factor: 0.5 },
          { ...point, cop_date: "2026-12-31 06:40:57", power_factor: 0, active_w: 0 },
        ] }],
        alarms: [{ ...alarm, trigger_rule: rule }, { ...alarm, alarm_id: "second", name: "疑似漏电", trigger_rule: null }],
        past_alarms: [],
      })} onClose={vi.fn()} onArchive={vi.fn()} onRepair={vi.fn()} onSendPrompt={vi.fn()} /></ToastProvider>);
    try {
      const drawer = within(await screen.findByTestId("pole-patrol-drawer"));
      const table = within(await drawer.findByRole("table"));
      expect(table.getAllByRole("columnheader")).toHaveLength(5);
      expect(table.getByText("功率 / 功率因数")).toBeVisible();
      expect(table.getByText("功率因数 0.48")).toHaveClass("text-orange-700", "dark:text-orange-300");
      expect(table.getByText("功率因数 0.48").closest("td")).toHaveTextContent("23.92W");
      expect(table.getByText("功率因数 -")).toBeVisible();
      expect(table.getByText("功率因数 0.50")).not.toHaveClass("text-orange-700");
      expect(table.getByText("功率因数 0.00")).not.toHaveClass("text-orange-700");
      expect(drawer.getByTestId("patrol-cursor")).toHaveTextContent("功率因数 0.48");
      expect(drawer.getByText(/触发条件/).closest("article")).toHaveTextContent(rule);
      expect(drawer.getByText("疑似漏电").closest("article")).not.toHaveTextContent("触发条件");
    } finally { view.unmount(); }
  });

  it("surfaces non-current unresolved alarms in global search, patrol drawer, alarms funnel, and topology inspector", async () => {
    const { socket, close } = workspace();
    try {
      const baseRespond = socket.autoRespond!;
      baseRespond("smartlight.canvas.alarms_calibrate", { action: "calibrate", rule_key: "dimming" });
      socket.autoRespond = (action, payload) => {
        if (action === "smartlight.canvas.global_search" && payload.query === "新兴北路055") {
          return {
            streets: [],
            cabinets: [],
            poles: [{
              pole_code: "新兴北路055",
              road: "新兴北路",
              cabinet_code: "0046",
              coord_source: "catalog",
              status: "lit_alarm",
              alarms: "灯杆漏电",
              non_current_alarms: "欠流报警",
            }],
            alarms: [
              {
                event_id: "LAMP-AL001",
                kind: "lamp",
                periodic: false,
                recovered: false,
                title: "新兴北路055 主道灯 / 灯杆漏电",
                road: "新兴北路",
                device_code: "新兴北路055",
                raw_count: 1,
                detail: "首次告警 2026-12-30 04:00:07。",
              },
              {
                event_id: "PLAN-A",
                kind: "plan_false",
                periodic: true,
                recovered: false,
                title: "测试路003 欠流报警",
                road: "新兴北路",
                device_code: "新兴北路055",
                raw_count: 1,
                detail: "额定 60W，调光 50% 时实测 0.15A（32.2W），触发现行欠流阈值 0.15A。",
              },
              {
                event_id: "REC-07740012",
                kind: "recovered",
                periodic: false,
                recovered: true,
                title: "八达路3#配电箱 疑似漏电",
                road: "八达路",
                device_code: "07740012",
                raw_count: 12,
                detail: "00:00后电压稳定恢复至229V",
              },
            ],
          };
        }
        return baseRespond(action, payload);
      };

      const trigger = await screen.findByRole("button", { name: /搜索道路、配电箱、灯杆或告警/ });
      fireEvent.click(trigger);
      const input = await screen.findByLabelText("搜索道路、配电箱、灯杆或告警");
      fireEvent.change(input, { target: { value: "新兴北路055" } });

      const palette = within(screen.getByRole("dialog", { name: "全局搜索" }));
      await palette.findByText("疑似误报（未解除）");
      expect(palette.getByText("历史未解除告警")).toBeVisible();
      expect(palette.getByText(/历史未解除：欠流报警/)).toBeVisible();
      expect(palette.getByRole("button", { name: "监测核查" })).toBeVisible();

      fireEvent.click(palette.getByText("测试路003 欠流报警"));
      expect(await screen.findByTestId("alarm-cluster-PLAN-A")).toHaveTextContent("已处理");
      fireEvent.click(screen.getByTestId("alarm-locate-PLAN-A"));
      fireEvent.click(await screen.findByText("← 返回告警列表"));
      expect(screen.getByTestId("alarm-cluster-PLAN-A")).toHaveTextContent("已处理");
      expect(screen.queryByTestId("alarm-cluster-PLAN-B")).toBeNull();
      expect(screen.getByText("④ 疑似误报筛选").closest("button")).toHaveAttribute("aria-pressed", "true");
    } finally {
      close();
    }

    const patrolView = render(
      <ToastProvider>
        <PolePatrolDrawer
          target={{ pole_code: "新兴北路055", hours: 48 }}
          onLoad={vi.fn().mockResolvedValue({
            pole_code: "新兴北路055",
            road: "新兴北路",
            cabinet_code: "0046",
            cabinet_name: "前进路",
            rtu_code: "07740046",
            hours: 48,
            verdict_tone: "err",
            verdict_text: "主道灯共 62 次巡测。12-30 04:00 历史未解除欠流报警，当前无新上报（仍未解除）。12-29 00:10 已解除历史欠流报警，已自动消警。",
            arms: [{
              alone_lamp_id: "arm055",
              effect: "主道灯",
              rated_w: 60,
              points: [
                { cop_date: "2026-12-30 04:00:07", switch_on: true, dimming: 50, voltage_v: 223.6, current_a: 0.15, active_w: 32.2, power_factor: 0.9, event_kind: "alarm", event_tag: "灯杆漏电触发、欠流报警触发" },
              ],
            }],
            alarms: [
              {
                alarm_id: "8eb3f87e",
                event_id: "LAMP-8eb3f87e",
                archivable: true,
                alone_lamp_id: "arm055",
                name: "灯杆漏电",
                effect: "主道灯",
                historical: false,
                non_current: false,
                first_at: "2026-12-30 04:00:07",
                last_at: "2026-12-30 07:00:26",
                pending_days: 0,
                trigger_snapshot: "12-30 04:00:07 / 223.6V / 0.15A / 32.2W / 调光 50%",
                refresh_snapshot: "12-30 07:00:26 / 212.4V / 0.28A / 58.88W / 调光 100%",
                nearest_point_ts: "2026-12-30 04:00:07",
                tag: "安全隐患",
                reason: "即使有亮灯记录，仍需现场复核线路安全。",
                trigger_points: [],
              },
              {
                alarm_id: "b1ad17af",
                event_id: "PLAN-b1ad17af",
                archivable: false,
                alone_lamp_id: "arm055",
                name: "欠流报警",
                effect: "主道灯",
                historical: false,
                non_current: true,
                first_at: "2026-12-30 04:00:07",
                last_at: "2026-12-30 06:36:59",
                pending_days: 0,
                trigger_snapshot: "12-30 04:00:07 / 223.6V / 0.15A / 32.2W / 调光 50%",
                refresh_snapshot: "12-30 06:36:59 / 220.1V / 0.15A / 31.36W / 调光 50%",
                nearest_point_ts: "2026-12-30 04:00:07",
                tag: "调光引起低电流",
                reason: "额定 60W，调光 50% 时实测 0.15A，触发现行欠流阈值 0.15A（仍有 32.2W 功率）。当前无新上报（仍未解除），请核对调光档位与欠流阈值。",
                trigger_points: [],
              },
            ],
            past_alarms: [
              {
                alarm_id: "34dc4d12",
                event_id: null,
                archivable: false,
                alone_lamp_id: "arm055",
                name: "欠流报警",
                effect: "主道灯",
                historical: true,
                non_current: false,
                first_at: "2026-12-29 00:10:07",
                last_at: "2026-12-29 06:48:43",
                cleared_at: "2026-12-29 18:05:18",
                pending_days: null,
                trigger_snapshot: "12-29 00:10:07 / 221.1V / 0.15A / 31.51W / 调光 50%",
                refresh_snapshot: "12-29 06:48:43 / 220.6V / 0.15A / 31.44W / 调光 50%",
                clear_snapshot: "12-29 18:05:18 / 208.9V / 0.24A / 48.63W / 调光 80%",
                nearest_point_ts: null,
                tag: "调光引起低电流",
                reason: "已自动消警。",
                trigger_points: [],
              },
            ],
          })}
          onClose={vi.fn()}
          onSendPrompt={vi.fn()}
          onArchive={vi.fn()}
          onRepair={vi.fn()}
        />
      </ToastProvider>,
    );
    const patrolDrawer = within(await screen.findByTestId("pole-patrol-drawer"));
    await patrolDrawer.findByText("① 未解除告警时间对照（2 条）");
    const timeline = within(patrolDrawer.getByTestId("patrol-event-timeline"));
    const simultaneous = timeline.getByRole("button", { name: /灯杆漏电触发/ }).closest("li")!;
    expect(simultaneous.querySelectorAll("time")).toHaveLength(1);
    expect(within(simultaneous).getByRole("button", { name: /欠流报警触发.*当前无新上报/ })).toBeVisible();
    expect(timeline.queryByRole("button", { name: /末次巡测/ })).toBeNull();
    fireEvent.click(timeline.getByRole("button", { name: /灯杆漏电刷新/ }));
    expect(patrolDrawer.getByText(/未匹配到对应采样/)).toBeVisible();
    expect(patrolDrawer.queryByTestId("patrol-cursor")).toBeNull();
    expect(patrolDrawer.getByText("当前无新上报（仍未解除）")).toBeVisible();
    expect(patrolDrawer.getByText("本时段已解除历史记录")).toBeVisible();
    expect(patrolDrawer.getByText("已解除")).toBeVisible();
    patrolView.unmount();

    const onPatrol = vi.fn();
    const topoData = normalizeTopology({
      streets: [{ street_id: "s1", street_name: "新兴北路", pole_count: 1, lamp_count: 1, open_rate_pct: 100 }],
      selected: { road: "新兴北路", cabinet_code: "07740046", pole_code: "新兴北路055", scope_mode: "road" },
      cabinets: [{ cabinet_id: "c46", cabinet_code: "0046", rtu_id: "r46", rtu_code: "07740046", name: "前进路", road: "新兴北路", lng: 111.55, lat: 24.41, status: "online", alarm_count: 0, cop_date: "2026-12-30 07:00:00" }],
      poles: [{
        pole_id: "lp055",
        pole_code: "新兴北路055",
        road: "新兴北路",
        cabinet_code: "07740046",
        lng: 111.55,
        lat: 24.41,
        status: "lit_alarm",
        is_lit: true,
        has_coplog: true,
        last_report_at: "2026-12-30 07:00:26",
        alarm_count: 1,
        alarm_names: ["灯杆漏电"],
        non_current_alarm_names: ["欠流报警"],
        voltage: 212.4,
        current_a: 0.28,
        power_w: 58.88,
        arms: [{
          alone_lamp_id: "arm055",
          effect: "主道灯",
          rated_w: 60,
          active_w: 58.88,
          voltage_v: 212.4,
          current_a: 0.28,
          switch_on: true,
          dimming: 100,
          alarm_names: "灯杆漏电",
          non_current_alarms: "欠流报警",
        }],
      }],
      causal_chain: { verdict_level: "isolated_lamp", verdict_title: "单灯告警", verdict_detail: "", nodes: [] },
    });
    const topoView = render(
      <ToastProvider>
        <TopologySpatialView
          data={topoData}
          loading={false}
          focus={null}
          focusSeq={0}
          onPatrol={onPatrol}
          onQuery={vi.fn()}
          onNavigateTab={vi.fn()}
          onSendPrompt={vi.fn()}
        />
      </ToastProvider>,
    );
    const nonCurrentBtn = screen.getByRole("button", { name: "历史未消除告警：欠流报警" });
    expect(nonCurrentBtn).toBeVisible();
    fireEvent.click(nonCurrentBtn);
    expect(onPatrol).toHaveBeenCalledWith({ pole_code: "新兴北路055", event: "欠流报警" });
    topoView.unmount();
  });

  it("queries real l_his_coplog last-lit records on demand and distinguishes micro-current snapshots", async () => {
    const requestMutation = vi.fn().mockImplementation(async (action: string, payload: Record<string, unknown>) => {
      if (action === "smartlight.canvas.pole_last_lit" && payload.lookback_days === 30) {
        return {
          pole_code: "示范路034",
          lookback_days: 30,
          scanned_days: 30,
          partial: false,
          arms: [
            {
              alone_lamp_id: "arm-main",
              effect: "主道灯",
              status: "lit",
              last_lit_at: "2026-12-26 21:30:12",
              last_lit_v: 234.6,
              last_lit_a: 0.39,
              last_lit_w: 87.8,
              last_lit_pf: 0.96,
              last_lit_dimming: 80,
              last_energized_at: "2026-12-26 21:30:12",
              max_voltage_v: 236.5,
              max_current_a: 0.41,
              sample_count: 100,
              valid_sample_count: 100,
              legacy_elecparam: null,
            },
            {
              alone_lamp_id: "arm-aux",
              effect: "辅道灯",
              status: "energized_no_load",
              last_lit_at: "",
              last_lit_v: null,
              last_lit_a: null,
              last_lit_w: null,
              last_lit_pf: null,
              last_lit_dimming: null,
              last_energized_at: "2027-01-01 06:00:00",
              max_voltage_v: 238.0,
              max_current_a: 0,
              sample_count: 100,
              valid_sample_count: 100,
              legacy_elecparam: { at: "2025-05-08 21:45:14", voltage_v: 242.8, current_a: 0.03, power_factor: 0.68 },
            },
          ],
        };
      }
      if (action === "smartlight.canvas.pole_last_lit" && payload.lookback_days === 90) {
        return {
          pole_code: "示范路034",
          lookback_days: 90,
          scanned_days: 90,
          partial: false,
          arms: [
            {
              alone_lamp_id: "arm-main",
              effect: "主道灯",
              status: "lit",
              last_lit_at: "2026-12-26 21:30:12",
              last_lit_v: 234.6,
              last_lit_a: 0.39,
              last_lit_w: 87.8,
              last_lit_pf: 0.96,
              last_lit_dimming: 80,
              last_energized_at: "2026-12-26 21:30:12",
              max_voltage_v: 236.5,
              max_current_a: 0.41,
              sample_count: 100,
              valid_sample_count: 100,
              legacy_elecparam: null,
            },
            {
              alone_lamp_id: "arm-aux",
              effect: "辅道灯",
              status: "no_valid_reading",
              last_lit_at: "",
              last_lit_v: null,
              last_lit_a: null,
              last_lit_w: null,
              last_lit_pf: null,
              last_lit_dimming: null,
              last_energized_at: "",
              max_voltage_v: null,
              max_current_a: null,
              sample_count: 0,
              valid_sample_count: 0,
              legacy_elecparam: { at: "2025-05-08 21:45:14", voltage_v: 242.8, current_a: 0.03, power_factor: 0.68 },
            },
          ],
        };
      }
      return {};
    });

    const topoData = normalizeTopology({
      selected: { road: "示范路", scope_mode: "road" },
      streets: [{ street_id: "s1", street_name: "示范路", pole_count: 1, lamp_count: 2, open_rate_pct: 0 }],
      cabinets: [{ cabinet_id: "c1", cabinet_code: "0004", rtu_code: "0004", name: "示范箱", road: "示范路", status: "online" }],
      poles: [{
        pole_id: "p34",
        pole_code: "示范路034",
        road: "示范路",
        cabinet_code: "0004",
        status: "unlit",
        sub_status: "invalid_reading",
        is_lit: false,
        voltage: 0,
        current_a: 0,
        power_w: 0,
        arms: [
          {
            alone_lamp_id: "arm-main",
            effect: "主道灯",
            rated_w: 150,
            active_w: 0,
            has_power_reading: false,
            switch_on: false,
            dimming: 0,
            legacy_elecparam: { at: "2025-05-08 21:45:14", voltage_v: 242.8, current_a: 0.41, power_factor: 0.96 },
          },
          {
            alone_lamp_id: "arm-aux",
            effect: "辅道灯",
            rated_w: 150,
            active_w: 0,
            has_power_reading: false,
            switch_on: false,
            dimming: 0,
            legacy_elecparam: { at: "2025-05-08 21:45:14", voltage_v: 242.8, current_a: 0.03, power_factor: 0.68 },
          },
        ],
      }],
      causal_chain: { verdict_level: "isolated_lamp", verdict_title: "单灯异常", verdict_detail: "", nodes: [] },
    });

    const view = render(
      <ToastProvider>
        <TopologySpatialView
          data={topoData}
          client={{ status: "open", requestMutation } as unknown as NanobotClient}
          loading={false}
          focus={null}
          focusSeq={0}
          onQuery={vi.fn()}
          onNavigateTab={vi.fn()}
          onSendPrompt={vi.fn()}
        />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByTestId("drawer-pole-row-示范路034"));
    expect(screen.queryByText(/早年电参快照/)).toBeNull();
    expect(screen.getAllByTestId("arm-query-last-lit-30d")).toHaveLength(2);
    expect(requestMutation).not.toHaveBeenCalled();

    fireEvent.click(screen.getAllByTestId("arm-query-last-lit-30d")[0]);
    expect(await screen.findByText(/最近一次亮灯时间（历史巡测）2026-12-26 21:30:12（234\.6V \/ 0\.39A \/ 87\.8W \/ 功率因数 0\.96）/)).toBeVisible();
    expect(screen.getByText(/近 30 天历史巡测有电但无电流/)).toBeVisible();

    fireEvent.click(screen.getByTestId("arm-expand-last-lit-90d"));
    expect(await screen.findByText(/近 90 天历史巡测无有效电压电流读数，无亮灯记录/)).toBeVisible();
    expect(requestMutation).toHaveBeenCalledWith("smartlight.canvas.pole_last_lit", { pole_code: "示范路034", lookback_days: 90 });
    view.unmount();
  });

  it("prevents inner scroll container jumping when clicking map container or cabinet pills", () => {
    const onSelectCabinet = vi.fn();
    const protoFocus = vi.spyOn(HTMLElement.prototype, "focus");
    const view = render(
      <LeafletMapCanvas
        layer="street"
        expanded={false}
        loading={false}
        showCables={false}
        fitTriggerKey="scroll-guard"
        flyTarget={null}
        cabinets={[{
          cabinet_id: "CAB-70", rtu_id: "RTU-70", rtu_code: "900070", cabinet_code: "0070", name: "建材批发市场对面",
          road: "示范西路", lng: 111.533, lat: 24.414, status: "downstream_warn", alarm_count: 0,
          downstream_poles: 99, downstream_faults: 9, cop_date: "2027-01-01 17:00:01",
        }]}
        poles={[{
          pole_id: "P-1", pole_code: "示范西路255", road: "示范西路", cabinet_code: "0070",
          lng: 111.532, lat: 24.415, status: "lit", is_lit: true,
          sub_status: "normal", alarm_count: 0, alarm_names: [],
          voltage: 230, current_a: 0.65, power_w: 148, arms: [],
        }]}
        selectedKind={null}
        selectedId=""
        onSelectLayer={vi.fn()}
        onToggleCables={vi.fn()}
        onToggleExpand={vi.fn()}
        onSelectPole={vi.fn()}
        onSelectCabinet={onSelectCabinet}
      />,
    );
    try {
      const mapEl = screen.getByTestId("slippy-map-viewport");
      protoFocus.mockClear();
      mapEl.focus();
      expect(protoFocus).toHaveBeenCalledWith({ preventScroll: true });

      const cabBtn = screen.getByTestId("map-cabinet-900070");
      protoFocus.mockClear();
      const down = new MouseEvent("mousedown", { bubbles: true, cancelable: true });
      cabBtn.dispatchEvent(down);
      expect(down.defaultPrevented).toBe(true);
      expect(protoFocus).toHaveBeenCalledWith({ preventScroll: true });

      fireEvent.click(cabBtn);
      expect(onSelectCabinet).toHaveBeenCalledTimes(1);
    } finally {
      protoFocus.mockRestore();
      view.unmount();
    }
  });
});
