import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import {
  AlertTriangle,
  CalendarClock,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  History,
  Layers,
  MessageSquare,
  Moon,
  PlugZap,
  RotateCcw,
  Search,
  Settings2,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Sun,
  Zap,
} from "@/icons";
import { Button } from "@/components/ui/button";
import { useCopyFeedback } from "@/hooks/useCopyFeedback";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import { AiStrategyStudioPanel, StudioSavedPlans, type Seed, type StudioCatalog, type StudioRpc } from "./AiStrategyStudioPanel";
import { CityPlansTimelinePanel } from "./CityPlansTimelinePanel";
import type {
  CanvasControlActResponse,
  CanvasControlProposal,
  CanvasControlResult,
  CanvasControlReceipt,
  CanvasControlRelay,
  CanvasControlSimResponse,
  CanvasControlTargetOption,
  CanvasControlTargetType,
  PlanRequest,
  SmartLightCanvasFocusTarget,
} from "./types";

const PRESETS = [
  { label: "下半夜节能", desc: "主道保照度，辅道半功率", main: 100, aux: 50, needsAux: true },
  { label: "迎检全亮", desc: "主辅双臂 100% 满功率", main: 100, aux: 100 },
  { label: "深夜极限省电", desc: "主道 70%，关闭辅道灯", main: 70, aux: 0 },
  { label: "仅调辅道", desc: "主道不动，辅道降至 50%", main: null, aux: 50, needsAux: true },
];

const QUICK_DIM_STEPS = [0, 30, 50, 70, 100] as const;

const RECEIPT_STATUS: Record<string, string> = {
  applied: "已执行", reverted: "已解除", conflict: "状态已变化", failed: "未成功", unknown: "待核实",
};

type ControlStage =
  | { kind: "draft" }
  | { kind: "prepared"; proposal: CanvasControlProposal }
  | { kind: "applied"; operationId: string; result: CanvasControlResult; rehearsal: boolean };

function encodeTargetKey(targetType: CanvasControlTargetType, value: string): string {
  return `${targetType}:${value}`;
}

function decodeTargetKey(encoded: string): { targetType: CanvasControlTargetType; value: string } {
  if (encoded.startsWith("pole:")) {
    return { targetType: "pole", value: encoded.slice(5) };
  }
  if (encoded.startsWith("cabinet:")) {
    return { targetType: "cabinet", value: encoded.slice(8) };
  }
  if (encoded.startsWith("street:")) {
    return { targetType: "street", value: encoded.slice(7) };
  }
  return { targetType: "street", value: encoded };
}

const RELAY_STATES = ["当前合闸", "当前分闸", "分闸反馈待核", "台账停用", "状态待回传"] as const;

function relayState(value: string) {
  if (value === "合闸" || value === "当前合闸") return "当前合闸";
  if (value === "分闸反馈待核") return value;
  if (value === "分闸" || value === "当前分闸") return "当前分闸";
  if (value === "台账停用" || value === "停用分闸") return "台账停用";
  return "状态待回传";
}

function relayLabel(relay: CanvasControlRelay) {
  const label = "支路" + relay.relay_no;
  const name = relay.name.trim();
  if (!name || /^(?:支路\s*)?\d+$/.test(name)) return label;
  if (name.startsWith(label + "（") && name.endsWith("）")) return name;
  return label + "（" + name + "）";
}

