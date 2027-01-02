import { LocalToastViewport, ToastProvider } from "@/components/ui/toast";
import "./leaflet-overrides.css";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { ThemeToggleIcon } from "@/components/icons/ThemeToggleIcon";
import {
  Activity,
  Columns2,
  Maximize2,
  MessageCircle,
  OverviewIcon,
  PanelRightClose,
  RefreshCw,
  Search,
  Settings2,
  ShieldAlert,
  Sparkles,
  X,
  Zap,
  type IconComponent,
} from "@/icons";
import { Button } from "@/components/ui/button";
import { useRegisterSidebarPanel } from "@/components/ui/sidebar-panel";
import { sidePanelSurfaceClassName } from "@/components/ui/floating-surface";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { HoverHint } from "@/components/ui/tooltip";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import type { NanobotClient } from "@/lib/nanobot-client";
import { cn } from "@/lib/utils";
import type { SmartLightCapability } from "../../../packages/client-events/openui";
import { AlarmsFunnelView } from "./AlarmsFunnelView";
import { BriefingView } from "./BriefingView";
import { CabinetHistoryDrawer } from "./CabinetHistoryDrawer";
import { PolePatrolDrawer, type PatrolTarget, type PatrolData } from "./PolePatrolDrawer";
import { CabinetMatrixModal } from "./CabinetMatrixModal";
import { GovernanceCenterDrawer, type GovernanceRequest } from "./GovernanceCenterDrawer";
import { GlobalSearchPalette } from "./GlobalSearchPalette";
import { decodeBase64Bytes } from "./xlsx-download";
import { useWorkBoard } from "./useWorkBoard";
import { WorkOrderDrawer } from "./WorkOrderDrawer";
import { ControlSimulatorView } from "./ControlSimulatorView";
import { EnergyAuditView } from "./EnergyAuditView";
import { TopologySpatialView } from "./TopologySpatialView";
import {
  defaultReplayTitle,
  withCoordinates,
  normalizeAlarms,
  normalizeAlarmsDispose,
  normalizeAudit,
  normalizeBriefing,
  normalizeControlAct,
  normalizeControlSim,
  normalizeExportXlsx,
  normalizeTopology,
  normalizeTrends,
  type GovernanceDomain,
  type GovernanceOverview,
  type CanvasTrends,
  type CanvasAlarmFilter,
  type AlarmCalibration,
  type CanvasAlarmsDisposeResponse,
  type CanvasAlarmsResponse,
  type CanvasAuditResponse,
  type CanvasBriefingResponse,
  type CanvasControlActResponse,
  type CanvasControlSimResponse,
  type CanvasControlTargetType,
  type CanvasExportKind,
  type CanvasExportXlsxResponse,
  type CanvasTopologyResponse,
  type CanvasTopologyScopeMode,
  type SmartLightCanvasFocusTarget,
  type SmartLightCanvasTab,
} from "./types";
import { useSmartLightCanvasResize } from "./useSmartLightCanvasResize";

const CANVAS_OPEN_STORAGE_KEY = "nanobot.smartlight.canvasOpen.v1";

const CANVAS_FULLSCREEN_KEY = "nanobot.smartlight.canvasFullscreen.v1";

export function readStoredCanvasFullscreen(): boolean {
  try {
    return localStorage.getItem(CANVAS_FULLSCREEN_KEY) !== "false";
  } catch {
    return true;
  }
}

export function writeStoredCanvasFullscreen(value: boolean): void {
  try {
    localStorage.setItem(CANVAS_FULLSCREEN_KEY, String(value));
  } catch {
    // The layout still works when storage is disabled.
  }
}

export function readStoredCanvasOpen(): boolean {
  try {
    const raw = localStorage.getItem(CANVAS_OPEN_STORAGE_KEY);
    if (raw === "false" || raw === "0") return false;
    return true;
  } catch {
    return true;
  }
}

export function writeStoredCanvasOpen(open: boolean): void {
  try {
    localStorage.setItem(CANVAS_OPEN_STORAGE_KEY, open ? "true" : "false");
  } catch {
    // Ignore storage errors in restricted contexts.
  }
}

const TAB_ITEMS: ReadonlyArray<{ id: SmartLightCanvasTab; label: string; shortLabel: string; Icon: IconComponent }> = [
  { id: "briefing", label: "AI 值班总览", shortLabel: "总览", Icon: OverviewIcon },
  { id: "topology", label: "地图与故障定位", shortLabel: "地图", Icon: Zap },
  { id: "control", label: "智能控灯与调光方案", shortLabel: "控灯", Icon: Settings2 },
  { id: "alarms", label: "告警筛查与处置", shortLabel: "告警", Icon: ShieldAlert },
  { id: "audit", label: "用电核查与设备巡检", shortLabel: "巡检", Icon: Activity },
];

export function SmartLightCanvasToggleButton({
  open,
  activeTab,
  hasUnreadFocus = false,
  onToggle,
}: {
  open: boolean;
  activeTab: SmartLightCanvasTab;
  hasUnreadFocus?: boolean;
  onToggle: () => void;
}) {
  const { t } = useTranslation();
  const label = t("openui.smartlight.canvasToggle");
  const hint = open ? t("openui.smartlight.canvasToggleClose") : t("openui.smartlight.canvasToggleOpen");
  const shortTab = t(`openui.smartlight.tabsShort.${activeTab}`);

  return (
    <HoverHint content={`${hint} (${shortTab})`} side="bottom">
      <Button
        type="button"
        variant={open ? "secondary" : "outline"}
        size="sm"
        aria-label={label}
        aria-pressed={open}
        data-header-label=""
        data-testid="smartlight-canvas-toggle"
        onClick={onToggle}
        className={cn(
          "host-no-drag relative h-7 w-7 shrink-0 gap-1.5 rounded-full p-0 text-xs font-medium lg:w-auto lg:px-2.5",
          open ? "border border-primary/40 text-foreground" : "text-muted-foreground hover:text-foreground",
        )}
      >
        <Columns2 className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden />
        <span className="hidden lg:inline">{label}</span>
        <span className="hidden rounded-full bg-primary/15 px-1.5 text-[10px] font-semibold text-primary lg:inline">
          {shortTab}
        </span>
        {hasUnreadFocus && !open ? (
          <span
            data-testid="smartlight-canvas-pulse"
            className="absolute end-0 top-0 h-2 w-2 rounded-full bg-primary"
            aria-hidden
          />
        ) : null}
      </Button>
    </HoverHint>
  );
}

async function readSnapshot(client: NanobotClient, action: "smartlight.canvas.topology" | "smartlight.canvas.alarms",
  payload: Record<string, unknown>) {
  const compress = typeof DecompressionStream === "function" && typeof Blob.prototype.stream === "function";
  const raw = await client.requestMutation<{ gzip_base64?: string }>(action,
    compress ? { ...payload, accept_gzip: true } : payload);
  if (!raw?.gzip_base64) return raw;
  const bytes = decodeBase64Bytes(raw.gzip_base64);
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Response(stream).json() as Promise<unknown>;
}

