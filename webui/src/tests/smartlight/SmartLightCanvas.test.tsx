import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import manifest from "../../../../nanobot/openui/generated/chat-library.json";
import {
  openUICapability,
  parseSmartLightCanvasFocus,
} from "../../../../packages/client-events/openui";
import { ThreadShell } from "../../components/thread/ThreadShell";
import { NanobotClient } from "../../lib/nanobot-client";
import { ClientProvider } from "../../providers/ClientProvider";
import {
  TILE_SIZE,
  buildSequentialCableRoutes,
  cabinetFillColor,
  computeAutoFitView,
  getPoleMarkerStyle,
  latToWorldPx,
  lngToWorldPx,
  worldPxToLat,
  worldPxToLng,
} from "../../smartlight/SlippyMapCanvas";
import { TopologySpatialView } from "../../smartlight/TopologySpatialView";
import type { CanvasTopologyResponse } from "../../smartlight/types";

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

function createFixtureRpcResponder() {
  let recoveredDisposed = false;
  let singleClusterDisposed = false;

  const buildAlarms = () => ({
    funnel: {
      raw_total: 1209,
      daytime_or_transient_filtered: 71,
      chronic_comm_offline: 398,
      self_recovered: 120,
      clustered_lamp_alarms: 446,
      active_clusters: singleClusterDisposed ? 65 : 66,
      isolated_faults: 100,
    },
    clusters: [
      {
        event_id: "CAB-07740084",
        kind: "cabinet",
        severity: "critical",
        title: "桃源路1#箱 (RTU 07740084) 支路1-2回路欠电流致下游111盏连片未亮",
        road: "桃源路",
        device_code: "07740084",
        raw_count: 53,
        evidence: "三相电压228V正常，支路1/2 relay_enabled=0 且电流0.0A",
        sample_poles: ["桃源路001", "桃源路002"],
        recovered: false,
        disposed: singleClusterDisposed,
        disposed_at: singleClusterDisposed ? "2026-12-26T06:00:00Z" : null,
      },
      {
        event_id: "REC-07740012",
        kind: "recovered",
        severity: "recovered",
        title: "八达路3#配电箱 瞬时相过压已自愈恢复",
        road: "八达路",
        device_code: "07740012",
        raw_count: 12,
        evidence: "00:00后电压稳定恢复至229V",
        sample_poles: [],
        recovered: true,
        disposed: recoveredDisposed,
        disposed_at: recoveredDisposed ? "2026-12-26T06:01:00Z" : null,
      },
    ],
  });

  return (action: string, payload: Record<string, unknown>): unknown => {
    switch (action) {
      case "smartlight.canvas.briefing":
        return {
          source_mode: "live",
          live_control: false,
          clock: {
            date: "2026-12-26",
            sunrise: "07:15",
            sunset: "17:53",
            is_daytime_cut: true,
          },
          scale: {
            roads: 99,
            cabinets: 131,
            rtus_total: 131,
            rtus_online: 128,
            rtus_offline: 1,
            rtus_disabled: 2,
            poles: 6276,
            lamps: 11454,
            rated_kw: 1227.05,
            active_plans: 31,
          },
          kpis: {
            open_rate_pct: 98.52,
            online_rate_pct: 91.1,
            report_date: "2026-12-25",
            raw_alarms: 1209,
            root_cause_clusters: 66,
            isolated_faults: 100,
            noise_reduction_pct: 86.3,
            saving_potential_kwh_month: 4860,
          },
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

      case "smartlight.canvas.topology":
        return {
          streets: [
            { street_id: "s1", street_name: "桃源路", pole_count: 116, lamp_count: 232, open_rate_pct: 0.0 },
            { street_id: "s2", street_name: "景观大道", pole_count: 262, lamp_count: 578, open_rate_pct: 99.1 },
          ],
          selected: {
            road: String(payload.road ?? "桃源路"),
            cabinet_code: String(payload.cabinet_code ?? "07740084"),
            search: String(payload.search ?? ""),
          },
          cabinets: [
            {
              cabinet_id: "cab-84",
              cabinet_code: "0084",
              rtu_id: "rtu-84",
              rtu_code: "07740084",
              name: "桃源路1#配电箱",
              road: "桃源路",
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
              road: "桃源路",
              cabinet_code: "07740084",
              lng: 111.556,
              lat: 24.416,
              status: "alarm",
              voltage: 225.8,
              current_a: 0.04,
              power_w: 8.59,
              arms: [
                { effect: "主道灯", rated_w: 220, active_w: 8.59, switch_on: true, dimming: 100 },
                { effect: "辅道灯", rated_w: 90, active_w: 88.2, switch_on: true, dimming: 100 },
              ],
            },
          ],
          causal_chain: {
            verdict_level: "cabinet_root_cause",
            verdict_title: "AI 判定：0084箱支路1-2未吸合致连片失电",
            verdict_detail: "三相进线228V正常，无需逐杆换灯，优先检修配电箱接触器",
            nodes: [
              { layer: "道路", title: "桃源路", subtitle: "116杆 / 亮灯率0%", status: "warn" },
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

      case "smartlight.canvas.control_sim": {
        const target = String(payload.target ?? "景观大道");
        const targetType = payload.target_type === "pole" ? "pole" : "street";
        const mainDim = typeof payload.main_dimming === "number" ? payload.main_dimming : 100;
        const auxDim = typeof payload.aux_dimming === "number" ? payload.aux_dimming : 50;
        return {
          targets: [
            { target_type: "street", value: "景观大道", label: "景观大道（262杆 / 578灯）", poles: 262, lamps: 578 },
            { target_type: "street", value: "潇贺大道西段", label: "潇贺大道西段（452杆 / 769灯）", poles: 452, lamps: 769 },
          ],
          selected_target: {
            target_type: targetType,
            target,
            poles: targetType === "pole" ? 1 : 262,
            main_lamps: targetType === "pole" ? 1 : 262,
            main_kw: targetType === "pole" ? 0.22 : 39.03,
            aux_lamps: targetType === "pole" ? 1 : 262,
            aux_kw: targetType === "pole" ? 0.09 : 38.97,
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
              message: "预演回执（实控开关未开启，未动现场电闸）",
              receipt_code: "HZ-REHEARSAL-8801",
              executed_at: 1_766_728_800,
              affected: 524,
            },
          };
        }
        return {
          stage: "reverted",
          message: "已解除临时控制，恢复按《4景观大道22点关辅道》自主运行",
        };
      }

      case "smartlight.canvas.alarms":
        return buildAlarms();

      case "smartlight.canvas.alarms_dispose":
        if (payload.recovered_only) {
          recoveredDisposed = true;
          return { disposed_count: 1, raw_archived: 12, alarms: buildAlarms() };
        }
        singleClusterDisposed = true;
        return { disposed_count: 1, raw_archived: 53, alarms: buildAlarms() };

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
          ],
          health_cards: [
            {
              node: "power_deviation",
              title: "满亮有功功率严重偏离额定值",
              count: 48,
              severity: "high",
              summary: "如爱莲西路001额定220W实测8.59W，疑似驱动老化",
            },
          ],
          health_detail:
            payload.health_node === "power_deviation"
              ? {
                  node: "power_deviation",
                  title: "满亮有功功率严重偏离额定值明细",
                  columns: ["杆号", "道路", "额定功率W", "实测功率W"],
                  rows: [{ 杆号: "爱莲西路001", 道路: "爱莲西路", 额定功率W: 220, 实测功率W: 8.59 }],
                }
              : null,
        };

      case "smartlight.canvas.export_xlsx":
        return {
          filename:
            payload.kind === "subhealth_sheet"
              ? "贺州照明亚健康整改台账_2026-12-26.xlsx"
              : "贺州照明现场抢修单_2026-12-26.xlsx",
          mime_type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
          // Valid "PK\x03\x04" zip magic header in base64: UEsDBA==
          base64: "UEsDBA==",
          row_count: 18,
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

describe("SmartLightCanvasPane 5-Tab Split-Pane Workspace", () => {
  it("defaults open on desktop without setting data-preview-open, renders all 5 tabs, 2-step control rehearsal, alarm disposal, and Excel Blob export", async () => {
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

    const view = render(
      <ClientProvider client={client} token="tok">
        <ThreadShell session={session} title="智慧照明值班" onToggleSidebar={() => {}} />
      </ClientProvider>,
    );

    try {
      // Docked pane defaults open on >=1024px and MUST NOT set data-preview-open on .thread-preview-layout
      const pane = await screen.findByTestId("smartlight-canvas-pane");
      expect(pane).toBeVisible();
      const previewSection = view.container.querySelector(".thread-preview-layout");
      expect(previewSection).not.toHaveAttribute("data-preview-open");

      // Header badges: Hezhou scale + daytime cut + rehearsal mode
      await waitFor(() =>
        expect(screen.getByTestId("smartlight-scale-badge")).toHaveTextContent("99路 / 131箱 / 6,276杆"),
      );
      expect(screen.getByTestId("smartlight-clock-badge")).toHaveTextContent("白天断电静默期");
      expect(screen.getByTestId("smartlight-mode-badge")).toHaveTextContent("真实数据·安全预演");

      // TAB 1: BriefingView — insights & navigation + AI prompt
      const criticalInsight = await screen.findByTestId("briefing-insight-critical");
      fireEvent.click(within(criticalInsight).getByRole("button", { name: /让小羲研判/ }));
      await waitFor(() =>
        expect(
          socket.sent.some(
            (f) => f.type === "message" && String(f.content).includes("帮我排查桃源路昨晚为什么大面积不亮"),
          ),
        ).toBe(true),
      );

      // Should have navigated to TAB 2: TopologySpatialView
      await screen.findByTestId("smartlight-view-topology");
      await waitFor(() =>
        expect(screen.getByTestId("topology-causal-chain")).toHaveTextContent("0084箱支路1-2未吸合"),
      );

      // Click pole circle on spatial vector SVG -> Dual-Arm Electrical Inspector
      const poleNode = await screen.findByTestId("map-pole-爱莲西路001");
      fireEvent.click(poleNode);
      const inspector = screen.getByTestId("topology-inspector-card");
      expect(inspector).toHaveTextContent("爱莲西路001");
      expect(inspector).toHaveTextContent("主道灯（额定 220W）");
      expect(inspector).toHaveTextContent("实测 8.6W");

      // Jump from Pole Inspector -> TAB 3: ControlSimulatorView
      fireEvent.click(within(inspector).getByRole("button", { name: /送入控灯沙盘/ }));
      await screen.findByTestId("smartlight-view-control");
      await waitFor(() =>
        expect(screen.getByText(/🔒 支路6 24h外接电保护/)).toBeInTheDocument(),
      );
      expect(screen.getByTestId("control-savings-readout")).toHaveTextContent("142.5 kWh");

      // Uncheck main arm -> shows dual-arm anti-misoperation lock
      const mainCheckbox = screen.getByRole("checkbox", { name: "勾选控制主道灯" });
      fireEvent.click(mainCheckbox);
      expect(screen.getByText("🔒 未勾选保持原状防误关")).toBeInTheDocument();

      // 2-step control rehearsal: ① 预览影响范围 -> ② 确认执行 -> 预演回执 -> ↺ 解除临时控制
      fireEvent.click(screen.getByRole("button", { name: "① 预览影响范围" }));
      const confirmBtn = await screen.findByRole("button", { name: "② 确认执行" });
      expect(screen.getByTestId("control-confirm-gate")).toHaveTextContent("524 项受控目标");

      fireEvent.click(confirmBtn);
      await waitFor(() =>
        expect(screen.getByTestId("control-confirm-gate")).toHaveTextContent(
          "预演回执（实控开关未开启，未动现场电闸）",
        ),
      );
      expect(screen.getByTestId("control-confirm-gate")).toHaveTextContent("HZ-REHEARSAL-8801");

      fireEvent.click(screen.getByRole("button", { name: /解除临时控制/ }));
      await screen.findByRole("button", { name: "① 预览影响范围" });

      // TAB 4: AlarmsFunnelView — 4-stage funnel, disposal, and .xlsx export
      fireEvent.click(screen.getByTestId("smartlight-tab-alarms"));
      await screen.findByTestId("smartlight-view-alarms");
      await waitFor(() =>
        expect(screen.getByTestId("alarms-funnel-cards")).toHaveTextContent("1,209 条"),
      );
      expect(screen.getByTestId("alarms-funnel-cards")).toHaveTextContent("66 起根因包");

      // Single cluster disposal
      const cabCluster = await screen.findByTestId("alarm-cluster-CAB-07740084");
      fireEvent.click(within(cabCluster).getByRole("button", { name: "标记已处置" }));
      await waitFor(() => expect(cabCluster).toHaveTextContent("✓ 已处置归档"));

      // Batch dispose recovered
      fireEvent.click(screen.getByRole("button", { name: /批量消警已恢复项/ }));
      await waitFor(() =>
        expect(screen.getByTestId("alarm-cluster-REC-07740012")).toHaveTextContent("✓ 已处置归档"),
      );

      // Export repair sheet Excel (.xlsx Blob download)
      fireEvent.click(screen.getByRole("button", { name: /导出 Excel 现场抢修单/ }));
      await waitFor(() => expect(createObjectURL).toHaveBeenCalledTimes(1));
      const downloadedBlob = createObjectURL.mock.calls[0]?.[0] as Blob;
      expect(downloadedBlob).toBeInstanceOf(Blob);
      expect(downloadedBlob.size).toBe(4); // "PK\x03\x04"
      expect(anchorClick).toHaveBeenCalledTimes(1);

      // TAB 5: EnergyAuditView — toggleable charts + inline :5100 health_detail + subhealth Excel export
      fireEvent.click(screen.getByTestId("smartlight-tab-audit"));
      await screen.findByTestId("smartlight-view-audit");
      await waitFor(() => expect(screen.getByText(/桃源路（116杆）/)).toBeInTheDocument());

      fireEvent.click(screen.getByRole("button", { name: "配电箱日用电异动稽核" }));
      await waitFor(() => expect(screen.getByText(/07740046 前进路1#箱/)).toBeInTheDocument());

      const healthCard = await screen.findByTestId("health-card-power_deviation");
      fireEvent.click(healthCard);
      const detailPanel = await screen.findByTestId("health-detail-panel");
      expect(detailPanel).toHaveTextContent("爱莲西路001");
      expect(detailPanel).toHaveTextContent("8.59");

      fireEvent.click(within(detailPanel).getByRole("button", { name: "导出整改台账 Excel" }));
      await waitFor(() => expect(createObjectURL).toHaveBeenCalledTimes(2));
      expect(revokeObjectURL).not.toThrow();
    } finally {
      view.unmount();
      client.close();
    }
  });

  it("auto-opens and focuses the target tab when smartlight.canvas_focus arrives for the active chatId", async () => {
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
        <ThreadShell session={session} title="联动测试" onToggleSidebar={() => {}} />
      </ClientProvider>,
    );

    try {
      await screen.findByTestId("smartlight-canvas-pane");

      // Collapse canvas via header toggle
      fireEvent.click(screen.getByTestId("smartlight-canvas-toggle"));
      expect(screen.queryByTestId("smartlight-canvas-pane")).toBeNull();

      // Push smartlight.canvas_focus for a DIFFERENT chat -> stays closed
      act(() => {
        socket.push({
          event: "smartlight.canvas_focus",
          chat_id: "other-chat-999",
          tab: "alarms",
          focus: { road: "八达路" },
          turn_id: "t-other",
        });
      });
      expect(screen.queryByTestId("smartlight-canvas-pane")).toBeNull();

      // Push smartlight.canvas_focus for ACTIVE chat -> auto-opens on target tab with sync pill!
      act(() => {
        socket.push({
          event: "smartlight.canvas_focus",
          chat_id: "hz-chat-1",
          tab: "topology",
          focus: { road: "桃源路", cabinet_code: "07740084" },
          turn_id: "t-active",
        });
      });

      await screen.findByTestId("smartlight-canvas-pane");
      await screen.findByTestId("smartlight-view-topology");
      expect(screen.getByTestId("smartlight-ai-synced-pill")).toBeInTheDocument();
    } finally {
      view.unmount();
      client.close();
    }
  });

  it("uses compact header pill + Sheet drawer on mobile (<1024px) without hiding chat conversation", async () => {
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
      // Docked pane is not mounted on <1024px; toggle pill is visible
      expect(screen.queryByTestId("smartlight-canvas-pane")).toBeNull();
      const toggleBtn = await screen.findByTestId("smartlight-canvas-toggle");

      // Server-push focus shows unread pulse badge on mobile pill
      act(() => {
        socket.push({
          event: "smartlight.canvas_focus",
          chat_id: "hz-chat-1",
          tab: "alarms",
          focus: { road: "桃源路" },
        });
      });
      expect(await screen.findByTestId("smartlight-canvas-pulse")).toBeInTheDocument();

      // Clicking toggle pill opens the Sheet drawer on the focused tab
      fireEvent.click(toggleBtn);
      expect(await screen.findByTestId("smartlight-view-alarms")).toBeInTheDocument();
    } finally {
      view.unmount();
      client.close();
    }
  });
});

describe("TopologySpatialView Web Mercator GIS Slippy Map", () => {
  function makeCorridorTopology(poleCount = 2): CanvasTopologyResponse {
    const poles = Array.from({ length: poleCount }, (_, idx) => ({
      pole_id: `p-${idx + 1}`,
      pole_code: idx === 0 ? "爱莲西路001" : `潇贺大道西段${String(idx + 1).padStart(3, "0")}`,
      road: poleCount > 10 ? "潇贺大道西段" : "桃源路",
      cabinet_code: "07740084",
      lng: 111.52 + idx * 0.00012,
      lat: 24.405 + idx * 0.00005,
      status: idx === 0 ? ("alarm" as const) : ("lit" as const),
      voltage: 226.4,
      current_a: 0.68,
      power_w: idx === 0 ? 8.59 : 150.0,
      arms: [
        { effect: "主道灯", rated_w: 150, active_w: idx === 0 ? 8.59 : 148.5, switch_on: true, dimming: 100 },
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
        {
          cabinet_id: "cab-85",
          cabinet_code: "0085",
          rtu_id: "rtu-85",
          rtu_code: "07740085",
          name: "潇贺大道2#配电箱",
          road: "潇贺大道西段",
          lng: 111.558,
          lat: 24.418,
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

  it("computes exact Web Mercator EPSG:3857 tile coordinates for Hezhou GCJ-02 points", () => {
    const wx = lngToWorldPx(111.552, 15);
    const wy = latToWorldPx(24.413, 15);
    expect(Math.floor(wx / TILE_SIZE)).toBe(26537);
    expect(Math.floor(wy / TILE_SIZE)).toBe(14091);
    expect(worldPxToLng(wx, 15)).toBeCloseTo(111.552, 6);
    expect(worldPxToLat(wy, 15)).toBeCloseTo(24.413, 6);

    const topo = makeCorridorTopology(2);
    const fit = computeAutoFitView(topo.cabinets, topo.poles, 640, 300);
    expect(fit.zoom).toBeGreaterThanOrEqual(12);
    expect(fit.zoom).toBeLessThanOrEqual(18);
  });

  it("switches 街道图 / 卫星图 / 矢量图, toggles 展开大图, handles + / - / 复位 & drag-pan vs <5px marker clicks, and falls back offline", async () => {
    const onQuery = vi.fn();
    const onNavigateTab = vi.fn();
    const onSendPrompt = vi.fn();

    const view = render(
      <TopologySpatialView
        data={makeCorridorTopology(2)}
        loading={false}
        focus={null}
        focusSeq={0}
        onQuery={onQuery}
        onNavigateTab={onNavigateTab}
        onSendPrompt={onSendPrompt}
      />,
    );

    try {
      const viewport = screen.getByTestId("slippy-map-viewport");
      const streetBtn = screen.getByTestId("map-layer-street");
      const satBtn = screen.getByTestId("map-layer-satellite");
      const vecBtn = screen.getByTestId("map-layer-vector");

      // Default layer is street (高德街道底图) with referrerPolicy="no-referrer" 256x256 tiles
      expect(streetBtn).toHaveAttribute("aria-pressed", "true");
      expect(viewport).toHaveAttribute("data-map-layer", "street");
      const streetTiles = viewport.querySelectorAll('img[data-tile-role="base"]');
      expect(streetTiles.length).toBeGreaterThan(0);
      expect(streetTiles[0]).toHaveAttribute("referrerpolicy", "no-referrer");
      expect(streetTiles[0]?.getAttribute("src")).toMatch(/wprd0[1-4]\.is\.autonavi\.com\/appmaptile\?lang=zh_cn&size=1&style=7/);

      // Switch to 卫星图 -> renders both satellite base (style=6) and road label overlay (style=8)
      fireEvent.click(satBtn);
      expect(satBtn).toHaveAttribute("aria-pressed", "true");
      expect(viewport).toHaveAttribute("data-map-layer", "satellite");
      const satBaseTiles = viewport.querySelectorAll('img[data-tile-role="base"]');
      const satOverlayTiles = viewport.querySelectorAll('img[data-tile-role="overlay"]');
      expect(satBaseTiles.length).toBeGreaterThan(0);
      expect(satOverlayTiles.length).toBe(satBaseTiles.length);
      expect(satBaseTiles[0]?.getAttribute("src")).toMatch(/webst0[1-4]\.is\.autonavi\.com\/appmaptile\?style=6/);
      expect(satOverlayTiles[0]?.getAttribute("src")).toMatch(/webst0[1-4]\.is\.autonavi\.com\/appmaptile\?style=8/);

      // Switch to 矢量图 -> zero external tile images
      fireEvent.click(vecBtn);
      expect(vecBtn).toHaveAttribute("aria-pressed", "true");
      expect(viewport.querySelectorAll("img").length).toBe(0);

      // Switch back to 街道图 and test 展开大图 / 收起 toggle
      fireEvent.click(streetBtn);
      const mapCard = screen.getByTestId("topology-map-card");
      const expandBtn = screen.getByTestId("map-expand-toggle");
      expect(mapCard.className).toContain("xl:col-span-7");
      expect(viewport.style.height).toBe("300px");

      fireEvent.click(expandBtn);
      expect(expandBtn).toHaveTextContent("收起");
      expect(mapCard.className).toContain("xl:col-span-12");
      expect(viewport.style.height).toBe("420px");

      fireEvent.click(expandBtn);
      expect(expandBtn).toHaveTextContent("展开大图");
      expect(viewport.style.height).toBe("300px");

      // Zoom + / - / 复位 controls
      const zoomIndicator = screen.getByTestId("map-zoom-indicator");
      const initialZoom = Number(zoomIndicator.textContent?.replace("Z", ""));
      fireEvent.click(screen.getByTestId("map-zoom-in"));
      expect(zoomIndicator).toHaveTextContent(`Z${Math.min(18, initialZoom + 1)}`);

      fireEvent.click(screen.getByTestId("map-zoom-out"));
      fireEvent.click(screen.getByTestId("map-zoom-out"));
      expect(zoomIndicator).toHaveTextContent(`Z${Math.max(11, initialZoom - 1)}`);

      fireEvent.click(screen.getByTestId("map-zoom-reset"));
      expect(zoomIndicator).toHaveTextContent(`Z${initialZoom}`);

      // Clicking cabinet marker (<5px) updates inspector and queries cabinet topology
      fireEvent.click(screen.getByTestId("map-cabinet-07740085"));
      expect(screen.getByTestId("topology-inspector-card")).toHaveTextContent("潇贺大道2#配电箱");
      expect(onQuery).toHaveBeenCalledWith(
        expect.objectContaining({ cabinet_code: "07740085" }),
      );

      // Dragging >= 5px pans map without selecting pole marker; clicking pole (<5px) selects pole
      fireEvent.pointerDown(viewport, { button: 0, pointerId: 1, clientX: 200, clientY: 150 });
      fireEvent.pointerMove(viewport, { pointerId: 1, clientX: 245, clientY: 175 });
      fireEvent.pointerUp(viewport, { pointerId: 1, clientX: 245, clientY: 175 });
      await new Promise((r) => setTimeout(r, 5));

      fireEvent.click(screen.getByTestId("map-pole-爱莲西路001"));
      expect(screen.getByTestId("topology-inspector-card")).toHaveTextContent("爱莲西路001");

      // Searching a specific pole zooms in to Z17
      const searchInput = screen.getByLabelText("搜索道路或设备编码");
      fireEvent.change(searchInput, { target: { value: "爱莲西路001" } });
      fireEvent.submit(searchInput.closest("form")!);
      expect(zoomIndicator).toHaveTextContent("Z17");

      // Offline fallback ONLY when ALL base tiles in the batch error out
      const currentBaseImgs = Array.from(viewport.querySelectorAll('img[data-tile-role="base"]'));
      expect(currentBaseImgs.length).toBeGreaterThan(1);
      // Partial error (1 tile) must NOT fallback
      fireEvent.error(currentBaseImgs[0]!);
      expect(viewport).toHaveAttribute("data-map-layer", "street");
      expect(screen.queryByTestId("map-offline-fallback-notice")).toBeNull();

      // Remaining tiles error -> batch fails -> automatic fallback to vector with notice
      for (const img of currentBaseImgs.slice(1)) {
        fireEvent.error(img);
      }
      await waitFor(() => expect(viewport).toHaveAttribute("data-map-layer", "vector"));
      expect(screen.getByTestId("map-offline-fallback-notice")).toBeInTheDocument();
    } finally {
      view.unmount();
    }
  });

  it("renders all 452 poles on long corridors like 潇贺大道西段 without truncating at 220", () => {
    const view = render(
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
    try {
      const svg = screen.getByTestId("topology-spatial-svg");
      const renderedPoles = svg.querySelectorAll('[data-testid^="map-pole-"]');
      expect(renderedPoles.length).toBe(452);
      expect(screen.getByTestId("map-pole-潇贺大道西段452")).toBeInTheDocument();
    } finally {
      view.unmount();
    }
  });

  it("renders 3-tier cabinet colors on 江北路, scopes 9-layer diagnosis to clicked healthy 0120 without map jump, and resets to road summary", () => {
    expect(cabinetFillColor("online")).toBe("#2563eb");
    expect(cabinetFillColor("downstream_warn")).toBe("#d97706");
    expect(cabinetFillColor("alarm")).toBe("#dc2626");
    expect(cabinetFillColor("offline")).toBe("#dc2626");
    expect(cabinetFillColor("disabled")).toBe("#64748b");

    const jiangbeiCabinets: CanvasTopologyResponse["cabinets"] = [
      {
        cabinet_id: "cab-0021",
        cabinet_code: "0021",
        rtu_id: "rtu-0021",
        rtu_code: "07740021",
        name: "贺州大道3#土地局门口",
        road: "贺州大道",
        lng: 111.5512,
        lat: 24.4118,
        status: "downstream_warn",
        u_a: 229.4,
        u_b: 228.9,
        u_c: 229.1,
        i_a: 8.4,
        i_b: 7.9,
        i_c: 8.1,
        alarm_count: 0,
        cop_date: "2026-12-26 13:20:00",
        downstream_poles: 67,
        downstream_faults: 6,
      },
      {
        cabinet_id: "cab-0085",
        cabinet_code: "0085",
        rtu_id: "rtu-0085",
        rtu_code: "07740085",
        name: "江北路2#贺州税务局",
        road: "江北路",
        lng: 111.5535,
        lat: 24.4132,
        status: "alarm",
        u_a: 228.7,
        u_b: 228.5,
        u_c: 228.4,
        i_a: 0.0,
        i_b: 6.2,
        i_c: 0.0,
        alarm_count: 1,
        cop_date: "2026-12-26 13:21:00",
        downstream_poles: 93,
        downstream_faults: 60,
      },
      {
        cabinet_id: "cab-0120",
        cabinet_code: "0120",
        rtu_id: "rtu-0120",
        rtu_code: "07740120",
        name: "利群巷（人民路交口）",
        road: "江北路",
        lng: 111.5561,
        lat: 24.4148,
        status: "online",
        u_a: 238.0,
        u_b: 237.0,
        u_c: 237.4,
        i_a: 0.0,
        i_b: 0.0,
        i_c: 0.0,
        alarm_count: 0,
        cop_date: "2026-12-26 13:22:00",
        downstream_poles: 0,
        downstream_faults: 0,
      },
    ];

    const jiangbeiPoles: CanvasTopologyResponse["poles"] = [
      {
        pole_id: "p-jb-085",
        pole_code: "江北路085",
        road: "江北路",
        cabinet_code: "07740085",
        lng: 111.5539,
        lat: 24.4135,
        status: "alarm",
        voltage: 0,
        current_a: 0,
        power_w: 0,
        arms: [{ effect: "主道灯", rated_w: 120, active_w: 0, switch_on: false, dimming: 0 }],
      },
    ];

    const roadWideData: CanvasTopologyResponse = {
      streets: [{ street_id: "st-jb", street_name: "江北路", pole_count: 253, lamp_count: 480, open_rate_pct: 62.5 }],
      selected: { road: "江北路", cabinet_code: "", search: "" },
      cabinets: jiangbeiCabinets,
      poles: jiangbeiPoles,
      causal_chain: {
        verdict_level: "cabinet_root_cause",
        verdict_title: "配电箱/支路级连片根因：江北路 2条供电回路断路/欠流（回路断路）",
        verdict_detail: "下游 60 杆未亮/告警收敛至上游配电箱（RTU 07740085）",
        scope: "road",
        focus_cabinet_code: "07740085",
        nodes: [
          { layer: "1. 道路走廊", title: "江北路", subtitle: "纳管 253 杆", status: "fault" },
          { layer: "2. 配电控制箱", title: "江北路2#贺州税务局", subtitle: "主责箱号 0085", status: "warn" },
          { layer: "3. 智能终端 RTU", title: "RTU 07740085", subtitle: "在线 / A相 228.7V", status: "warn" },
          { layer: "4. 接触器支路", title: "共 3 路接触器支路", subtitle: "常规支路正常", status: "ok" },
          { layer: "5. 路灯开关组", title: "开关组 3 组", subtitle: "映射完整", status: "warn" },
          { layer: "6. 供电回路", title: "监测回路 9 条", subtitle: "回路断路", status: "fault" },
          { layer: "7. 照明灯杆", title: "下游灯杆 75 杆", subtitle: "异常/未亮 60 杆", status: "fault" },
          { layer: "8. 单灯控制器", title: "单灯控制器 75 台", subtitle: "白天断电静默期", status: "warn" },
          { layer: "9. 双臂灯具光源", title: "主/辅道灯具 120 盏", subtitle: "活跃单灯硬件告警 58 处", status: "fault" },
        ],
      },
    };

    const scoped0120Data: CanvasTopologyResponse = {
      ...roadWideData,
      selected: { road: "江北路", cabinet_code: "07740120", search: "" },
      causal_chain: {
        verdict_level: "healthy",
        verdict_title: "该配电箱运行正常：0120 利群巷（人民路交口） RTU 在线、三相电压正常、0 告警",
        verdict_detail: "该配电箱运行正常：RTU 在线、三相电压正常、0 告警（台账未挂载单灯控制器灯杆）",
        scope: "cabinet",
        focus_cabinet_code: "07740120",
        nodes: Array.from({ length: 9 }, (_, i) => ({
          layer: `${i + 1}. 层级`,
          title: i === 1 ? "利群巷（人民路交口）" : i === 2 ? "RTU 07740120" : "运行正常",
          subtitle: "0 告警",
          status: "ok" as const,
        })),
      },
    };

    const onQuery = vi.fn();
    const view = render(
      <TopologySpatialView
        data={roadWideData}
        loading={false}
        focus={null}
        focusSeq={0}
        onQuery={onQuery}
        onNavigateTab={() => {}}
        onSendPrompt={() => {}}
      />,
    );

    try {
      // 3-tier map legend + 3 distinct cabinet marker fill colors
      const mapCard = screen.getByTestId("topology-map-card");
      expect(mapCard).toHaveTextContent("配电箱及下游正常");
      expect(mapCard).toHaveTextContent("箱体正常·下游单灯异常");
      expect(mapCard).toHaveTextContent("配电箱自身告警/离线");

      const pin0021 = screen.getByTestId("map-cabinet-07740021");
      const pin0085 = screen.getByTestId("map-cabinet-07740085");
      const pin0120 = screen.getByTestId("map-cabinet-07740120");
      expect(Array.from(pin0021.querySelectorAll("rect")).at(-1)?.getAttribute("fill")).toBe("#d97706");
      expect(pin0085.querySelectorAll("rect").length).toBe(2); // Selected halo ring + badge rect!
      expect(Array.from(pin0085.querySelectorAll("rect")).at(-1)?.getAttribute("fill")).toBe("#dc2626");
      expect(Array.from(pin0120.querySelectorAll("rect")).at(-1)?.getAttribute("fill")).toBe("#2563eb");

      // Road load with no cabinet_code defaults inspector to causal_chain.focus_cabinet_code (0085, not 0021!)
      expect(screen.getByTestId("topology-inspector-card")).toHaveTextContent("江北路2#贺州税务局");
      expect(screen.getByTestId("topology-causal-scope-pill")).toHaveTextContent("当前诊断范围：江北路（全段汇总 3箱）");

      // Zoom in manually, then click blue 0120 -> queries { road: "江北路", cabinet_code: "07740120" } WITHOUT resetting zoom!
      const zoomIndicator = screen.getByTestId("map-zoom-indicator");
      fireEvent.click(screen.getByTestId("map-zoom-in"));
      const userZoomText = zoomIndicator.textContent;

      fireEvent.click(pin0120);
      expect(onQuery).toHaveBeenCalledWith({ road: "江北路", cabinet_code: "07740120" });

      view.rerender(
        <TopologySpatialView
          data={scoped0120Data}
          loading={false}
          focus={null}
          focusSeq={0}
          onQuery={onQuery}
          onNavigateTab={() => {}}
          onSendPrompt={() => {}}
        />,
      );

      // Zoom stays preserved; all 3 road cabinets remain on map; inspector & 9-layer chain strictly show healthy 0120!
      expect(screen.getByTestId("map-zoom-indicator").textContent).toBe(userZoomText);
      expect(screen.getByTestId("map-cabinet-07740085")).toBeInTheDocument();
      expect(screen.getByTestId("map-cabinet-07740021")).toBeInTheDocument();
      expect(screen.getByTestId("map-cabinet-07740120")).toBeInTheDocument();

      const inspector = screen.getByTestId("topology-inspector-card");
      expect(inspector).toHaveTextContent("利群巷（人民路交口）");
      expect(inspector).toHaveTextContent("在线正常");
      expect(inspector).toHaveTextContent("0 杆（台账未挂载单灯控制器灯杆）");

      const causalChain = screen.getByTestId("topology-causal-chain");
      expect(screen.getByTestId("topology-causal-scope-pill")).toHaveTextContent(
        "当前诊断范围：0120 利群巷（人民路交口）（单箱）",
      );
      expect(causalChain).toHaveTextContent("该配电箱运行正常");
      expect(causalChain).not.toHaveTextContent("0085");
      expect(causalChain.querySelectorAll(".border-destructive").length).toBe(0);

      // Clicking [查看江北路全段汇总] clears cabinet_code without jumping zoom
      fireEvent.click(screen.getByTestId("topology-scope-reset-road"));
      expect(onQuery).toHaveBeenLastCalledWith({ road: "江北路", search: undefined });
      expect(screen.getByTestId("map-zoom-indicator").textContent).toBe(userZoomText);
    } finally {
      view.unmount();
    }
  });

  it("eliminates radial spiderweb lines on 永丰路 (132 poles + 3.9km cabinet 0117), zooms straight to Z16, toggles 走线, and jumps via distant cabinet chip", () => {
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
        status: "daytime_off" as const,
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
          road: "爱莲湖公园",
          lng: 111.574886,
          lat: 24.408378,
          status: "online",
          u_a: 231.2,
          u_b: 230.8,
          u_c: 231.0,
          i_a: 0,
          i_b: 0,
          i_c: 0,
          alarm_count: 0,
          cop_date: "2026-12-26 13:20:00",
          downstream_poles: 132,
          downstream_faults: 0,
        },
      ],
      poles: yongfengPoles,
      causal_chain: {
        verdict_level: "daytime_cut",
        verdict_title: "白天断电静默期：永丰路昨晚 132/132 杆正常点亮",
        verdict_detail: "当前处于常规分闸断电时段",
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
      // 1) Auto-fit ignores 3.9km distant cabinet 0117 (>800m) and zooms straight into Z16 on 永丰路!
      const zoomIndicator = screen.getByTestId("map-zoom-indicator");
      expect(zoomIndicator).toHaveTextContent("Z16");

      const svg = screen.getByTestId("topology-spatial-svg");
      // ZERO radial lines and ZERO cross-city lead-in lines (>600m)!
      expect(svg.querySelectorAll("line").length).toBe(0);
      expect(screen.queryByTestId("map-leadin-07740117")).toBeNull();

      // Clean sequential road-following cable polyline is rendered by default (1.8px, opacity 0.65)
      const polylines = screen.getAllByTestId("map-cable-polyline");
      expect(polylines.length).toBeGreaterThanOrEqual(1);
      expect(polylines[0]).toHaveAttribute("stroke-width", "1.8");
      expect(polylines[0]).toHaveAttribute("stroke-opacity", "0.65");

      // 132 crisp Z16 pole markers (r = 5.5, stroke-width = 1.3)
      const pole001 = screen.getByTestId("map-pole-永丰路001");
      const poleCircle = pole001.querySelector("circle");
      expect(poleCircle).toHaveAttribute("r", "5.5");
      expect(poleCircle).toHaveAttribute("stroke-width", "1.3");

      // 2) Distant cabinet chip is displayed with exact 3.9km message
      const distantChip = screen.getByTestId("map-distant-cabinet-chip");
      expect(distantChip).toHaveTextContent(
        "⚡ 关联配电箱 0117 距本路段 3.9km（跨片区台账关联，点此跳转查看配电箱位置）",
      );

      // 3) Toggle [走线] pill OFF -> hides all polylines (仅看点位), click again -> restores polylines
      const cablesToggle = screen.getByTestId("map-cables-toggle");
      expect(cablesToggle).toHaveAttribute("aria-pressed", "true");
      fireEvent.click(cablesToggle);
      expect(cablesToggle).toHaveAttribute("aria-pressed", "false");
      expect(cablesToggle).toHaveTextContent("仅看点位");
      expect(screen.queryAllByTestId("map-cable-polyline").length).toBe(0);

      fireEvent.click(cablesToggle);
      expect(cablesToggle).toHaveAttribute("aria-pressed", "true");
      expect(screen.getAllByTestId("map-cable-polyline").length).toBeGreaterThanOrEqual(1);

      // 4) Zoom in to Z17 -> r = 6.5, stroke-width = 1.5 + non-overlapping (>=44px) compact pole suffix labels!
      fireEvent.click(screen.getByTestId("map-zoom-in"));
      expect(zoomIndicator).toHaveTextContent("Z17");
      expect(screen.getByTestId("map-pole-永丰路001").querySelector("circle")).toHaveAttribute("r", "6.5");
      const labelsLayer = screen.getByTestId("map-pole-labels-layer");
      const labelTexts = Array.from(labelsLayer.querySelectorAll("text"));
      expect(labelTexts.length).toBeGreaterThan(0);
      expect(labelTexts.length).toBeLessThan(yongfengPoles.length);
      for (let i = 0; i < labelTexts.length; i += 1) {
        for (let j = i + 1; j < labelTexts.length; j += 1) {
          const xi = Number(labelTexts[i]!.getAttribute("x"));
          const yi = Number(labelTexts[i]!.getAttribute("y"));
          const xj = Number(labelTexts[j]!.getAttribute("x"));
          const yj = Number(labelTexts[j]!.getAttribute("y"));
          expect(Math.hypot(xi - xj, yi - yj)).toBeGreaterThanOrEqual(43.9);
        }
      }

      // 5) Clicking distant cabinet chip jumps to 0117 at Z17, and clicking again returns to Z16 on 永丰路!
      fireEvent.click(distantChip);
      expect(zoomIndicator).toHaveTextContent("Z17");
      expect(onQuery).toHaveBeenCalledWith({ road: "永丰路", cabinet_code: "07740117" });
      expect(distantChip).toHaveTextContent("返回本路段灯杆");

      fireEvent.click(distantChip);
      expect(zoomIndicator).toHaveTextContent("Z16");
    } finally {
      view.unmount();
    }
  });

  it("breaks cable polylines across >160m gaps, draws 1 dashed lead-in when <=600m, dims sibling cabinet poles to 0.35, and reports unmapped (0,0) poles honestly", () => {
    // Verify zoom-adaptive marker sizing ladder
    expect(getPoleMarkerStyle(12)).toEqual({ r: 3, strokeWidth: 0.7 });
    expect(getPoleMarkerStyle(13)).toEqual({ r: 3, strokeWidth: 0.7 });
    expect(getPoleMarkerStyle(14)).toEqual({ r: 3.8, strokeWidth: 0.9 });
    expect(getPoleMarkerStyle(15)).toEqual({ r: 4.6, strokeWidth: 1.1 });
    expect(getPoleMarkerStyle(16)).toEqual({ r: 5.5, strokeWidth: 1.3 });
    expect(getPoleMarkerStyle(17)).toEqual({ r: 6.5, strokeWidth: 1.5 });
    expect(getPoleMarkerStyle(18)).toEqual({ r: 6.5, strokeWidth: 1.5 });

    const multiSegData: CanvasTopologyResponse = {
      streets: [{ street_id: "st-jb", street_name: "江北路", pole_count: 6, lamp_count: 12, open_rate_pct: 80 }],
      selected: { road: "江北路", cabinet_code: "07740085", search: "" },
      cabinets: [
        {
          cabinet_id: "cab-0085",
          cabinet_code: "0085",
          rtu_id: "rtu-0085",
          rtu_code: "07740085",
          name: "江北路2#贺州税务局",
          road: "江北路",
          lng: 111.5535,
          lat: 24.4132,
          status: "alarm",
          u_a: 228.7,
          u_b: 228.5,
          u_c: 228.4,
          i_a: 0,
          i_b: 6.2,
          i_c: 0,
          alarm_count: 1,
          cop_date: "2026-12-26 13:21:00",
        },
        {
          cabinet_id: "cab-0086",
          cabinet_code: "0086",
          rtu_id: "rtu-0086",
          rtu_code: "07740086",
          name: "帝景湾",
          road: "江北路",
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
          cop_date: "2026-12-26 13:21:00",
        },
      ],
      poles: [
        // Cluster A near cab-0085 (~30m apart)
        {
          pole_id: "p1",
          pole_code: "江北路001",
          road: "江北路",
          cabinet_code: "07740085",
          lng: 111.5537,
          lat: 24.4133,
          status: "alarm",
          voltage: 0,
          current_a: 0,
          power_w: 0,
          arms: [],
        },
        {
          pole_id: "p2",
          pole_code: "江北路002",
          road: "江北路",
          cabinet_code: "07740085",
          lng: 111.55395,
          lat: 24.4134,
          status: "alarm",
          voltage: 0,
          current_a: 0,
          power_w: 0,
          arms: [],
        },
        // Cluster B for cab-0085 >300m away (>160m threshold -> MUST break polyline segment!)
        {
          pole_id: "p3",
          pole_code: "江北路050",
          road: "江北路",
          cabinet_code: "07740085",
          lng: 111.5572,
          lat: 24.4152,
          status: "alarm",
          voltage: 0,
          current_a: 0,
          power_w: 0,
          arms: [],
        },
        {
          pole_id: "p4",
          pole_code: "江北路051",
          road: "江北路",
          cabinet_code: "07740085",
          lng: 111.55745,
          lat: 24.4153,
          status: "alarm",
          voltage: 0,
          current_a: 0,
          power_w: 0,
          arms: [],
        },
        // Sibling cabinet 0086 pole -> dimmed to opacity 0.35 when 0085 is focused!
        {
          pole_id: "p5",
          pole_code: "江北路101",
          road: "江北路",
          cabinet_code: "07740086",
          lng: 111.5562,
          lat: 24.4141,
          status: "lit",
          voltage: 228,
          current_a: 0.5,
          power_w: 110,
          arms: [],
        },
        // Unmapped pole with honest (0, 0) coordinates -> skipped on SVG and counted in header!
        {
          pole_id: "p-unmapped",
          pole_code: "江北路景观灯001",
          road: "江北路",
          cabinet_code: "07740085",
          lng: 0,
          lat: 0,
          status: "lit",
          voltage: 228,
          current_a: 0.4,
          power_w: 90,
          arms: [],
        },
      ],
      causal_chain: {
        verdict_level: "cabinet_root_cause",
        verdict_title: "回路断路",
        verdict_detail: "0085 回路断路",
        scope: "cabinet",
        focus_cabinet_code: "07740085",
        nodes: [{ layer: "1. 道路走廊", title: "江北路", subtitle: "单箱", status: "fault" }],
      },
    };

    const routes = buildSequentialCableRoutes(multiSegData.cabinets, multiSegData.poles);
    const group85 = routes.groups.find((g) => g.cabinetCode === "07740085")!;
    expect(group85.segments).toHaveLength(2); // Broken across the >160m gap!
    expect(group85.leadInPole?.pole_code).toBe("江北路001"); // Single nearest pole <=600m!
    expect(routes.distantCabinets).toHaveLength(0);

    const view = render(
      <TopologySpatialView
        data={multiSegData}
        loading={false}
        focus={null}
        focusSeq={0}
        onQuery={() => {}}
        onNavigateTab={() => {}}
        onSendPrompt={() => {}}
      />,
    );

    try {
      // Single dashed lead-in line from 0085 to nearest pole ONLY
      const leadIn85 = screen.getByTestId("map-leadin-07740085");
      expect(leadIn85).toHaveAttribute("stroke-dasharray", "5 4");
      expect(leadIn85).toHaveAttribute("stroke-width", "1.8");

      // Unmapped (0, 0) pole is NOT rendered as a fake marker, and header reports "（另 1 杆未录入坐标）"
      expect(screen.queryByTestId("map-pole-江北路景观灯001")).toBeNull();
      expect(screen.getByTestId("map-unmapped-poles-note")).toHaveTextContent("（另 1 杆未录入坐标）");
      expect(screen.getByTestId("topology-map-card")).toHaveTextContent("2 箱 / 5 杆");

      // Focused cabinet 07740085 poles have opacity="1", while sibling cabinet 07740086 pole has opacity="0.35"
      expect(screen.getByTestId("map-pole-江北路001")).toHaveAttribute("opacity", "1");
      expect(screen.getByTestId("map-pole-江北路101")).toHaveAttribute("opacity", "0.35");
    } finally {
      view.unmount();
    }
  });
});