function RelaySafetyPanel({ relays, loading, lamps }: { relays: CanvasControlRelay[]; loading: boolean; lamps: number }) {
  const [expanded, setExpanded] = useState(false);
  const groups = new Map<string, CanvasControlRelay[]>();
  const protectedCount = relays.filter((r) => r.protected_24h).length;
  const mismatchCount = relays.filter((r) => relayState(r.state) === "分闸反馈待核").length;
  const unbound = relays.every((r) => r.target_lamps != null)
    ? lamps - relays.reduce((sum, r) => sum + (r.target_lamps ?? 0), 0) : 0;
  const important = (r: CanvasControlRelay) => r.protected_24h || relayState(r.state) === "分闸反馈待核";
  const priority = relays.filter(important).length;
  const compact = !priority && relays.length > 0;
  const hidden = relays.length - Math.max(6, priority);
  const visible = new Set([...relays].sort((a, b) =>
    Number(important(b)) - Number(important(a)) || a.rtu_code.localeCompare(b.rtu_code) || a.relay_no - b.relay_no
  ).slice(0, Math.max(6, priority)));
  for (const relay of relays) {
    const key = relay.cabinet_code || relay.rtu_code;
    const rows = groups.get(key);
    if (rows) rows.push(relay);
    else groups.set(key, [relay]);
  }

  return (
    <section className="min-w-0 space-y-2.5 text-xs" data-testid="control-relay-panel" aria-label="关联配电箱支路与供电保护">
      {compact ? (
        <button
          type="button"
          className="flex w-full items-center justify-between gap-2 rounded-lg border border-border/70 bg-muted/40 px-3 py-2 text-left transition-colors hover:bg-muted/70"
          data-testid="control-relays-expand"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
        >
          <span className="inline-flex min-w-0 flex-wrap items-center gap-1.5">
            <PlugZap className="size-3.5 shrink-0 text-primary" aria-hidden />
            <span className="font-medium text-foreground">关联支路 {relays.length} 路</span>
            <span className="text-muted-foreground">
              （{RELAY_STATES.flatMap((s, i) => {
                const n = relays.filter(r => relayState(r.state) === s).length;
                return n || i < 2 ? [s.replace("当前", "") + " " + n] : [];
              }).join(" / ")}）
            </span>
          </span>
          <span className="inline-flex shrink-0 items-center gap-1 font-medium text-primary">
            {expanded ? "收起" : "展开"}支路明细
            {expanded ? <ChevronDown className="size-3.5" aria-hidden /> : <ChevronRight className="size-3.5" aria-hidden />}
          </span>
        </button>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="inline-flex items-center gap-1.5 whitespace-nowrap font-semibold text-foreground">
            <PlugZap className="size-3.5 text-primary" aria-hidden />
            <span>关联配电箱支路与供电保护</span>
          </h3>
          <div className="flex flex-wrap items-center gap-1.5">
            {protectedCount > 0 && (
              <span className="inline-flex items-center gap-1 whitespace-nowrap rounded-full border border-primary/25 bg-primary/10 px-2 py-0.5 text-[11px] font-medium text-primary">
                <ShieldCheck className="size-3" aria-hidden />
                24小时常供电支路保护（台账 {protectedCount} 路）
              </span>
            )}
            {mismatchCount > 0 && (
              <span className="inline-flex items-center gap-1 whitespace-nowrap rounded-full border border-orange-500/30 bg-orange-500/15 px-2 py-0.5 text-[11px] font-semibold text-orange-800 dark:text-orange-300">
                <AlertTriangle className="size-3" aria-hidden />
                含 {mismatchCount} 路分闸反馈待核
              </span>
            )}
          </div>
        </div>
      )}

      {unbound > 0 && (
        <p className="rounded-md bg-muted/50 px-2.5 py-1 text-[11px] text-muted-foreground">
          目标中 {unbound} 盏未匹配本箱支路
        </p>
      )}

      {compact && !expanded ? null : relays.length ? (
        <div className="space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-1 text-[11px]">
            <span className="font-medium tabular-nums text-foreground">
              共关联 {groups.size} 座配电箱 / {relays.length} 路支路
            </span>
            {!compact && hidden > 0 && (
              <button
                type="button"
                data-testid="control-relays-expand"
                aria-expanded={expanded}
                onClick={() => setExpanded(!expanded)}
                className="inline-flex items-center gap-0.5 whitespace-nowrap font-medium text-primary hover:underline"
              >
                <span>{expanded ? "收起其余支路" : `展开其余 ${hidden} 路支路`}</span>
                {expanded ? <ChevronDown className="size-3" aria-hidden /> : <ChevronRight className="size-3" aria-hidden />}
              </button>
            )}
          </div>
          <p className="text-[11px] leading-4 text-muted-foreground">
            以下是近 2 小时的监测数据。显示分闸却仍有电流时，请到现场核查。
          </p>

          {Array.from(groups, ([code, rows]) => {
            const first = rows[0]!;
            const shown = expanded ? rows : rows.filter((r) => visible.has(r));
            return (
              <section
                key={code}
                data-testid={"relay-group-" + code}
                className="min-w-0 space-y-2 rounded-lg border border-border/60 bg-muted/20 p-2.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
                  <h4 className="min-w-0 break-words font-semibold text-foreground">
                    <span className="mr-1.5 inline-block rounded-md border border-primary/20 bg-primary/10 px-1.5 py-0.5 font-mono text-[11px] text-primary">
                      {first.cabinet_code || code.slice(-4) || "箱号待核"}
                    </span>
                    {first.cabinet_name || "配电箱"}
                  </h4>
                  {first.last_patrol_time && (
                    <span className="whitespace-nowrap text-[11px] tabular-nums text-muted-foreground">
                      巡测 {first.last_patrol_time}
                    </span>
                  )}
                </div>

                <div className="flex flex-wrap gap-1.5 text-[11px] tabular-nums">
                  <span className="rounded bg-muted px-1.5 py-0.5 text-muted-foreground">共 {rows.length} 路</span>
                  {RELAY_STATES.map((state, i) => {
                    const count = rows.filter((r) => relayState(r.state) === state).length;
                    return count || i < 2 ? (
                      <span
                        key={state}
                        className={cn(
                          "rounded px-1.5 py-0.5",
                          state === "当前合闸" && count > 0
                            ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                            : state === "分闸反馈待核" && count > 0
                              ? "bg-orange-500/15 font-medium text-orange-800 dark:text-orange-300"
                              : "bg-muted/70 text-muted-foreground",
                        )}
                      >
                        {state.replace("当前", "")} {count}
                      </span>
                    ) : null;
                  })}
                </div>

                {shown.length > 0 && (
                  <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,9.5rem),1fr))] gap-1.5">
                    {shown.map((relay) => {
                      const state = relayState(relay.state);
                      return (
                        <div
                          key={relay.rtu_code + "-" + relay.relay_no}
                          className={cn(
                            "flex min-w-0 flex-col gap-1 rounded-lg border px-2.5 py-2 transition-colors",
                            relay.protected_24h
                              ? "border-primary/40 bg-primary/[0.06]"
                              : state === "分闸反馈待核"
                                ? "border-orange-500/40 bg-orange-500/[0.06]"
                                : "border-border/60 bg-card",
                          )}
                        >
                          <div className="flex items-center justify-between gap-1.5">
                            <span className="min-w-0 break-words font-medium text-foreground">{relayLabel(relay)}</span>
                            <span
                              data-testid="relay-position"
                              className={cn(
                                "inline-flex shrink-0 items-center gap-1 whitespace-nowrap text-[11px] font-medium",
                                state === "当前合闸"
                                  ? "text-emerald-700 dark:text-emerald-400"
                                  : state === "分闸反馈待核"
                                    ? "text-orange-800 dark:text-orange-300"
                                    : state === "当前分闸"
                                      ? "text-slate-600 dark:text-slate-300"
                                      : "text-muted-foreground",
                              )}
                            >
                              <span
                                className={cn(
                                  "size-1.5 rounded-full",
                                  state === "当前合闸"
                                    ? "bg-emerald-500"
                                    : state === "分闸反馈待核"
                                      ? "bg-orange-500"
                                      : "bg-slate-400",
                                )}
                                aria-hidden
                              />
                              {state}
                            </span>
                          </div>
                          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                            {relay.target_lamps != null && (
                              <span className="text-muted-foreground">目标 {relay.target_lamps} 盏</span>
                            )}
                            {state === "分闸反馈待核" && (
                              <span className="font-medium text-orange-800 dark:text-orange-300">
                                有电流{relay.current_a != null ? " " + relay.current_a + " A" : ""}，核对开关反馈
                              </span>
                            )}
                            {relay.protected_24h && (
                              <span className="inline-flex items-center gap-1 rounded bg-primary/12 px-1.5 py-0.5 text-[10.5px] font-medium text-primary">
                                <ShieldCheck className="size-3" aria-hidden />
                                🔒 24小时常供电保护（禁断电）
                              </span>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>
            );
          })}
        </div>
      ) : (
        <p className="rounded-lg border border-dashed border-border/70 bg-muted/20 px-3 py-2.5 text-muted-foreground">
          {loading ? "正在读取关联支路保护状态..." : "未查到关联支路，请核对设备台账。"}
        </p>
      )}
    </section>
  );
}

export function ControlSimulatorView({
  data,
  loading,
  focus,
  focusSeq,
  onSimulate,
  onControlAct,
  loadPlans,
  strategy,
  onStrategyChange,
  actPlans,
  plansRevision,
  onSendPrompt,
}: {
  data: CanvasControlSimResponse | null;
  loading: boolean;
  focus: SmartLightCanvasFocusTarget | null;
  focusSeq: number;
  onSimulate: (params: {
    dim_start?: string;
    dim_end?: string;
    target_type: CanvasControlTargetType;
    target: string;
    main_enabled: boolean;
    main_dimming: number;
    aux_enabled: boolean;
    aux_dimming: number;
  }, debounce?: boolean) => void;
  strategy?: StudioRpc;
  onStrategyChange?: () => void;
  loadPlans: () => Promise<unknown>;
  actPlans?: (request: PlanRequest) => Promise<unknown>;
  plansRevision?: number;
  onControlAct: (params: {
    step: "prepare" | "confirm" | "revert";
    operation_id?: string;
    target_type: CanvasControlTargetType;
    target: string;
    main_enabled: boolean;
    main_dimming: number;
    aux_enabled: boolean;
    aux_dimming: number;
  }) => Promise<CanvasControlActResponse>;
  onSendPrompt: (prompt: string) => void;
}) {
  const showPlans = focus?.category === "plans_overview" || focus?.category === "plan_gaps" || focus?.category === "expired_plans";
  const [view, setView] = useState(showPlans ? "plans" : focus?.category === "strategy_studio" ? "studio" : "sandbox");
  const [seed, setSeed] = useState<Seed>(focus?.road ? { roads: [focus.road] } : {});
  const [fine, setFine] = useState(false);
  const [catalog, setCatalog] = useState<StudioCatalog>();
  const [catalogFailed, setCatalogFailed] = useState(false);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    let current = true;
    if (!strategy) return;
    setCatalogFailed(false);
    void strategy<StudioCatalog>({ action: "catalog" }).then(result => {
      if (current && result?.roads?.length) setCatalog(result);
      else if (current) setCatalogFailed(true);
    }).catch(() => { if (current) setCatalogFailed(true); });
    return () => { current = false; };
  }, [strategy, reload, plansRevision]);
  const [dimStart, setDimStart] = useState("22:30");
  const [dimEnd, setDimEnd] = useState("");
  const tabsRef = useRef<HTMLDivElement>(null);
  const [targetType, setTargetType] = useState<CanvasControlTargetType>("street");
  const [targetValue, setTargetValue] = useState<string>("");
  const [targetFilter, setTargetFilter] = useState("");
  useEffect(() => { setTargetFilter(""); }, [targetType]);
  const [contextRoad, setContextRoad] = useState<string>("");
  const [mainChecked, setMainEnabled] = useState<boolean>(true);
  const [mainDimming, setMainDimming] = useState<number>(100);
  const [auxChecked, setAuxEnabled] = useState<boolean>(true);
  const [auxDimming, setAuxDimming] = useState<number>(50);
  const [stage, setStage] = useState<ControlStage>({ kind: "draft" });
  const [busyStep, setBusyStep] = useState<"prepare" | "confirm" | "revert" | null>(null);
  const beginAttempt = useToastAttempt(
    JSON.stringify([focusSeq, targetType, targetValue, mainChecked, mainDimming, auxChecked, auxDimming]),
  );

  const pendingAct = useRef(false);
  const consumedLocalFocusSeqRef = useRef<number>(-1);

  useEffect(() => {
    if (!data) return;
    if (!targetValue && data.selected_target.target && data.selected_target.target_type === targetType) {
      setTargetType(data.selected_target.target_type);
      setTargetValue(data.selected_target.target);
      setContextRoad(data.selected_target.road ?? "");
    }
  }, [data, targetType, targetValue]);

  useEffect(() => {
    if (!focus || focusSeq <= consumedLocalFocusSeqRef.current) return;
    consumedLocalFocusSeqRef.current = focusSeq;
    const nextType: CanvasControlTargetType =
      focus.target_type
      ?? (focus.pole_code
        ? "pole"
        : focus.cabinet_code || focus.rtu_code || focus.kind === "cabinet"
          ? "cabinet"
          : "street");
    const nextTarget =
      focus.target ?? focus.pole_code ?? focus.cabinet_code ?? focus.rtu_code ?? focus.road ?? "";
    if (focus.category === "strategy_studio") {
      setSeed(focus.road ? { roads: [focus.road] } : {});
      setView("studio");
      return;
    }
    if (showPlans || nextTarget) setView(showPlans ? "plans" : "sandbox");
    if (nextTarget) {
      setDimStart(focus.dim_start ?? "22:30");
      setDimEnd(focus.dim_end ?? "");
      setTargetType(nextType);
      setTargetValue(nextTarget);
      setContextRoad(focus.road ?? "");
      setMainEnabled(focus.main_enabled ?? true);
      setMainDimming(focus.main_dimming ?? 100);
      setAuxEnabled(focus.aux_enabled ?? true);
      setAuxDimming(focus.aux_dimming ?? 50);
      setStage({ kind: "draft" });
    }
  }, [focus, focusSeq, showPlans]);

  function scheduleSimulate(
    next: {
      target_type: CanvasControlTargetType;
      target: string;
      main_enabled: boolean;
      main_dimming: number;
      aux_enabled: boolean;
      aux_dimming: number;
    },
    immediate = false,
  ) {
    if (!next.target) return;
    const params = { ...next, ...(validWindow ? windowParams(dimStart, dimEnd) : {}) };
    if (immediate) onSimulate(params);
    else onSimulate(params, true);
  }

  const streetOptions = useMemo(
    () => (data?.targets ?? []).filter((t) => t.target_type === "street"),
    [data?.targets],
  );

  const cabinetOptions = useMemo(() => {
    const map = new Map<string, CanvasControlTargetOption>();
    for (const c of data?.cabinets ?? []) {
      map.set(c.value, c);
    }
    for (const t of data?.targets ?? []) {
      if (t.target_type === "cabinet" && !map.has(t.value)) {
        map.set(t.value, t);
      }
    }
    return Array.from(map.values());
  }, [data?.cabinets, data?.targets]);

  const poleOptions = useMemo(
    () => (data?.targets ?? []).filter((t) => t.target_type === "pole"),
    [data?.targets],
  );

  const targetOptions = useMemo(() => {
    const activeType = targetValue ? targetType : (data?.selected_target.target_type ?? "street");
    const activeVal = targetValue || data?.selected_target.target || "";
    const pool =
      activeType === "cabinet"
        ? [...cabinetOptions]
        : activeType === "pole"
          ? [...poleOptions]
          : [...streetOptions];

    if (activeVal && !pool.some((opt) => opt.target_type === activeType && opt.value === activeVal)) {
      const sel = data?.selected_target;
      const totalLamps = (sel?.main_lamps ?? 0) + (sel?.aux_lamps ?? 0) + (sel?.other_lamps ?? 0);
      const prefix = activeType === "pole" ? "单杆" : activeType === "cabinet" ? "配电箱" : "道路";
      pool.unshift({
        target_type: activeType,
        value: activeVal,
        label: sel?.label || `${prefix}：${activeVal}`,
        poles: sel?.poles ?? 0,
        lamps: totalLamps,
        ...(contextRoad ? { road: contextRoad } : {}),
      });
    }
    return pool;
  }, [cabinetOptions, contextRoad, data?.selected_target, poleOptions, streetOptions, targetType, targetValue]);

  const effectiveTarget = targetValue || (targetType === data?.selected_target.target_type ? data.selected_target.target : "");
  const targetQuery = targetFilter.trim().toLowerCase();
  const matchingTargets = targetQuery ? targetOptions.filter(opt =>
    [opt.label, opt.value, opt.road].some(value => value?.toLowerCase().includes(targetQuery))) : targetOptions;
  const currentOption = targetOptions.find(opt => opt.value === effectiveTarget);
  const visibleTargets = currentOption && !matchingTargets.includes(currentOption)
    ? [currentOption, ...matchingTargets] : matchingTargets;
  const sel = data?.selected_target.target === effectiveTarget && data.selected_target.target_type === targetType
    ? data.selected_target : undefined;

  const inactive = sel?.cabinet_state === "disabled";
  const mainEnabled = mainChecked && !!sel?.main_lamps;
  const auxEnabled = auxChecked && !!sel?.aux_lamps;
  const affectedLamps =
    (mainEnabled ? (sel?.main_lamps ?? 0) : 0) + (auxEnabled ? (sel?.aux_lamps ?? 0) : 0);

  function handleSwitchTargetType(nextType: CanvasControlTargetType) {
    setMainEnabled(true);
    setAuxEnabled(true);
    setTargetType(nextType);
    setContextRoad("");
    setStage({ kind: "draft" });
    const nextDefault =
      nextType === "cabinet"
        ? cabinetOptions[0]?.value ?? ""
        : nextType === "pole"
          ? poleOptions[0]?.value ?? ""
          : streetOptions[0]?.value ?? "";
    setTargetValue(nextDefault);
    if (nextDefault) {
      scheduleSimulate(
        {
          target_type: nextType,
          target: nextDefault,
          main_enabled: true,
          main_dimming: mainDimming,
          aux_enabled: true,
          aux_dimming: auxDimming,
        },
        true,
      );
    }
  }

  function applyPreset(main: number | null, aux: number, road?: string) {
    if (road) {
      setView("sandbox");
      setTargetType("street");
      setTargetValue(road);
      setContextRoad(road);
      tabsRef.current?.scrollIntoView?.({ block: "nearest" });
    }
    setStage({ kind: "draft" });
    setMainEnabled(main !== null);
    setMainDimming(main ?? mainDimming);
    setAuxEnabled(true);
    setAuxDimming(aux);
    scheduleSimulate({
      target_type: road ? "street" : targetType, target: road ?? effectiveTarget,
      main_enabled: main !== null, main_dimming: main ?? mainDimming,
      aux_enabled: true, aux_dimming: aux,
    }, true);
  }

  async function runStep(step: "prepare" | "confirm" | "revert", operationId?: string, receipt?: CanvasControlReceipt) {
    const target = receipt?.target ?? effectiveTarget;
    if (pendingAct.current || !target || (inactive && step !== "revert") || (step === "prepare" && (!affectedLamps || loading))) return;
    pendingAct.current = true;
    setBusyStep(step);
    const attempt = beginAttempt();
    try {
      const response = await onControlAct({
        step,
        ...(operationId ? { operation_id: operationId } : {}),
        target_type: receipt?.target_type ?? targetType,
        target,
        main_enabled: mainEnabled,
        main_dimming: mainDimming,
        aux_enabled: auxEnabled,
        aux_dimming: auxDimming,
      });
      if (!attempt.current()) return;
      if (response.stage === "conflict" || response.stage === "failed") {
        setStage({ kind: "draft" });
        attempt.show?.({
          tone: "error",
          message: response.message,
        });
      } else if (response.stage === "prepared") {
        setStage({ kind: "prepared", proposal: response.proposal });
      } else if (response.stage === "applied") {
        if (response.result.status !== "applied") {
          setStage({ kind: "draft" });
          attempt.show?.({
            tone: "error",
            message: response.result.message,
          });
          return;
        }
        if (!operationId) throw new Error("缺少操作编号，请先核对回执。");
        setStage({ kind: "applied", operationId, result: response.result, rehearsal: response.rehearsal });
        attempt.show?.({
          tone: "success",
          message: response.rehearsal
            ? `模拟记录已生成（未开启现场控灯权限，未操作现场设备） ${response.result.receipt_code ?? ""}`
            : `控灯指令已正式下发，回执 ${response.result.receipt_code ?? ""}`,
        });
      } else if (response.stage === "reverted") {
        if (!receipt || (stage.kind === "applied" && stage.operationId === operationId)) {
          setStage({ kind: "draft" });
        }
        attempt.show?.({
          tone: "info",
          message: response.message || `已解除 ${target} 的临时控制，恢复原方案运行`,
        });
      }
    } catch (err) {
      if (!attempt.current()) return;
      setStage({ kind: "draft" });
      const errMsg = err instanceof Error ? err.message : "控灯操作请求失败，请稍后重试";
      attempt.show?.({
        tone: "error",
        message: errMsg,
      });
    } finally {
      pendingAct.current = false;
      setBusyStep(null);
    }
  }

  function handleConfirmClick(ev: MouseEvent<HTMLButtonElement>, operationId: string) {
    if (ev.detail > 1) return;
    void runStep("confirm", operationId);
  }

  const sim = sel ? data?.simulation : undefined;
  const sunset = sim?.sunset || "17:53";
  const sunrise = sim?.sunrise || "07:15";
  const minute = (time: string) => {
    const [h, m] = time.split(":").map(Number);
    return ((h ?? 0) + 12) % 24 * 60 + (m ?? 0);
  };
  const duration = minute(sunrise) - minute(sunset);
  const valid = (start: string, stop: string) => !!start && minute(start) >= minute(sunset) &&
    minute(start) < minute(stop || sunrise) && minute(stop || sunrise) <= minute(sunrise);
  const validWindow = valid(dimStart, dimEnd);
  const nightly = sim?.nightly_saved_kwh;
  const monthly = sim?.monthly_saved_kwh;
  const costSaved = sim?.monthly_saved_cny;
  const hasSavings = nightly != null && monthly != null && costSaved != null;
  const summary = validWindow && !loading && affectedLamps && sel && hasSavings
    ? `【照明节电测算】目标：${sel.label || sel.target}（${sel.poles} 杆 / 涉及 ${affectedLamps} 盏）`
      + ` / 时段：${dimStart} 至 ${dimEnd || `日出(${sunrise})`}`
      + ` / 调光设置：主道 ${mainEnabled ? mainDimming + "%" : "保持不变"}、辅道 ${auxEnabled ? auxDimming + "%" : "保持不变"}`
      + ` / 预计每晚省电 ${nightly} 度，每月省电 ${monthly} 度（约省电费 ${costSaved} 元）`
    : "";
  const { copied, copy } = useCopyFeedback(summary);
  const windowParams = (start: string, stop: string) => ({
    ...(start !== "22:30" && { dim_start: start }), ...(stop && { dim_end: stop }),
  });
  function setWindow(start: string, stop: string) {
    setDimStart(start);
    setDimEnd(stop);
    setStage({ kind: "draft" });
    if (valid(start, stop) && effectiveTarget) onSimulate({
      target: effectiveTarget, target_type: targetType, main_enabled: mainEnabled, main_dimming: mainDimming,
      aux_enabled: auxEnabled, aux_dimming: auxDimming, ...windowParams(start, stop),
    }, true);
  }
  const hours = (minute(dimEnd || sunrise) - minute(dimStart)) / 60;
  const xFor = (clock: string) => Math.round(46 + (minute(clock) - minute(sunset)) * 336 / duration);
  const change = xFor(dimStart);
  const stopX = xFor(dimEnd || sunrise);
  const curvePoints = [{ time: sunset, x: 46 },
    ...(change > 90 && change < 338 ? [{ time: dimStart, x: change }] : []),
    ...(stopX < 338 && stopX - change > 40 ? [{ time: dimEnd, x: stopX }] : []), { time: sunrise, x: 382 }];
  const line = (level: number) => {
    if (!validWindow) return "";
    const y = Math.round(112 - 0.74 * level);
    const resume = stopX < 382 ? `${stopX},38 382,38 ` : "";
    return `46,38 ${change},38 ${change},${y} ${stopX},${y} ${resume}382,112`;
  };
  const area = (level: number) => {
    const pts = line(level);
    return pts ? `46,112 ${pts} 382,112` : "";
  };

  function launch(next: Seed) {
    setSeed(next);
    setView("studio");
    tabsRef.current?.scrollIntoView?.({ block: "nearest" });
  }
  function saved() {
    setView("plans");
    setReload(v => v + 1);
    onStrategyChange?.();
  }
  const dimClause = [mainEnabled && `主道灯${mainDimming}%`, auxEnabled && `辅道灯${auxDimming}%`].filter(Boolean).join("、");
  const targetSeed: Seed = {
    ...(targetType === "street" ? { roads: [effectiveTarget] }
      : targetType === "pole" ? { pole: effectiveTarget } : { cabinet: effectiveTarget }),
    intent: `日落全亮，${dimClause ? `${dimStart} ${dimClause}，` : ""}${dimEnd ? dimEnd + "全亮，日出" : "日出"}关灯`,
  };

  const viewTabs = [
    ["studio", "AI 定制调光方案", Sparkles],
    ["plans", "全城现行控灯方案", CalendarClock],
    ["sandbox", "临时调光与节电测算", Settings2],
  ] as const;

  const viewSwitch = (
    <div ref={tabsRef} className="sl-card flex flex-wrap items-center justify-between gap-2.5 rounded-xl p-2">
      <div
        className="inline-flex flex-wrap gap-1 rounded-lg border border-border/60 bg-muted/60 p-1"
        role="group"
        aria-label="控灯与策略视图"
      >
        {viewTabs.map(([key, label, Icon]) => {
          const active = view === key;
          return (
            <button
              type="button"
              key={key}
              aria-pressed={active}
              disabled={busyStep !== null}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-all disabled:opacity-50",
                active
                  ? "bg-primary font-semibold text-primary-foreground shadow-sm"
                  : "text-muted-foreground hover:bg-background/70 hover:text-foreground",
              )}
              onClick={() => {
                if (key === "studio" && view !== key) setSeed({});
                setView(key);
              }}
            >
              <Icon className="size-3.5 shrink-0" aria-hidden />
              <span>{label}</span>
            </button>
          );
        })}
      </div>

      {catalog && (
        <div className="flex flex-wrap items-center gap-1.5 text-[11px] tabular-nums">
          {(["today", "winter", "summer"] as const).map((s, i) => (
            <span
              key={s}
              className={cn(
                "inline-flex items-center gap-1 rounded-full px-2.5 py-1",
                i === 0
                  ? "border border-primary/25 bg-primary/10 font-semibold text-primary"
                  : "border border-border/60 bg-muted/40 text-muted-foreground",
              )}
            >
              {i === 0 && <Moon className="size-3 shrink-0" aria-hidden />}
              <span>{["今日", "冬至", "夏至"][i]} 日落 {catalog.solar[s].sunset} / 日出 {catalog.solar[s].sunrise}</span>
            </span>
          ))}
        </div>
      )}
    </div>
  );

  if (view === "studio") return (
    <div className="min-w-0 space-y-3.5 px-3.5 pb-20 pt-3.5 [overflow-wrap:anywhere] sm:px-4 sm:pt-4" data-testid="smartlight-view-control">
      {viewSwitch}
      {catalog && strategy ? (
        <AiStrategyStudioPanel
          key={focusSeq}
          rpc={strategy}
          catalog={catalog}
          seed={focus?.category === "strategy_studio" && !seed.plan_id && !seed.intent && !seed.spec && focus.road ? { roads: [focus.road] } : seed}
          onSaved={saved}
        />
      ) : catalogFailed ? (
        <div className="sl-card flex items-center justify-between gap-3 rounded-xl p-3.5 text-xs">
          <span className="text-muted-foreground">道路目录与日出日落时间加载未成功</span>
          <Button size="sm" variant="outline" onClick={() => setReload(v => v + 1)}>重新加载道路与日出日落时间</Button>
        </div>
      ) : (
        <div className="sl-card rounded-xl p-4 text-xs text-muted-foreground">正在加载道路与日出日落时间…</div>
      )}
    </div>
  );

  if (view === "plans") return (
    <div className="min-w-0 space-y-3.5 px-3.5 pb-20 pt-3.5 [overflow-wrap:anywhere] sm:px-4 sm:pt-4" data-testid="smartlight-view-control">
      {viewSwitch}
      {catalog && strategy && (
        <StudioSavedPlans
          catalog={catalog}
          launch={launch}
          restore={id => {
            if (!window.confirm("撤销这套工作台方案及其关联的支路时间和分时电流基准？")) return;
            void strategy({ action: "restore", plan_id: id }).then(saved).catch(() =>
              beginAttempt().show?.({ tone: "error", message: "撤销未完成，请刷新重试。" }));
          }}
        />
      )}
      <CityPlansTimelinePanel
        key={focusSeq}
        revision={plansRevision}
        load={loadPlans}
        onSendPrompt={onSendPrompt}
        initialView={focus?.category === "expired_plans" ? "expired" : focus?.category === "plan_gaps" ? "gaps" : undefined}
        launch={strategy ? launch : undefined}
        act={async request => { const result = await actPlans?.(request); setReload(v => v + 1); return result; }}
        onImport={(road) => applyPreset(100, 50, road)}
      />
    </div>
  );

  return (
    <div className="min-w-0 space-y-3.5 px-3.5 pb-20 pt-3.5 [overflow-wrap:anywhere] sm:px-4 sm:pt-4" data-testid="smartlight-view-control">
      {viewSwitch}

      {/* Unified Sandbox Command Header */}
      <div className="sl-card space-y-3 rounded-xl p-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex items-center gap-2.5">
            <div className="flex size-9 shrink-0 items-center justify-center rounded-xl border border-primary/25 bg-primary/10 text-primary">
              <Zap className="size-4" aria-hidden />
            </div>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-sm font-bold text-foreground">夜间临时调光与节电试算</h2>
                <span
                  className={cn(
                    "inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-medium",
                    data?.live_control
                      ? "border-destructive/30 bg-destructive/10 text-destructive"
                      : "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
                  )}
                >
                  {data?.live_control ? <ShieldAlert className="size-3" aria-hidden /> : <ShieldCheck className="size-3" aria-hidden />}
                  <span>{data?.live_control ? "已开启现场控灯权限，确认后临时调光" : "仅模拟控灯，不改变现场亮度"}</span>
                </span>
              </div>
              <p className="mt-0.5 text-[11px] text-muted-foreground">
                按道路、配电箱或单杆试算主辅灯臂独立调光收益，支持两步安全确认与一键恢复原方案
              </p>
            </div>
          </div>

          {catalog && sel && strategy && (
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={!!busyStep}
                aria-expanded={fine}
                onClick={() => setFine(!fine)}
                className="h-8 text-xs"
              >
                {fine ? "收起详细设置" : "模拟隔杆亮灯，选择路侧和灯具用途"}
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={!!busyStep}
                onClick={() => launch(targetSeed)}
                className="h-8 border-primary/30 bg-primary/10 text-xs font-medium text-primary hover:bg-primary/15"
              >
                <Sparkles className="mr-1 size-3.5" aria-hidden />
                转为长期自动方案（用 AI 细化）
              </Button>
            </div>
          )}
        </div>

        {inactive && (
          <div className="flex items-center gap-2 rounded-lg border border-border bg-muted/50 px-3 py-2 text-xs font-medium text-muted-foreground">
            <AlertTriangle className="size-3.5 shrink-0" aria-hidden />
            <span>所属配电箱已停用，仅展示台账测算，暂停预览。</span>
          </div>
        )}
        {sel?.cabinet_state === "offline" && (
          <div className="flex items-center gap-2 rounded-lg border border-orange-500/30 bg-orange-500/10 px-3 py-2 text-xs font-medium text-orange-800 dark:text-orange-200">
            <AlertTriangle className="size-3.5 shrink-0" aria-hidden />
            <span>终端离线，未确认供电状态。测算不代表指令可送达。</span>
          </div>
        )}
        {catalog && sel && strategy && fine && (
          <div className="border-t border-border/60 pt-3">
            <AiStrategyStudioPanel key={JSON.stringify(targetSeed)} rpc={strategy} seed={targetSeed} catalog={catalog} transfer={launch} onSaved={saved} />
          </div>
        )}
      </div>

      <div className="sl-control-grid">
        {/* Left Column: Target Scope + Scenario Presets + Dual-Arm Dimming + Relay Protection */}
        <div className="sl-control-col-6 sl-card space-y-3.5 rounded-xl p-3.5">
          {/* 1. Target Scope Selector */}
          <div className="space-y-2.5 rounded-xl border border-border/70 bg-muted/25 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label htmlFor="smartlight-ctrl-target" className="inline-flex items-center gap-1.5 text-xs font-bold text-foreground">
                <Layers className="size-3.5 text-primary" aria-hidden />
                <span>控制目标范围</span>
              </label>
              <div
                role="group"
                aria-label="选择控灯范围方式"
                className="inline-flex flex-wrap rounded-lg border border-border/70 bg-background p-0.5 text-[11px]"
              >
                <button
                  type="button"
                  data-testid="ctrl-mode-street"
                  aria-pressed={targetType === "street"}
                  onClick={() => handleSwitchTargetType("street")}
                  className={cn(
                    "rounded-md px-2 py-1 font-medium transition-all",
                    targetType === "street"
                      ? "bg-primary font-semibold text-primary-foreground shadow-sm"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  按道路控灯
                </button>
                <button
                  type="button"
                  data-testid="ctrl-mode-cabinet"
                  aria-pressed={targetType === "cabinet"}
                  onClick={() => handleSwitchTargetType("cabinet")}
                  className={cn(
                    "rounded-md px-2 py-1 font-medium transition-all",
                    targetType === "cabinet"
                      ? "bg-primary font-semibold text-primary-foreground shadow-sm"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  按配电箱控灯
                </button>
                {targetType === "pole" || poleOptions.length > 0 ? (
                  <button
                    type="button"
                    data-testid="ctrl-mode-pole"
                    aria-pressed={targetType === "pole"}
                    onClick={() => handleSwitchTargetType("pole")}
                    className={cn(
                      "rounded-md px-2 py-1 font-medium transition-all",
                      targetType === "pole"
                        ? "bg-primary font-semibold text-primary-foreground shadow-sm"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    按单杆控灯
                  </button>
                ) : null}
              </div>
            </div>

            {targetType === "cabinet" && contextRoad ? (
              <div
                data-testid="control-cabinet-scope-note"
                className="rounded-lg border border-primary/30 bg-primary/10 px-2.5 py-1.5 text-[11px] font-medium text-foreground"
              >
                按本箱全部供电范围控灯（来源道路：{contextRoad}）
              </div>
            ) : null}

            <div className="grid gap-2 sm:grid-cols-[1fr_auto]">
              <div className="relative flex items-center">
                <Search className="pointer-events-none absolute left-2.5 size-3.5 text-muted-foreground" aria-hidden />
                <input
                  type="search"
                  data-testid="ctrl-target-filter"
                  aria-label="快速过滤控制目标"
                  placeholder="快速过滤道路或配电箱..."
                  value={targetFilter}
                  onChange={e => setTargetFilter(e.target.value)}
                  className="h-8 w-full min-w-0 rounded-lg border border-border/80 bg-background pl-8 pr-2.5 text-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                />
              </div>
              <span className="inline-flex h-8 shrink-0 items-center rounded-lg border border-border/60 bg-background px-2.5 text-[11px] tabular-nums text-muted-foreground">
                {!data && loading ? "加载中…" : `匹配 ${matchingTargets.length} 项`}
              </span>
            </div>

            <select
              id="smartlight-ctrl-target"
              aria-label="控制目标范围"
              value={encodeTargetKey(targetType, effectiveTarget)}
              onChange={(ev) => {
                const decoded = decodeTargetKey(ev.target.value);
                setContextRoad("");
                setMainEnabled(true);
                setAuxEnabled(true);
                setTargetType(decoded.targetType);
                setTargetValue(decoded.value);
                setStage({ kind: "draft" });
                scheduleSimulate(
                  {
                    target_type: decoded.targetType,
                    target: decoded.value,
                    main_enabled: true,
                    main_dimming: mainDimming,
                    aux_enabled: true,
                    aux_dimming: auxDimming,
                  },
                  true,
                );
              }}
              className="h-9 w-full min-w-0 max-w-full rounded-lg border border-border/80 bg-card px-2.5 text-xs font-medium text-foreground shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
            >
              {!data && loading && <option value="">正在读取控灯范围…</option>}
              {visibleTargets.map((opt) => (
                <option
                  key={encodeTargetKey(opt.target_type, opt.value)}
                  value={encodeTargetKey(opt.target_type, opt.value)}
                >
                  {opt.label}
                </option>
              ))}
            </select>

            {sel ? (
              <div
                data-testid="control-target-breakdown"
                className="flex flex-wrap items-center gap-1.5 pt-0.5 font-mono text-[11px]"
              >
                <span className="rounded-md border border-border/70 bg-card px-2 py-0.5 font-semibold text-foreground">
                  {sel.poles}杆
                </span>
                <span className="rounded-md border border-primary/25 bg-primary/10 px-2 py-0.5 text-primary">
                  主{sel.main_lamps}盏({sel.main_kw?.toLocaleString() ?? "暂无"}kW)
                </span>
                <span className="rounded-md border border-orange-500/25 bg-orange-500/10 px-2 py-0.5 text-orange-800 dark:text-orange-300">
                  辅{sel.aux_lamps}盏({sel.aux_kw?.toLocaleString() ?? "暂无"}kW)
                </span>
                {sel.other_lamps > 0 && (
                  <span className="rounded-md border border-border/70 bg-card px-2 py-0.5 text-muted-foreground">
                    其他灯臂{sel.other_lamps}盏({sel.other_kw.toLocaleString()}kW)
                  </span>
                )}
              </div>
            ) : null}
          </div>

          {/* 2. Quick Scenario Presets */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-foreground">常用调光场景</span>
              <span className="text-[11px] text-muted-foreground">点击快速套用亮度组合</span>
            </div>
            <div className="grid grid-cols-2 gap-2" role="group" aria-label="常用调光场景">
              {PRESETS.map(({ label, desc, main, aux, needsAux }) => {
                const isPressed = !!affectedLamps
                  && (!sel?.main_lamps ? main === null : (main === null ? !mainEnabled : mainEnabled && mainDimming === main))
                  && (sel?.aux_lamps ? auxEnabled && auxDimming === aux : !needsAux);
                return (
                  <button
                    key={label}
                    type="button"
                    disabled={busyStep !== null || !sel || (!sel.main_lamps && !sel.aux_lamps) || (!sel.aux_lamps && needsAux)}
                    aria-pressed={isPressed}
                    className={cn(
                      "group flex flex-col justify-between gap-1.5 rounded-xl border p-2.5 text-left text-xs transition-all disabled:opacity-45",
                      isPressed
                        ? "border-primary bg-primary/[0.08] ring-1 ring-primary/30"
                        : "border-border/70 bg-card hover:border-primary/40 hover:bg-accent/50",
                    )}
                    onClick={() => applyPreset(main, aux)}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="font-semibold text-foreground">{label}</span>
                      <span className="font-mono text-[11px] font-medium text-primary">
                        {[sel?.main_lamps ? "主" + (main === null ? "不变" : main + "%") : "",
                          sel?.aux_lamps ? "辅" + aux + "%" : ""].filter(Boolean).join(" / ")}
                      </span>
                    </div>
                    <span className="text-[11px] leading-4 text-muted-foreground">{desc}</span>
                    <div className="grid grid-cols-2 gap-1 pt-0.5" aria-hidden>
                      <div className="h-1 overflow-hidden rounded-full bg-muted">
                        <div
                          className="h-full rounded-full bg-primary transition-all"
                          style={{ width: `${main === null ? (mainEnabled ? mainDimming : 0) : main}%`, opacity: main === null ? 0.35 : 1 }}
                        />
                      </div>
                      <div className="h-1 overflow-hidden rounded-full bg-muted">
                        <div className="h-full rounded-full bg-orange-500 transition-all" style={{ width: `${aux}%` }} />
                      </div>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>

          {/* 3. Dual-Arm Independent Dimming Controls */}
          <div className="space-y-2.5 rounded-xl border border-border/80 bg-muted/25 p-3">
            <div className="flex flex-wrap items-center justify-between gap-1 text-xs">
              <span className="inline-flex items-center gap-1.5 font-bold text-foreground">
                <Zap className="size-3.5 text-primary" aria-hidden />
                <span>双臂灯头独立调光</span>
              </span>
              <span className="rounded-full bg-emerald-500/10 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300">
                仅调已勾选灯臂
              </span>
            </div>

            {/* Main Road Arm Card */}
            <div
              className={cn(
                "space-y-2 rounded-lg border p-2.5 transition-colors",
                mainEnabled ? "border-primary/35 bg-card shadow-sm" : "border-border/60 bg-muted/30",
              )}
            >
              <div className="flex flex-wrap items-center justify-between gap-1.5 text-xs">
                <label className="flex cursor-pointer items-center gap-2 font-semibold text-foreground">
                  <input
                    type="checkbox"
                    aria-label="勾选控制主道灯"
                    disabled={!sel?.main_lamps}
                    checked={mainEnabled}
                    onChange={(ev) => {
                      const checked = ev.target.checked;
                      setMainEnabled(checked);
                      setStage({ kind: "draft" });
                      scheduleSimulate(
                        {
                          target_type: targetType,
                          target: effectiveTarget,
                          main_enabled: checked,
                          main_dimming: mainDimming,
                          aux_enabled: auxEnabled,
                          aux_dimming: auxDimming,
                        },
                        true,
                      );
                    }}
                    className="size-3.5 accent-primary"
                  />
                  <span className="inline-flex items-center gap-1.5">
                    <span className="size-2 rounded-full bg-primary" aria-hidden />
                    <span>主道灯</span>
                  </span>
                </label>
                <span
                  className={cn(
                    "rounded-md px-2 py-0.5 font-mono text-xs font-semibold tabular-nums",
                    mainEnabled ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground",
                  )}
                >
                  {mainEnabled
                    ? `${mainDimming}%（${mainDimming === 0 ? "关闭" : mainDimming === 100 ? "全亮" : "调光"}）`
                    : !sel && loading ? "读取中…" : sel?.main_lamps ? "保持原状" : "无主道灯"}
                </span>
              </div>

              <input
                type="range"
                aria-label="主道灯调光百分比"
                min={0}
                max={100}
                step={10}
                disabled={!mainEnabled}
                value={mainDimming}
                onChange={(ev) => {
                  const val = Number(ev.target.value);
                  setMainDimming(val);
                  setStage({ kind: "draft" });
                  scheduleSimulate({
                    target_type: targetType,
                    target: effectiveTarget,
                    main_enabled: mainEnabled,
                    main_dimming: val,
                    aux_enabled: auxEnabled,
                    aux_dimming: auxDimming,
                  });
                }}
                className="h-1.5 w-full cursor-pointer accent-primary disabled:cursor-not-allowed disabled:opacity-40"
              />

              <div className="flex items-center justify-between gap-1">
                {QUICK_DIM_STEPS.map((pct) => (
                  <button
                    key={pct}
                    type="button"
                    disabled={!mainEnabled || busyStep !== null}
                    onClick={() => {
                      setMainDimming(pct);
                      setStage({ kind: "draft" });
                      scheduleSimulate({
                        target_type: targetType,
                        target: effectiveTarget,
                        main_enabled: mainEnabled,
                        main_dimming: pct,
                        aux_enabled: auxEnabled,
                        aux_dimming: auxDimming,
                      }, true);
                    }}
                    className={cn(
                      "flex-1 rounded py-0.5 font-mono text-[10.5px] tabular-nums transition-colors disabled:opacity-40",
                      mainEnabled && mainDimming === pct
                        ? "bg-primary font-semibold text-primary-foreground"
                        : "bg-muted/70 text-muted-foreground hover:bg-accent hover:text-foreground",
                    )}
                  >
                    {pct}%
                  </button>
                ))}
              </div>
            </div>

            {/* Aux Road Arm Card */}
            <div
              className={cn(
                "space-y-2 rounded-lg border p-2.5 transition-colors",
                auxEnabled ? "border-orange-500/40 bg-card shadow-sm" : "border-border/60 bg-muted/30",
              )}
            >
              <div className="flex flex-wrap items-center justify-between gap-1.5 text-xs">
                <label className="flex cursor-pointer items-center gap-2 font-semibold text-foreground">
                  <input
                    type="checkbox"
                    aria-label="勾选控制辅道灯"
                    disabled={!sel?.aux_lamps}
                    checked={auxEnabled}
                    onChange={(ev) => {
                      const checked = ev.target.checked;
                      setAuxEnabled(checked);
                      setStage({ kind: "draft" });
                      scheduleSimulate(
                        {
                          target_type: targetType,
                          target: effectiveTarget,
                          main_enabled: mainEnabled,
                          main_dimming: mainDimming,
                          aux_enabled: checked,
                          aux_dimming: auxDimming,
                        },
                        true,
                      );
                    }}
                    className="size-3.5 accent-orange-500"
                  />
                  <span className="inline-flex items-center gap-1.5">
                    <span className="size-2 rounded-full bg-orange-500" aria-hidden />
                    <span>辅道灯</span>
                  </span>
                </label>
                <span
                  className={cn(
                    "rounded-md px-2 py-0.5 font-mono text-xs font-semibold tabular-nums",
                    auxEnabled
                      ? "bg-orange-500/15 text-orange-800 dark:text-orange-300"
                      : "bg-muted text-muted-foreground",
                  )}
                >
                  {auxEnabled
                    ? `${auxDimming}%（${auxDimming === 0 ? "关闭" : auxDimming === 100 ? "全亮" : "降亮节能"}）`
                    : !sel && loading ? "读取中…" : sel?.aux_lamps ? "保持原状" : "无辅道灯"}
                </span>
              </div>

              <input
                type="range"
                aria-label="辅道灯调光百分比"
                min={0}
                max={100}
                step={10}
                disabled={!auxEnabled}
                value={auxDimming}
                onChange={(ev) => {
                  const val = Number(ev.target.value);
                  setAuxDimming(val);
                  setStage({ kind: "draft" });
                  scheduleSimulate({
                    target_type: targetType,
                    target: effectiveTarget,
                    main_enabled: mainEnabled,
                    main_dimming: mainDimming,
                    aux_enabled: auxEnabled,
                    aux_dimming: val,
                  });
                }}
                className="h-1.5 w-full cursor-pointer accent-orange-500 disabled:cursor-not-allowed disabled:opacity-40"
              />

              <div className="flex items-center justify-between gap-1">
                {QUICK_DIM_STEPS.map((pct) => (
                  <button
                    key={pct}
                    type="button"
                    disabled={!auxEnabled || busyStep !== null}
                    onClick={() => {
                      setAuxDimming(pct);
                      setStage({ kind: "draft" });
                      scheduleSimulate({
                        target_type: targetType,
                        target: effectiveTarget,
                        main_enabled: mainEnabled,
                        main_dimming: mainDimming,
                        aux_enabled: auxEnabled,
                        aux_dimming: pct,
                      }, true);
                    }}
                    className={cn(
                      "flex-1 rounded py-0.5 font-mono text-[10.5px] tabular-nums transition-colors disabled:opacity-40",
                      auxEnabled && auxDimming === pct
                        ? "bg-orange-500 font-semibold text-white"
                        : "bg-muted/70 text-muted-foreground hover:bg-accent hover:text-foreground",
                    )}
                  >
                    {pct}%
                  </button>
                ))}
              </div>
            </div>
          </div>

          {/* 4. Relay Safety & Matched Plans */}
          <div className="min-w-0 space-y-2.5 rounded-xl border border-border/70 bg-card p-3">
            <RelaySafetyPanel
              key={encodeTargetKey(targetType, effectiveTarget)}
              relays={sel ? data?.relays ?? [] : []}
              loading={loading}
              lamps={sel ? sel.main_lamps + sel.aux_lamps + sel.other_lamps : 0}
            />

            {sel && (data?.existing_plans ?? []).length > 0 ? (
              <details className="border-t border-border/60 pt-2 text-xs text-muted-foreground">
                <summary className="cursor-pointer font-medium text-primary hover:underline">
                  匹配 {data?.existing_plans.length} 套有效方案
                </summary>
                <p className="mt-1.5 leading-relaxed">
                  {(data?.existing_plans ?? [])
                    .map((p) => `《${p.plan_name}》${p.steps_summary ? `(${p.steps_summary})` : ""}`)
                    .join("；")}
                </p>
              </details>
            ) : sel && !loading ? (
              <div className="flex items-center gap-1.5 border-t border-border/60 pt-2 text-[11px] text-muted-foreground">
                <CalendarClock className="size-3.5 shrink-0" aria-hidden />
                <span>未匹配有效方案</span>
              </div>
            ) : null}
          </div>
        </div>

        {/* Right Column: Time Window + Hero Savings KPIs + Night Profile SVG + Two-Step Safety Gate */}
        <div className="sl-control-col-6 sl-card flex flex-col justify-between space-y-3.5 rounded-xl p-3.5">
          <div className="space-y-3">
            {/* 1. Time Window & Online Controller Reachability */}
            <div className="space-y-2 rounded-xl border border-border/70 bg-muted/25 p-3 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-1.5">
                <span className="inline-flex items-center gap-1.5 font-bold text-foreground">
                  <Clock className="size-3.5 text-primary" aria-hidden />
                  <span>调光生效时段（仅用于试算）</span>
                </span>
                <span
                  className={cn(
                    "rounded-full px-2 py-0.5 text-[11px] font-medium tabular-nums",
                    validWindow ? "bg-primary/10 text-primary" : "bg-orange-500/15 text-orange-800 dark:text-orange-300",
                  )}
                >
                  {validWindow ? "每晚 " + Number(hours.toFixed(2)) + " 小时，按 30 晚估算" : "请在日落至次日日出之间选择起止时间"}
                </span>
              </div>

              <fieldset disabled={busyStep !== null || stage.kind !== "draft"} className="flex min-w-0 flex-wrap items-center gap-2">
                <div className="inline-flex items-center gap-1.5 rounded-lg border border-border/80 bg-background px-2 py-1">
                  <Moon className="size-3 text-primary" aria-hidden />
                  <input
                    aria-label="调光开始时间"
                    type="time"
                    value={dimStart}
                    className="bg-transparent font-mono text-xs focus:outline-none"
                    onChange={e => setWindow(e.target.value, dimEnd)}
                  />
                </div>
                <span className="text-muted-foreground">至</span>
                <div className="inline-flex items-center gap-1.5 rounded-lg border border-border/80 bg-background px-2 py-1">
                  <Sun className="size-3 text-orange-500" aria-hidden />
                  <input
                    aria-label="调光结束时间"
                    type="time"
                    value={dimEnd || sunrise}
                    className="bg-transparent font-mono text-xs focus:outline-none"
                    onChange={e => setWindow(dimStart, e.target.value)}
                  />
                </div>
                <Button
                  type="button"
                  size="sm"
                  variant={!dimEnd ? "default" : "outline"}
                  aria-pressed={!dimEnd}
                  className="h-7 px-2.5 text-xs"
                  onClick={() => setWindow(dimStart, "")}
                >
                  至日出
                </Button>
              </fieldset>

              {sel?.online_lamps !== undefined && (
                sel.online_lamps === 0 ? (
                  <p className="rounded-md bg-orange-500/10 px-2.5 py-1.5 text-[11px] font-medium text-orange-700 dark:text-orange-300">
                    近 48 小时没有单灯控制器在线回复，建议改用配电箱定时开关管理。
                  </p>
                ) : (
                  <p className="text-[11px] text-muted-foreground">
                    近 48 小时有在线回复的单灯控制器覆盖 <strong className="font-semibold text-foreground">{sel.online_lamps}</strong> 盏灯
                  </p>
                )
              )}
            </div>

            {/* 2. Hero Savings Readout & Plan Comparison */}
            <div className="space-y-2.5 rounded-xl border border-primary/25 bg-gradient-to-br from-primary/[0.07] via-primary/[0.02] to-transparent p-3 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span
                  data-testid="control-savings-readout"
                  className="font-mono text-xs font-semibold text-primary"
                >
                  {!validWindow ? "时段无效，暂停估算" : loading ? "正在测算..." : !affectedLamps ? "未选中可调灯臂" : hasSavings ? (
                    <>
                      较满亮每晚省 {nightly.toLocaleString()} kWh | 月省{" "}
                      {monthly.toLocaleString()} kWh (¥
                      {costSaved.toLocaleString()})
                    </>
                  ) : "缺少功率或时段数据，暂无法估算节电量"}
                </span>
                {summary && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    data-testid="control-copy-sim"
                    onClick={copy}
                    className="h-7 gap-1 px-2.5 text-xs"
                  >
                    {copied ? <Check className="size-3 text-emerald-600" aria-hidden /> : <Copy className="size-3" aria-hidden />}
                    <span>{copied ? "已复制" : "复制测算摘要"}</span>
                  </Button>
                )}
              </div>

              {validWindow && !loading && !!affectedLamps && hasSavings && (
                <div className="grid grid-cols-3 gap-2 tabular-nums">
                  <div className="rounded-lg border border-border/60 bg-card/90 p-2">
                    <p className="text-[11px] text-muted-foreground">每晚预计节电</p>
                    <p className="mt-0.5 font-mono text-sm font-bold text-foreground">
                      {nightly.toLocaleString()} <span className="text-[11px] font-normal text-muted-foreground">kWh</span>
                    </p>
                  </div>
                  <div className="rounded-lg border border-primary/25 bg-card/90 p-2">
                    <p className="text-[11px] text-muted-foreground">30 晚累计节电</p>
                    <p className="mt-0.5 font-mono text-sm font-bold text-primary">
                      {monthly.toLocaleString()} <span className="text-[11px] font-normal">kWh</span>
                    </p>
                  </div>
                  <div className="rounded-lg border border-emerald-500/25 bg-card/90 p-2">
                    <p className="text-[11px] text-muted-foreground">预计月省电费</p>
                    <p className="mt-0.5 font-mono text-sm font-bold text-emerald-700 dark:text-emerald-300">
                      ¥{costSaved.toLocaleString()}
                    </p>
                  </div>
                </div>
              )}

              {validWindow && !!affectedLamps && !loading && sim && sim.incremental_saving_kwh_month !== undefined ? (
                <div className="space-y-1 text-xs font-semibold leading-5 tabular-nums">
                  {sim.incremental_saving_kwh_month < 0 ? (
                    <p className="rounded-md border border-orange-500/30 bg-orange-500/10 px-2.5 py-1 text-orange-800 dark:text-orange-200">
                      较现行方案预计每月增耗 {Math.abs(sim.incremental_saving_kwh_month).toLocaleString()} kWh（现行方案均亮更低）
                    </p>
                  ) : sim.incremental_saving_kwh_month > 0 ? (
                    <p className="text-emerald-700 dark:text-emerald-300">
                      较现行方案每月多省 {sim.incremental_saving_kwh_month.toLocaleString()} kWh
                    </p>
                  ) : (
                    <p className="text-muted-foreground">与现行方案月耗电基本持平</p>
                  )}
                  <p className="text-[11px] font-normal text-muted-foreground">
                    按选中灯臂分时估算，未覆盖按满亮，隔杆按半数亮。
                  </p>
                </div>
              ) : validWindow && affectedLamps && !loading && data?.existing_plans.length ? (
                <p className="text-xs text-muted-foreground">所选灯臂无可比方案或指令冲突，暂不比较。</p>
              ) : null}
            </div>

            {/* 3. Architectural 24h Night Dimming Profile SVG */}
            <div className="space-y-1.5 rounded-xl border border-border/70 bg-card p-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2 px-1 text-[11px]">
                <span className="font-semibold text-foreground">夜间分时亮度曲线预览</span>
                <div className="flex flex-wrap items-center gap-3 tabular-nums">
                  <span className="inline-flex items-center gap-1.5 font-medium text-primary">
                    <span className="h-0.5 w-3.5 rounded bg-primary" aria-hidden />
                    主道 {mainEnabled ? `${mainDimming}%` : "保持原状"}
                  </span>
                  <span className="inline-flex items-center gap-1.5 font-medium text-orange-600 dark:text-orange-400">
                    <span className="h-0.5 w-3.5 border-t-2 border-dashed border-orange-500" aria-hidden />
                    辅道 {auxEnabled ? `${auxDimming}%` : "保持原状"}
                  </span>
                </div>
              </div>

              <svg
                viewBox="0 0 420 144"
                className="h-auto w-full rounded-lg bg-muted/25"
                aria-label="夜间分时调光亮度曲线"
              >
                <defs>
                  <linearGradient id="sl-ctrl-main-grad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="hsl(var(--primary))" stopOpacity="0.22" />
                    <stop offset="100%" stopColor="hsl(var(--primary))" stopOpacity="0.02" />
                  </linearGradient>
                  <linearGradient id="sl-ctrl-aux-grad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="#f97316" stopOpacity="0.18" />
                    <stop offset="100%" stopColor="#f97316" stopOpacity="0.01" />
                  </linearGradient>
                </defs>

                {validWindow && stopX > change && (
                  <>
                    <rect
                      x={change}
                      y="24"
                      width={Math.max(2, stopX - change)}
                      height="88"
                      rx="3"
                      fill="hsl(var(--primary))"
                      fillOpacity="0.06"
                    />
                    <line x1={change} y1="24" x2={change} y2="112" stroke="hsl(var(--primary))" strokeOpacity="0.35" strokeDasharray="3 3" />
                    {stopX < 382 && (
                      <line x1={stopX} y1="24" x2={stopX} y2="112" stroke="hsl(var(--primary))" strokeOpacity="0.35" strokeDasharray="3 3" />
                    )}
                  </>
                )}

                <line x1="42" y1="112" x2="392" y2="112" stroke="hsl(var(--border))" strokeWidth="1" />
                <line x1="42" y1="75" x2="392" y2="75" stroke="hsl(var(--border))" strokeDasharray="2 3" strokeWidth="0.9" />
                <line x1="42" y1="38" x2="392" y2="38" stroke="hsl(var(--border))" strokeDasharray="3 3" strokeWidth="1" />
                <text x="8" y="42" fill="hsl(var(--muted-foreground))" fontSize="10">100%</text>
                <text x="13" y="79" fill="hsl(var(--muted-foreground))" fontSize="10">50%</text>
                <text x="18" y="115" fill="hsl(var(--muted-foreground))" fontSize="10">0%</text>

                {mainEnabled && validWindow && (
                  <polygon points={area(mainDimming)} fill="url(#sl-ctrl-main-grad)" />
                )}
                {auxEnabled && validWindow && (
                  <polygon points={area(auxDimming)} fill="url(#sl-ctrl-aux-grad)" />
                )}

                <polyline
                  fill="none"
                  stroke="hsl(var(--primary))"
                  strokeWidth="2.8"
                  strokeLinejoin="round"
                  strokeLinecap="round"
                  points={mainEnabled ? line(mainDimming) : ""}
                />
                <polyline
                  fill="none"
                  stroke="#f97316"
                  strokeWidth="2.4"
                  strokeDasharray="6 3"
                  strokeLinejoin="round"
                  strokeLinecap="round"
                  points={auxEnabled ? line(auxDimming) : ""}
                />

                {curvePoints.map((pt, idx) => {
                  const count = Math.max(2, curvePoints.length);
                  return (
                    <g key={`${pt.time}-${idx}`}>
                      <circle cx={pt.x} cy="112" r="2" fill="hsl(var(--muted-foreground))" />
                      <text
                        x={pt.x}
                        y="131"
                        textAnchor={idx === 0 ? "start" : idx === count - 1 ? "end" : "middle"}
                        fill="hsl(var(--muted-foreground))"
                        fontSize="10.5"
                      >
                        {pt.time}
                      </text>
                    </g>
                  );
                })}

                <text x="46" y="17" fill="hsl(var(--primary))" fontSize="10.5" fontWeight="bold">
                  主道灯 {mainEnabled ? `${mainDimming}%` : "保持原状"}
                </text>
                <text x="210" y="17" fill="#f97316" fontSize="10.5" fontWeight="bold">
                  辅道灯 {auxEnabled ? `${auxDimming}%` : "保持原状"}
                </text>
              </svg>
            </div>
          </div>

          {/* 4. Two-Step Gateway Safety Confirmation Gate */}
          <div
            data-testid="control-confirm-gate"
            className={cn(
              "space-y-2.5 rounded-xl border p-3.5 transition-colors",
              stage.kind === "prepared"
                ? "border-orange-500/50 bg-orange-500/[0.05]"
                : stage.kind === "applied"
                  ? "border-emerald-500/45 bg-emerald-500/[0.06]"
                  : "border-primary/40 bg-gradient-to-b from-primary/[0.05] to-transparent",
            )}
          >
            {!validWindow ? (
              <p className="text-xs font-medium text-orange-800 dark:text-orange-200">请先核对调光时段</p>
            ) : !affectedLamps ? (
              <p className="text-xs text-muted-foreground">
                {!sel ? "请选择有效目标" : !sel.main_lamps && !sel.aux_lamps
                  ? "该目标没有主道灯或辅道灯，无法预览" : "请勾选要控制的灯臂"}
              </p>
            ) : stage.kind === "draft" ? (
              <>
                <div className="flex flex-wrap items-center justify-between gap-1.5 text-xs">
                  <span className="flex items-center gap-1.5 font-bold text-foreground">
                    <ShieldCheck className="h-4 w-4 text-primary" aria-hidden />
                    <span>第 1 步：预览控灯影响范围</span>
                  </span>
                  <span className="rounded-full bg-primary/10 px-2.5 py-0.5 font-mono text-[11px] font-semibold text-primary">
                    目标范围 {sel?.poles ?? 0} 杆 / 涉及 {affectedLamps} 盏灯
                  </span>
                </div>
                <p className="text-xs leading-5 text-muted-foreground">
                  {data?.live_control
                    ? "预览不下发指令。确认后临时调光，解除后恢复原有分时方案。"
                    : "确认后仅生成模拟记录，不改变现场亮度或方案。"}
                </p>
                <div className="flex flex-wrap gap-2 pt-0.5">
                  <Button
                    type="button"
                    size="sm"
                    disabled={inactive || busyStep !== null || loading || !affectedLamps}
                    onClick={() => { void runStep("prepare"); }}
                    className="h-9 flex-1 text-xs font-semibold shadow-sm"
                  >
                    {busyStep === "prepare" ? "正在生成影响预览..." : "① 预览影响范围"}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={loading || busyStep !== null}
                    onClick={() =>
                      onSendPrompt(
                        `请评估${targetType === "street" ? "道路" : targetType === "cabinet" ? "配电箱" : "灯杆"} ${effectiveTarget} 的调光方案，${affectedLamps} 盏，${dimStart} 至${dimEnd || "日出"}，`
                        + [mainEnabled && `主道灯 ${mainDimming}%`, auxEnabled && `辅道灯 ${auxDimming}%`].filter(Boolean).join("、")
                        + (sim?.monthly_saved_kwh != null ? `，按 30 晚比全亮预计省 ${sim.monthly_saved_kwh} kWh` : "，节电量待核")
                        + (inactive ? "。配电箱停用" : sel?.cabinet_state === "offline" ? "。终端离线" : "")
                        + "。请核对节电收益和照度风险，缺少实测照度时不要判断达标。只分析，不执行控灯。",
                      )
                    }
                    className="h-9 gap-1.5 px-3 text-xs font-medium"
                  >
                    <MessageSquare className="h-3.5 w-3.5 text-primary" aria-hidden />
                    <span>问小羲</span>
                  </Button>
                </div>
              </>
            ) : stage.kind === "prepared" ? (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="flex items-center gap-1.5 font-bold text-foreground">
                    <ShieldAlert className="h-4 w-4 text-destructive" aria-hidden />
                    <span>待人工确认：{stage.proposal.title}</span>
                  </span>
                  <span
                    className={cn(
                      "rounded-full px-2.5 py-0.5 text-[11px] font-semibold",
                      stage.proposal.risk === "high"
                        ? "bg-destructive text-destructive-foreground"
                        : "bg-orange-500/20 text-orange-800 dark:text-orange-200",
                    )}
                  >
                    {stage.proposal.risk === "high" ? "高风险" : stage.proposal.risk === "low" ? "低风险" : "中风险"}
                  </span>
                </div>
                {stage.proposal.summary ? (
                  <p className="text-xs leading-5 text-muted-foreground">{stage.proposal.summary}</p>
                ) : null}
                <ul className="list-disc space-y-1 rounded-lg border border-border/60 bg-card/80 py-2 pl-6 pr-3 text-xs text-muted-foreground">
                  <li>
                    涉及范围：<strong className="text-foreground">{stage.proposal.target_count} 项受控目标</strong>
                    （{mainEnabled ? `主道调至 ${mainDimming}%` : "主道锁定不动"}；
                    {auxEnabled ? `辅道调至 ${auxDimming}%` : "辅道锁定不动"}）
                  </li>
                  <li>{data?.live_control ? "确认后下发临时调光指令，不更改分时计划" : "确认后只记录模拟操作，不改变现场照明"}</li>
                  {sim?.is_daytime_cut ? (
                    <li>白天非亮灯时段（{sim.sunrise} 至 {sim.sunset}），请先核实现场供电</li>
                  ) : null}
                  {stage.proposal.warnings.map((w, idx) => (
                    <li key={idx}>{w}</li>
                  ))}
                </ul>
                <div className="flex gap-2 pt-0.5">
                  <Button
                    type="button"
                    size="sm"
                    variant={data?.live_control ? "destructive" : "default"}
                    disabled={busyStep !== null}
                    onClick={(ev) => handleConfirmClick(ev, stage.proposal.operation_id)}
                    className="h-9 flex-1 text-xs font-semibold shadow-sm"
                  >
                    {busyStep === "confirm" ? "正在提交执行..." : "② 确认执行"}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={busyStep !== null}
                    onClick={() => setStage({ kind: "draft" })}
                    className="h-9 px-3.5 text-xs"
                  >
                    取消
                  </Button>
                </div>
              </>
            ) : (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="inline-flex items-center gap-1.5 font-bold text-emerald-700 dark:text-emerald-300">
                    <Check className="size-4 shrink-0" aria-hidden />
                    <span>{stage.rehearsal ? "模拟记录已生成（未开启现场控灯权限，未操作现场设备）" : "实控回执（已下发至现场）"}</span>
                  </span>
                  {stage.result.receipt_code ? (
                    <span className="rounded bg-card px-2 py-0.5 font-mono text-[11px] font-semibold text-foreground shadow-sm">
                      {stage.result.receipt_code}
                    </span>
                  ) : null}
                </div>
                <p className="text-xs leading-5 text-muted-foreground">
                  {stage.result.message}（涉及 {stage.result.affected} 项受控对象）
                </p>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busyStep !== null}
                  onClick={() => { void runStep("revert", stage.operationId); }}
                  className="h-auto min-h-8 w-full gap-1.5 whitespace-normal bg-card text-xs font-medium"
                >
                  <RotateCcw className="h-3.5 w-3.5" aria-hidden />
                  <span>{busyStep === "revert" ? "正在取消临时调光..." : "↺ 取消临时调光（恢复原有自动控灯方案）"}</span>
                </Button>
              </>
            )}
          </div>
        </div>
      </div>

      {/* Recent Control Operations Ledger */}
      <section className="sl-card space-y-2.5 rounded-xl p-3.5 text-xs" aria-label="近期控灯操作台账与一键恢复">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="inline-flex items-center gap-1.5 text-sm font-bold text-foreground">
            <History className="size-4 text-primary" aria-hidden />
            <span>近期控灯操作台账与一键恢复</span>
          </h3>
          {data?.recent_operations?.length ? (
            <span className="rounded-full bg-muted px-2.5 py-0.5 text-[11px] tabular-nums text-muted-foreground">
              最近 {data.recent_operations.length} 条记录
            </span>
          ) : null}
        </div>

        {data?.recent_operations?.length ? (
          <div className="grid gap-2 [grid-template-columns:repeat(auto-fit,minmax(min(100%,18rem),1fr))]">
            {data.recent_operations.map((op) => (
              <div
                key={op.operation_id}
                className={cn(
                  "flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-l-4 bg-muted/20 p-3",
                  op.rehearsal ? "border-border/70 border-l-primary" : "border-border/70 border-l-destructive",
                )}
              >
                <div className="min-w-0 flex-1 basis-48 space-y-1 break-words">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <strong
                      className={cn(
                        "rounded px-1.5 py-0.5 text-[10.5px] font-semibold",
                        op.rehearsal
                          ? "bg-primary/10 text-primary"
                          : "bg-destructive/10 text-destructive",
                      )}
                    >
                      {op.rehearsal ? "预演" : "实控"}
                    </strong>
                    <span
                      className={cn(
                        "rounded px-1.5 py-0.5 text-[10.5px] font-medium",
                        op.status === "applied"
                          ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                          : "bg-muted text-muted-foreground",
                      )}
                    >
                      {RECEIPT_STATUS[op.status] ?? "待核实"}
                    </span>
                    <span className="ml-auto text-[11px] tabular-nums text-muted-foreground">{op.updated_at}</span>
                  </div>
                  <p className="font-semibold text-foreground" title={op.summary}>{op.title || op.target}</p>
                  {op.receipt_code && (
                    <p className="break-all font-mono text-[11px] text-muted-foreground">回执 {op.receipt_code}</p>
                  )}
                </div>
                {op.can_revert && op.status === "applied" && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    aria-label={"取消临时调光 " + op.target}
                    disabled={busyStep !== null || loading}
                    onClick={() => { void runStep("revert", op.operation_id, op); }}
                    className="h-7 gap-1 bg-card text-xs"
                  >
                    <RotateCcw className="h-3 w-3" aria-hidden />
                    取消临时调光
                  </Button>
                )}
              </div>
            ))}
          </div>
        ) : (
          <p className="rounded-lg border border-dashed border-border/70 bg-muted/20 px-3 py-4 text-center text-muted-foreground">
            {loading ? "正在读取回执..." : "暂无控灯回执"}
          </p>
        )}
      </section>
    </div>
  );
}