export function SmartLightCanvasPane({
  client,
  capability,
  shellRef,
  mode,
  onChangeLayout,
  theme,
  onToggleTheme,
  chatOpen,
  onToggleChat,
  open,
  activeTab,
  focus,
  focusSeq,
  aiSynced,
  onSelectTab,
  onClose,
  onSendPrompt,
}: {
  client: NanobotClient;
  capability: SmartLightCapability;
  shellRef: RefObject<HTMLElement>;
  mode: "fullscreen" | "docked" | "sheet";
  onChangeLayout: (fullscreen: boolean) => void;
  theme: "light" | "dark";
  onToggleTheme?: () => void;
  chatOpen: boolean;
  onToggleChat: () => void;
  open: boolean;
  activeTab: SmartLightCanvasTab;
  focus: SmartLightCanvasFocusTarget | null;
  focusSeq: number;
  aiSynced: boolean;
  onSelectTab: (tab: SmartLightCanvasTab, nextFocus?: SmartLightCanvasFocusTarget) => void;
  onClose: () => void;
  onSendPrompt: (prompt: string) => void;
}) {
  const fullscreen = mode === "fullscreen";
  useRegisterSidebarPanel(mode !== "sheet" && open);
  const { width, panelRef, startResize } = useSmartLightCanvasResize(shellRef, mode === "docked" && open);
  const beginAttempt = useToastAttempt("smartlight-canvas-rpc");

  const work = useWorkBoard(client, open, activeTab, focusSeq, focus);
  const refreshWork = work.refresh;
  const [briefing, setBriefing] = useState<CanvasBriefingResponse | null>(null);
  const [topology, setTopology] = useState<CanvasTopologyResponse | null>(null);
  const [controlSim, setControlSim] = useState<CanvasControlSimResponse | null>(null);
  const [alarms, setAlarms] = useState<CanvasAlarmsResponse | null>(null);
  const [city, setCity] = useState<CanvasTrends | null>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const [governanceFocus, setGovernanceFocus] = useState<GovernanceDomain | "all">();
  const [directory, setDirectory] = useState<"search" | "matrix" | "missing" | null>(null);
  const [historyCode, setHistoryCode] = useState("");
  const [patrol, setPatrol] = useState<PatrolTarget | null>(null);
  const loadPatrol = useCallback(async (pole_code: string, hours: number) =>
    await client.requestMutation("smartlight.canvas.pole_patrol", { pole_code, hours }) as PatrolData, [client]);
  const [history, setHistory] = useState<CanvasTrends | null>(null);
  const citySeq = useRef(0);
  const [audit, setAudit] = useState<CanvasAuditResponse | null>(null);

  const [alarmKeyword, setAlarmKeyword] = useState("");
  const [auditSearch, setAuditSearch] = useState("");
  const [auditDimension, setAuditDimension] = useState("all");
  const [alarmFilter, setAlarmFilter] = useState<CanvasAlarmFilter>("all");
  const [auditChartMode, setAuditChartMode] = useState<"rate" | "energy">("rate");
  const [auditHealthNode, setAuditHealthNode] = useState<string | null>(null);
  const scrollTopByTabRef = useRef<Partial<Record<SmartLightCanvasTab, number>>>({});
  const [visitedAlarms, setVisitedAlarms] = useState(activeTab === "alarms");
  const [returnToAlarms, setReturnToAlarms] = useState<{ source: string; seq: number }>();
  const [visitedTopology, setVisitedTopology] = useState<boolean>(activeTab === "topology");

  const [loadingMap, setLoadingMap] = useState<Record<SmartLightCanvasTab, boolean>>({
    briefing: false,
    topology: false,
    control: false,
    alarms: false,
    audit: false,
  });

  const loadedTabsRef = useRef<Set<SmartLightCanvasTab>>(new Set());
  const [updatedAt, setUpdatedAt] = useState<Partial<Record<SmartLightCanvasTab, Date>>>({});
  const markTabLoaded = useCallback((tab: SmartLightCanvasTab) => {
    loadedTabsRef.current.add(tab);
    const now = new Date();
    setUpdatedAt(prev => ({ ...prev, [tab]: now }));
  }, []);
  const consumedFocusSeqRef = useRef<number>(0);
  const reqSeqRef = useRef<Record<SmartLightCanvasTab, number>>({
    briefing: 0,
    topology: 0,
    control: 0,
    alarms: 0,
    audit: 0,
  });
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useLayoutEffect(() => {
    const content = contentRef.current;
    if (!open || !content) return;
    const targeted = focus && focusSeq > consumedFocusSeqRef.current;
    const top = targeted ? 0 : scrollTopByTabRef.current[activeTab] ?? 0;
    content.scrollTop = top;
    // A newly focused event scrolls to its own search field once the data arrives.
    if (targeted) return;
    const frame = requestAnimationFrame(() => { content.scrollTop = top; });
    return () => cancelAnimationFrame(frame);
  }, [activeTab, open, focus, focusSeq]);

  useEffect(() => {
    if (activeTab !== "topology" || returnToAlarms?.seq !== focusSeq) setReturnToAlarms(undefined);
    if (open && activeTab === "topology") setVisitedTopology(true);
    if (open && activeTab === "alarms") setVisitedAlarms(true);
  }, [activeTab, open, focusSeq, returnToAlarms]);

  const setTabLoading = useCallback((tab: SmartLightCanvasTab, loading: boolean) => {
    if (!mountedRef.current) return;
    setLoadingMap((prev) => (prev[tab] === loading ? prev : { ...prev, [tab]: loading }));
  }, []);

  const reportRpcError = useCallback(
    (tab: SmartLightCanvasTab, err: unknown) => {
      if (!mountedRef.current) return;
      const attempt = beginAttempt();
      const detail = err instanceof Error && err.message ? err.message : "照明工作台数据请求失败";
      attempt.show?.({
        tone: "error",
        message: detail,
        dedupeKey: `smartlight-rpc:${tab}`,
      });
    },
    [beginAttempt],
  );

  const fetchCity = useCallback(async () => {
    if (client.status !== "open") return;
    const seq = ++citySeq.current;
    try {
      const raw = await client.requestMutation("smartlight.canvas.trends", {});
      if (mountedRef.current && seq === citySeq.current) setCity(normalizeTrends(raw));
    } catch (err) {
      if (seq === citySeq.current) reportRpcError("audit", err);
    }
  }, [client, reportRpcError]);

  useEffect(() => {
    if (open && activeTab === "audit" && !city) void fetchCity();
  }, [activeTab, city, fetchCity, open]);

  useEffect(() => {
    if (!historyCode) return;
    let current = true;
    void client.requestMutation("smartlight.canvas.trends", { cabinet_code: historyCode }).then((raw) => {
      if (current) setHistory(normalizeTrends(raw));
    }).catch((err: unknown) => {
      if (!current) return;
      setHistoryCode("");
      reportRpcError("audit", err);
    });
    return () => { current = false; };
  }, [client, historyCode, reportRpcError]);

  useEffect(() => {
    if (!open) {
      setDirectory(null);
      setGovernanceFocus(undefined);
      setPatrol(null);
      setHistoryCode("");
      return;
    }
    if (historyCode || directory || governanceFocus || patrol) return;
    function shortcut(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || event.repeat || event.shiftKey || event.altKey
        || !(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== "k") return;
      const target = event.target;
      if (target instanceof Element && target.closest("input,textarea,[contenteditable=true]")
        && !target.closest('[data-testid="smartlight-canvas-surface"]')
        && !(fullscreen && target.closest('[data-testid="lighting-chat"]'))) return;
      const modal = document.querySelector('[role="dialog"][data-state="open"]');
      if (modal && !modal.querySelector('[data-testid="smartlight-canvas-surface"]')) return;
      event.preventDefault();
      setDirectory("search");
    }
    // Claim the workspace shortcut before the app's session search handles the bubble phase.
    window.addEventListener("keydown", shortcut, true);
    return () => window.removeEventListener("keydown", shortcut, true);
  }, [open, directory, historyCode, governanceFocus, patrol, fullscreen]);

  function openHistory(code: string) {
    setDirectory(null);
    setHistory(null);
    setHistoryCode(code);
  }

  const briefingAlarmSnapshot = useRef<string | undefined>(undefined);
  const lastTopologyQuery = useRef<{
    road?: string;
    cabinet_code?: string;
    search?: string;
    scope_mode?: CanvasTopologyScopeMode;
  } | null>(null);

  const replayRequested = useRef(false);
  const replay = topology?.window_mode === "last_night";
  const fetchTopology = useCallback(
    async (params: NonNullable<typeof lastTopologyQuery.current> = {}, force = false) => {
      lastTopologyQuery.current = params;
      if (typeof client.requestMutation !== "function" || client.status !== "open") return;
      const reqId = ++reqSeqRef.current.topology;
      setTabLoading("topology", true);
      try {
        const payload: Record<string, unknown> = {};
        if (force) payload.force_refresh = true;
        if (replayRequested.current) payload.window_mode = "last_night";
        if (params.road) payload.road = params.road;
        if (params.cabinet_code) payload.cabinet_code = params.cabinet_code;
        if (params.search) payload.search = params.search;
        if (params.scope_mode) payload.scope_mode = params.scope_mode;
        const raw = await readSnapshot(client, "smartlight.canvas.topology", payload);
        if (!mountedRef.current || reqId !== reqSeqRef.current.topology) return;
        const next = normalizeTopology(raw);
        if (replayRequested.current !== (next.window_mode === "last_night") ||
          (replayRequested.current && !next.replay_window_label)) throw new Error("未获取到该时段的设备监测数据，请稍后重试");
        if (!params.road && !params.cabinet_code && !params.search && next?.selected.road) {
          lastTopologyQuery.current = { road: next.selected.road };
        }
        setTopology(next);
        markTabLoaded("topology");
      } catch (err) {
        if (!mountedRef.current || reqId !== reqSeqRef.current.topology) return;
        replayRequested.current = replay;
        reportRpcError("topology", err);
      } finally {
        if (mountedRef.current && reqId === reqSeqRef.current.topology) {
          setTabLoading("topology", false);
        }
      }
    },
    [client, replay, markTabLoaded, reportRpcError, setTabLoading],
  );

  function changeWindow(next: boolean) {
    replayRequested.current = next;
    if (activeTab !== "topology") {
      loadedTabsRef.current.delete("topology");
      onSelectTab("topology");
    } else {
      void fetchTopology(lastTopologyQuery.current ?? {});
    }
  }

  const [matrixRevision, setMatrixRevision] = useState(0);
  const [plansRevision, setPlansRevision] = useState(0);
  const [lastOtherTabSeq, setLastOtherTabSeq] = useState(-1);
  const isPlanFocus = focus?.category === "plans_overview" || focus?.category === "plan_gaps" || focus?.category === "expired_plans";
  const strategy = useCallback(<T,>(payload: Record<string, unknown>) =>
    client.requestMutation<T>("smartlight.canvas.strategy", payload), [client]);
  const forcePlans = useRef(false);
  const loadPlans = useCallback(() => {
    const force = forcePlans.current;
    forcePlans.current = false;
    return client.requestMutation("smartlight.canvas.plans_overview", force ? { force_refresh: true } : {});
  }, [client]);
  const lastControlQuery = useRef<SmartLightCanvasFocusTarget>({});
  const fetchControlSim = useCallback(
    async (
      params: {
        target_type?: CanvasControlTargetType;
        target?: string;
        road?: string;
        main_enabled?: boolean;
        main_dimming?: number;
        dim_start?: string;
        dim_end?: string;
        aux_enabled?: boolean;
        aux_dimming?: number;
      } = {},
      debounce = false,
    ) => {
      if (typeof client.requestMutation !== "function" || client.status !== "open") return;
      const previous = lastControlQuery.current;
      lastControlQuery.current = params.target && params.target === previous.target && params.target_type === previous.target_type
        ? { road: previous.road, ...params } : params;
      const reqId = ++reqSeqRef.current.control;
      setTabLoading("control", true);
      try {
        if (debounce) {
          await new Promise((resolve) => window.setTimeout(resolve, 150));
          if (!mountedRef.current || reqId !== reqSeqRef.current.control) return;
        }
        const payload: Record<string, unknown> = {};
        if (params.target_type) payload.target_type = params.target_type;
        if (params.target) payload.target = params.target;
        if (params.dim_start) payload.dim_start = params.dim_start;
        if (params.dim_end) payload.dim_end = params.dim_end;
        if (typeof params.main_enabled === "boolean") payload.main_enabled = params.main_enabled;
        if (typeof params.main_dimming === "number") payload.main_dimming = params.main_dimming;
        if (typeof params.aux_enabled === "boolean") payload.aux_enabled = params.aux_enabled;
        if (typeof params.aux_dimming === "number") payload.aux_dimming = params.aux_dimming;
        const raw = await client.requestMutation("smartlight.canvas.control_sim", payload);
        if (!mountedRef.current || reqId !== reqSeqRef.current.control) return;
        setControlSim(normalizeControlSim(raw));
        markTabLoaded("control");
      } catch (err) {
        if (!mountedRef.current || reqId !== reqSeqRef.current.control) return;
        setControlSim(null);
        reportRpcError("control", err);
      } finally {
        if (mountedRef.current && reqId === reqSeqRef.current.control) {
          setTabLoading("control", false);
        }
      }
    },
    [client, markTabLoaded, reportRpcError, setTabLoading],
  );

  const fetchAlarms = useCallback(
    async (snapshotId?: string, force = false) => {
      if (typeof client.requestMutation !== "function" || client.status !== "open") return;
      const reqId = ++reqSeqRef.current.alarms;
      setTabLoading("alarms", true);
      try {
        // Always load full unfiltered cluster set so client-side filter pills switch in 0ms without mutating global badge
        const raw = await readSnapshot(client, "smartlight.canvas.alarms", {
          filter: "all", ...(force && { force_refresh: true }), ...(snapshotId && { snapshot_id: snapshotId }),
        });
        if (!mountedRef.current || reqId !== reqSeqRef.current.alarms) return;
        setAlarms(normalizeAlarms(raw));
        markTabLoaded("alarms");
      } catch (err) {
        if (!mountedRef.current || reqId !== reqSeqRef.current.alarms) return;
        reportRpcError("alarms", err);
      } finally {
        if (mountedRef.current && reqId === reqSeqRef.current.alarms) {
          setTabLoading("alarms", false);
        }
      }
    },
    [client, markTabLoaded, reportRpcError, setTabLoading],
  );

  const [governance, setGovernance] = useState<GovernanceOverview>();
  const [governanceLoading, setGovernanceLoading] = useState(false);
  const [governanceError, setGovernanceError] = useState(false);
  const governanceSeq = useRef(0);
  const fetchGovernance = useCallback(async () => {
    const seq = ++governanceSeq.current;
    setGovernanceLoading(true);
    setGovernanceError(false);
    try {
      const result = await client.requestMutation<GovernanceOverview>("smartlight.canvas.governance_overview", {});
      if (!result?.domains || !result.totals) throw new Error("未获取到待处理配置汇总");
      if (mountedRef.current && seq === governanceSeq.current) setGovernance(result);
    } catch {
      if (mountedRef.current && seq === governanceSeq.current) {
        setGovernance(undefined);
        setGovernanceError(true);
      }
    } finally {
      if (mountedRef.current && seq === governanceSeq.current) setGovernanceLoading(false);
    }
  }, [client]);

  function openGovernance(domain: GovernanceDomain | "all" = "all") {
    setGovernanceFocus(domain);
    if (!governanceLoading) void fetchGovernance();
  }

  const fetchBriefing = useCallback(async (force = false) => {
    if (typeof client.requestMutation !== "function" || client.status !== "open") return;
    const reqId = ++reqSeqRef.current.briefing;
    const auditSeq = reqSeqRef.current.audit;
    const alarmSeq = reqSeqRef.current.alarms;
    setTabLoading("briefing", true);
    try {
      const raw = await client.requestMutation("smartlight.canvas.briefing", force ? { force_refresh: true } : {});
      if (!mountedRef.current || reqId !== reqSeqRef.current.briefing) return;
      const result = normalizeBriefing(raw);
      briefingAlarmSnapshot.current = result.alarm_snapshot_id;
      // The new briefing invalidates the center and supplies its alarm snapshot.
      void fetchGovernance();
      if (auditSeq === reqSeqRef.current.audit) {
        setBriefing(result);
        loadedTabsRef.current.delete("audit");
      } else {
        setBriefing((prev) => ({ ...result, health_summary: prev?.health_summary ?? result.health_summary }));
      }
      if (loadedTabsRef.current.has("alarms") && alarmSeq === reqSeqRef.current.alarms) {
        void fetchAlarms(result.alarm_snapshot_id, force && !result.alarm_snapshot_id);
      }
      markTabLoaded("briefing");
    } catch (err) {
      if (!mountedRef.current || reqId !== reqSeqRef.current.briefing) return;
      reportRpcError("briefing", err);
    } finally {
      if (mountedRef.current && reqId === reqSeqRef.current.briefing) {
        setTabLoading("briefing", false);
      }
    }
  }, [client, fetchAlarms, fetchGovernance, markTabLoaded, reportRpcError, setTabLoading]);

  const fetchAudit = useCallback(
    async (modeVal: "rate" | "energy" = auditChartMode, nodeVal: string | null = auditHealthNode, force = false) => {
      if (typeof client.requestMutation !== "function" || client.status !== "open") return;
      const reqId = ++reqSeqRef.current.audit;
      setTabLoading("audit", true);
      try {
        const payload: Record<string, unknown> = { chart_mode: modeVal };
        if (force) payload.force_refresh = true;
        if (nodeVal) payload.health_node = nodeVal;
        const raw = await client.requestMutation("smartlight.canvas.audit", payload);
        if (!mountedRef.current || reqId !== reqSeqRef.current.audit) return;
        const result = normalizeAudit(raw);
        setAudit(result);
        setBriefing((prev) => prev && result.health_summary ? { ...prev, health_summary: result.health_summary } : prev);
        markTabLoaded("audit");
      } catch (err) {
        if (!mountedRef.current || reqId !== reqSeqRef.current.audit) return;
        reportRpcError("audit", err);
      } finally {
        if (mountedRef.current && reqId === reqSeqRef.current.audit) {
          setTabLoading("audit", false);
        }
      }
    },
    [auditChartMode, auditHealthNode, client, markTabLoaded, reportRpcError, setTabLoading],
  );

  // Load briefing whenever canvas opens or socket becomes open.
  useEffect(() => {
    if (!open) return;
    // onStatus immediately replays the current connection state.
    const unstatus = client.onStatus((st) => {
      if (st === "open" && open && !loadedTabsRef.current.has("briefing")) {
        void fetchBriefing();
      }
    });
    return unstatus;
  }, [client, fetchBriefing, open]);

  // Consume each focusSeq ONCE so clicking top tab buttons never re-fires stale focus or wipes user selections!
  useEffect(() => {
    if (!open || client.status !== "open") return;
    const hasUnconsumedFocus = focusSeq > consumedFocusSeqRef.current && focus !== null;
    if (hasUnconsumedFocus) {
      const category = focus.category;
      setGovernanceFocus(category === "governance" ? "all" : undefined);
      setPatrol(focus.pole_code && (category === "pole_patrol" || category === "pole_patrol_48")
        ? { pole_code: focus.pole_code, hours: category === "pole_patrol_48" ? 48 : 24 } : null);
      setHistoryCode("");
      setDirectory(null);
      consumedFocusSeqRef.current = focusSeq;
    }

    if (activeTab !== "control") setLastOtherTabSeq(focusSeq);

    if (activeTab === "briefing") {
      if (hasUnconsumedFocus && loadedTabsRef.current.has("briefing")) {
        void fetchBriefing();
      }
      return;
    }

    if (activeTab === "topology") {
      if (hasUnconsumedFocus && focus?.category?.startsWith("configure_") && loadedTabsRef.current.has("topology")) return;
      if (
        hasUnconsumedFocus
        && focus
        && (focus.road || focus.cabinet_code || focus.rtu_code || focus.pole_code || focus.scope_mode)
      ) {
        const cabCode = focus.cabinet_code ?? focus.rtu_code;
        void fetchTopology(focus.pole_code ? { search: focus.pole_code } : {
          road: focus.road,
          cabinet_code: cabCode,
          scope_mode: focus.scope_mode ?? (cabCode && !focus.road ? "cabinet" : undefined),
        });
      } else if (hasUnconsumedFocus || !loadedTabsRef.current.has("topology")) {
        void fetchTopology(hasUnconsumedFocus ? {} : lastTopologyQuery.current ?? {});
      }
      return;
    }

    if (activeTab === "control") {
      if (hasUnconsumedFocus && isPlanFocus) {
        if (!loadedTabsRef.current.has("control")) void fetchControlSim(lastControlQuery.current);
        return;
      }
      if (hasUnconsumedFocus && focus) {
        const inferredType: CanvasControlTargetType | undefined =
          focus.target_type
          ?? (focus.pole_code
            ? "pole"
            : focus.cabinet_code || focus.rtu_code || focus.kind === "cabinet"
              ? "cabinet"
              : focus.road
                ? "street"
                : undefined);
        const inferredTarget =
          focus.target ?? focus.pole_code ?? focus.cabinet_code ?? focus.rtu_code ?? focus.road;
        void fetchControlSim({
          target_type: inferredType,
          target: inferredTarget,
          road: focus.road,
          main_enabled: focus.main_enabled,
          main_dimming: focus.main_dimming,
          aux_enabled: focus.aux_enabled,
          aux_dimming: focus.aux_dimming,
        });
      } else if (!loadedTabsRef.current.has("control")) {
        void fetchControlSim(lastControlQuery.current);
      }
      return;
    }

    if (activeTab === "alarms") {
      if (hasUnconsumedFocus && focus && focus.category !== "work_orders") {
        const kind = focus.category;
        setAlarmFilter(
          kind === "plan_false" || kind === "recovered" || kind === "disposed"
            ? kind
            : !focus.event_id && (kind === "cabinet" || kind === "lamp" || kind === "urgent" || kind === "hardware" || kind === "communication")
              ? kind
              : "all",
        );
        setAlarmKeyword(focus.event_id ? "" : [
          focus.pole_code || focus.cabinet_code || focus.rtu_code || focus.device || focus.road,
          focus.alarm_type,
        ].filter(Boolean).join(" "));
      }
      if (!loadedTabsRef.current.has("alarms")) {
        void fetchAlarms(briefingAlarmSnapshot.current);
      } else if (hasUnconsumedFocus && (focus?.category === "alarm.dispose"
        || (focus?.event_id && !alarms?.clusters.some((c) => c.event_id === focus.event_id)))) {
        void fetchAlarms();
      }
      return;
    }

    if (activeTab === "audit") {
      if (hasUnconsumedFocus && focus) {
        setAuditSearch(focus.cabinet_code || focus.rtu_code || focus.road || "");
        setAuditDimension("all");
        const nextMode = focus.chart_mode ?? auditChartMode;
        const nextNode = focus.health_node ?? null;
        if (nextMode !== auditChartMode) {
          setAuditChartMode(nextMode);
        }
        setAuditHealthNode(nextNode);
        const alreadyHasDetail = !nextNode || audit?.health_detail?.node === nextNode;
        if (!loadedTabsRef.current.has("audit") || !audit || !alreadyHasDetail) {
          void fetchAudit(nextMode, nextNode);
        }
      } else if (!loadedTabsRef.current.has("audit")) {
        void fetchAudit(auditChartMode, auditHealthNode);
      }
    }
  }, [
    activeTab,
    alarms,
    auditChartMode,
    auditHealthNode,
    client.status,
    fetchAlarms,
    fetchAudit,
    fetchBriefing,
    fetchControlSim,
    fetchTopology,
    focus,
    focusSeq,
    isPlanFocus,
    open,
  ]);

  const handleRefresh = useCallback(() => {
    void refreshWork();
    if (activeTab === "topology") {
      setMatrixRevision((v) => v + 1);
      void fetchTopology(lastTopologyQuery.current ?? undefined, true);
    } else if (activeTab === "control") {
      forcePlans.current = true;
      setPlansRevision((v) => v + 1);
      void fetchControlSim(lastControlQuery.current);
    } else if (activeTab === "alarms" && !loadedTabsRef.current.has("alarms")) {
      void fetchAlarms(undefined, true);
    } else if (activeTab === "audit") {
      void fetchCity();
      void fetchAudit(auditChartMode, auditHealthNode, true);
    }
    void fetchBriefing(true);
  }, [
    activeTab,
    auditChartMode,
    auditHealthNode,
    fetchAlarms,
    fetchAudit,
    fetchBriefing,
    fetchControlSim,
    fetchCity,
    refreshWork,
    fetchTopology,
  ]);

  const handleControlAct = useCallback(
    async (params: {
      step: "prepare" | "confirm" | "revert";
      operation_id?: string;
      target_type: CanvasControlTargetType;
      target: string;
      main_enabled: boolean;
      main_dimming: number;
      aux_enabled: boolean;
      aux_dimming: number;
    }): Promise<CanvasControlActResponse> => {
      try {
        const { step, operation_id, target_type, target } = params;
        const payload = step === "prepare" ? params : { step, operation_id, target_type, target };
        const raw = await client.requestMutation("smartlight.canvas.control_act", payload);
        return normalizeControlAct(raw);
      } finally {
        if (params.step !== "prepare" && mountedRef.current) {
          void fetchControlSim(lastControlQuery.current);
        }
      }
    },
    [client, fetchControlSim],
  );

  const handleAlarmsCalibrate = useCallback(async (payload: AlarmCalibration) => {
    const raw = await client.requestMutation("smartlight.canvas.alarms_calibrate", payload);
    if (!mountedRef.current) return;
    reqSeqRef.current.alarms++;
    setTabLoading("alarms", false);
    setAlarms(normalizeAlarms(raw));
    void fetchBriefing();
    if ((payload.rule_key === "all" || payload.rule_key === "ledger" || payload.rule_key === "overcurrent_mismatch") && lastTopologyQuery.current) {
      void fetchTopology(lastTopologyQuery.current);
    }
  }, [client, fetchBriefing, fetchTopology, setTabLoading]);

  const handleAlarmsDispose = useCallback(
    async (payload: { event_ids?: string[]; recovered_only?: boolean; local_pole?: string }): Promise<CanvasAlarmsDisposeResponse> => {
      const raw = await client.requestMutation("smartlight.canvas.alarms_dispose", payload);
      const parsed = normalizeAlarmsDispose(raw);
      if (mountedRef.current) {
        reqSeqRef.current.alarms++;
        setTabLoading("alarms", false);
        setAlarms(parsed.alarms);
        if (lastTopologyQuery.current) {
          void fetchTopology(lastTopologyQuery.current);
        }
        void fetchBriefing();
      }
      return parsed;
    },
    [client, fetchBriefing, fetchTopology, setTabLoading],
  );

  const handleExportXlsx = useCallback(
    async (
      kind: CanvasExportKind,
      node?: string,
    ): Promise<CanvasExportXlsxResponse> => {
      const payload: Record<string, unknown> = { kind };
      if ((kind === "repair_sheet" || kind === "noise_fix_sheet") && alarms?.snapshot_id) payload.snapshot_id = alarms.snapshot_id;
      if (node) payload.node = node;
      const raw = await client.requestMutation("smartlight.canvas.export_xlsx", payload);
      return normalizeExportXlsx(raw);
    },
    [client, alarms?.snapshot_id],
  );

  async function actGovernance(request: GovernanceRequest) {
    const result = await client.requestMutation<{ changed: boolean }>("smartlight.canvas.governance_act", request);
    loadedTabsRef.current.delete("audit");
    setPlansRevision(v => v + 1);
    setMatrixRevision(v => v + 1);
    if (lastTopologyQuery.current) void fetchTopology(lastTopologyQuery.current);
    if (activeTab === "control") void fetchControlSim(lastControlQuery.current);
    else loadedTabsRef.current.delete("control");
    await fetchBriefing();
    if (activeTab === "audit") await fetchAudit(auditChartMode, auditHealthNode);
    return result.changed;
  }

  function governanceDetails(key: GovernanceDomain, pole?: string) {
    setGovernanceFocus(undefined);
    if (key === "power" && pole) onSelectTab("topology", { pole_code: pole });
    else if (key === "plans") onSelectTab("control", { category: "plans_overview" });
    else if (key === "alarms") onSelectTab("alarms", { category: "plan_false" });
    else onSelectTab("topology", { category: "configure_" + key });
  }

  const liveControl = briefing?.live_control ?? capability.live_control === true;
  const sourceMode = briefing?.source_mode ?? capability.source_mode;
  const scaleText = briefing
    ? `${briefing.scale.roads ?? "-"}路 / ${briefing.scale.cabinets ?? "-"}箱 / ${briefing.scale.poles.toLocaleString()}杆`
    : "正在加载照明设备数据...";
  const clock = briefing?.clock;
  const replayButtonLabel = defaultReplayTitle(clock, replay ? topology?.replay_window_label : undefined);

  // Refresh a desk left open across sunrise, sunset or midnight using the city's calendar.
  useEffect(() => {
    if (!open || !clock || client.status !== "open") return;
    const midnight = Date.parse(`${clock.date}T00:00:00+08:00`);
    const now = Date.now();
    const next = [clock.sunrise, clock.sunset]
      .map((time) => Date.parse(`${clock.date}T${time}:00+08:00`))
      .concat(midnight + 86400000)
      .find((boundary) => boundary > now);
    if (!next) return;
    const timer = window.setTimeout(() => {
      setMatrixRevision((v) => v + 1);
      setPlansRevision((v) => v + 1);
      if (activeTab !== "topology") loadedTabsRef.current.delete("topology");
      if (activeTab !== "control") loadedTabsRef.current.delete("control");
      if (activeTab !== "audit") loadedTabsRef.current.delete("audit");
      handleRefresh();
    }, next - now + 1000);
    return () => window.clearTimeout(timer);
  }, [activeTab, client.status, clock, handleRefresh, open]);

  // Canonical invariant S-01: actionable_events strictly excludes kind==="recovered" and never mutates on Tab 4 filter clicks
  const activeAlarmCount =
    alarms?.funnel.actionable_events
    ?? (alarms ? alarms.funnel.active_clusters + alarms.funnel.isolated_faults : undefined)
    ?? briefing?.kpis.actionable_events
    ?? ((briefing?.kpis.root_cause_clusters ?? 0) + (briefing?.kpis.isolated_faults ?? 0));

  const anyLoading = loadingMap[activeTab] || loadingMap.briefing || loadingMap.alarms;
  const lastUpdate = updatedAt[activeTab];
  const updateTime = lastUpdate?.toTimeString().slice(0, 8);

  const directoryActions = {
    client, onClose: () => setDirectory(null), onHistory: openHistory,
    onPatrol: (code: string) => {
      setDirectory(null);
      setPatrol({ pole_code: code });
    },
    onNavigate: (tab: SmartLightCanvasTab, next: SmartLightCanvasFocusTarget) => {
      setDirectory(null);
      if (tab === "alarms") {
        setAlarmFilter(
          next.category === "plan_false" || next.category === "recovered" || next.category === "disposed"
            ? next.category
            : "all",
        );
      }
      onSelectTab(tab, next);
    },
  };

  const workspaceBody = (
    <div className="flex h-full min-h-0 flex-1 flex-col overflow-hidden bg-background [container:lighting/inline-size]" data-testid="smartlight-canvas-surface">
      {/* Top Workspace Header Strip */}
      <div className="sl-header flex shrink-0 flex-wrap items-center justify-between gap-x-2.5 gap-y-1.5 border-b border-border bg-card px-3.5 py-1.5 shadow-sm">
        <div className="flex min-w-0 shrink-0 items-center gap-2">
          <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-gradient-to-br from-blue-600 to-indigo-600 text-white shadow-sm">
            <Sparkles className="size-3.5" aria-hidden />
          </div>
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="whitespace-nowrap text-xs font-bold tracking-tight text-foreground sm:text-sm">
              小羲智慧照明工作台
            </span>
            <span
              data-testid="smartlight-scale-badge"
              className="whitespace-nowrap rounded-full border border-border bg-muted/60 px-2 py-0.5 font-mono text-[11px] font-medium text-muted-foreground"
            >
              {scaleText}
            </span>
          </div>
        </div>

        <div className="sl-header-actions ml-auto flex min-w-0 flex-wrap items-center justify-end gap-1.5 text-[11px]">
          <button type="button" onClick={() => setDirectory("search")} aria-keyshortcuts="Control+k Meta+k"
            className="sl-search-trigger inline-flex h-8 min-w-[110px] max-w-[260px] flex-auto items-center gap-1.5 rounded-full border border-border bg-muted/55 px-2.5 text-xs text-muted-foreground transition-colors hover:border-primary/60 hover:bg-card hover:text-foreground">
            <Search className="size-3.5 shrink-0 text-primary" aria-hidden />
            <span className="flex-1 truncate text-left">搜索道路、配电箱、灯杆或告警</span>
            <kbd className="sl-search-kbd hidden shrink-0 rounded border border-border bg-card px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground sm:inline">Ctrl+K</kbd>
          </button>

          <button type="button" data-testid="governance-open" onClick={() => openGovernance()}
            className="inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-primary/30 bg-primary/10 px-2.5 text-xs font-semibold text-primary transition-colors hover:bg-primary/15">
            一键修正配置
            {governance && <span className="rounded-full bg-primary px-1.5 py-0.2 font-mono text-[11px] text-primary-foreground">
              {governance.totals.automatic || "已生效 " + governance.totals.applied}</span>}
          </button>

          {fullscreen && (
            <button type="button" data-testid="lighting-chat-toggle" aria-expanded={chatOpen}
              className="inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg bg-primary px-2.5 text-xs font-semibold text-primary-foreground shadow-sm transition-opacity hover:opacity-90"
              onClick={onToggleChat}>
              <MessageCircle className="size-3.5" aria-hidden />{chatOpen ? "收起小羲" : "问小羲"}
            </button>
          )}
          {fullscreen && onToggleTheme && (
            <button type="button" data-testid="lighting-theme" className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-border bg-card text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
              aria-label={theme === "dark" ? "切换浅色主题" : "切换深色主题"}
              title={theme === "dark" ? "切换浅色主题" : "切换深色主题"} onClick={onToggleTheme}>
              <ThemeToggleIcon theme={theme} className="size-4" />
            </button>
          )}
          {mode !== "sheet" && (
            <button type="button" data-testid="lighting-layout"
              className="inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-accent"
              onClick={() => onChangeLayout(!fullscreen)}>
              {fullscreen ? <Columns2 className="size-3.5" aria-hidden /> : <Maximize2 className="size-3.5" aria-hidden />}
              {fullscreen ? "分屏显示" : "全屏显示"}
            </button>
          )}
          {lastUpdate && <time dateTime={lastUpdate.toISOString()}
            className="hidden shrink-0 whitespace-nowrap text-[11px] tabular-nums text-muted-foreground [@container(min-width:1120px)]:inline">
            更新于 {updateTime}
          </time>}
          <button
            type="button"
            aria-label="刷新照明工作台数据"
            title={lastUpdate ? `刷新照明工作台数据，更新于 ${lastUpdate.toLocaleDateString("zh-CN")} ${updateTime}` : "刷新照明工作台数据"}
            onClick={handleRefresh}
            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-border bg-card text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", anyLoading && "animate-spin")} aria-hidden />
          </button>

          <button
            type="button"
            aria-label="收起照明工作台"
            title="收起照明工作台"
            onClick={onClose}
            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-border bg-card text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          >
            {mode === "sheet" ? (
              <X className="h-4 w-4" aria-hidden />
            ) : (
              <PanelRightClose className="h-4 w-4" aria-hidden />
            )}
          </button>
        </div>
      </div>

      {/* 5-Tab Navigation Bar + Inline Status & Window Controls */}
      <div className="sl-navigation flex shrink-0 flex-wrap items-center justify-between gap-x-2 gap-y-1.5 border-b border-border bg-card/90 px-3.5 py-1.5">
        <div role="tablist" aria-label="智慧照明工作台视图" className="flex min-w-0 items-center gap-1 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
          {TAB_ITEMS.map((tab) => {
            const selected = activeTab === tab.id;
            const TabIcon = tab.Icon;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-label={tab.label}
                aria-selected={selected}
                data-testid={`smartlight-tab-${tab.id}`}
                onClick={() => onSelectTab(tab.id)}
                className={cn(
                  "inline-flex shrink-0 items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-semibold transition-all focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                  selected
                    ? "bg-primary text-primary-foreground shadow-sm"
                    : "text-muted-foreground hover:bg-accent hover:text-foreground",
                )}
              >
                <TabIcon className={cn("h-3.5 w-3.5 shrink-0", selected ? "text-primary-foreground" : "text-primary")} aria-hidden />
                <span className="sl-tab-label">{tab.label}</span>
                <span aria-hidden className="sl-tab-short hidden">{tab.shortLabel}</span>
                {tab.id === "alarms" && activeAlarmCount > 0 ? (
                  <span
                    data-testid="smartlight-alarms-badge"
                    className={cn(
                      "ml-0.5 rounded-full px-1.5 py-0.2 font-mono text-[10px] font-bold",
                      selected
                        ? "bg-primary-foreground/20 text-primary-foreground"
                        : "bg-destructive/15 text-destructive",
                    )}
                  >
                    {activeAlarmCount}
                  </span>
                ) : null}
              </button>
            );
          })}
        </div>

        <div className="sl-nav-status flex shrink-0 flex-wrap items-center gap-1.5 text-[11px]">
          {aiSynced ? (
            <span
              data-testid="smartlight-ai-synced-pill"
              className="hidden shrink-0 items-center gap-1 font-medium text-primary sm:inline-flex"
            >
              <Sparkles className="h-3 w-3" aria-hidden />
              <span>AI 已联动</span>
            </span>
          ) : null}

          {clock ? (
            <span
              data-testid="smartlight-clock-badge"
              className={cn(
                "inline-flex h-7 items-center gap-1.5 whitespace-nowrap rounded-full border px-2 font-medium",
                clock.is_daytime_cut
                  ? "border-orange-500/30 bg-orange-500/10 text-orange-700 dark:text-orange-300"
                  : "border-emerald-500/35 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
              )}
            >
              <span
                className={cn(
                  "inline-block h-1.5 w-1.5 shrink-0 rounded-full",
                  clock.is_daytime_cut ? "bg-orange-500" : "bg-emerald-500",
                )}
              />
              <span>{clock.is_daytime_cut ? "白天关灯时段" : "夜间亮灯时段"}</span>
              <span className="sl-clock-hours">
                {" "}({clock.is_daytime_cut ? `${clock.sunrise}-${clock.sunset}` : `${clock.sunset}-${clock.sunrise}`})
              </span>
            </span>
          ) : null}

          <div role="group" aria-label="地图与配电箱监测时段" className="inline-flex h-7 shrink-0 items-center rounded-lg border border-border bg-muted/60 p-0.5">
            <span className="sl-window-prefix px-1.5 text-muted-foreground">地图</span>
            {[false, true].map(night => (
              <button type="button" key={String(night)} data-testid={night ? "window-replay" : "window-realtime"}
                title={night ? `${replayButtonLabel}（查看满亮时段历史监测记录）` : "查看设备实时监测数据"}
                aria-pressed={replay === night} onClick={() => changeWindow(night)}
                className={cn("h-6 whitespace-nowrap rounded-md px-2 font-semibold transition-colors",
                  replay === night ? "bg-primary text-primary-foreground shadow-sm" : "text-muted-foreground hover:bg-card hover:text-foreground")}>
                {night ? replayButtonLabel : "当前实时"}
              </button>
            ))}
          </div>

          <span
            data-testid="smartlight-mode-badge"
            className={cn(
              "inline-flex h-7 items-center whitespace-nowrap rounded-full border px-2 font-medium",
              liveControl
                ? "border-destructive/30 bg-destructive/15 text-destructive"
                : "border-primary/25 bg-primary/10 text-primary",
            )}
          >
            {sourceMode === "demo"
              ? "演示模式（仅模拟）"
              : liveControl
                ? "真实数据（可实际控灯）"
                : "真实数据（仅模拟控灯）"}
          </span>
        </div>
      </div>

      {governanceFocus && <GovernanceCenterDrawer data={governance}
        focus={governanceFocus === "all" ? undefined : governanceFocus}
        close={() => setGovernanceFocus(undefined)} act={actGovernance}
        error={governanceError} loading={governanceLoading} reload={() => void fetchGovernance()}
        details={governanceDetails} download={() => handleExportXlsx("config_governance")} />}
      {work.drawer && <WorkOrderDrawer {...work.drawer} key={focusSeq} board={work.board} busy={work.busy}
        changeOrder={work.changeOrder} onClose={() => work.setDrawer(null)}
        onLocate={(next) => {
          work.setDrawer(null);
          onSelectTab("topology", next);
        }} />}
      {directory === "search" && <GlobalSearchPalette {...directoryActions} />}
      {(directory === "matrix" || directory === "missing") && <CabinetMatrixModal replay={replay} today={clock?.date} revision={matrixRevision} missing={directory === "missing"} {...directoryActions} />}
      {historyCode && <CabinetHistoryDrawer key={historyCode} code={historyCode} data={history}
        onClose={() => setHistoryCode("")} onSendPrompt={onSendPrompt} />}
      {patrol && <PolePatrolDrawer key={patrol.pole_code + ":" + patrol.hours} target={patrol} onLoad={loadPatrol} onArchive={handleAlarmsDispose}
        onClose={() => setPatrol(null)} onRepair={work.create} onSendPrompt={onSendPrompt} />}

      {/* Scrollable Active Tab Content with CSS Container Query Context (@container canvas) */}
      <div ref={contentRef}
        onScroll={event => { scrollTopByTabRef.current[activeTab] = event.currentTarget.scrollTop; }}
        className="smartlight-canvas-scroll min-h-0 flex-1 overflow-y-auto overscroll-contain">
        {activeTab === "briefing" ? (
          <BriefingView governance={governance} onGovernance={() => openGovernance()}
            notes={{ board: work.board, busy: work.busy, changeNote: work.changeNote, highlight: focus?.category === "shift_notes" }}
            data={briefing && alarms ? {
              ...briefing,
              kpis: {
                ...briefing.kpis,
                actionable_events: activeAlarmCount,
                raw_alarms: alarms.funnel.raw_total,
                root_cause_clusters: alarms.funnel.active_clusters,
                isolated_faults: alarms.funnel.isolated_faults,
                noise_reduction_pct: alarms.funnel.raw_total
                  ? (1 - activeAlarmCount / alarms.funnel.raw_total) * 100 : null,
              },
            } : briefing}
            onOrders={() => { work.setDrawer({ query: "" }); void refreshWork(); }}
            onMatrix={() => setDirectory("matrix")}
            loading={loadingMap.briefing}
            onExportHandover={() => handleExportXlsx("shift_handover")}
            onNavigateTab={(tab, next) => {
              if (tab === "alarms") { setAlarmFilter("all"); setAlarmKeyword(""); }
              onSelectTab(tab, next);
            }}
            onSendPrompt={onSendPrompt}
          />
        ) : null}

        {visitedTopology || activeTab === "topology" ? (
          <div className={cn(activeTab !== "topology" && "hidden")}>
            <TopologySpatialView
              today={clock?.date}
              alarmSource={returnToAlarms?.source}
              onRealtime={() => changeWindow(false)}
              onCircuitsChanged={() => {
                loadedTabsRef.current.delete("audit");
                void fetchTopology(lastTopologyQuery.current ?? {});
                void fetchBriefing();
              }}
              onCoordinates={(positions) => {
                setTopology(prev => prev && withCoordinates(prev, positions));
                void fetchBriefing();
              }}
              onRepair={work.create}
              data={topology}
              client={client}
              matrixRevision={matrixRevision}
              cabinetCount={briefing?.scale.cabinets ?? undefined}
              onMatrix={(missing) => setDirectory(missing ? "missing" : "matrix")}
              onHistory={openHistory}
              onPatrol={setPatrol}
              power={{ items: governance?.power, apply: arm => actGovernance({
                action: arm.applied ? "restore_all" : "apply_all_recommended", domain: "power", alone_lamp_id: arm.alone_lamp_id,
              }) }}
              loading={loadingMap.topology}
              isActive={activeTab === "topology"}
              focus={focus}
              focusSeq={focusSeq}
              onQuery={(params) => { void fetchTopology(params); }}
              onNavigateTab={onSelectTab}
              onSendPrompt={onSendPrompt}
            />
          </div>
        ) : null}

        {activeTab === "control" ? (
          <ControlSimulatorView
            data={controlSim}
            loadPlans={loadPlans}
            strategy={strategy}
            onStrategyChange={() => {
              loadedTabsRef.current.delete("alarms");
              loadedTabsRef.current.delete("audit");
              void fetchBriefing();
            }}
            actPlans={async request => {
              const result = await client.requestMutation("smartlight.canvas.plans_act", request);
              loadedTabsRef.current.delete("audit");
              void fetchBriefing();
              void fetchControlSim(lastControlQuery.current);
              return result;
            }}
            plansRevision={plansRevision}
            loading={loadingMap.control}
            focus={focusSeq <= lastOtherTabSeq ? lastControlQuery.current
              : isPlanFocus ? { ...lastControlQuery.current, category: focus?.category } : focus ?? lastControlQuery.current}
            focusSeq={focusSeq}
            onSimulate={(params, debounce) => { void fetchControlSim(params, debounce); }}
            onControlAct={handleControlAct}
            onSendPrompt={onSendPrompt}
          />
        ) : null}

        {visitedAlarms || activeTab === "alarms" ? (
          <div className={cn(activeTab !== "alarms" && "hidden")}>
            <AlarmsFunnelView
              board={work.board}
              onOrders={(query = "") => { work.setDrawer({ query }); void refreshWork(); }}
              onRepair={work.create}
              isActive={activeTab === "alarms"}
              focusSeq={activeTab === "alarms" && focus && focus.category !== "work_orders" ? focusSeq : undefined}
              initialEvent={focus?.event_id}
              initialKeyword={focus?.event_id ? focus.alarm_type : undefined}
              keyword={alarmKeyword}
              onKeyword={setAlarmKeyword}
              data={alarms}
              loading={loadingMap.alarms}
              filter={alarmFilter}
              onFilterChange={setAlarmFilter}
              onDispose={handleAlarmsDispose}
              onPatrol={setPatrol}
              onCalibrate={handleAlarmsCalibrate}
              onExportRepairXlsx={() => handleExportXlsx("repair_sheet")}
              onExportNoiseXlsx={group => handleExportXlsx("noise_fix_sheet", group)}
              onNavigateTab={(tab, next) => {
                if (tab === "topology" && next) {
                  scrollTopByTabRef.current.alarms = contentRef.current?.scrollTop ?? 0;
                  const source = next.pole_code || next.cabinet_code || next.rtu_code || next.road || "告警设备";
                  setReturnToAlarms({ source, seq: focusSeq + 1 });
                }
                onSelectTab(tab, next);
              }}
              onSendPrompt={onSendPrompt}
            />
          </div>
        ) : null}

        {activeTab === "audit" ? (
          <EnergyAuditView governance={governance} onGovernance={openGovernance}
            board={work.board}
            onViewOrder={(query) => work.setDrawer({ query })}
            onRepair={work.create}
            data={audit}
            trends={city}
            onHistory={openHistory}
            onPatrol={setPatrol}
            loading={loadingMap.audit}
            chartMode={auditChartMode}
            search={auditSearch} onSearch={setAuditSearch}
            dimension={auditDimension} onDimension={setAuditDimension}
            focusHealth={focus?.category === "health_summary"}
            selectedHealthNode={auditHealthNode}
            onSelectChartMode={(nextMode) => {
              setAuditChartMode(nextMode);
              if (!audit || !loadedTabsRef.current.has("audit")) {
                void fetchAudit(nextMode, auditHealthNode);
              }
            }}
            onSelectHealthNode={(nextNode) => {
              setAuditHealthNode(nextNode);
              if (nextNode) void fetchAudit(auditChartMode, nextNode);
            }}
            onExportXlsx={handleExportXlsx}
            onNavigateTab={onSelectTab}
            onSendPrompt={onSendPrompt}
          />
        ) : null}
      </div>
    </div>
  );

  if (mode === "sheet") {
    return (
      <Sheet open={open} onOpenChange={(next) => { if (!next) onClose(); }}>
        <SheetContent
          side="right"
          showCloseButton={false}
          aria-label="小羲智慧照明工作台"
          className="w-[min(96vw,720px)] max-w-none gap-0 p-0 sm:max-w-none"
        >
          <SheetTitle className="sr-only">小羲智慧照明工作台</SheetTitle>
          <SheetDescription className="sr-only">
            AI 智慧照明五合一动态工作台
          </SheetDescription>
          <ToastProvider scopeKey="smartlight-sheet">
            <LocalToastViewport surface="preview" />
            {workspaceBody}
          </ToastProvider>
        </SheetContent>
      </Sheet>
    );
  }

  if (!open) return null;

  return (
    <aside
      ref={panelRef}
      aria-label="小羲智慧照明工作台"
      data-testid="smartlight-canvas-pane"
      data-fullscreen={fullscreen}
      style={fullscreen ? undefined : { width: `${width}px` }}
      className={cn("flex min-h-0 shrink-0 flex-col", fullscreen
        ? "sl-fullscreen fixed inset-0 z-30 h-dvh w-screen bg-background"
        : "relative h-full pt-[var(--sidebar-top-inset,0.5rem)] pr-2 pb-2")}
    >
      {!fullscreen && <button
        type="button"
        aria-label="调整照明工作台宽度"
        onPointerDown={startResize}
        className="group absolute inset-y-0 left-0 z-20 flex w-2.5 cursor-col-resize touch-none items-center justify-center focus-visible:outline-none"
      >
        <span
          aria-hidden
          className="h-24 w-1 rounded-full bg-foreground/20 opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100"
        />
      </button>}

      <div className={cn("flex min-h-0 flex-1 flex-col", !fullscreen && sidePanelSurfaceClassName, !fullscreen && "border border-border/60")}>
        {workspaceBody}
      </div>
    </aside>
  );
}
