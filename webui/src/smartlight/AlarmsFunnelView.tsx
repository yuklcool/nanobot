import { repairStates, type CreateRepair, type WorkBoard } from "./types";
import type { PatrolTarget } from "./PolePatrolDrawer";
import { useEffect, useMemo, useRef, useState } from "react";
import { Check, ChevronDown, ChevronRight, Download, MessageSquare, Search, ShieldAlert, Wrench, Zap } from "@/icons";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { useCopyFeedback } from "@/hooks/useCopyFeedback";
import { cn } from "@/lib/utils";
import type {
  AlarmCalibration,
  NoiseGroupKey,
  CanvasAlarmCluster,
  CanvasAlarmFunnel,
  CanvasAlarmFilter,
  CanvasAlarmsDisposeResponse,
  CanvasAlarmsResponse,
  CanvasExportXlsxResponse,
  SmartLightCanvasFocusTarget,
  SmartLightCanvasTab,
} from "./types";
import { AlarmEvidence, NoiseGovernancePanel } from "./NoiseGovernancePanel";
import { triggerBase64XlsxDownload, triggerCsvDownload } from "./xlsx-download";

const PAGE_SIZE = 30;
const ruleTitles = {
  contactor_timing: "配电箱与单灯关灯时间缓冲",
  under05: "单灯调光欠流",
  rating: "配电箱回路欠流",
  timing: "开关灯前后短时欠流",
  lit_stale: "巡测已亮灯，旧告警未消",
  overcurrent_mismatch: "电流稳定但超过登记的额定值",
  empty_circuit: "空回路或回路对应异常",
  early_shutoff: "配电箱提前拉闸校时",
  sunrise_daylit: "清晨异常亮灯延时",
  orphan_ledger: "未绑灯杆的单控台账清理",
};

const funnelCard = "relative flex min-w-0 flex-col items-start overflow-hidden rounded-xl border border-border/80 bg-card px-3 py-2.5 text-left shadow-sm";

type AlarmGroup = "lamp" | "cabinet";
type AlarmSort = "priority" | "newest" | "oldest";

function alarmTypeName(cluster: CanvasAlarmCluster) {
  return cluster.alarm_name?.trim() || cluster.alarm_type?.trim()
    || (cluster.title.includes(" / ") ? cluster.title.split(" / ").at(-1)?.trim() : "");
}

function compareAlarmTime(a: CanvasAlarmCluster, b: CanvasAlarmCluster, order: AlarmSort) {
  const left = a.alarm_first_at || a.alarm_last_at;
  const right = b.alarm_first_at || b.alarm_last_at;
  if (!left || !right) return Number(!!right) - Number(!!left);
  return order === "newest" ? right.localeCompare(left) : left.localeCompare(right);
}

function RawAlarmCard({ funnel, onPickAlarmType }: {
  funnel?: CanvasAlarmFunnel;
  onPickAlarmType?: (alarmType: string, group: AlarmGroup) => void;
}) {
  const [open, setOpen] = useState<"preview" | "clicked" | null>(null);
  const leaveTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const cancelLeave = () => clearTimeout(leaveTimer.current);
  useEffect(() => cancelLeave, []);
  const breakdown = funnel?.raw_breakdown;
  const total = funnel?.raw_total.toLocaleString("zh-CN") ?? "…";
  const content = <>
    <span className="absolute inset-x-0 top-0 h-1 bg-primary" aria-hidden />
    <span className="font-semibold text-muted-foreground">① 原始告警总数</span>
    <span className="flex w-full flex-wrap items-center justify-between gap-x-1">
      <strong className="font-mono text-lg tabular-nums text-foreground">{total} 条</strong>
      {!!breakdown && !!funnel?.raw_total && <span className="font-medium text-primary">查看分类</span>}
    </span>
    <span className="text-muted-foreground">已按灯杆、灯臂和告警类型合并重复记录，不重不漏。</span>
  </>;
  if (!breakdown || !funnel?.raw_total) {
    return <section data-testid="alarm-funnel-raw-card" className={funnelCard}>{content}</section>;
  }

  function preview() {
    cancelLeave();
    setOpen(current => current ?? "preview");
  }
  function leave() {
    cancelLeave();
    leaveTimer.current = setTimeout(() => setOpen(null), 150);
  }

  return <Popover open={open !== null} onOpenChange={next => setOpen(next ? "clicked" : null)}>
    <PopoverTrigger asChild>
      <button type="button" data-testid="alarm-funnel-raw-card"
        className={cn(funnelCard, "hover:border-primary/50 focus-visible:ring-2 focus-visible:ring-primary")}
        onMouseEnter={preview} onMouseLeave={leave} onFocus={preview}
        onKeyDown={event => {
          if (event.key === "Escape" && open) {
            event.preventDefault();
            setOpen(null);
          }
        }}
        onClick={event => {
          // Pointer focus opens a preview before the first click. Keep it open until the next click.
          event.preventDefault();
          cancelLeave();
          setOpen(current => current === "clicked" ? null : "clicked");
        }}>
        {content}
      </button>
    </PopoverTrigger>
    <PopoverContent data-testid="raw-alarm-breakdown-popover" aria-label="原始告警类型明细"
      align="start" collisionPadding={10} onMouseEnter={cancelLeave} onMouseLeave={leave}
      onOpenAutoFocus={event => event.preventDefault()} onCloseAutoFocus={event => event.preventDefault()}
      className="z-30 w-[340px] max-w-[calc(100vw-20px)] space-y-3 rounded-xl border border-border bg-popover p-3 text-xs leading-5 shadow-lg sm:w-[420px]">
      <div className="flex items-center justify-between gap-2 border-b border-border pb-2">
        <h3 className="text-sm font-semibold">原始告警类型明细</h3>
        <strong className="tabular-nums text-blue-700 dark:text-blue-300">共 {total} 条</strong>
      </div>
      {[
        { key: "lamp" as const, title: "单灯告警", count: breakdown.lamp_total, rows: breakdown.lamp_types },
        { key: "cabinet" as const, title: "配电箱告警", count: breakdown.cabinet_total, rows: breakdown.cabinet_types },
      ].map(group => group.count > 0 && <section key={group.title}>
        <h4 className="mb-1 font-semibold text-blue-700 dark:text-blue-300">{group.title}（共 {group.count.toLocaleString("zh-CN")} 条）</h4>
        <ul className="grid grid-cols-2 gap-x-2 gap-y-1 sm:gap-x-4">
          {group.rows.map(row => <li key={row.name} className="min-w-0">
            <button type="button" onClick={() => {
              cancelLeave();
              setOpen(null);
              onPickAlarmType?.(row.name, group.key);
            }} className="flex w-full items-baseline justify-between gap-1 rounded px-1.5 py-0.5 text-left hover:bg-accent focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary">
              <span className="min-w-0 [overflow-wrap:anywhere]">{row.name}</span>
              <span className="font-mono font-semibold tabular-nums">{row.count.toLocaleString("zh-CN")}</span>
            </button>
          </li>)}
        </ul>
      </section>)}
      <p className="border-t pt-2 text-[11px] text-muted-foreground">点击任一告警类型可直接筛选明细</p>
    </PopoverContent>
  </Popover>;
}

