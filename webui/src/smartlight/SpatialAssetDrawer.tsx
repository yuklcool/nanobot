import { CopyCoordinatesButton } from "./CopyCoordinatesButton";
import { triggerCsvDownload } from "./xlsx-download";
import { copyTextToClipboard } from "@/lib/clipboard";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { useCopyFeedback } from "@/hooks/useCopyFeedback";
import type { CoordinateActions } from "./CoordGovernanceDrawer";
import { balanceText, cabinetLabels, currentText, type CreateRepair } from "./types";
import type { PatrolTarget } from "./PolePatrolDrawer";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Copy, ListFilter, Search, Zap } from "@/icons";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  extractPoleOrder,
  hasOfflineHistory,
  hasValidCoord,
  isOfflinePole,
  isPoleFaultStatus,
  isUndercurrentOnlyPole,
  isUnmonitoredPole,
  offlineAlarmLabel,
  interruptionMissedPhase,
  interruptionNightPrefix,
  patrolHHMM,
  poleBelongsToCabinet,
  poleReportLabel,
  poleStatusLabel,
  uncertainPoleReading,
} from "./map-geometry";
import type {
  CanvasCabinetNode,
  CanvasPoleLastLitArm,
  CanvasPoleLastLitResponse,
  PowerActions,
  CanvasPoleArm,
  CanvasPoleNode,
  CanvasTopologyScopeMode,
} from "./types";

export type DrawerTab = "cabinets" | "poles" | "detail";
export type PoleStatusFilter = "all" | "fault" | "unlit" | "lit_alarm" | "offline" | "interrupted" | "unmonitored" | "unmapped" | "normal";

export type SelectedSpatialEntity =
  | { kind: "cabinet"; item: CanvasCabinetNode }
  | { kind: "pole"; item: CanvasPoleNode };

function poleSeverityRank(pole: CanvasPoleNode): number {
  if (pole.status === "unlit" || (pole.status === "alarm" && !pole.is_lit)) return 0;
  if (pole.status === "lit_alarm" || pole.status === "alarm") return isUndercurrentOnlyPole(pole) ? 2 : 1;
  if (isUnmonitoredPole(pole)) return 3;
  if (!hasValidCoord(pole.lng, pole.lat)) return 4;
  return 5;
}

function poleDotColorClass(pole: CanvasPoleNode): string {
  if (pole.sub_status === "night_interrupted") return "bg-sky-500";
  if (pole.sub_status === "controller_offline" || pole.sub_status === "old_record") return "bg-slate-600 dark:bg-slate-300";
  if (uncertainPoleReading(pole.sub_status)) return "bg-orange-500";
  if (pole.status === "unlit" || (pole.status === "alarm" && !pole.is_lit)) return "bg-red-500";
  if (pole.status === "lit_alarm" || pole.status === "alarm") return "bg-orange-500";
  if (isUnmonitoredPole(pole)) {
    return pole.sub_status === "patrol_pending" ? "bg-cyan-500" : "bg-slate-500";
  }
  if (pole.status === "daytime_off") return "bg-sky-500";
  return "bg-emerald-500";
}

function poleBadgeClass(pole: CanvasPoleNode): string {
  if (pole.sub_status === "night_interrupted") return "bg-sky-500/15 text-sky-800 dark:text-sky-200";
  if (pole.sub_status === "controller_offline" || pole.sub_status === "old_record") return "bg-slate-500/15 text-slate-800 dark:text-slate-200";
  if (uncertainPoleReading(pole.sub_status)) return "bg-orange-500/20 text-orange-800 dark:text-orange-200";
  if (pole.sub_status === "patrol_pending") return "bg-cyan-500/15 text-cyan-800 dark:text-cyan-200";
  if (pole.status === "unlit" || (pole.status === "alarm" && !pole.is_lit)) {
    return "bg-destructive text-destructive-foreground";
  }
  if (pole.status === "lit_alarm" || pole.status === "alarm") {
    return "bg-orange-500/20 text-orange-800 dark:text-orange-200";
  }
  if (isUnmonitoredPole(pole)) {
    return "bg-slate-500/20 text-slate-700 dark:text-slate-300";
  }
  if (pole.status === "daytime_off") {
    return "bg-sky-500/15 text-sky-700 dark:text-sky-300";
  }
  return "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300";
}