function severityBadge(severity: CanvasAlarmCluster["severity"]): { label: string; cls: string } {
  if (severity === "critical") return { label: "紧急", cls: "bg-destructive text-destructive-foreground" };
  if (severity === "high") return { label: "高优先级", cls: "bg-destructive/85 text-destructive-foreground" };
  if (severity === "recovered") {
    return { label: "已退出实时", cls: "bg-muted text-muted-foreground" };
  }
  return { label: "中优先级", cls: "bg-orange-500/20 text-orange-800 dark:text-orange-200" };
}

function kindLabel(kind: CanvasAlarmCluster["kind"]): string {
  if (kind === "cabinet") return "配电箱告警";
  return "独立单灯";
}

function resolveClusterValidRoad(cluster: CanvasAlarmCluster): string | undefined {
  if (cluster.focus_road !== undefined) {
    return cluster.focus_road.trim() || undefined;
  }
  const road = cluster.road.trim();
  if (!road) return undefined;
  if (road.includes("#") || road.includes("配电箱") || road.includes("控制箱")) {
    return undefined;
  }
  return road;
}

function CopyFaultSummary({ cluster }: { cluster: CanvasAlarmCluster }) {
  const road = resolveClusterValidRoad(cluster) || cluster.road || "待核实";
  const verdict = cluster.evidence_detail?.verdict || cluster.evidence || "待现场核实";
  const { copied, copy } = useCopyFeedback(`【路灯故障】${cluster.title} / 道路：${road} / 结论：${verdict}`);
  return <Button type="button" size="sm" variant="outline" className="h-7 px-2 text-xs"
    data-testid="alarm-copy-summary" onClick={() => void copy()}>
    {copied ? "已复制" : "复制故障"}
  </Button>;
}

function buildTopologyFocusForCluster(cluster: CanvasAlarmCluster): SmartLightCanvasFocusTarget {
  const validRoad = resolveClusterValidRoad(cluster);
  const isCabinetOrRtu =
    cluster.kind === "cabinet"
    || cluster.has_pole === false
    || cluster.event_id.startsWith("CAB-")
    || (cluster.kind === "recovered" && !cluster.sample_poles.length &&
      (Boolean(cluster.rtu_code) || (!cluster.has_pole && /配电箱|控制箱/.test(cluster.road))))
    || Boolean(cluster.rtu_code && cluster.device_code.trim() === cluster.rtu_code.trim());

  if (isCabinetOrRtu) {
    const cabCode = (cluster.rtu_code || (cluster.has_pole === false ? "" : cluster.device_code)).trim();
    return {
      ...(validRoad ? { road: validRoad } : {}),
      ...(cabCode ? { cabinet_code: cabCode } : {}),
      scope_mode: "cabinet",
    };
  }

  const poleCode = cluster.device_code.trim() || cluster.sample_poles[0]?.trim() || "";
  return {
    ...(validRoad ? { road: validRoad } : {}),
    ...(poleCode ? { pole_code: poleCode } : {}),
  };
}

function matchesRawType(cluster: CanvasAlarmCluster, name: string, group: AlarmGroup, breakdown: CanvasAlarmFunnel["raw_breakdown"]) {
  if ((cluster.kind === "cabinet" || cluster.kind === "lamp") && cluster.kind !== group) return false;
  // Older snapshots only carry the alarm type in the title. Never match mentions in the evidence.
  const type = cluster.alarm_name || cluster.alarm_type;
  if (type) return type === name;
  const title = cluster.title.trim();
  if (title.includes(" / ")) return title.endsWith(" / " + name);
  // Legacy free-form titles can include a description after the type. Prefer the more specific type.
  const types = group === "lamp" ? breakdown?.lamp_types : breakdown?.cabinet_types;
  return title.includes(name) && !types?.some(row => row.name !== name && row.name.includes(name) && title.includes(row.name));
}