export function SpatialAssetDrawer({
  today,
  activeTab,
  setActiveTab,
  coordinates,
  cabinets,
  poles,
  coveragePoles = poles,
  matchedPoles,
  undercurrentOnlyCount,
  hideUndercurrent,
  setHideUndercurrent,
  statusFilter,
  setStatusFilter,
  roadFilter,
  setRoadFilter,
  activeRoadName,
  scopeMode,
  filterQuery,
  onFilterQueryChange,
  onExecuteGlobalSearch,
  selectedEntity,
  onSelectCabinet,
  onSelectPole,
  onRepair,
  onHistory,
  onPatrol,
  onLoadLastLit,
  power,
  onSwitchToCabinetScope,
  onSendCabinetToControl,
  onSendPoleToControl,
  onAskAi,
}: {
  today?: string;
  activeTab: DrawerTab;
  setActiveTab: (tab: DrawerTab) => void;
  cabinets: readonly CanvasCabinetNode[];
  coordinates?: CoordinateActions;
  coveragePoles?: readonly CanvasPoleNode[];
  matchedPoles: readonly CanvasPoleNode[];
  undercurrentOnlyCount: number;
  hideUndercurrent: boolean;
  setHideUndercurrent: (hide: boolean) => void;
  statusFilter: PoleStatusFilter;
  setStatusFilter: (status: PoleStatusFilter) => void;
  roadFilter: string;
  setRoadFilter: (road: string) => void;
  poles: readonly CanvasPoleNode[];
  activeRoadName: string;
  scopeMode: CanvasTopologyScopeMode;
  filterQuery: string;
  onFilterQueryChange: (query: string) => void;
  onExecuteGlobalSearch: (query: string) => void;
  selectedEntity: SelectedSpatialEntity | null;
  onSelectCabinet: (cabinet: CanvasCabinetNode, options?: { flyTo?: boolean }) => void;
  onSelectPole: (pole: CanvasPoleNode, options?: { flyTo?: boolean }) => void;
  onRepair?: CreateRepair;
  onHistory?: (code: string) => void;
  onPatrol?: (target: PatrolTarget) => void;
  onLoadLastLit?: (poleCode: string, lookbackDays?: 30 | 90) => Promise<CanvasPoleLastLitResponse>;
  power?: PowerActions;
  onSwitchToCabinetScope: (cabinet: CanvasCabinetNode) => void;
  onSendCabinetToControl: (cabinet: CanvasCabinetNode) => void;
  onSendPoleToControl: (pole: CanvasPoleNode) => void;
  onAskAi: (prompt: string) => void;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  const listScroll = useRef({ poles: 0, cabinets: 0 });
  useLayoutEffect(() => {
    if (listRef.current && activeTab !== "detail") listRef.current.scrollTop = listScroll.current[activeTab];
  }, [activeTab]);
  useLayoutEffect(() => {
    listScroll.current = { poles: 0, cabinets: 0 };
    if (listRef.current) listRef.current.scrollTop = 0;
  }, [filterQuery, roadFilter, statusFilter, hideUndercurrent, activeRoadName, scopeMode]);
  const [faultFirstSort, setFaultFirstSort] = useState<boolean>(true);
  const [poleRenderLimit, setPoleRenderLimit] = useState<number>(80);

  const streetBuckets = useMemo(() => {
    const map = new Map<string, { road: string; count: number; faults: number }>();
    for (const pole of poles) {
      const road = pole.road.trim() || "未标注路段";
      const cur = map.get(road) ?? { road, count: 0, faults: 0 };
      cur.count += 1;
      if (isPoleFaultStatus(pole.status)) cur.faults += 1;
      map.set(road, cur);
    }
    return Array.from(map.values()).sort((a, b) => b.count - a.count || a.road.localeCompare(b.road, "zh-CN"));
  }, [poles]);

  useEffect(() => {
    setPoleRenderLimit(80);
  }, [filterQuery, roadFilter, statusFilter, hideUndercurrent, poles]);

  const poleCounts = useMemo(() => {
    let fault = 0;
    let unlit = 0;
    let litAlarm = 0;
    let offline = 0;
    let interrupted = 0;
    let unmonitored = 0;
    let patrolPending = 0;
    let hasMissingNight = false;
    let hasDaytimeOff = false;
    let unmapped = 0;
    for (const p of poles) {
      const isUnlit = p.status === "unlit" || (p.status === "alarm" && !p.is_lit);
      const isLitAlarm = p.status === "lit_alarm" || (p.status === "alarm" && Boolean(p.is_lit));
      if (isUnlit) {
        unlit += 1;
        fault += 1;
      } else if (isLitAlarm) {
        litAlarm += 1;
        fault += 1;
      }
      if (isUnmonitoredPole(p)) {
        unmonitored += 1;
        if (p.sub_status === "patrol_pending") patrolPending += 1;
        else if (p.has_coplog) hasMissingNight = true;
      }
      if (p.sub_status === "daytime_off") hasDaytimeOff = true;
      if (isOfflinePole(p)) offline += 1;
      if (p.sub_status === "night_interrupted") interrupted += 1;
      if (!hasValidCoord(p.lng, p.lat)) unmapped += 1;
    }
    return {
      total: poles.length,
      fault,
      unlit,
      litAlarm,
      offline,
      interrupted,
      unmonitored,
      patrolPending,
      hasMissingNight,
      hasDaytimeOff,
      unmapped,
      normal: poles.length - fault - unmonitored,
    };
  }, [poles]);

  const normalizedQuery = filterQuery.trim().toLowerCase();
  const hasPoleFilters = statusFilter !== "all" || roadFilter !== "all" || hideUndercurrent || Boolean(normalizedQuery);
  function resetPoleFilters() {
    setStatusFilter("all");
    setRoadFilter("all");
    setHideUndercurrent(false);
    onFilterQueryChange("");
  }

  // Preserve empty matches so operators can expand the search citywide.
  const filteredCabinets = useMemo(() => {
    if (!normalizedQuery) return cabinets;
    return cabinets.filter(
      (c) =>
        c.name.toLowerCase().includes(normalizedQuery)
        || c.cabinet_code.toLowerCase().includes(normalizedQuery)
        || c.rtu_code.toLowerCase().includes(normalizedQuery)
        || c.road.toLowerCase().includes(normalizedQuery),
    );
  }, [cabinets, normalizedQuery]);

  const cabinetRows = activeTab === "cabinets" ? filteredCabinets.map(cab => {
    const localPoles = coveragePoles.filter(p => poleBelongsToCabinet(p, cab));
    const localFaults = localPoles.filter(p => isPoleFaultStatus(p.status)).length;
    return {
      cab, roadPolesCount: cab.road_poles ?? localPoles.length, roadFaults: cab.road_fault_poles ?? localFaults,
      totalPolesCount: cab.total_poles ?? cab.downstream_poles ?? localPoles.length,
      totalFaultsCount: cab.total_fault_poles ?? cab.downstream_faults ?? localFaults,
    };
  }) : [];

  function exportCabinets() {
    triggerCsvDownload("当前视野配电箱清单.csv", [
      ["箱号", "终端号", "配电箱名称", "所属道路", "运行状态", "进线电流(A)", "出线电流(A)", "异常杆数", "总杆数"],
      ...cabinetRows.map(({ cab, totalPolesCount, totalFaultsCount }) => [
        cab.cabinet_code, cab.rtu_code, cab.name, cab.registered_road || cab.road,
        cabinetBadge(cab, totalPolesCount, totalFaultsCount).text, cab.total_current_a,
        cab.outgoing_a ?? cab.wiring?.outgoing_a, totalFaultsCount, totalPolesCount,
      ]),
    ]);
  }

  const filteredPoles = useMemo(() => {
    return [...matchedPoles].sort((a, b) => {
      if (faultFirstSort) {
        const sevDiff = poleSeverityRank(a) - poleSeverityRank(b);
        if (sevDiff !== 0) return sevDiff;
      }
      const roadDiff = a.road.localeCompare(b.road, "zh-CN");
      if (roadDiff !== 0 && streetBuckets.length > 1) return roadDiff;
      const orderDiff = extractPoleOrder(a.pole_code) - extractPoleOrder(b.pole_code);
      return orderDiff !== 0 ? orderDiff : a.pole_code.localeCompare(b.pole_code, "zh-CN");
    });
  }, [faultFirstSort, matchedPoles, streetBuckets.length]);

  function exportPoles() {
    triggerCsvDownload("当前视野单灯杆清单.csv", [
      ["灯杆编号", "所属道路", "所属配电箱", "运行状态", "告警类型", "功率(W)", "末次巡测时间", "经度", "纬度"],
      ...filteredPoles.map(p => {
        const mapped = hasValidCoord(p.lng, p.lat);
        const missingPower = p.has_coplog === false || p.sub_status === "invalid_reading"
          || (p.sub_status === "controller_offline" && !hasOfflineHistory(p));
        const alarms = [p.alarm_names?.join("、"),
          p.non_current_alarm_names?.length && "历史未消除：" + p.non_current_alarm_names.join("、")];
        return [p.pole_code, p.road, p.cabinet_code, poleStatusLabel(p), alarms.filter(Boolean).join("；"),
          missingPower ? undefined : p.power_w, p.last_report_at, mapped ? p.lng : undefined, mapped ? p.lat : undefined];
      }),
    ]);
  }

  const visibleFaults = matchedPoles.filter((p) => isPoleFaultStatus(p.status)).length;
  const displayedPoles = useMemo(
    () => filteredPoles.slice(0, poleRenderLimit),
    [filteredPoles, poleRenderLimit],
  );

  const cabinet = selectedEntity?.kind === "cabinet" ? selectedEntity.item : null;
  const pole = selectedEntity?.kind === "pole" ? selectedEntity.item : null;
  const count = cabinet ? filteredCabinets.length : filteredPoles.length;
  const index = cabinet ? filteredCabinets.indexOf(cabinet) : pole ? filteredPoles.indexOf(pole) : -1;
  function step(delta: number) {
    if (!count) return;
    const next = index < 0 ? (delta < 0 ? count - 1 : 0) : (index + delta + count) % count;
    if (cabinet) onSelectCabinet(filteredCabinets[next], { flyTo: true });
    else onSelectPole(filteredPoles[next], { flyTo: true });
  }

  const tabs = [
    ["cabinets", `配电箱 (${cabinets.length})`],
    ["poles", `单灯杆 (${matchedPoles.length})`],
    ["detail", "当前详情"],
  ] as const;
  return (
    <div data-testid="topology-inspector-card"
      className="sl-drawer-pane-height sl-card flex min-h-0 min-w-0 flex-col overflow-hidden rounded-xl bg-card text-xs">
      <div className="m-2 grid shrink-0 grid-cols-[1fr_minmax(max-content,1.35fr)_1fr] gap-0.5 rounded-lg border bg-muted/60 p-0.5 text-[11px]">
        {tabs.map(([tab, label]) => (
          <button key={tab} type="button" data-testid={`drawer-tab-${tab}`} aria-pressed={activeTab === tab}
            onClick={() => setActiveTab(tab)}
            className={cn("flex h-7 items-center justify-center gap-1 whitespace-nowrap rounded-md px-1 font-semibold transition-colors",
              activeTab === tab ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:bg-background hover:text-foreground")}>
            {label}
            {tab === "poles" && visibleFaults > 0 && (
              <span className={cn("rounded-full px-1 text-[10px] tabular-nums",
                activeTab === tab ? "bg-primary-foreground/20" : "bg-destructive/15 text-destructive")}>异常{visibleFaults}</span>
            )}
            {tab === "detail" && selectedEntity && <span aria-hidden className="size-1.5 rounded-full bg-current" />}
          </button>
        ))}
      </div>

      {activeTab !== "detail" ? <>
      <div className="shrink-0 space-y-1.5 border-b px-2 pb-2">
        {/* Fast Local Filter Input + Sort Toggle */}
        <div className="flex items-center gap-1.5">
          <div className="relative min-w-0 flex-1">
            <Search className="pointer-events-none absolute top-1/2 left-2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <input
              type="text"
              aria-label="筛选当前列表箱号或杆号"
              data-testid="drawer-local-search"
              value={filterQuery}
              onChange={(ev) => onFilterQueryChange(ev.target.value)}
              onKeyDown={(ev) => {
                if (ev.key === "Enter" && filterQuery.trim()) {
                  ev.preventDefault();
                  onExecuteGlobalSearch(filterQuery.trim());
                }
              }}
              placeholder={activeTab === "poles" ? "筛选杆号、道路或箱号" : "筛选箱号、名称或终端号"}
              className="h-7 w-full rounded-md border border-border/80 bg-background pr-2 pl-7 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
            />
          </div>
          {activeTab === "cabinets" && (
            <button type="button" data-testid="spatial-cabinets-export-csv" disabled={!filteredCabinets.length} onClick={exportCabinets}
              className="h-7 shrink-0 whitespace-nowrap rounded-md border px-1.5 text-[11px] font-medium hover:bg-accent disabled:opacity-50">
              导出箱体 CSV
            </button>
          )}
          {activeTab === "poles" && <>
            <button
              type="button"
              data-testid="pole-sort-toggle"
              aria-pressed={faultFirstSort}
              onClick={() => setFaultFirstSort((v) => !v)}
              title="切换异常优先排序或杆号顺序"
              className={cn(
                "inline-flex h-7 shrink-0 items-center gap-1 rounded-md border px-2 text-[11px] font-medium transition-colors",
                faultFirstSort
                  ? "border-primary/50 bg-primary/10 text-primary"
                  : "border-border/70 bg-background text-muted-foreground hover:text-foreground",
              )}
            >
              <ListFilter className="h-3 w-3" aria-hidden />
              <span>{faultFirstSort ? "异常优先" : "按杆号"}</span>
            </button>
            <button type="button" data-testid="spatial-poles-export-csv" disabled={!filteredPoles.length} onClick={exportPoles}
              className="h-7 shrink-0 whitespace-nowrap rounded-md border px-1.5 text-[11px] font-medium hover:bg-accent disabled:opacity-50">
              导出杆单 CSV
            </button>
          </>}
        </div>

        {/* Pole Status Filter Chips + Cross-Street Filter Chips */}
        {activeTab === "poles" ? (
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-1" role="group" aria-label="灯杆状态筛选">
              {(
                [
                  { id: "all", label: `全部 ${poleCounts.total}` },
                  { id: "normal", label: `${poleCounts.hasDaytimeOff ? "正常巡测记录" : "正常亮灯记录"} ${poleCounts.normal}` },
                  { id: "fault", label: `仅异常 ${poleCounts.fault}` },
                  { id: "offline", label: `离线 ${poleCounts.offline}` },
                  { id: "interrupted", label: `亮灯后半夜失联 ${poleCounts.interrupted}` },
                  {
                    id: "unmonitored",
                    label: poleCounts.patrolPending > 0
                      ? poleCounts.patrolPending === poleCounts.unmonitored
                        ? `监测上报中 ${poleCounts.unmonitored}`
                        : `上报中 ${poleCounts.patrolPending} / 未接或无数据 ${poleCounts.unmonitored - poleCounts.patrolPending}`
                      : `${poleCounts.hasMissingNight ? "未接监测 / 昨夜无数据" : "未装单控或暂未上报"} ${poleCounts.unmonitored}`,
                  },
                  { id: "unmapped", label: `无坐标 ${poleCounts.unmapped}` },
                  { id: "unlit", label: `未亮或待核 ${poleCounts.unlit}` },
                  { id: "lit_alarm", label: `亮灯有告警 ${poleCounts.litAlarm}` },
                ] as const
              ).map((chip) => {
                const active = statusFilter === chip.id;
                if ((chip.id === "offline" || chip.id === "interrupted") && !poleCounts[chip.id] && !active) return null;
                return (
                  <button
                    key={chip.id}
                    type="button"
                    data-testid={`pole-filter-${chip.id}`}
                    aria-pressed={active}
                    onClick={() => setStatusFilter(chip.id)}
                    className={cn(
                      "rounded-full px-1.5 py-0.5 text-[11px] leading-4 font-medium transition-colors",
                      active
                        ? "bg-primary text-primary-foreground dark:bg-blue-700 dark:text-white"
                        : "border border-border/70 bg-card text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {chip.label}
                  </button>
                );
              })}
              {coordinates && (poleCounts.unmapped > 0 || statusFilter === "unmapped") &&
                <button type="button" className="rounded-full bg-primary/10 px-1.5 py-0.5 text-[11px] font-medium text-primary"
                  disabled={coordinates.busy} onClick={coordinates.open}>缺失位置补填</button>}
            </div>
            {poleCounts.patrolPending > 0 && (
              <p
                data-testid="sunset-patrol-window-banner"
                className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1.5 text-[11px] leading-4 text-cyan-900 dark:text-cyan-100"
              >
                日落开灯首轮数据回传中：当前视野已回传亮灯 <strong className="font-mono">{poleCounts.normal}</strong> 杆，另有{" "}
                <strong className="font-mono">{poleCounts.patrolPending}</strong> 杆等待首轮上报（开灯后约 15~45 分钟陆续回传）。
              </p>
            )}
            {undercurrentOnlyCount > 0 && (
              <div className="flex flex-wrap items-center justify-between gap-1 text-[11px] tabular-nums">
                <span className="text-muted-foreground">
                  {hideUndercurrent ? "已隐藏" : "含"}调光引起的欠流告警 {undercurrentOnlyCount} 杆
                </span>
                <button type="button" data-testid="toggle-hide-undercurrent" aria-pressed={hideUndercurrent}
                  onClick={() => setHideUndercurrent(!hideUndercurrent)}
                  className={cn("rounded-full px-2 py-1 font-medium transition-colors",
                    hideUndercurrent ? "bg-primary text-primary-foreground" : "bg-primary/10 text-primary hover:bg-primary/20")}>
                  {hideUndercurrent ? "恢复显示" : "隐藏调光欠流"}（{undercurrentOnlyCount} 杆）
                </button>
              </div>
            )}
            {streetBuckets.length >= 2 ? (
              <div
                data-testid="pole-street-filters"
                role="group"
                aria-label="跨街路段筛选"
                className="flex flex-wrap items-center gap-1 border-t border-border/50 pt-1.5"
              >
                <button
                  type="button"
                  data-testid="pole-road-chip-all"
                  aria-pressed={roadFilter === "all"}
                  onClick={() => setRoadFilter("all")}
                  className={cn(
                    "rounded-md px-2 py-0.5 text-[10.5px] font-medium transition-colors",
                    roadFilter === "all"
                      ? "bg-secondary font-semibold text-foreground ring-1 ring-primary/50"
                      : "border border-border/60 bg-background text-muted-foreground hover:text-foreground",
                  )}
                >
                  全部路段 ({poles.length})
                </button>
                {streetBuckets.map((b) => {
                  const active = roadFilter === b.road;
                  return (
                    <button
                      key={b.road}
                      type="button"
                      data-testid={`pole-road-chip-${b.road}`}
                      aria-pressed={active}
                      onClick={() => setRoadFilter(b.road)}
                      className={cn(
                        "rounded-md px-2 py-0.5 text-[10.5px] font-medium transition-colors",
                        active
                          ? "bg-secondary font-semibold text-foreground ring-1 ring-primary/50"
                          : "border border-border/60 bg-background text-muted-foreground hover:text-foreground",
                      )}
                    >
                      {b.road} {b.count}
                      {b.faults > 0 ? ` (异常${b.faults})` : ""}
                    </button>
                  );
                })}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>

      {/* Scrollable Asset Directory Body */}
      <div key={activeTab} ref={listRef} onScroll={ev => { listScroll.current[activeTab] = ev.currentTarget.scrollTop; }}
        className="min-h-0 flex-1 overflow-y-auto p-2">
        {activeTab === "cabinets" ? (
          filteredCabinets.length === 0 ? (
            <HonestZeroMatchState
              query={filterQuery}
              onGlobalSearch={() => onExecuteGlobalSearch(filterQuery.trim())}
              onResetFilters={normalizedQuery ? () => onFilterQueryChange("") : undefined}
            />
          ) : (
            <div className="space-y-1.5">
              {cabinetRows.map(({ cab, roadPolesCount, totalPolesCount, totalFaultsCount, roadFaults }) => {
                const key = cab.cabinet_id || cab.rtu_code;
                const isSelected =
                  selectedEntity?.kind === "cabinet"
                  && (selectedEntity.item.cabinet_id || selectedEntity.item.rtu_code) === key;
                const hasCrossStreetMore =
                  scopeMode === "road" && totalPolesCount > roadPolesCount;

                const cabStripe = cab.status === "disabled"
                  ? "border-l-4 border-l-slate-300 dark:border-l-slate-600"
                  : cab.status === "offline" || cab.status === "alarm" || cab.alarm_count > 0
                    ? "border-l-4 border-l-destructive"
                    : totalFaultsCount > 0 || cab.status === "downstream_warn"
                      ? "border-l-4 border-l-orange-500"
                      : "border-l-4 border-l-emerald-500";

                return (
                  <div
                    key={key}
                    data-testid={`drawer-cabinet-row-${cab.rtu_code || cab.cabinet_code}`}
                    onClick={() => onSelectCabinet(cab, { flyTo: true })}
                    className={cn(
                      "cursor-pointer rounded-xl border p-2.5 text-xs transition-all",
                      cabStripe,
                      isSelected
                        ? "border-primary bg-secondary/75 shadow-sm ring-1 ring-primary/25"
                        : "border-border/75 bg-card hover:border-primary/45 hover:shadow-sm",
                    )}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1.5">
                      <span className="break-words font-semibold text-foreground">
                        ⚡ {cab.cabinet_code || cab.rtu_code} {cab.name}
                      </span>
                      <span
                        className={cn(
                          "shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold",
                          cab.status === "disabled" ? "bg-muted text-muted-foreground"
                            : cab.status === "offline" || cab.status === "alarm" || cab.alarm_count > 0
                            ? "bg-destructive text-destructive-foreground"
                            : totalFaultsCount > 0 || cab.status === "downstream_warn"
                              ? "bg-orange-500/20 text-orange-800 dark:text-orange-200"
                              : "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
                        )}
                      >
                        {cab.status === "disabled" ? cabinetLabels.disabled
                          : scopeMode === "road" && hasCrossStreetMore && roadFaults !== totalFaultsCount
                          ? (cab.status === "offline" ? "离线 / " : cab.alarm_count > 0 ? "告警" + cab.alarm_count + " / " : "")
                            + "本路异常" + roadFaults + " 全箱异常" + totalFaultsCount
                          : cab.status === "offline"
                          ? "离线"
                          : cab.alarm_count > 0
                            ? `告警${cab.alarm_count}`
                            : totalFaultsCount > 0
                              ? `下游异常${totalFaultsCount}`
                              : totalPolesCount === 0 ? cabinetLabels.unmounted : cabinetLabels.healthy}
                      </span>
                    </div>
                    <div className="mt-1 flex flex-wrap items-center justify-between gap-1 font-mono text-[11px] text-muted-foreground">
                      <span>
                        {hasCrossStreetMore
                          ? `本路${roadPolesCount}杆 / 全箱${totalPolesCount}杆`
                          : `全箱${totalPolesCount}杆`}
                      </span>
                      <span>
                        {(() => {
                          if (cab.status === "disabled") return "停用";
                          if (cab.status === "offline") return "无实时电压电流数据";
                          const inA = cab.total_current_a ?? 0;
                          const outA = cab.outgoing_a ?? cab.wiring?.outgoing_a;
                          if (outA !== undefined && ((inA === 0 && outA > 0) || (outA > 1 && inA < outA * 0.25))) {
                            return currentText(cab.total_current_a, outA);
                          }
                          return "三相 " + [cab.i_a, cab.i_b, cab.i_c].map((v) => v?.toFixed(1) ?? "暂无").join("/") + " A";
                        })()}
                      </span>
                    </div>
                    {hasCrossStreetMore ? (
                      <button
                        type="button"
                        onClick={(ev) => {
                          ev.stopPropagation();
                          onSwitchToCabinetScope(cab);
                        }}
                        className="mt-1.5 w-full rounded border border-primary/40 bg-primary/10 px-2 py-0.5 text-center text-[11px] font-medium text-primary hover:bg-primary/20"
                      >
                        切换全箱跨街视图 ({totalPolesCount}杆 | 异常{totalFaultsCount}杆)
                      </button>
                    ) : null}
                  </div>
                );
              })}
            </div>
          )
        ) : filteredPoles.length === 0 && hideUndercurrent && undercurrentOnlyCount > 0 ? (
          <div className="space-y-2 py-6 text-center">
            <p className="text-muted-foreground">当前匹配的灯杆只有调光引起的欠流告警，已隐藏。</p>
            <Button type="button" size="sm" variant="outline" data-testid="drawer-restore-undercurrent-btn"
              className="h-7 px-2.5 text-xs text-blue-800 dark:text-blue-200" onClick={() => setHideUndercurrent(false)}>
              恢复显示调光欠流
            </Button>
          </div>
        ) : filteredPoles.length === 0 ? (
          <HonestZeroMatchState
            query={filterQuery}
            onGlobalSearch={() => onExecuteGlobalSearch(filterQuery.trim())}
            onResetFilters={hasPoleFilters ? resetPoleFilters : undefined}
          />
        ) : (
          <div className="space-y-1">
            {displayedPoles.map((pole) => {
              const key = pole.pole_id || pole.pole_code;
              const isSelected =
                selectedEntity?.kind === "pole"
                && (selectedEntity.item.pole_id || selectedEntity.item.pole_code) === key;
              const mapped = hasValidCoord(pole.lng, pole.lat);
              const offlinePoll = pole.sub_status === "controller_offline";
              const showReportTime = offlinePoll || pole.sub_status === "old_record";
              const interruption = pole.patrol_interruption;
              return (
                <button
                  key={key}
                  type="button"
                  data-testid={`drawer-pole-row-${pole.pole_code}`}
                  onClick={() => onSelectPole(pole, { flyTo: mapped })}
                  className={cn(
                    "flex w-full items-center justify-between gap-1 rounded-lg border px-2 py-1.5 text-left text-xs transition-colors",
                    (showReportTime || interruption || statusFilter === "offline") && "flex-wrap",
                    isSelected
                      ? "border-primary bg-secondary/75"
                      : "border-border/60 bg-card hover:border-primary/40",
                  )}
                >
                  <div className="flex min-w-0 items-center gap-1.5">
                    <span className={cn("inline-block h-2 w-2 shrink-0 rounded-full", poleDotColorClass(pole))} />
                    <span className="flex min-w-0 flex-wrap items-center gap-x-1">
                      <span className="truncate font-medium text-foreground" title={pole.pole_code}>{pole.pole_code}</span>
                      {statusFilter === "offline" && !offlinePoll && (
                        <span className="text-[11px] text-muted-foreground">{offlineAlarmLabel(pole)}</span>
                      )}
                      {isUndercurrentOnlyPole(pole) && (
                        <span className="rounded bg-primary/10 px-1 text-[10px] text-primary">
                          仅调光欠流
                        </span>
                      )}
                    </span>
                    {streetBuckets.length >= 2 && pole.road ? (
                      <span className="max-w-16 truncate rounded bg-muted px-1 text-[10px] text-muted-foreground">
                        {pole.road}
                      </span>
                    ) : null}
                    {!mapped ? (
                      <span className="shrink-0 rounded border border-border/80 bg-muted/60 px-1 py-0.2 text-[10px] text-muted-foreground">
                        无坐标
                      </span>
                    ) : null}
                  </div>
                  <div className="ml-auto flex shrink-0 items-center justify-end gap-1 font-mono text-[10.5px] tabular-nums">
                    {!showReportTime && <span className={cn(
                      !pole.historical_reading && !interruption && pole.has_coplog !== false && pole.sub_status !== "invalid_reading" && pole.voltage >= 300
                        ? "font-semibold text-destructive"
                        : "text-muted-foreground",
                    )}>
                      {(pole.historical_reading || interruption) && <span className="font-sans">历史 </span>}
                      {pole.has_coplog === false ? "暂无巡测" : pole.sub_status === "invalid_reading" ? "缺少电压电流数据" : pole.voltage.toFixed(0) + "V/" + pole.power_w.toFixed(0) + "W"}
                    </span>}
                    <span className={cn("rounded px-1.5 py-0.2 text-[10px] font-sans font-medium", poleBadgeClass(pole))}>
                      {poleStatusLabel(pole)}
                    </span>
                  </div>
                  {showReportTime && pole.last_report_at && (
                    <span className="basis-full pl-3.5 text-[11px] tabular-nums text-muted-foreground">
                      {poleReportLabel(pole)} {pole.last_report_at}
                    </span>
                  )}
                  {interruption && (
                    <span className="basis-full pl-3.5 text-[11px] tabular-nums text-sky-800 dark:text-sky-200">
                      {patrolHHMM(interruption.last_valid_at)} 正常亮灯 → {patrolHHMM(interruption.last_missed_at) || "随后"} 查询无响应
                    </span>
                  )}
                </button>
              );
            })}

            {filteredPoles.length > poleRenderLimit ? (
              <button
                type="button"
                data-testid="drawer-poles-load-more"
                onClick={() => setPoleRenderLimit((n) => n + 120)}
                className="mt-1 w-full rounded-lg border border-border/70 bg-background py-1.5 text-center text-xs font-medium text-primary hover:bg-accent"
              >
                展开更多灯杆（已显示 {displayedPoles.length} / 共 {filteredPoles.length} 杆）
              </button>
            ) : null}
          </div>
        )}
      </div>
      </> : (
        <div data-testid="drawer-pinned-inspector" className="flex min-h-0 flex-1 flex-col">
          <div className="flex shrink-0 items-center justify-between gap-1 border-b px-2 pb-2 text-[11px]">
            <button type="button" className="font-semibold text-primary hover:underline"
              onClick={() => setActiveTab(cabinet ? "cabinets" : "poles")}>
              {cabinet ? "← 返回配电箱清单" : "← 返回单灯杆清单"}
            </button>
            <div className="flex gap-1">
              {[-1, 1].map(delta => <button key={delta} type="button" disabled={!count || (count === 1 && index === 0)}
                className="rounded border px-2 py-1 hover:bg-accent disabled:opacity-50"
                onClick={() => step(delta)}>{delta < 0 ? "‹ 上一个" : "下一个 ›"}</button>)}
            </div>
          </div>
          <div key={pole?.pole_code ?? cabinet?.rtu_code} className="min-h-0 flex-1 overflow-y-auto p-2.5">
            {cabinet ? (
              <PinnedCabinetInspector cabinet={cabinet} poles={coveragePoles} activeRoadName={activeRoadName}
                scopeMode={scopeMode} onSwitchToCabinetScope={() => onSwitchToCabinetScope(cabinet)} />
            ) : pole ? (
              <PinnedPoleInspector today={today} coordinates={coordinates} pole={pole} onPatrol={onPatrol} onLoadLastLit={onLoadLastLit} power={power} />
            ) : <p className="py-3 text-center text-muted-foreground">请从清单或地图选择配电箱或单灯杆。</p>}
          </div>
          {selectedEntity && <div className="shrink-0 space-y-1.5 border-t border-border/80 bg-card p-2.5">
            <div className="grid grid-cols-[1.35fr_1fr] gap-1.5">
              {pole && onPatrol && <Button type="button" size="sm" className="h-8 px-1.5 text-xs font-semibold shadow-sm"
                onClick={() => onPatrol({ pole_code: pole.pole_code })}>历史曲线与告警记录</Button>}
              {cabinet && onHistory && <Button type="button" size="sm" className="h-8 px-1.5 text-xs font-semibold shadow-sm"
                onClick={() => onHistory(cabinet.rtu_code || cabinet.cabinet_code)}>历史电流与用电曲线</Button>}
              <Button type="button" size="sm" variant="outline" className="h-8 px-1.5 text-xs font-medium"
                onClick={() => selectedEntity.kind === "pole" ? onSendPoleToControl(selectedEntity.item)
                  : onSendCabinetToControl(selectedEntity.item)}>去控灯页面测试</Button>
            </div>
            <div className="grid grid-cols-[1fr_1.3fr_1fr] gap-1.5 [&>button]:h-7 [&>button]:whitespace-nowrap [&>button]:px-1 [&>button]:text-[11px]">
              {onRepair && <Button type="button" variant="outline" size="sm"
                onClick={() => {
                  const { road, lng, lat } = selectedEntity.item;
                  const position = hasValidCoord(lng, lat) ? { lng, lat } : {};
                  if (selectedEntity.kind === "pole") {
                    const pole = selectedEntity.item;
                    onRepair({ source_kind: "pole", source_ref: pole.pole_code, road, ...position,
                      title: pole.pole_code + " 现场检修", pole_code: pole.pole_code, cabinet_code: pole.cabinet_code,
                      diagnosis: poleContext(pole).slice(0, 2000) });
                  } else {
                    const cab = selectedEntity.item;
                    onRepair({ source_kind: "cabinet", source_ref: cab.rtu_code || cab.cabinet_code, road, ...position,
                      title: cab.name + " 配电箱检修", cabinet_code: cab.rtu_code || cab.cabinet_code,
                      severity: cab.status === "offline" || cab.status === "alarm" ? "high" : "medium",
                      diagnosis: cabinetContext(cab) });
                  }
                }}>建抢修单</Button>}
              <CopyCoordinatesButton point={selectedEntity.item} road={selectedEntity.item.road}
                name={pole?.pole_code || cabinet?.name || cabinet?.cabinet_code || ""} />
              <Button type="button" size="sm" variant="outline" onClick={() => onAskAi(selectedEntity.kind === "pole"
                ? poleContext(selectedEntity.item) + "。请逐臂核对开关反馈、调光与实测功率，缺测时不要推断亮灭。"
                : cabinetContext(selectedEntity.item) + "请按全箱核对供电与下游巡测，区分通信、采样和实际故障，给出核查建议。"
              )}>问小羲诊断</Button>
            </div>
          </div>}
        </div>
      )}
    </div>
  );
}

function HonestZeroMatchState({
  query,
  onGlobalSearch,
  onResetFilters,
}: {
  query: string;
  onGlobalSearch: () => void;
  onResetFilters?: () => void;
}) {
  const trimmed = query.trim();
  return (
    <div
      data-testid="drawer-empty-search"
      className="space-y-2 rounded-lg border border-dashed border-border/80 bg-card/60 p-3 text-center text-xs text-muted-foreground"
    >
      <p>
        {trimmed
          ? "当前范围无匹配项，按回车执行全城检索"
          : "当前筛选条件下暂无匹配设备"}
      </p>
      {(trimmed || onResetFilters) && <div className="flex flex-wrap items-center justify-center gap-2">
        {trimmed && <Button type="button" size="sm" variant="outline" data-testid="drawer-global-search-btn"
          onClick={onGlobalSearch} className="h-auto max-w-full gap-1 whitespace-normal px-2.5 py-1 text-xs text-foreground">
          <Zap className="h-3 w-3 text-primary" aria-hidden />
          <span className="min-w-0 [overflow-wrap:anywhere]">全城检索 &ldquo;{trimmed}&rdquo;</span>
        </Button>}
        {onResetFilters && <Button type="button" size="sm" variant="outline" data-testid="drawer-reset-filters-btn"
          onClick={onResetFilters} className="h-7 px-2.5 text-xs text-blue-800 dark:text-blue-200">
          重置筛选
        </Button>}
      </div>}
    </div>
  );
}

function CopyDeviceCode({ code }: { code: string }) {
  const begin = useToastAttempt(code);
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);

  async function copy() {
    const attempt = begin();
    const ok = await copyTextToClipboard(code);
    if (!attempt.current()) return;
    clearTimeout(timer.current);
    setCopied(ok);
    if (ok) timer.current = setTimeout(() => setCopied(false), 1500);
    else attempt.show?.({ tone: "error", message: "无法复制编号，请检查剪贴板权限" });
  }

  return <button type="button" onClick={() => void copy()} disabled={!code} title={code}
    className="inline-flex shrink-0 items-center gap-1 rounded px-1.5 py-1 text-xs text-primary hover:bg-accent disabled:opacity-50">
    <Copy className="h-3 w-3" aria-hidden />{copied ? "已复制" : "复制编号"}
  </button>;
}

function cabinetBadge(cabinet: CanvasCabinetNode, totalPoles: number | undefined, totalFaults: number) {
  return cabinet.status === "disabled"
      ? { text: "停用", cls: "bg-muted text-muted-foreground" }
      : cabinet.status === "offline"
      ? { text: "离线", cls: "bg-destructive text-destructive-foreground" }
      : cabinet.status === "alarm" || cabinet.alarm_count > 0
        ? { text: `箱体告警 ${cabinet.alarm_count} 条`, cls: "bg-destructive text-destructive-foreground" }
        : cabinet.status === "downstream_warn" || totalFaults > 0
          ? {
              text: cabinetLabels.downstream_warn,
              cls: "bg-orange-500/20 text-orange-800 dark:text-orange-200",
            }
          : { text: totalPoles === 0 ? cabinetLabels.unmounted : cabinetLabels.healthy, cls: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300" };
}

function PinnedCabinetInspector({
  cabinet,
  poles,
  activeRoadName,
  scopeMode,
  onSwitchToCabinetScope,
}: {
  cabinet: CanvasCabinetNode;
  poles: readonly CanvasPoleNode[];
  activeRoadName: string;
  scopeMode: CanvasTopologyScopeMode;
  onSwitchToCabinetScope: () => void;
}) {
  const localCabPoles = useMemo(
    () => poles.filter((p) => poleBelongsToCabinet(p, cabinet)),
    [cabinet, poles],
  );
  const localFaults = useMemo(
    () => localCabPoles.filter((p) => isPoleFaultStatus(p.status)).length,
    [localCabPoles],
  );

  const totalPoles = cabinet.total_poles ?? cabinet.downstream_poles;
  const totalFaults = cabinet.total_fault_poles ?? cabinet.downstream_faults ?? localFaults;
  const roadPoles = cabinet.road_poles ?? localCabPoles.length;
  const roadFaults = cabinet.road_fault_poles ?? localFaults;

  const isCrossStreetMismatch =
    scopeMode === "road"
    && typeof totalPoles === "number"
    && totalPoles > roadPoles;

  const statusBadge = cabinetBadge(cabinet, totalPoles, totalFaults);

  const phaseRows = useMemo(() => {
    const wiringPhases = cabinet.wiring?.phases ?? [];
    const defaults = [
      { key: "A", label: "A相", dot: "bg-yellow-500", v: cabinet.u_a, i: cabinet.i_a },
      { key: "B", label: "B相", dot: "bg-emerald-500", v: cabinet.u_b, i: cabinet.i_b },
      { key: "C", label: "C相", dot: "bg-rose-500", v: cabinet.u_c, i: cabinet.i_c },
    ];
    return defaults.map((def, idx) => {
      const matched =
        wiringPhases.find((p) => p.name.toUpperCase().startsWith(def.key))
        ?? wiringPhases[idx];
      return {
        key: def.key,
        label: def.label,
        dot: def.dot,
        voltage: matched?.voltage_v ?? def.v,
        current: matched?.current_a ?? def.i,
        pf: matched?.power_factor,
      };
    });
  }, [cabinet.i_a, cabinet.i_b, cabinet.i_c, cabinet.u_a, cabinet.u_b, cabinet.u_c, cabinet.wiring?.phases]);

  const historical = cabinet.status === "offline" || cabinet.status === "disabled";
  const relaySummary = useMemo(() => {
    const relays = cabinet.wiring?.relays ?? [];
    if (relays.length === 0) return null;
    let totalCircuits = 0;
    let alarmItems = 0;
    let feedbackMismatches = 0;
    const rows = relays.map((relay) => {
      const circuitCount = relay.circuits.length;
      const circuitAlarms = relay.circuits.filter((c) => c.alarm).length;
      const feedbackMismatch =
        !historical
        && relay.enabled
        && !relay.protected_24h
        && relay.state === "分闸"
        && (relay.current_a ?? 0) > 0;
      totalCircuits += circuitCount;
      if (relay.alarm) alarmItems += 1;
      alarmItems += circuitAlarms;
      if (feedbackMismatch) feedbackMismatches += 1;
      return {
        relay,
        circuitCount,
        circuitAlarms,
        feedbackMismatch,
      };
    });
    return { relays: rows, totalCircuits, alarmItems, feedbackMismatches };
  }, [cabinet.wiring?.relays, historical]);

  const outgoingCurrent = cabinet.outgoing_a ?? cabinet.wiring?.outgoing_a;
  const needsOutgoingLine =
    cabinet.status !== "disabled"
    && (outgoingCurrent ?? 0) > 0
    && ((cabinet.total_current_a ?? 0) <= 0 || ((outgoingCurrent ?? 0) > 1 && (cabinet.total_current_a ?? 0) < (outgoingCurrent ?? 0) * 0.25));

  const { copied, copy } = useCopyFeedback([
    `【配电箱 ${cabinet.cabinet_code || "待核实"}】${cabinet.name}`,
    `终端号：${cabinet.rtu_code || "待核实"}，所属道路：${cabinet.registered_road || cabinet.road || "待核实"}`,
    `运行状态：${statusBadge.text}，${historical ? "历史巡测" : "巡测"}时间：${cabinet.cop_date || "暂无"}`,
    ...(needsOutgoingLine ? [`进出线电流：${currentText(cabinet.total_current_a, outgoingCurrent)}`] : []),
    phaseRows.map(p => [p.label, p.voltage == null ? "暂无" : p.voltage.toFixed(1) + " V", "/",
      p.current == null ? "暂无" : p.current.toFixed(2) + " A"].join(" ")).join("，"),
    ...(relaySummary && relaySummary.feedbackMismatches > 0
      ? [`支路反馈：${relaySummary.feedbackMismatches} 路支路显示分闸但有电流，请核对开关反馈`]
      : []),
    `下游共 ${totalPoles ?? localCabPoles.length} 杆，异常 ${totalFaults} 杆`,
  ].join("\n"));

  const poleBreakdown = useMemo(() => {
    if (typeof totalPoles !== "number" || totalPoles <= 0) return null;
    const sb = cabinet.street_breakdown ?? [];
    if (sb.length > 0) {
      const unlit = sb.reduce((sum, item) => sum + item.unlit, 0);
      const litAlarm = sb.reduce((sum, item) => sum + item.lit_alarm, 0);
      const unmonitored = sb.reduce((sum, item) => sum + item.unmonitored, 0);
      const lit = sb.reduce((sum, item) => sum + item.lit, 0);
      return { normal: lit, unlit, litAlarm, unmonitored };
    }
    if (
      cabinet.unlit_poles !== undefined
      || cabinet.lit_alarm_poles !== undefined
      || cabinet.unmonitored_poles !== undefined
    ) {
      const unlit = cabinet.unlit_poles ?? 0;
      const litAlarm = cabinet.lit_alarm_poles ?? 0;
      const unmonitored = cabinet.unmonitored_poles ?? 0;
      const normal = Math.max(0, totalPoles - unlit - litAlarm - unmonitored);
      return { normal, unlit, litAlarm, unmonitored };
    }
    return null;
  }, [cabinet.lit_alarm_poles, cabinet.street_breakdown, cabinet.unlit_poles, cabinet.unmonitored_poles, totalPoles]);

  const balanceLabel =
    cabinet.wiring && cabinet.wiring.status !== "非实时"
      ? balanceText(cabinet.wiring.status, cabinet.wiring.imbalance_pct)
      : "";
  const balanceAlert = Boolean(
    cabinet.wiring && (
      cabinet.wiring.status === "偏高"
      || cabinet.wiring.status.includes("不平衡")
      || cabinet.wiring.status.includes("缺相")
      || cabinet.wiring.status.includes("待核")
      || cabinet.wiring.status.includes("进线为零")
    ),
  );

  return (
    <div className="space-y-2">
      <div className="space-y-0.5">
        <div className="flex flex-wrap items-center justify-between gap-1.5">
          <span className="flex min-w-0 flex-wrap items-center gap-1">
            <span className="break-words text-sm font-bold text-foreground">{cabinet.name}</span>
            <CopyDeviceCode key={cabinet.rtu_code || cabinet.cabinet_code} code={cabinet.rtu_code || cabinet.cabinet_code} />
            <button type="button" data-testid="spatial-cabinet-copy-summary" onClick={copy}
              className="shrink-0 rounded px-1.5 py-1 text-xs text-primary hover:bg-accent">
              {copied ? "已复制" : "复制箱体摘要"}
            </button>
          </span>
          <span className={cn("shrink-0 rounded px-1.5 py-0.5 text-[11px] font-medium", statusBadge.cls)}>
            {statusBadge.text}
          </span>
        </div>
        <div className="font-mono text-[11px] text-muted-foreground">
          箱号 {cabinet.cabinet_code} | 终端号 {cabinet.rtu_code} | 登记:{cabinet.registered_road || cabinet.road || "城区"}
        </div>
      </div>

      {/* Structured Electrical Telemetry Card */}
      <div
        data-testid="cabinet-inspector-telemetry"
        className="space-y-2 rounded-lg border border-border/70 bg-background p-2.5 text-[11px] tabular-nums"
      >
        <div className="flex flex-wrap items-center justify-between gap-1.5">
          <span className="text-muted-foreground">
            {cabinet.status === "offline" || cabinet.status === "disabled" ? "历史巡测 " : "巡测 "}
            <span className="font-mono text-foreground">{cabinet.cop_date || "暂无"}</span>
          </span>
          {balanceLabel ? (
            <span
              className={cn(
                "rounded px-1.5 py-0.5 text-[10.5px] font-medium",
                balanceAlert
                  ? "bg-orange-500/15 text-orange-800 dark:text-orange-200"
                  : "bg-muted text-muted-foreground",
              )}
            >
              {balanceLabel}
            </span>
          ) : null}
        </div>

        {cabinet.status !== "disabled" ? (
          <>
            <div className="flex flex-wrap items-center justify-between gap-1 rounded-md bg-muted/55 px-2 py-1.5">
              <span className="text-muted-foreground">进出线电流</span>
              <span className="font-mono font-semibold text-foreground">
                {currentText(cabinet.total_current_a, cabinet.outgoing_a ?? cabinet.wiring?.outgoing_a)}
              </span>
            </div>

            <div className="grid grid-cols-3 gap-1.5">
              {phaseRows.map((phase) => (
                <div
                  key={phase.key}
                  className="rounded-md border border-border/60 bg-card px-1.5 py-1.5 text-center"
                >
                  <div className="flex items-center justify-center gap-1 text-[10.5px] text-muted-foreground">
                    <span className={cn("inline-block h-1.5 w-1.5 rounded-full", phase.dot)} aria-hidden />
                    <span>{phase.label}</span>
                  </div>
                  <div className="mt-0.5 font-mono text-xs font-bold text-foreground">
                    {phase.voltage !== undefined ? `${phase.voltage.toFixed(1)} V` : "暂无"}
                  </div>
                  <div className="font-mono text-[10.5px] text-muted-foreground">
                    {phase.current !== undefined ? `${phase.current.toFixed(2)} A` : "暂无"}
                  </div>
                  {phase.pf !== undefined ? (
                    <div className="font-mono text-[10px] text-muted-foreground">
                      功率因数 {phase.pf.toFixed(2)}
                    </div>
                  ) : null}
                </div>
              ))}
            </div>
          </>
        ) : null}
      </div>

      {/* Relay & Circuit Compact Overview (when wiring data is available) */}
      {cabinet.status !== "disabled" && relaySummary ? (
        <div
          data-testid="cabinet-inspector-relays"
          className="space-y-1.5 rounded-lg border border-border/70 bg-background p-2.5 text-[11px] tabular-nums"
        >
          <div className="flex flex-wrap items-center justify-between gap-1">
            <span className="font-semibold text-foreground">支路与回路运行</span>
            <span className="font-mono text-[10.5px] text-muted-foreground">
              {relaySummary.relays.length} 支路 / {relaySummary.totalCircuits} 回路
              {relaySummary.feedbackMismatches > 0 ? (
                <span className="ml-1 font-semibold text-orange-800 dark:text-orange-200">
                  反馈待核 {relaySummary.feedbackMismatches}
                </span>
              ) : null}
              {relaySummary.alarmItems > 0 ? (
                <span className="ml-1 font-semibold text-destructive">异常 {relaySummary.alarmItems}</span>
              ) : null}
            </span>
          </div>
          <div className="space-y-1">
            {relaySummary.relays.map(({ relay, circuitCount, circuitAlarms, feedbackMismatch }) => {
              const closed = relay.enabled && (relay.protected_24h || relay.state.includes("合"));
              const stateText = !relay.enabled
                ? "停用"
                : relay.protected_24h
                  ? "24小时常通电保护"
                  : feedbackMismatch
                    ? "分闸反馈待核"
                    : relay.state || "未知";
              return (
                <div
                  key={relay.relay_no}
                  className={cn(
                    "flex flex-wrap items-center justify-between gap-1 rounded-md border bg-card px-2 py-1",
                    feedbackMismatch ? "border-orange-500/40 bg-orange-500/[0.04]" : "border-border/50",
                  )}
                >
                  <div className="flex items-center gap-1.5">
                    <span className="font-medium text-foreground">支路 {relay.relay_no}</span>
                    <span
                      className={cn(
                        "rounded px-1 py-0.2 text-[10px] font-medium",
                        relay.alarm
                          ? "bg-destructive/15 text-destructive"
                          : feedbackMismatch
                            ? "bg-orange-500/15 text-orange-800 dark:text-orange-200"
                            : closed
                              ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                              : "bg-muted text-muted-foreground",
                      )}
                    >
                      {stateText}
                    </span>
                  </div>
                  <div className="flex items-center gap-1.5 font-mono text-[10.5px] text-muted-foreground">
                    <span>{circuitCount} 回路</span>
                    {relay.current_a !== undefined ? <span>{relay.current_a.toFixed(2)}A</span> : null}
                    {relay.leak_ma !== undefined && relay.leak_ma > 0 ? (
                      <span className="text-orange-700 dark:text-orange-300">漏电 {relay.leak_ma.toFixed(0)}mA</span>
                    ) : null}
                    {relay.alarm || circuitAlarms > 0 ? (
                      <span className="rounded bg-destructive/15 px-1 font-sans text-[10px] font-medium text-destructive">
                        {relay.alarm ? (relay.alarm_labels?.[0] || "支路告警") : `回路告警 ${circuitAlarms}`}
                      </span>
                    ) : null}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      ) : null}

      {/* Downstream Poles & Cross-Street Scope Card */}
      {typeof totalPoles === "number" ? (
        totalPoles === 0 ? (
          <div className="rounded-lg border border-border/70 bg-background px-2.5 py-2 font-mono text-[11px] text-muted-foreground">
            0 杆（台账未挂载单灯控制器灯杆）
          </div>
        ) : (
          <div
            data-testid="cabinet-inspector-downstream"
            className="space-y-2 rounded-lg border border-border/70 bg-background p-2.5 text-[11px] tabular-nums"
          >
            <div className="flex flex-wrap items-center justify-between gap-1">
              <span className="font-semibold text-foreground">
                该箱共管灯杆 <span className="font-mono">{totalPoles}</span> 杆
              </span>
              <span
                className={cn(
                  "rounded px-1.5 py-0.5 text-[10.5px] font-medium",
                  totalFaults > 0
                    ? "bg-orange-500/15 text-orange-800 dark:text-orange-200"
                    : "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
                )}
              >
                {totalFaults > 0 ? `异常 ${totalFaults} 杆` : "全部正常"}
              </span>
            </div>

            {poleBreakdown ? (
              <dl className="grid grid-cols-4 divide-x rounded-md bg-muted/55 py-1.5 text-center">
                <div>
                  <dt className="text-[10px] text-muted-foreground">正常记录</dt>
                  <dd className="font-mono font-semibold text-emerald-700 dark:text-emerald-300">{poleBreakdown.normal}</dd>
                </div>
                <div>
                  <dt className="text-[10px] text-muted-foreground">未亮待确认</dt>
                  <dd className={cn("font-mono font-semibold", poleBreakdown.unlit > 0 ? "text-destructive" : "text-foreground")}>
                    {poleBreakdown.unlit}
                  </dd>
                </div>
                <div>
                  <dt className="text-[10px] text-muted-foreground">亮灯有告警</dt>
                  <dd className={cn("font-mono font-semibold", poleBreakdown.litAlarm > 0 ? "text-orange-700 dark:text-orange-300" : "text-foreground")}>
                    {poleBreakdown.litAlarm}
                  </dd>
                </div>
                <div>
                  <dt className="text-[10px] text-muted-foreground">待回传</dt>
                  <dd className="font-mono font-semibold text-muted-foreground">{poleBreakdown.unmonitored}</dd>
                </div>
              </dl>
            ) : null}

            {isCrossStreetMismatch ? (
              <div className="space-y-1.5 rounded-md border border-orange-500/35 bg-orange-500/10 p-2 text-foreground">
                <div className="leading-4">
                  本路({activeRoadName || "当前路"})供电 <strong>{roadPoles}</strong> 杆(异常{roadFaults}) | 该箱共管灯杆{" "}
                  <strong>{totalPoles}</strong> 杆(异常{totalFaults})
                </div>
                {cabinet.street_breakdown && cabinet.street_breakdown.length > 0 ? (
                  <div className="space-y-1">
                    {cabinet.street_breakdown.map((b) => (
                      <div
                        key={b.road}
                        className="flex items-center justify-between gap-1 rounded bg-background/80 px-2 py-0.5 text-[10.5px]"
                      >
                        <span className="truncate font-medium text-foreground">
                          {b.road}
                          {b.road === activeRoadName ? (
                            <span className="ml-1 rounded bg-primary/15 px-1 text-[9.5px] text-primary">当前路</span>
                          ) : null}
                        </span>
                        <span className="shrink-0 font-mono text-muted-foreground">
                          {b.poles}杆
                          {b.fault_poles > 0 ? (
                            <span className="ml-1 font-semibold text-destructive">异常{b.fault_poles}</span>
                          ) : null}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : null}
                <button
                  type="button"
                  data-testid="inspector-switch-cabinet-scope"
                  onClick={onSwitchToCabinetScope}
                  className="inline-flex w-full items-center justify-center rounded-md border border-primary/35 bg-background px-2 py-1 text-center font-semibold text-primary hover:bg-primary/10"
                >
                  <span>查看全箱 {totalPoles} 杆明细与逐级排查 →</span>
                </button>
              </div>
            ) : cabinet.street_breakdown && cabinet.street_breakdown.length > 1 ? (
              <div className="space-y-1">
                <div className="text-[10.5px] text-muted-foreground">跨街供电分布</div>
                {cabinet.street_breakdown.map((b) => (
                  <div
                    key={b.road}
                    className="flex items-center justify-between gap-1 rounded border border-border/50 bg-card px-2 py-0.5 text-[10.5px]"
                  >
                    <span className="truncate text-foreground">{b.road}</span>
                    <span className="shrink-0 font-mono text-muted-foreground">
                      {b.poles}杆
                      {b.fault_poles > 0 ? (
                        <span className="ml-1 font-semibold text-destructive">异常{b.fault_poles}</span>
                      ) : null}
                    </span>
                  </div>
                ))}
              </div>
            ) : null}
          </div>
        )
      ) : null}
    </div>
  );
}

function cabinetContext(cab: CanvasCabinetNode) {
  const code = cab.rtu_code || cab.cabinet_code;
  const title = `配电箱 ${cab.name}（${code}）`;
  if (cab.status === "disabled") return title + "台账停用，历史读数不代表当前供电。";
  const time = cab.status === "offline" ? "终端离线，电参为历史记录，不能据此判停电" : "末次巡测";
  const volts = [cab.u_a, cab.u_b, cab.u_c].map((v) => v ?? "暂无").join("/");
  const count = cab.total_poles ?? cab.downstream_poles;
  const downstream = count === 0 ? "未挂载单灯杆" : `全箱 ${count ?? "未知"} 杆，异常 ${cab.total_fault_poles ?? cab.downstream_faults ?? "待核"} 杆`;
  const balance = cab.wiring?.status && cab.wiring.status !== "非实时" ? "，" + balanceText(cab.wiring.status, cab.wiring.imbalance_pct) : "";
  const mismatchRelays = cab.status !== "offline"
    ? (cab.wiring?.relays ?? []).filter((r) => r.enabled && !r.protected_24h && r.state === "分闸" && (r.current_a ?? 0) > 0).length
    : 0;
  const feedbackNote = mismatchRelays > 0 ? `，另有 ${mismatchRelays} 路支路显示分闸但有电流（需核对接触器开关反馈）` : "";
  return `${title}箱体告警 ${cab.alarm_count} 条，${downstream}。${time}（${cab.cop_date || "时间未知"}），三相 ${volts} V，${currentText(cab.total_current_a, cab.outgoing_a ?? cab.wiring?.outgoing_a)}${balance}${feedbackNote}。`;
}

function poleContext(pole: CanvasPoleNode) {
  const status = poleStatusLabel(pole);
  const readings = pole.arms.map((arm) => [arm.effect, armMeasurement(arm, pole.historical_reading), armState(arm), ...armValues(arm).map(pair => pair.join(" ")), arm.alarm_names ? "告警：" + arm.alarm_names : ""].filter(Boolean).join("，")).join("；");
  return `灯杆 ${pole.pole_code}（${pole.road || "道路待核"}，配电箱 ${pole.cabinet_code || "待核"}），${status}。`
    + (pole.sub_status === "controller_offline" && !hasOfflineHistory(pole) ? `${poleReportLabel(pole)} ${pole.last_report_at || "时间待核"}，无有效电压电流读数，亮灭未知。`
      : pole.has_coplog === false ? "暂无巡测，亮灭未知。" : `${pole.historical_reading ? "历史" : "末次"}巡测 ${pole.last_report_at || "时间待核"}。${readings}`)
    + (pole.alarm_names?.length ? "。告警：" + pole.alarm_names.join("、") : "")
    + (pole.non_current_alarm_names?.length ? "。历史未消除告警：" + pole.non_current_alarm_names.join("、") : "");
}

function armMeasurement(arm: CanvasPoleArm, historical = false) {
  const rated = arm.power_config?.applied ? arm.power_config.calibrated_w + "W（工作台校准，原台账 " + arm.rated_w + "W）"
    : arm.rated_w > 0 ? arm.rated_w + "W" : "暂无";
  const measured = arm.has_power_reading === false ? "暂无" : arm.active_w.toFixed(1) + "W";
  return `额定 ${rated}，${historical ? "历史功率" : "实测"} ${measured}`;
}

function armState(arm: CanvasPoleArm) {
  if (arm.has_power_reading === false && arm.voltage_v === undefined && arm.current_a === undefined) {
    return "暂无有效电压电流读数，亮灭待核实";
  }
  const supply = arm.energized === undefined ? "供电未知" : arm.energized ? "带电" : "未带电";
  const source = arm.missed_polls !== undefined ? "末次有效巡测"
    : arm.restored ? "当前已离线，以下为离线前最后记录：" : "末次巡测";
  return `${source}${supply} / ${arm.switch_on ? (arm.dimming_measured === false ? "开关位开，调光值未知" : "调光 " + arm.dimming + "%") : "开关位关"}`;
}

function armValues(arm: CanvasPoleArm) {
  return [
    ["电压", arm.voltage_v === undefined ? "暂无" : arm.voltage_v.toFixed(1) + " V"],
    ["电流", arm.current_a === undefined ? "暂无" : arm.current_a.toFixed(3) + " A"],
    ["功率因数", arm.power_factor?.toFixed(2) ?? "暂无"],
  ];
}

function isArmCurrentlyLit(arm: CanvasPoleArm): boolean {
  return arm.voltage_v !== undefined && arm.voltage_v > 80 && arm.current_a !== undefined && arm.current_a >= 0.05;
}

function ArmHistoryFooter({
  arm,
  today,
  historical,
  history,
  loading,
  error,
  scannedDays,
  lookbackDays,
  partial,
  onQuery30d,
  onExpand90d,
}: {
  arm: CanvasPoleArm;
  today?: string;
  historical: boolean;
  history?: CanvasPoleLastLitArm;
  loading: boolean;
  error: boolean;
  scannedDays?: number;
  lookbackDays?: number;
  partial?: boolean;
  onQuery30d?: () => void;
  onExpand90d?: () => void;
}) {
  if (arm.last_lit_at && arm.missed_poll_at) {
    return <p className="text-sky-800 dark:text-sky-200">
      {interruptionNightPrefix(arm.last_lit_at, today)} {patrolHHMM(arm.last_lit_at)} 正常亮灯，{interruptionMissedPhase(arm.missed_poll_at)} {patrolHHMM(arm.missed_poll_at)} 查询无响应
    </p>;
  }
  if (isArmCurrentlyLit(arm) && (!historical || arm.last_lit_at)) {
    const stamp = arm.last_lit_at || arm.last_energized_at;
    return <p className="text-muted-foreground">最近一次亮灯时间（北京时间）{stamp || "当前亮灯中"}</p>;
  }

  if (history) {
    const days = scannedDays ?? lookbackDays ?? 30;
    if (history.status === "lit" && history.last_lit_at) {
      const parts: string[] = [];
      if (history.last_lit_v !== null) parts.push(`${history.last_lit_v.toFixed(1)}V`);
      if (history.last_lit_a !== null) parts.push(`${history.last_lit_a.toFixed(2)}A`);
      if (history.last_lit_w !== null) parts.push(`${history.last_lit_w.toFixed(1)}W`);
      if (history.last_lit_pf !== null) parts.push(`功率因数 ${history.last_lit_pf.toFixed(2)}`);
      return (
        <p data-testid="arm-last-lit-record" className="font-medium text-emerald-700 dark:text-emerald-300">
          最近一次亮灯时间（历史巡测）{history.last_lit_at}{parts.length ? `（${parts.join(" / ")}）` : ""}
        </p>
      );
    }

    const summary = history.status === "energized_no_load"
      ? `近 ${days} 天历史巡测有电但无电流（最近一次通电时间 ${history.last_energized_at}${history.max_voltage_v !== null ? `，最高 ${history.max_voltage_v.toFixed(1)}V / ${(history.max_current_a ?? 0).toFixed(2)}A` : ""}），无亮灯记录`
      : `近 ${days} 天历史巡测无有效电压电流读数，无亮灯记录`;

    return (
      <div data-testid="arm-last-lit-record" className="space-y-0.5">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
          <span className="text-orange-800 dark:text-orange-200">{summary}{partial ? "（历史记录较多，本次先查近期）" : ""}</span>
          {onExpand90d && (lookbackDays ?? 30) < 90 && !loading && (
            <button type="button" data-testid="arm-expand-last-lit-90d"
              onClick={onExpand90d}
              className="font-medium text-blue-800 underline underline-offset-2 hover:opacity-80 dark:text-blue-200">
              继续查近 90 天
            </button>
          )}
        </div>
        {loading && <p className="text-muted-foreground">正在回溯近 90 天历史巡测…</p>}
        {error && <p className="text-destructive">历史巡测回溯失败，请稍后重试。</p>}
      </div>
    );
  }

  const currentHint = historical
    ? "仅有历史记录，当前亮灭待确认"
    : arm.restored
      ? (arm.voltage_v !== undefined && arm.voltage_v > 80
        ? "离线前末次有电无流，当前亮灭待确认"
        : "当前已离线，亮灭待确认")
      : arm.voltage_v !== undefined && arm.voltage_v > 80
        ? "当前有电但无电流（未亮灯）"
        : "当前无有效亮灯电参";

  return (
    <div className="space-y-0.5">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
        <span className="text-muted-foreground">
          {loading ? "正在从历史巡测核查近 30 天最近一次亮灯时间…"
            : arm.last_lit_at ? `最近一次亮灯时间（北京时间）${arm.last_lit_at}`
              : onQuery30d ? currentHint
                : `最近一次通电时间（北京时间）${arm.last_energized_at || "暂无记录"}`}
        </span>
        {onQuery30d && !loading && (
          <button type="button" data-testid="arm-query-last-lit-30d"
            onClick={onQuery30d}
            className="font-medium text-blue-800 underline underline-offset-2 hover:opacity-80 dark:text-blue-200">
            查历史巡测末次亮灯
          </button>
        )}
      </div>
      {error && <p className="text-destructive">历史巡测核查超时或失败，请重试。</p>}
    </div>
  );
}

function ArmReadings({ arm, today, historical, verify, power, pole, history, historyLoading, historyError, scannedDays, lookbackDays, partial, onQuery30d, onExpand90d }: {
  arm: CanvasPoleArm;
  today?: string;
  historical: boolean;
  verify?: (name: string) => void;
  power?: PowerActions;
  pole: string;
  history?: CanvasPoleLastLitArm;
  historyLoading: boolean;
  historyError: boolean;
  scannedDays?: number;
  lookbackDays?: number;
  partial?: boolean;
  onQuery30d?: () => void;
  onExpand90d?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const config = arm.power_config ?? power?.items?.find(r => r.alone_lamp_id === arm.alone_lamp_id &&
    r.pole_code === pole && r.effect === arm.effect && r.catalog_w === arm.rated_w);
  async function calibrate() {
    if (!power || !config || busy) return;
    setBusy(true);
    setError(false);
    try {
      await power.apply(config);
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }
  const delta = arm.power_deviation_pct;
  const dimmed = arm.dimming_measured !== false && arm.switch_on && arm.dimming > 0 && arm.dimming < 100;
  const rated = arm.reference_w ?? arm.rated_w;
  const reference = dimmed && rated > 0 ? rated * arm.dimming / 100 : null;
  const low = !historical && arm.energized && arm.switch_on && arm.dimming_measured !== false && arm.dimming === 100 && delta !== undefined && delta < -30;
  const high = !historical && arm.energized && arm.switch_on && arm.dimming_measured !== false && delta !== undefined && delta > 100 && !config?.applied;
  const lineVoltsHazard = !historical && arm.voltage_v !== undefined && arm.voltage_v >= 300;
  const lowVoltsWarn = !historical && !lineVoltsHazard && arm.voltage_v !== undefined && arm.voltage_v > 0 && arm.voltage_v < 175 && arm.active_w >= 5;
  const highVoltsWarn = !historical && !lineVoltsHazard && arm.voltage_v !== undefined && arm.voltage_v >= 255;
  return (
    <div className="min-w-0 space-y-1 rounded-lg border border-border/70 bg-background p-2 text-[11px] leading-4 tabular-nums">
      <div className="flex flex-wrap justify-between gap-x-1 font-medium">
        <span>{arm.effect}（{arm.reference_w ? "台账" : "额定"} {arm.rated_w > 0 ? arm.rated_w + "W" : "暂无"}）</span>
        <span className="text-xs font-bold text-primary">{historical ? "历史功率" : "实测"} {arm.has_power_reading === false ? "暂无" : arm.active_w.toFixed(1) + "W"}</span>
      </div>
      {config?.applied ? <p className="font-medium text-primary">
        {config.calibrated_w}W（已校准，原台账 {arm.rated_w}W）
      </p> : arm.reference_w && <p className="font-medium text-primary">本地校准参考 {arm.reference_w}W</p>}
      {config && power && <>
        <p className="leading-4 text-muted-foreground">{config.basis}</p>
        <Button type="button" size="sm" variant="outline" className="h-auto w-full whitespace-normal px-1 py-1 text-xs text-primary"
          disabled={busy} onClick={() => void calibrate()}>
          {busy ? "正在复核…" : config.applied ? "撤销校准" : "一键按正常亮灯实测功率校准 → " + config.calibrated_w + "W"}
        </Button>
        {error && <p role="alert" className="text-destructive">校准未确认，请刷新后复核最新巡测。</p>}
      </>}
      <dl className="grid grid-cols-3 divide-x rounded-md bg-muted/60 py-1 text-center">
        {armValues(arm).map(([label, value]) => (
          <div key={label}>
            <dt className="text-muted-foreground">{label}</dt>
            <dd className={cn(
              "font-mono font-semibold",
              label === "电压" && (lineVoltsHazard ? "text-destructive" : (lowVoltsWarn || highVoltsWarn) ? "text-orange-700 dark:text-orange-300" : ""),
            )}>{value}</dd>
          </div>
        ))}
      </dl>
      <p>{arm.historical_at && <span>{arm.historical_at} </span>}{armState(arm)}</p>
      {!historical && (reference !== null ? (
        <p className="text-muted-foreground">按调光比例估算约 {Number(reference.toFixed(1))}W</p>
      ) : arm.dimming_measured !== false && arm.switch_on && (
      <div className="flex items-center gap-2">
        <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted" aria-hidden="true">
          {delta !== undefined && <div className={cn("h-full rounded-full", low ? "bg-destructive" : high ? "bg-orange-500" : "bg-primary")}
            style={{ width: Math.max(0, Math.min(100, 100 + delta)) + "%" }} />}
        </div>
        <span className={low ? "text-destructive" : high ? "font-medium text-orange-700 dark:text-orange-300" : "text-muted-foreground"}>
          偏差 {delta === undefined ? "暂无" : (delta > 0 ? "+" : "") + delta.toFixed(1) + "%"}
        </span>
      </div>))}
      {arm.scheduled_off && <p className="text-muted-foreground">关灯与节能方案一致</p>}
      <ArmHistoryFooter arm={arm} today={today} historical={historical} history={history} loading={historyLoading} error={historyError}
        scannedDays={scannedDays} lookbackDays={lookbackDays} partial={partial}
        onQuery30d={onQuery30d} onExpand90d={onExpand90d} />
      {arm.alarm_names?.split(/[、,，;；]/).map(name => name.trim()).filter(Boolean).map((name) => (
        <button type="button" key={name} disabled={!verify} className="mr-1 rounded bg-destructive/10 px-1 font-medium text-destructive hover:underline"
          onClick={() => verify?.(name)}>告警 {name}</button>
      ))}
      {arm.non_current_alarms?.split(/[、,，;；]/).map(name => name.trim()).filter(Boolean).map((name) => (
        <button type="button" key={`nc-${name}`} disabled={!verify}
          className="mr-1 rounded bg-orange-500/10 px-1 font-medium text-orange-800 hover:underline dark:text-orange-300"
          onClick={() => verify?.(name)}>历史未消除告警 {name}</button>
      ))}
      {low && <p className="text-destructive">调光 100% 时功率偏低，请复测供电和驱动。</p>}
      {lineVoltsHazard && (
        <p className="font-medium text-destructive">
          实测电压高达 {arm.voltage_v!.toFixed(1)}V（接近 380V 线电压），高度疑似零线断线或错接双火线，请立即现场排查供电安全。
        </p>
      )}
      {lowVoltsWarn && (
        <p className="text-orange-700 dark:text-orange-300">
          实测电压偏低（{arm.voltage_v!.toFixed(1)}V，低于 175V），疑似线路末端压降过大、零线接触不良或电压采样异常。
        </p>
      )}
      {high && (arm.active_w > 700 ? (
        <p className="text-orange-700 dark:text-orange-300">实测功率超常规单灯上限，疑似一控多杆并接、外接负载或电流采样倍率异常，请现场复核。</p>
      ) : !(config && power) ? (
        <p className="text-orange-700 dark:text-orange-300">实测功率显著高于台账额定值，疑似一控多灯或台账瓦数偏小，请核对灯具台账。</p>
      ) : null)}
    </div>
  );
}

const poleLastLitCache = new Map<string, CanvasPoleLastLitResponse>();

function PinnedPoleInspector({
  today,
  coordinates,
  pole,
  onPatrol,
  onLoadLastLit,
  power,
}: {
  today?: string;
  pole: CanvasPoleNode;
  coordinates?: CoordinateActions;
  onPatrol?: (target: PatrolTarget) => void;
  onLoadLastLit?: (poleCode: string, lookbackDays?: 30 | 90) => Promise<CanvasPoleLastLitResponse>;
  power?: PowerActions;
}) {
  const mapped = hasValidCoord(pole.lng, pole.lat);
  const local = pole.coord_source === "interpolated" || pole.coord_source === "map_picked";
  const point = pole.suggested_coord;
  const [lastLit, setLastLit] = useState<CanvasPoleLastLitResponse | null>(() =>
    poleLastLitCache.get(`${pole.pole_code}:90`) ?? poleLastLitCache.get(`${pole.pole_code}:30`) ?? null,
  );
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState(false);
  const historySeqRef = useRef(0);

  const fetchHistory = useCallback((days: 30 | 90) => {
    if (!onLoadLastLit) return;
    const key = `${pole.pole_code}:${days}`;
    const hit = poleLastLitCache.get(key);
    if (hit) {
      setLastLit(hit);
      setHistoryLoading(false);
      setHistoryError(false);
      return;
    }
    const seq = ++historySeqRef.current;
    setHistoryLoading(true);
    setHistoryError(false);
    void onLoadLastLit(pole.pole_code, days)
      .then((res) => {
        if (seq !== historySeqRef.current) return;
        if (res && Array.isArray(res.arms)) {
          if (!res.partial) poleLastLitCache.set(key, res);
          setLastLit(res);
        }
      })
      .catch(() => {
        if (seq === historySeqRef.current) setHistoryError(true);
      })
      .finally(() => {
        if (seq === historySeqRef.current) setHistoryLoading(false);
      });
  }, [onLoadLastLit, pole.pole_code]);

  useEffect(() => {
    const seqRef = historySeqRef;
    const cached = poleLastLitCache.get(`${pole.pole_code}:90`) ?? poleLastLitCache.get(`${pole.pole_code}:30`) ?? null;
    setLastLit(cached);
    setHistoryLoading(false);
    setHistoryError(false);
    return () => { seqRef.current += 1; };
  }, [pole.pole_code]);

  const historyByArm = useMemo(() => {
    const map = new Map<string, CanvasPoleLastLitArm>();
    for (const item of lastLit?.arms ?? []) {
      if (item.alone_lamp_id) map.set(item.alone_lamp_id, item);
      map.set(`effect:${item.effect}`, item);
    }
    return map;
  }, [lastLit]);

  const historical = pole.historical_reading === true && (pole.status === "unlit" || pole.sub_status === "patrol_pending");
  const interruption = pole.patrol_interruption;
  const first = patrolHHMM(interruption?.first_missed_at);
  const last = patrolHHMM(interruption?.last_missed_at);
  const missedRange = first && last && first !== last ? `${first} 至 ${last}` : first || last || "随后";

  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <span className="flex min-w-0 flex-wrap items-center gap-1">
          <span className="break-all text-sm font-bold text-foreground">{pole.pole_code}</span>
          <CopyDeviceCode key={pole.pole_code} code={pole.pole_code} />
        </span>
        <span className={cn("shrink-0 rounded px-1.5 py-0.5 text-[11px] font-medium", poleBadgeClass(pole))}>
          {poleStatusLabel(pole)}
        </span>
      </div>

      <div className="flex flex-wrap justify-between gap-x-2 text-[11px] text-muted-foreground">
        <span>{pole.road || "道路未标注"} / 配电箱 {pole.cabinet_code || "未绑定"}</span>
        <span>{pole.sub_status === "controller_offline" ? "单灯控制器离线，亮灭待核" : pole.has_coplog === false ? "暂无巡测"
          : pole.sub_status === "invalid_reading" ? "缺少电压电流数据" : (historical ? "历史整杆 " : "整杆 ") + pole.power_w.toFixed(1) + " W"}</span>
        {pole.last_report_at && <span>{poleReportLabel(pole)} {pole.last_report_at}</span>}
      </div>

      {coordinates && (!mapped || local) && (
        <section className="space-y-1.5 rounded-lg border border-primary/30 bg-primary/5 p-2 text-xs">
          <p className="font-medium tabular-nums">{local
            ? (pole.coord_source === "map_picked" ? "手动标注位置 " : "估算位置 ") + pole.lng + ", " + pole.lat
            : point ? "推荐估算位置 " + point.lng + ", " + point.lat : "需地图选点确认"}</p>
          {(point || local) && <p className="text-muted-foreground">{pole.coord_basis}</p>}
          <div className="flex flex-wrap gap-1.5">
            {point && <Button size="sm" disabled={coordinates.busy} onClick={() => coordinates.act({
              action: "apply_suggested", scope: "pole", pole_code: pole.pole_code,
            })}>一键采用估算位置</Button>}
            <Button size="sm" variant="outline" disabled={coordinates.busy} className="h-auto whitespace-normal py-1.5"
              onClick={() => coordinates.pick({ ...pole, basis: pole.coord_basis || "",
                suggested_lng: point?.lng, suggested_lat: point?.lat })}>
              {local ? "地图重新选点" : point || !pole.cabinet_lng ? "在地图上点选位置" : "定位到所属配电箱并在地图选点"}
            </Button>
            {local && <Button size="sm" variant="outline" disabled={coordinates.busy} onClick={() => coordinates.act({
              action: "restore", scope: "pole", pole_code: pole.pole_code,
            })}>撤销补录</Button>}
          </div>
        </section>
      )}
      {(pole.alarm_names && pole.alarm_names.length > 0) || (pole.non_current_alarm_names && pole.non_current_alarm_names.length > 0) ? (
        <div className="flex flex-wrap gap-1">
          {pole.alarm_names?.map((name, idx) => (
            <button type="button" disabled={!onPatrol} onClick={() => onPatrol?.({ pole_code: pole.pole_code, event: name })}
              key={`${name}-${idx}`}
              className="rounded bg-destructive/15 px-1.5 py-0.5 text-[10.5px] font-medium text-destructive"
            >
              {name}
            </button>
          ))}
          {pole.non_current_alarm_names?.map((name, idx) => (
            <button type="button" disabled={!onPatrol} onClick={() => onPatrol?.({ pole_code: pole.pole_code, event: name })}
              key={`nc-${name}-${idx}`}
              className="rounded bg-orange-500/15 px-1.5 py-0.5 text-[10.5px] font-medium text-orange-800 dark:text-orange-200"
            >
              历史未消除告警：{name}
            </button>
          ))}
        </div>
      ) : null}

      {interruption && (
        <p data-testid="pole-interruption-banner"
          className="rounded-lg border border-sky-200 bg-sky-50 px-2 py-1.5 text-[11px] leading-4 text-sky-900 dark:border-sky-800 dark:bg-sky-950/60 dark:text-sky-100">
          {interruptionNightPrefix(interruption.last_valid_at, today)} {patrolHHMM(interruption.last_valid_at)} 正常亮灯，{missedRange}
          {interruption.missed_polls > 0 ? ` 连续 ${interruption.missed_polls} 次` : ""}查询无响应（原系统不计离线，建议关注{interruptionMissedPhase(interruption.last_missed_at) === "后半夜" ? "后半夜" : "夜间"}通信或箱体供电）。
        </p>
      )}
      {pole.sub_status === "patrol_pending" && (
        <p data-testid="pole-patrol-pending-banner"
          className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-2 py-1.5 text-[11px] leading-4 text-cyan-900 dark:text-cyan-100">
          日落开灯首轮数据回传中，以下为上一轮亮灯记录，待本轮上报后自动更新当前实测电参。
        </p>
      )}
      {hasOfflineHistory(pole) && (
        <p className="text-xs font-medium text-muted-foreground">单灯控制器离线，以下为离线前最后记录，当前亮灭待确认。</p>
      )}
      {pole.arms.length > 0 ? (
        <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,320px),1fr))] gap-1.5">
          {pole.arms.map((arm, index) => {
            const hist = (arm.alone_lamp_id ? historyByArm.get(arm.alone_lamp_id) : undefined)
              ?? historyByArm.get(`effect:${arm.effect}`);
            return (
              <ArmReadings key={pole.pole_code + arm.effect + index} arm={arm} today={today} historical={historical} power={power} pole={pole.pole_code}
                history={hist} historyLoading={historyLoading} historyError={historyError}
                scannedDays={lastLit?.scanned_days} lookbackDays={lastLit?.lookback_days} partial={lastLit?.partial}
                onQuery30d={onLoadLastLit ? () => { fetchHistory(30); } : undefined}
                onExpand90d={onLoadLastLit ? () => { fetchHistory(90); } : undefined}
                verify={onPatrol && ((event) => onPatrol({ pole_code: pole.pole_code, event, effect: arm.effect }))} />
            );
          })}
        </div>
      ) : <p className="text-muted-foreground">暂无分臂巡测数据</p>}

      {!mapped && !coordinates ? (
        <div
          data-testid="inspector-unmapped-pole-note"
          className="rounded border border-border/70 bg-muted/50 px-2 py-1 text-[10.5px] text-muted-foreground"
        >
          台账暂缺有效坐标，地图无法定位。请按杆号核对。
        </div>
      ) : null}
    </div>
  );
}