export function AlarmsFunnelView({
  data,
  loading,
  filter,
  board,
  onOrders,
  onRepair,
  onPatrol,
  isActive = true,
  focusSeq,
  initialEvent,
  initialKeyword,
  keyword: savedKeyword,
  onKeyword,
  onFilterChange,
  onDispose,
  onCalibrate,
  onExportRepairXlsx,
  onExportNoiseXlsx,
  onNavigateTab,
  onSendPrompt,
}: {
  data: CanvasAlarmsResponse | null;
  loading: boolean;
  filter: CanvasAlarmFilter;
  board?: WorkBoard | null;
  onOrders?: (query?: string) => void;
  onRepair?: CreateRepair;
  onPatrol?: (target: PatrolTarget) => void;
  isActive?: boolean;
  focusSeq?: number;
  initialEvent?: string;
  initialKeyword?: string;
  keyword?: string;
  onKeyword?: (value: string) => void;
  onFilterChange: (next: CanvasAlarmFilter) => void;
  onDispose: (payload: { event_ids?: string[]; recovered_only?: boolean }) => Promise<CanvasAlarmsDisposeResponse>;
  onCalibrate?: (payload: AlarmCalibration) => Promise<void>;
  onExportNoiseXlsx?: (key: NoiseGroupKey) => Promise<CanvasExportXlsxResponse>;
  onExportRepairXlsx: () => Promise<CanvasExportXlsxResponse>;
  onNavigateTab: (tab: SmartLightCanvasTab, focus?: SmartLightCanvasFocusTarget) => void;
  onSendPrompt: (prompt: string) => void;
}) {
  const orders = useMemo(() => new Map((board?.orders ?? []).filter((o) => o.source_kind === "alarm_cluster")
    .map((o) => [o.source_ref, o])), [board]);
  const beginAttempt = useToastAttempt("smartlight-alarms");
  const [localKeyword, setLocalKeyword] = useState(initialKeyword ?? "");
  const [focusedEvent, setFocusedEvent] = useState(initialEvent);
  const [pickedType, setPickedType] = useState<{ name: string; group: AlarmGroup }>();
  const [sort, setSort] = useState<AlarmSort>("priority");
  const [quickType, setQuickType] = useState("");
  const [unassignedOnly, setUnassignedOnly] = useState(false);
  const [focusKeyword, setFocusKeyword] = useState(initialKeyword);
  const keyword = focusedEvent ? focusKeyword ?? "" : savedKeyword ?? localKeyword;
  const setKeyword = onKeyword ?? setLocalKeyword;
  const searchRef = useRef<HTMLInputElement>(null);
  const consumedFocus = useRef<number | undefined>(undefined);
  const pendingScroll = useRef(initialEvent);
  useEffect(() => {
    if (!isActive || focusSeq === undefined || consumedFocus.current === focusSeq) return;
    consumedFocus.current = focusSeq;
    pendingScroll.current = initialEvent;
    setPickedType(undefined);
    setQuickType("");
    setUnassignedOnly(false);
    setFocusedEvent(initialEvent);
    setFocusKeyword(initialKeyword);
  }, [focusSeq, initialEvent, initialKeyword, isActive]);
  useEffect(() => {
    if (!isActive || loading || !focusedEvent || pendingScroll.current !== focusedEvent) return;
    pendingScroll.current = undefined;
    searchRef.current?.scrollIntoView?.({ block: "center" });
  }, [focusedEvent, focusSeq, loading, isActive]);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => new Set());
  const [ledgerOpen, setLedgerOpen] = useState(false);
  const noiseMode = filter === "plan_false";
  const typeFilter = pickedType?.name === keyword ? pickedType : undefined;
  const grouped = noiseMode && !focusedEvent && !typeFilter && !!data?.noise_groups?.length;
  const [movedOnly, setMovedOnly] = useState(false);
  const [ledgerQuery, setLedgerQuery] = useState("");
  const [visibleLimit, setVisibleLimit] = useState<number>(PAGE_SIZE);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const seededSignatureRef = useRef<string>("");

  const allClusters = data?.clusters ?? [];
  const breakdown = data?.funnel.raw_breakdown;
  const calibrated = useMemo(() => new Set(data?.plan_rules?.filter((r) => r.calibrated)
    .map((r) => r.rule_key)), [data?.plan_rules]);

  // Exact per-pill counts over full alarms.clusters (0ms client-side)
  const pillCounts = useMemo(() => {
    const nature = { urgent: 0, communication: 0, hardware: 0 };
    let allActive = 0;
    let cabinet = 0;
    let lamp = 0;
    let recovered = 0;
    let disposed = 0;

    for (const c of allClusters) {
      if (c.kind === "plan_false") continue;
      const isRec = c.recovered || c.kind === "recovered";
      if (c.disposed) {
        disposed += 1;
      }
      if (isRec) {
        if (!c.disposed) recovered += 1;
      } else if (!c.disposed) {
        allActive += 1;
        nature[c.nature ?? (c.kind === "cabinet" ? "urgent" : "hardware")] += 1;
        if (c.kind === "cabinet") cabinet += 1;
        else if (c.kind === "lamp") lamp += 1;
      }
    }

    const serverCat = data?.funnel.category_counts;
    if (allClusters.length === 0 && serverCat) {
      return { ...serverCat, ...nature };
    }
    return {
      ...nature,
      all_active: allActive,
      cabinet,
      lamp,
      recovered,
      disposed,
    };
  }, [allClusters, data?.funnel.category_counts]);

  const pendingMode = !noiseMode && filter !== "disposed" && filter !== "recovered";
  const canCheckOrders = pendingMode && !!(board || onRepair || onOrders);
  const filterUnassigned = canCheckOrders && unassignedOnly;
  const categoryClusters = useMemo(() => {
    return allClusters.filter((c) => {
      const recovered = c.recovered || c.kind === "recovered";
      if (filter === "plan_false") {
        if (c.kind !== "plan_false") return false;
      } else if (c.kind === "plan_false") {
        return false;
      } else if (filter === "disposed") {
        if (!c.disposed) return false;
      } else if (filter === "recovered") {
        if (!recovered || c.disposed) return false;
      } else if (recovered || (filter !== "all" && c.kind !== filter && c.nature !== filter)
        || c.disposed) {
        return false;
      }
      const order = filterUnassigned && orders.get(c.event_id);
      return !order || order.status === "closed";
    });
  }, [allClusters, filter, filterUnassigned, orders]);

  const topTypes = useMemo(() => {
    if (!pendingMode) return [];
    const counts = new Map<string, number>();
    for (const cluster of categoryClusters) {
      const name = alarmTypeName(cluster);
      if (name) counts.set(name, (counts.get(name) ?? 0) + 1);
    }
    return [...counts].sort((a, b) => b[1] - a[1]).slice(0, 7).map(([name, count]) => ({ name, count }));
  }, [categoryClusters, pendingMode]);
  const activeType = topTypes.some(({ name }) => name === quickType) ? quickType : "";
  useEffect(() => { setQuickType(""); }, [filter]);

  const filteredClusters = useMemo(() => {
    const words = keyword.trim().toLowerCase().split(/\s+/);
    const matches = categoryClusters.filter((c) => {
      if (focusedEvent) return c.event_id === focusedEvent;
      if (typeFilter) return matchesRawType(c, typeFilter.name, typeFilter.group, breakdown);
      if (activeType && alarmTypeName(c) !== activeType) return false;
      return !words[0] || words.every((word) => [c.road, c.focus_road, c.device_code, c.rtu_code, c.title, c.alarm_name, c.evidence,
        ...c.sample_poles, ...(c.related_poles ?? [])].some((text) => text?.toLowerCase().includes(word)));
    });
    if (pendingMode && sort !== "priority") matches.sort((a, b) => compareAlarmTime(a, b, sort));
    return matches;
  }, [categoryClusters, activeType, breakdown, focusedEvent, keyword, pendingMode, sort, typeFilter]);

  const paginatedClusters = useMemo(
    () => filteredClusters.slice(0, visibleLimit),
    [filteredClusters, visibleLimit],
  );

  const pendingIds = paginatedClusters
    .filter((c) => !c.disposed && !c.recovered && c.kind !== "recovered" && c.kind !== "plan_false")
    .map((c) => c.event_id);
  const chosenIds = pendingIds.filter((id) => selected.has(id));
  const allSelected = pendingIds.length > 0 && chosenIds.length === pendingIds.length;

  // Fix A-01: Seed initial top-2 expanded cards in useEffect (never `|| idx < 2` in render!) so top 2 cards are 100% collapsible!
  useEffect(() => {
    if (filteredClusters.length === 0) return;
    const firstTwoSig = `${filter}:${filteredClusters[0]?.event_id ?? ""}:${filteredClusters[1]?.event_id ?? ""}`;
    if (seededSignatureRef.current === firstTwoSig) return;
    seededSignatureRef.current = firstTwoSig;
    const next = new Set<string>();
    if (filteredClusters[0]) next.add(filteredClusters[0].event_id);
    if (filteredClusters[1]) next.add(filteredClusters[1].event_id);
    setExpandedIds(next);
  }, [filter, filteredClusters]);

  function handleSelectFilterPill(nextFilter: CanvasAlarmFilter) {
    setSelected(new Set());
    setVisibleLimit(PAGE_SIZE);
    if (nextFilter === "plan_false") setLedgerOpen(false);
    if (focusedEvent || typeFilter) changeKeyword("");
    onFilterChange(nextFilter);
  }

  function changeKeyword(value: string, group?: AlarmGroup) {
    setFocusedEvent(undefined);
    setPickedType(group ? { name: value, group } : undefined);
    setKeyword(value);
    setVisibleLimit(PAGE_SIZE);
    setSelected(new Set());
  }

  function pickAlarmType(name: string, group: AlarmGroup) {
    const matches = allClusters.filter(c => matchesRawType(c, name, group, breakdown));
    const active = group === "cabinet" ? "cabinet" : "all";
    setQuickType("");
    changeKeyword(name, group);
    setLedgerOpen(false);
    if (matches.some(c => c.kind === group && !c.recovered && !c.disposed)) onFilterChange(active);
    else if (matches.some(c => c.kind === "plan_false")) onFilterChange("plan_false");
    else if (matches.some(c => !c.disposed)) onFilterChange("recovered");
    else onFilterChange(matches.length ? "disposed" : active);
  }

  function toggleExpanded(eventId: string) {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(eventId)) next.delete(eventId);
      else next.add(eventId);
      return next;
    });
  }

  async function handleDispose(ids: string[], recovered = false) {
    if (busyKey || !ids.length || ids.length > 500) return;
    setBusyKey(ids.length === 1 ? ids[0]! : "batch-selected");
    const attempt = beginAttempt();
    try {
      const res = await onDispose({ event_ids: ids });
      if (!attempt.current()) return;
      setSelected((prev) => new Set([...prev].filter((id) => !ids.includes(id))));
      attempt.show?.({
        tone: "success",
        message: res.rehearsal
          ? "已记录处置预演，未向现场系统消警"
          : recovered
            ? "已在工作台归档退出实时的告警"
            : "已确认处置 " + res.raw_archived + " 条关联告警",
      });
    } catch (err) {
      if (!attempt.current()) return;
      attempt.show?.({
        tone: "error",
        message: err instanceof Error ? err.message : "告警处置失败，请稍后重试",
      });
    } finally {
      setBusyKey(null);
    }
  }

  async function calibrate(
    rule_key: AlarmCalibration["rule_key"], restore: boolean,
    config?: AlarmCalibration["dimming_config"] | AlarmCalibration["rule_config"],
  ) {
    if (busyKey || !onCalibrate) return false;
    setBusyKey(rule_key);
    const attempt = beginAttempt();
    try {
      await onCalibrate({ rule_key, action: restore ? "restore" : "calibrate",
        ...(config && ("mode" in config ? { dimming_config: config } : { rule_config: config })),
        ...(rule_key === "all" && restore && { noise_only: true }),
      });
      if (restore) setMovedOnly(false);
      if (rule_key === "chronic_offline_ledger") setSelected(new Set());
      if (!attempt.current()) return false;
      setVisibleLimit(PAGE_SIZE);
      attempt.show?.({ tone: "success", message: restore ? "已撤销本地校准" : "已在工作台处理，现场设备设置未改变" });
      return true;
    } catch {
      if (attempt.current()) attempt.show?.({ tone: "error", message: "校准状态未确认，请刷新后核对" });
      return false;
    } finally {
      setBusyKey(null);
    }
  }

  async function handleBatchDisposeRecovered() {
    if (busyKey) return;
    setBusyKey("batch-recovered");
    const attempt = beginAttempt();
    try {
      const res = await onDispose({ recovered_only: true });
      if (!attempt.current()) return;
      attempt.show?.({
        tone: "success",
        message: res.disposed_count > 0
          ? (res.rehearsal ? "预演归档 " : "本地归档 ") + res.disposed_count + " 条已退出实时的告警，未向现场系统消警"
          : "当前没有待归档的历史告警",
      });
    } catch (err) {
      if (!attempt.current()) return;
      attempt.show?.({
        tone: "error",
        message: err instanceof Error ? err.message : "批量归档失败，请稍后重试",
      });
    } finally {
      setBusyKey(null);
    }
  }

  async function handleExportXlsx() {
    if (busyKey) return;
    setBusyKey("export-xlsx");
    const attempt = beginAttempt();
    try {
      const exported = await onExportRepairXlsx();
      triggerBase64XlsxDownload(exported);
      if (!attempt.current()) return;
      attempt.show?.({
        tone: "success",
        message: `已导出《${exported.filename}》（共 ${exported.row_count} 行明细）`,
      });
    } catch (err) {
      if (!attempt.current()) return;
      attempt.show?.({
        tone: "error",
        message: err instanceof Error ? err.message : "导出 Excel 抢修单失败",
      });
    } finally {
      setBusyKey(null);
    }
  }

  const funnel = data?.funnel;
  const excluded = funnel?.non_dispatch ?? ((funnel?.self_recovered ?? 0) + (funnel?.daytime_or_transient_filtered ?? 0)
    + (funnel?.maintenance_count ?? funnel?.chronic_comm_offline ?? 0) + (funnel?.archived_active ?? 0));
  const pending = funnel?.actionable_events ?? pillCounts.all_active;
  const resolved = funnel?.plan_calibrated ?? 0;
  const planPending = (funnel?.plan_total ?? 0) - resolved;
  const ledgerTerm = ledgerQuery.trim().toLowerCase();
  const ledgerRows = ledgerOpen ? (data?.offline_ledger ?? []).filter(r =>
    (!funnel?.maintenance_enabled || !movedOnly || r.moved) &&
    [r.road, r.pole || "杆号待核", r.cabinet || "箱号待核", r.effect, r.since]
      .some(field => field.toLowerCase().includes(ledgerTerm))) : [];

  function exportFilteredAlarms() {
    triggerCsvDownload("当前筛选告警清单.csv", [
      ["优先级", "分类", "告警标题", "告警类型", "所属道路", "配电箱", "关联灯杆", "首次告警时间", "最近上报时间", "核验依据", "工单状态"],
      ...filteredClusters.map(c => {
        const order = orders.get(c.event_id);
        const target = buildTopologyFocusForCluster(c);
        const poles = c.related_poles?.length ? c.related_poles : c.sample_poles;
        return [
          severityBadge(c.severity).label, c.kind === "recovered" ? "已退出实时" : kindLabel(c.kind),
          c.title, alarmTypeName(c), target.road || c.road, c.rtu_code || target.cabinet_code,
          poles.join("、") || target.pole_code, c.alarm_first_at, c.alarm_last_at,
          c.evidence || Object.values(c.evidence_detail ?? {}).join("；"),
          order ? repairStates[order.status] : board ? "未转工单" : "待核实",
        ];
      }),
    ]);
  }

  function exportLedger() {
    triggerCsvDownload("长期离线灯杆清单.csv", [
      ["灯杆编号", "所属道路", "配电箱", "灯臂", "告警类型", "离线起始时间", "持续小时", "归类状态"],
      ...ledgerRows.map(r => [
        r.pole, r.road, r.cabinet, r.effect, r.name, r.since, r.hours,
        r.moved ? "已转维保" : r.movable ? "可转维保" : "未转维保",
      ]),
    ]);
  }

  const exclusions = funnel && <p className="text-[11px] leading-4 text-muted-foreground">
    已退出实时 {funnel.self_recovered} / 停用 {funnel.disabled_excluded ?? 0} / 已归档 {funnel.archived_active ?? 0}
    <br />离线不足 72 小时 {funnel.recent_offline ?? 0} / {funnel.maintenance_count === undefined
      ? "长期离线 " + funnel.chronic_comm_offline : "已转维保 " + funnel.maintenance_count}
  </p>;
  const filterPills: ReadonlyArray<{ id: CanvasAlarmFilter; label: string; count: number }> = [
    { id: "all", label: "全部真故障待办", count: pillCounts.all_active },
    { id: "urgent", label: "紧急漏电与配电箱", count: pillCounts.urgent },
    { id: "hardware", label: "有电灭灯与硬件故障", count: pillCounts.hardware },
    { id: "communication", label: "通信离线待维保", count: pillCounts.communication },
    { id: "cabinet", label: "配电箱真故障", count: pillCounts.cabinet },
    { id: "lamp", label: "独立单灯真故障", count: pillCounts.lamp },
    { id: "plan_false", label: "疑似误报待处理", count: planPending },
    { id: "recovered", label: "已退出实时", count: pillCounts.recovered },
    { id: "disposed", label: "已归档", count: pillCounts.disposed },
  ];

  return (
    <div className="min-w-0 space-y-2.5 px-2.5 pb-20 pt-2.5 sm:px-4 sm:pt-3" data-testid="smartlight-view-alarms">
      {/* Header & Primary Action Bar */}
      <div className="sl-card flex flex-wrap items-center justify-between gap-2 rounded-xl px-3.5 py-2.5">
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
          <div className="flex size-8 shrink-0 items-center justify-center rounded-lg border border-primary/25 bg-primary/10 text-primary">
            <ShieldAlert className="size-4" aria-hidden />
          </div>
          <h2 className="text-sm font-bold text-foreground">告警筛查与处置</h2>
          <p className="hidden rounded-full border border-border/70 bg-muted/60 px-2.5 py-0.5 text-xs text-muted-foreground sm:block">
            漏电、低压、过流和真实失电优先核查。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 max-sm:[&>button]:px-2">
          {onOrders && <Button type="button" size="sm" variant="outline" className="h-8 gap-1.5 border-primary/30 bg-primary/5 text-xs font-semibold text-primary hover:bg-primary/10" onClick={() => onOrders()}>
            <Wrench className="hidden h-3.5 w-3.5 sm:block" aria-hidden />
            <span>抢修<span className="hidden sm:inline">工单</span>看板 (<span className="hidden sm:inline">待办 </span>{board?.pending ?? "..."})</span>
          </Button>}
          {!noiseMode && <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={busyKey !== null || !pillCounts.recovered || loading}
            onClick={() => { void handleBatchDisposeRecovered(); }}
            className="h-8 gap-1 px-2.5 text-xs"
          >
            <Check className="h-3.5 w-3.5" aria-hidden />
            <span>{busyKey === "batch-recovered" ? "归档中..." : "批量归档已退出实时的告警（全城）"}</span>
          </Button>}
          <Button
            type="button"
            size="sm"
            aria-label="导出 Excel 现场抢修单"
            disabled={busyKey !== null}
            onClick={() => { void handleExportXlsx(); }}
            className="h-8 gap-1 px-2.5 text-xs font-semibold shadow-sm"
          >
            <Download className="hidden h-3.5 w-3.5 sm:block" aria-hidden />
            <span>{busyKey === "export-xlsx" ? "正在生成 Excel..." : "导出抢修单"}</span>
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            aria-label="让小羲生成抢修方案"
            onClick={() => {
              const examples = focusedEvent ? filteredClusters.slice(0, 1)
                : paginatedClusters.filter(c => expandedIds.has(c.event_id) && !c.recovered && !c.disposed).slice(0, 2);
              onSendPrompt(`全城待办 ${pending} 项，配电箱 ${pillCounts.cabinet} 项、独立单灯 ${pillCounts.lamp} 项。`
                + (!focusedEvent && keyword ? `请优先核查与“${keyword}”相关的待办。` : "")
                + examples.map(c => `\n${focusedEvent ? "重点核查" : "展开的告警"} ${c.title}，${c.evidence}`).join("")
                + "\n请按安全风险和道路安排抢修顺序，漏电与过流单独核查。只给方案，不派单、不消警。");
            }}
            className="h-8 gap-1 px-2.5 text-xs"
          >
            <MessageSquare className="hidden h-3.5 w-3.5 text-primary sm:block" aria-hidden />
            <span>让小羲出方案</span>
          </Button>
        </div>
      </div>

      <section className="sl-card space-y-2.5 rounded-xl p-2.5 text-xs leading-5 tabular-nums sm:p-3.5">
        <div className="sl-funnel-grid" data-testid="alarms-funnel-cards">
          <RawAlarmCard key={String(isActive)} funnel={funnel} onPickAlarmType={pickAlarmType} />
          <section className={funnelCard}>
            <span className="absolute inset-x-0 top-0 h-1 bg-sky-500" aria-hidden />
            <h3 className="font-semibold text-muted-foreground">② 暂不派修与单独管理</h3>
            <div className="flex w-full flex-wrap items-center justify-between gap-x-1">
              <strong className="font-mono text-lg">{funnel ? excluded.toLocaleString() : "…"} 条</strong>
              {!!data?.offline_ledger?.length && (
                <button type="button" onClick={() => setLedgerOpen(!ledgerOpen)} aria-expanded={ledgerOpen}
                  className="font-semibold text-primary hover:underline">{ledgerOpen ? "收起" : "查看"}长期离线台账</button>
              )}
            </div>
            <div className="hidden sm:block">{exclusions}</div>
            {funnel && <details className="sm:hidden">
              <summary className="cursor-pointer text-primary">查看构成</summary>
              {exclusions}
            </details>}
          </section>
          <section className={funnelCard}>
            <span className="absolute inset-x-0 top-0 h-1 bg-violet-500" aria-hidden />
            <h3 className="font-semibold text-muted-foreground">③ 配电箱断电连带</h3>
            <strong className="font-mono text-lg">{funnel?.clustered_lamp_alarms.toLocaleString() ?? "…"} 条</strong>
            <p className="text-muted-foreground">并入箱体，不重复派单</p>
          </section>
          <button type="button" onClick={() => handleSelectFilterPill("plan_false")} aria-pressed={noiseMode}
            className={cn(funnelCard, "transition-all hover:-translate-y-0.5 hover:border-orange-500 aria-pressed:border-orange-500 aria-pressed:bg-orange-500/5 aria-pressed:ring-1 aria-pressed:ring-orange-500")}>
            <span className="absolute inset-x-0 top-0 h-1 bg-orange-500" aria-hidden />
            <span className="font-semibold text-orange-800 dark:text-orange-300">④ 疑似误报筛选</span>
            <strong className="font-mono text-lg">{funnel ? (funnel.plan_total ?? 0).toLocaleString() : "…"} 条</strong>
            <span className="text-muted-foreground">待处理 {planPending} / 已处理 {resolved}</span>
          </button>
          <button type="button" onClick={() => handleSelectFilterPill("all")} aria-pressed={filter === "all"}
            className={cn(funnelCard, "transition-all hover:-translate-y-0.5 hover:border-destructive aria-pressed:border-destructive aria-pressed:bg-destructive/5 aria-pressed:ring-1 aria-pressed:ring-destructive/60",
              "[@container(max-width:759px)]:col-span-2 [@container(max-width:759px)]:flex-row [@container(max-width:759px)]:flex-wrap [@container(max-width:759px)]:items-center [@container(max-width:759px)]:gap-x-2")}>
            <span className="absolute inset-x-0 top-0 h-1 bg-destructive" aria-hidden />
            <span className="font-semibold text-destructive">⑤ 真故障待处置</span>
            <strong className="font-mono text-lg text-destructive">{funnel ? pending.toLocaleString() : "…"} 项</strong>
            {funnel && <span className="text-muted-foreground">配电箱 {funnel.active_clusters} + 独立单灯 {funnel.isolated_faults}</span>}
          </button>
        </div>
        {funnel && <p className="rounded-lg bg-muted/40 px-2.5 py-1.5 text-muted-foreground">
          <strong className="mr-2 text-foreground">全城条数核对</strong>
          <span className="font-mono">{funnel.raw_total} - {excluded} - {funnel.clustered_lamp_alarms} - {funnel.plan_total ?? 0} = {pending}</span> 项待办
          <span className="hidden sm:inline">（配电箱 {funnel.active_clusters} + 单灯 {funnel.isolated_faults}）</span>。退出实时告警不代表已修好。
        </p>}
      </section>
      {!noiseMode && funnel?.maintenance_eligible !== undefined && <section aria-label="长期离线单独跟进"
        className="sl-card flex flex-wrap items-center justify-between gap-2 rounded-xl px-3.5 py-2.5 text-xs">
        <div className="min-w-0 space-y-1">
          <strong>长期离线单独跟进</strong> 符合 {funnel.maintenance_eligible} 条，已转 {funnel.maintenance_count} 条
          <p className="text-muted-foreground">仅将离线满 7 天且同杆无其他故障的记录单独跟进，明细随抢修单附上。</p>
        </div>
        <Button size="sm" variant="outline" className="h-auto whitespace-normal py-2 text-xs"
          disabled={!onCalibrate || loading || busyKey !== null} aria-pressed={funnel.maintenance_enabled}
          onClick={() => void calibrate("chronic_offline_ledger", !!funnel.maintenance_enabled)}>
          {funnel.maintenance_enabled ? "取消单独跟进，回到派修队列" : "开启长期离线单独跟进"}
        </Button>
      </section>}
      {ledgerOpen && data?.offline_ledger && <section className="sl-card space-y-2.5 rounded-xl p-3.5 text-xs" aria-label="长期离线台账">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="font-bold text-foreground">长期离线台账（{ledgerRows.length} 条）</h3>
          <div className="flex min-w-0 flex-1 basis-72 flex-wrap items-center justify-end gap-2">
            <div className="relative min-w-0 flex-1 basis-40 sm:max-w-56">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
              <input type="search" data-testid="offline-ledger-search" aria-label="筛选离线台账"
                placeholder="搜道路、杆号或箱号..." value={ledgerQuery} onChange={ev => setLedgerQuery(ev.target.value)}
                className="h-8 w-full rounded-lg border border-border/80 bg-background pl-8 pr-2.5 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring" />
            </div>
            <Button type="button" size="sm" variant="outline" className="h-8 gap-1 px-2.5 text-xs"
              data-testid="offline-ledger-export-csv" disabled={!ledgerRows.length} onClick={exportLedger}>
              <Download className="size-3.5" aria-hidden />导出 CSV
            </Button>
          </div>
        </div>
        {funnel?.maintenance_enabled && <label className="flex items-center gap-2">
          <input type="checkbox" checked={movedOnly} onChange={e => setMovedOnly(e.target.checked)} />仅看已转维保
        </label>}
        <p className="text-muted-foreground">按首次告警从早到晚排序，时长从首次告警算起。</p>
        {!ledgerRows.length && <p>没有匹配的离线记录。</p>}
        <ul key={ledgerQuery} className="max-h-64 divide-y overflow-y-auto">
          {ledgerRows.map((r) => <li className="flex flex-wrap items-center gap-2 py-2" key={r.id}>
            <span className="min-w-0 flex-1 basis-48 break-words">{r.cabinet || "箱号待核"} / {r.road && !r.pole.startsWith(r.road) ? r.road + " " : ""}
              {r.moved ? "【已转维保】" : r.movable ? "【可转维保】" : ""}{r.pole || "杆号待核"} {r.effect} {r.name === "不在线" ? "" : r.name}</span>
            <span className="tabular-nums text-muted-foreground">首次 {r.since}
              {r.hours != null && <strong> / {Math.floor(r.hours / 24)}天{r.hours % 24}小时</strong>}</span>
            {(r.pole || r.cabinet) && <div className="ml-auto flex gap-1">
              {r.pole && onPatrol && <button type="button" className="rounded-md border px-2 py-1 text-primary hover:bg-accent"
                onClick={() => onPatrol({ pole_code: r.pole })}>查看监测记录</button>}
              <button type="button" className="rounded-md border px-2 py-1 hover:bg-accent"
                onClick={() => onNavigateTab("topology", {
                  ...(r.road ? { road: r.road } : {}),
                  ...(r.pole ? { pole_code: r.pole } : { cabinet_code: r.cabinet, scope_mode: "cabinet" }),
                })}>查看地图位置</button>
            </div>}
          </li>)}
        </ul>
      </section>}

      {/* 0ms Client-Side Filter Pills With Exact Per-Category Counts */}
      {!noiseMode && <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="告警分类筛选">
          {filterPills.map((opt) => {
            const active = filter === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                data-testid={`alarm-filter-${opt.id}`}
                aria-pressed={active}
                onClick={() => handleSelectFilterPill(opt.id)}
                className={cn(
                  "inline-flex items-center gap-1 rounded-full px-3 py-1 text-xs font-medium transition-colors",
                  active
                    ? "bg-primary text-primary-foreground"
                    : "border border-border/70 bg-card text-muted-foreground hover:bg-accent hover:text-foreground",
                )}
              >
                <span>{opt.label}</span>
                <span className="font-mono text-[11px]">({opt.count})</span>
              </button>
            );
          })}
        </div>
        <span className="text-xs text-muted-foreground">
          显示 {paginatedClusters.length} / 共 {filteredClusters.length} 项
        </span>
      </div>}

      {focusedEvent && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-primary/10 px-3 py-2 text-xs">
          <span>{!loading && !filteredClusters.length ? "指定告警已不在当前待办中" : "当前仅查看指定告警"}</span>
          <button type="button" className="font-medium text-primary underline underline-offset-2"
            onClick={() => handleSelectFilterPill(filter === "plan_false" || filter === "recovered" || filter === "disposed" ? filter : "all")}>
            {filter === "plan_false" ? "显示本类全部记录" : filter === "recovered" ? "显示全部已退出实时的记录" : "显示全部待办"}
          </button>
        </div>
      )}
      {!grouped && <div className="flex flex-wrap items-center gap-2 text-xs">
        <div className="relative min-w-0 flex-1 basis-60">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <input
            type="search"
            ref={searchRef}
            aria-label="搜索告警"
            placeholder="搜索道路、箱号、终端号、杆号或故障标题"
            value={keyword}
            onChange={(event) => changeKeyword(event.target.value)}
            className="h-8 w-full rounded-lg border border-border/80 bg-background pl-8 pr-2.5 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          />
        </div>
        {pendingMode && <select data-testid="alarms-sort-select" aria-label="告警排序" value={sort}
          onChange={event => {
            setSort(event.target.value as AlarmSort);
            setSelected(new Set());
            setVisibleLimit(PAGE_SIZE);
          }}
          className="h-8 rounded-lg border border-border bg-background px-2 text-xs">
          <option value="priority">按严重程度（默认）</option>
          <option value="newest">最新发生优先</option>
          <option value="oldest">持续最久优先</option>
        </select>}
        {canCheckOrders && <button type="button" data-testid="alarms-unassigned-toggle" aria-pressed={unassignedOnly}
          disabled={board === null} title={board === null ? "工单列表暂不可用" : "隐藏已关联未关闭工单的告警"}
          className="h-8 rounded-lg border border-border px-2.5 hover:bg-accent aria-pressed:border-primary/50 aria-pressed:bg-primary/10 aria-pressed:text-primary disabled:opacity-50"
          onClick={() => {
            if (focusedEvent) changeKeyword("");
            setUnassignedOnly(!unassignedOnly);
            setSelected(new Set());
            setVisibleLimit(PAGE_SIZE);
          }}>仅看未转工单</button>}
        {!noiseMode && <Button type="button" size="sm" variant="outline" className="h-8 gap-1 px-2 text-xs"
          data-testid="alarms-export-filtered-csv" disabled={!filteredClusters.length} onClick={exportFilteredAlarms}>
          <Download className="size-3.5" aria-hidden />导出当前筛选 CSV
        </Button>}
        {pendingIds.length > 0 && (
          <>
            <label className="inline-flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={allSelected}
                disabled={busyKey !== null || loading || pendingIds.length > 500}
                onChange={() => setSelected(new Set(allSelected ? [] : pendingIds))}
              />
              本页全选
            </label>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-8 px-2.5 text-xs"
              disabled={!chosenIds.length || busyKey !== null || loading}
              onClick={() => { void handleDispose(chosenIds); }}
            >
              批量标记已处置（已选 {chosenIds.length} 项）
            </Button>
            {pendingIds.length > 500 && <span>每次最多处置 500 项，请缩小筛选范围或分批勾选。</span>}
          </>
        )}
      </div>}

      {!!topTypes.length && !focusedEvent && !typeFilter && (
        <div data-testid="alarms-type-pills" role="group" aria-label="高频告警类型" className="flex flex-wrap gap-1.5 text-xs">
          {[{ name: "", count: 0 }, ...topTypes].map(({ name, count }) => (
            <button key={name} type="button" aria-pressed={activeType === name}
              onClick={() => {
                setQuickType(activeType === name ? "" : name);
                setSelected(new Set());
                setVisibleLimit(PAGE_SIZE);
              }}
              className={cn("rounded-full px-2.5 py-1", activeType === name
                ? "bg-primary/15 font-medium text-primary ring-1 ring-inset ring-primary/40"
                : "bg-muted text-muted-foreground hover:bg-accent hover:text-foreground")}>
              {name ? name + " (" + count + ")" : "全部类型"}
            </button>
          ))}
        </div>
      )}

      {grouped && data ? (
        <NoiseGovernancePanel data={data} keyword={keyword} onKeywordChange={changeKeyword} busy={loading || busyKey !== null}
          canApply={!!onCalibrate} apply={calibrate} download={onExportNoiseXlsx}
          locate={target => onNavigateTab("topology", target)} onPatrol={onPatrol} />
      ) : (
      <div className="space-y-2">
        {loading && allClusters.length === 0 ? (
          <div className="rounded-xl border border-border/60 bg-muted/30 p-4 text-xs text-muted-foreground">
            正在汇总关联告警...
          </div>
        ) : paginatedClusters.length === 0 ? (
          <div className="rounded-xl border border-border/60 bg-muted/30 p-4 text-xs text-muted-foreground">
            {typeFilter ? "当前分类没有独立明细，部分原始告警已合并或单独管理。" : "当前筛选条件下无告警记录。"}
          </div>
        ) : (
          <>
            {paginatedClusters.map((cluster) => {
              const order = orders.get(cluster.event_id);
              const plan = cluster.kind === "plan_false";
              const sev = severityBadge(cluster.severity);
              const isExpanded = expandedIds.has(cluster.event_id);
              const target = buildTopologyFocusForCluster(cluster);
              const related = cluster.related_poles?.length ? cluster.related_poles : cluster.sample_poles;
              const unmatched = cluster.has_pole === false && cluster.kind === "lamp";
              const stripeCls = plan
                ? "border-l-4 border-l-orange-500"
                : cluster.severity === "critical" || cluster.severity === "high"
                  ? "border-l-4 border-l-destructive"
                  : cluster.severity === "recovered"
                    ? "border-l-4 border-l-slate-300 dark:border-l-slate-600"
                    : "border-l-4 border-l-orange-500";
              return (
                <div
                  key={cluster.event_id}
                  data-testid={`alarm-cluster-${cluster.event_id}`}
                  className={cn(
                    "sl-card rounded-xl p-3 transition-opacity",
                    stripeCls,
                    cluster.disposed && "opacity-60",
                  )}
                >
                  <div className="flex flex-wrap justify-between gap-2.5">
                    <div className="min-w-0 flex-1 basis-72 space-y-1 [overflow-wrap:anywhere]">
                      <div className="flex flex-wrap items-center gap-1.5 text-xs">
                        {!plan && !cluster.disposed && !cluster.recovered && cluster.kind !== "recovered" && (
                          <input
                            type="checkbox"
                            aria-label={"选择告警 " + cluster.title}
                            checked={selected.has(cluster.event_id)}
                            disabled={busyKey !== null || loading || (chosenIds.length >= 500 && !selected.has(cluster.event_id))}
                            onChange={() => setSelected((prev) => {
                              const next = new Set(prev);
                              if (next.has(cluster.event_id)) next.delete(cluster.event_id);
                              else next.add(cluster.event_id);
                              return next;
                            })}
                          />
                        )}
                        {plan && cluster.rule_key ? (
                          <>
                            <span className="rounded bg-orange-500/10 px-2 py-0.5 font-semibold text-orange-800 dark:text-orange-300">
                              {ruleTitles[cluster.rule_key]}
                            </span>
                            <span>{cluster.periodic ? "夜间反复出现（已退出实时）" : "当前仍在报警"}</span>
                            {(cluster.resolved ?? (cluster.circuit_resolved || calibrated.has(cluster.rule_key))) &&
                              <span className="text-emerald-700 dark:text-emerald-300">已处理</span>}
                          </>
                        ) : <span className={cn("rounded px-2 py-0.5 font-semibold", sev.cls)}>{sev.label}</span>}
                        {!plan && !cluster.recovered && <span className="rounded border border-border/70 bg-card px-2 py-0.5 text-foreground">
                          {kindLabel(cluster.kind)}{cluster.raw_count > 1 ? " / " + cluster.raw_count + " 条告警" : ""}
                        </span>}
                        {cluster.road && !cluster.title.startsWith(cluster.road) ? (
                          <span className="rounded bg-secondary px-2 py-0.5 text-secondary-foreground">
                            {cluster.road}
                          </span>
                        ) : null}
                        {cluster.disposed ? (
                          <span className="font-semibold text-emerald-600 dark:text-emerald-400">✓ 已归档（本地记录）</span>
                        ) : null}
                      </div>

                      <button
                        type="button"
                        aria-expanded={isExpanded}
                        data-testid={`alarm-toggle-${cluster.event_id}`}
                        onClick={() => toggleExpanded(cluster.event_id)}
                        className="flex w-full items-center gap-1 text-left text-xs font-semibold text-foreground hover:text-primary"
                      >
                        {isExpanded ? (
                          <ChevronDown className="h-3.5 w-3.5 shrink-0" aria-hidden />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5 shrink-0" aria-hidden />
                        )}
                        <span className="min-w-0 [overflow-wrap:anywhere]">{cluster.title}</span>
                      </button>

                      {cluster.recovered && cluster.title.includes("漏电") && (
                        <p className="mt-1 text-xs font-semibold text-destructive">涉漏电隐患仍建议现场复核安全</p>
                      )}
                      {isExpanded ? (
                        <div data-testid={`alarm-body-${cluster.event_id}`} className="space-y-1.5 pt-1 text-xs">
                          {cluster.evidence_detail ? (
                            <AlarmEvidence detail={cluster.evidence_detail}
                              priority={cluster.severity === "high" || cluster.severity === "critical" || /漏电|接地/.test(cluster.title)} />
                          ) : cluster.evidence ? (
                            <p className="text-muted-foreground">研判依据：{cluster.evidence.replace("涉漏电隐患仍建议现场复核安全。", "")}</p>
                          ) : null}
                          {related.length > 0 ? (
                            <div className="flex flex-wrap items-center gap-1">
                              <span className="text-[11px] text-muted-foreground">关联灯杆：</span>
                              {related.map((poleCode) => (
                                <button
                                  key={poleCode}
                                  type="button"
                                  onClick={() =>
                                    onNavigateTab("topology", {
                                      pole_code: poleCode,
                                    })
                                  }
                                  className="rounded border border-border/70 bg-card px-1.5 py-0.5 font-mono text-[11px] text-foreground hover:border-primary hover:text-primary"
                                >
                                  {poleCode}
                                </button>
                              ))}
                            </div>
                          ) : null}
                        </div>
                      ) : null}
                    </div>

                    <div className="flex max-w-full flex-wrap items-center gap-1.5">
                      {pendingMode && <CopyFaultSummary cluster={cluster} />}
                      {onPatrol && target.pole_code && (
                        <Button type="button" size="sm" variant="outline" className="h-7 px-2 text-xs"
                          onClick={() => onPatrol({ pole_code: target.pole_code!, event: cluster.event_id })}>
                          查看监测记录
                        </Button>
                      )}
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        data-testid={`alarm-locate-${cluster.event_id}`}
                        disabled={!target.cabinet_code && !target.pole_code}
                        onClick={() => onNavigateTab("topology", target)}
                        className="h-7 gap-1 px-2 text-xs"
                      >
                        <Zap className="h-3 w-3" aria-hidden />
                        <span>{!target.cabinet_code && !target.pole_code ? "无关联设备" : unmatched ? "定位配电箱" : "查看地图位置"}</span>
                      </Button>
                      {order ? (
                        <button type="button" className="rounded-lg bg-primary/10 p-1.5 text-xs text-primary"
                          onClick={() => onOrders?.(order.order_id)}>
                          {order.order_id} / {repairStates[order.status]}
                        </button>
                      ) : onRepair && !plan && !cluster.disposed && !cluster.recovered && cluster.kind !== "recovered" ? (
                        <Button type="button" size="sm" variant="outline" className="h-7 gap-1 px-2 text-xs"
                          onClick={() => onRepair({
                            source_kind: "alarm_cluster", source_ref: cluster.event_id, title: cluster.title,
                            road: resolveClusterValidRoad(cluster) ?? (cluster.road || undefined), severity: cluster.severity,
                            lng: cluster.lng, lat: cluster.lat,
                            cabinet_code: cluster.rtu_code || (cluster.kind === "cabinet" ? cluster.device_code : undefined),
                            pole_code: cluster.kind === "lamp" && !unmatched ? cluster.sample_poles[0] || (cluster.rtu_code ? undefined : cluster.device_code) : undefined,
                            diagnosis: [cluster.evidence, cluster.kind === "cabinet" && related.length
                              ? "关联灯杆 " + related.join("、") : ""].filter(Boolean).join("\n"),
                          })}><Wrench className="h-3 w-3 text-primary" aria-hidden /><span>一键转抢修工单</span></Button>
                      ) : null}
                      {!plan && !cluster.disposed ? (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          disabled={busyKey !== null}
                          onClick={() => { void handleDispose([cluster.event_id], cluster.recovered); }}
                          className="h-7 px-2.5 text-xs"
                        >
                          {busyKey === cluster.event_id ? "处置中..." : "标记已处置"}
                        </Button>
                      ) : null}
                    </div>
                  </div>
                </div>
              );
            })}

            {filteredClusters.length > visibleLimit ? (
              <div className="pt-1 text-center">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  data-testid="alarms-load-more"
                  onClick={() => setVisibleLimit((n) => n + PAGE_SIZE)}
                  className="h-8 px-4 text-xs"
                >
                  加载更多（剩余 {filteredClusters.length - visibleLimit} 项）
                </Button>
              </div>
            ) : null}
          </>
        )}
      </div>)}
    </div>
  );
}
