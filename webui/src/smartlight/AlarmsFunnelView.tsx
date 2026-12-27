import { repairStates, type CreateRepair, type WorkBoard } from "./types";
import { useEffect, useMemo, useRef, useState } from "react";
import { Check, ChevronDown, ChevronRight, Download, MessageSquare, Zap } from "@/icons";
import { Button } from "@/components/ui/button";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import type {
  CanvasAlarmCluster,
  CanvasAlarmFilter,
  CanvasAlarmsDisposeResponse,
  CanvasAlarmsResponse,
  CanvasExportXlsxResponse,
  SmartLightCanvasFocusTarget,
  SmartLightCanvasTab,
} from "./types";
import { triggerBase64XlsxDownload } from "./xlsx-download";

const PAGE_SIZE = 30;

function severityBadge(severity: CanvasAlarmCluster["severity"]): { label: string; cls: string } {
  if (severity === "critical") return { label: "紧急", cls: "bg-destructive text-destructive-foreground" };
  if (severity === "high") return { label: "高优", cls: "bg-destructive/85 text-destructive-foreground" };
  if (severity === "recovered") {
    return { label: "已自愈", cls: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300" };
  }
  return { label: "中优", cls: "bg-orange-500/20 text-orange-800 dark:text-orange-200" };
}

function kindLabel(kind: CanvasAlarmCluster["kind"]): string {
  if (kind === "cabinet") return "配电箱根因";
  if (kind === "recovered") return "已自愈恢复";
  return "零散单灯故障";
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

function buildTopologyFocusForCluster(cluster: CanvasAlarmCluster): SmartLightCanvasFocusTarget {
  const validRoad = resolveClusterValidRoad(cluster);
  const isCabinetOrRtu =
    cluster.kind === "cabinet"
    || cluster.event_id.startsWith("CAB-")
    || Boolean(cluster.rtu_code)
    || /^0774\d+$/.test(cluster.device_code.trim());

  if (isCabinetOrRtu) {
    const cabCode = (cluster.rtu_code || cluster.device_code).trim();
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

export function AlarmsFunnelView({
  data,
  loading,
  filter,
  board,
  onOrders,
  onRepair,
  initialEvent,
  initialKeyword,
  onFilterChange,
  onDispose,
  onExportRepairXlsx,
  onNavigateTab,
  onSendPrompt,
}: {
  data: CanvasAlarmsResponse | null;
  loading: boolean;
  filter: CanvasAlarmFilter;
  board?: WorkBoard | null;
  onOrders?: (query?: string) => void;
  onRepair?: CreateRepair;
  initialEvent?: string;
  initialKeyword?: string;
  onFilterChange: (next: CanvasAlarmFilter) => void;
  onDispose: (payload: { event_ids?: string[]; recovered_only?: boolean }) => Promise<CanvasAlarmsDisposeResponse>;
  onExportRepairXlsx: () => Promise<CanvasExportXlsxResponse>;
  onNavigateTab: (tab: SmartLightCanvasTab, focus?: SmartLightCanvasFocusTarget) => void;
  onSendPrompt: (prompt: string) => void;
}) {
  const orders = useMemo(() => new Map((board?.orders ?? []).filter((o) => o.source_kind === "alarm_cluster")
    .map((o) => [o.source_ref, o])), [board]);
  const beginAttempt = useToastAttempt("smartlight-alarms");
  const [keyword, setKeyword] = useState(initialKeyword ?? "");
  const [focusedEvent, setFocusedEvent] = useState(initialEvent);
  const searchRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (focusedEvent && !loading) searchRef.current?.scrollIntoView?.({ block: "center" });
  }, [focusedEvent, loading]);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => new Set());
  const [justDisposedIds, setJustDisposedIds] = useState<Set<string>>(() => new Set());
  const [visibleLimit, setVisibleLimit] = useState<number>(PAGE_SIZE);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const seededSignatureRef = useRef<string>("");

  const allClusters = data?.clusters ?? [];

  // Exact per-pill counts over full alarms.clusters (0ms client-side)
  const pillCounts = useMemo(() => {
    let allActive = 0;
    let cabinet = 0;
    let lamp = 0;
    let recovered = 0;
    let disposed = 0;

    for (const c of allClusters) {
      const isRec = c.recovered || c.kind === "recovered";
      if (c.disposed) {
        disposed += 1;
      }
      if (isRec) {
        if (!c.disposed) recovered += 1;
      } else if (!c.disposed) {
        allActive += 1;
        if (c.kind === "cabinet") cabinet += 1;
        else if (c.kind === "lamp") lamp += 1;
      }
    }

    const serverCat = data?.funnel.category_counts;
    if (allClusters.length === 0 && serverCat) {
      return serverCat;
    }
    return {
      all_active: allActive,
      cabinet,
      lamp,
      recovered,
      disposed,
    };
  }, [allClusters, data?.funnel.category_counts]);

  const filteredClusters = useMemo(() => {
    const query = keyword.trim().toLowerCase();
    return allClusters.filter((c) => {
      const recovered = c.recovered || c.kind === "recovered";
      if (filter === "disposed") {
        if (!c.disposed) return false;
      } else if (filter === "recovered") {
        if (!recovered) return false;
      } else if (recovered || (filter !== "all" && c.kind !== filter)
        || (c.disposed && !justDisposedIds.has(c.event_id))) {
        return false;
      }
      if (focusedEvent) return c.event_id === focusedEvent;
      return !query || [c.road, c.focus_road, c.device_code, c.rtu_code, c.title, c.evidence,
        ...c.sample_poles, ...(c.related_poles ?? [])].some((text) => text?.toLowerCase().includes(query));
    });
  }, [allClusters, filter, focusedEvent, justDisposedIds, keyword]);

  const paginatedClusters = useMemo(
    () => filteredClusters.slice(0, visibleLimit),
    [filteredClusters, visibleLimit],
  );

  const pendingIds = paginatedClusters
    .filter((c) => !c.disposed && !c.recovered && c.kind !== "recovered")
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
    setJustDisposedIds(new Set());
    setVisibleLimit(PAGE_SIZE);
    if (focusedEvent) { setFocusedEvent(undefined); setKeyword(""); }
    onFilterChange(nextFilter);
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
      setJustDisposedIds((prev) => new Set([...prev, ...ids]));
      setSelected((prev) => new Set([...prev].filter((id) => !ids.includes(id))));
      attempt.show?.({
        tone: "success",
        message: res.rehearsal
          ? "已记录处置预演，未向现场系统消警"
          : recovered
            ? "已在本地归档自愈事件"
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
          ? (res.rehearsal ? "预演归档 " : "本地归档 ") + res.disposed_count + " 起自愈事件，未向现场系统消警"
          : "当前没有待归档的自愈事件",
      });
    } catch (err) {
      if (!attempt.current()) return;
      attempt.show?.({
        tone: "error",
        message: err instanceof Error ? err.message : "批量消警失败，请稍后重试",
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
        message: `已导出《${exported.filename}》（共 ${exported.row_count} 行抢修明细）`,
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
  const filteredTransientTotal = (funnel?.self_recovered ?? 0) + (funnel?.daytime_or_transient_filtered ?? 0);
  const filterPills: ReadonlyArray<{ id: CanvasAlarmFilter; label: string; count: number }> = [
    { id: "all", label: "全部待办", count: pillCounts.all_active },
    { id: "cabinet", label: "配电箱根因", count: pillCounts.cabinet },
    { id: "lamp", label: "零散单灯", count: pillCounts.lamp },
    { id: "recovered", label: "已自愈", count: pillCounts.recovered },
    { id: "disposed", label: "已归档", count: pillCounts.disposed },
  ];

  return (
    <div className="space-y-4 p-3.5 sm:p-4" data-testid="smartlight-view-alarms">
      {/* Header & Primary Action Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-foreground">AI 告警因果降噪 &amp; 闭环抢修处置台</h2>
          <p className="text-xs text-muted-foreground">
            四级因果漏斗剔除白天断电假离线与下游连带报警，直指配电箱根因并支持一键导出 Excel 现场抢修单
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {onOrders && <Button type="button" size="sm" className="h-8 text-xs" onClick={() => onOrders()}>
            🔧 抢修工单看板 (待办 {board?.pending ?? "..."})
          </Button>}
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={busyKey !== null}
            onClick={() => { void handleBatchDisposeRecovered(); }}
            className="h-8 gap-1 px-2.5 text-xs"
          >
            <Check className="h-3.5 w-3.5" aria-hidden />
            <span>{busyKey === "batch-recovered" ? "归档中..." : "批量归档已恢复项"}</span>
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={busyKey !== null}
            onClick={() => { void handleExportXlsx(); }}
            className="h-8 gap-1 px-2.5 text-xs"
          >
            <Download className="h-3.5 w-3.5" aria-hidden />
            <span>{busyKey === "export-xlsx" ? "正在生成 Excel..." : "📋 导出 Excel 现场抢修单"}</span>
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() =>
              onSendPrompt("请根据当前告警降噪后的配电箱根因事件包与零散单灯故障，按紧急度和道路路线为我生成今晚现场抢修派单方案")
            }
            className="h-8 gap-1 px-2.5 text-xs"
          >
            <MessageSquare className="h-3.5 w-3.5" aria-hidden />
            <span>让小羲生成抢修方案</span>
          </Button>
        </div>
      </div>

      {/* 4-Stage AI Noise-Reduction Funnel (Container-Responsive) */}
      <div className="sl-funnel-grid text-xs" data-testid="alarms-funnel-cards">
        <div className="rounded-xl border border-border/70 bg-muted/30 p-2.5">
          <div className="text-muted-foreground">① 原始告警总量</div>
          <div className="mt-0.5 font-mono text-base font-bold text-foreground">
            {(funnel?.raw_total ?? 0).toLocaleString()} 条
          </div>
          <div className="text-[11px] text-muted-foreground">RTU + 单灯全量上报</div>
        </div>

        <div className="rounded-xl border border-border/70 bg-muted/30 p-2.5">
          <div className="text-muted-foreground">② 自愈/白天断电剔除</div>
          <div className="mt-0.5 font-mono text-base font-bold text-emerald-600 dark:text-emerald-400">
            -{filteredTransientTotal.toLocaleString()} 条
          </div>
          <div className="text-[11px] text-muted-foreground">
            自愈 {funnel?.self_recovered ?? 0} / 断电瞬态 {funnel?.daytime_or_transient_filtered ?? 0}
          </div>
        </div>

        <div className="rounded-xl border border-border/70 bg-muted/30 p-2.5">
          <div className="text-muted-foreground">③ 长离线分离建账</div>
          <div className="mt-0.5 font-mono text-base font-bold text-foreground">
            -{(funnel?.chronic_comm_offline ?? 0).toLocaleString()} 条
          </div>
          <div className="text-[11px] text-muted-foreground">&gt;=72h 沉默终端独立台账</div>
        </div>

        <div className="rounded-xl border-2 border-primary bg-card p-2.5">
          <div className="font-semibold text-primary">④ 配电箱根因包</div>
          <div className="mt-0.5 font-mono text-base font-bold text-foreground">
            {funnel?.active_clusters ?? 0} 起根因包
          </div>
          <div className="text-[11px] text-muted-foreground">
            归并 {funnel?.clustered_lamp_alarms ?? 0} 灯 + 零散 {funnel?.isolated_faults ?? 0}
          </div>
        </div>
      </div>

      {/* 0ms Client-Side Filter Pills With Exact Per-Category Counts */}
      <div className="flex flex-wrap items-center justify-between gap-2">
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
      </div>

      <div className="flex flex-wrap items-center gap-2 text-xs">
        <input
          type="search"
          ref={searchRef}
          aria-label="搜索告警"
          placeholder="搜索道路、箱号、RTU、杆号或故障标题"
          value={keyword}
          onChange={(event) => {
            setFocusedEvent(undefined);
            setKeyword(event.target.value);
            setVisibleLimit(PAGE_SIZE);
            setSelected(new Set());
          }}
          className="h-8 min-w-0 flex-1 basis-60 rounded-lg border border-border bg-background px-2.5"
        />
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
      </div>

      {/* Collapsible Cluster Cards + 30-Item Pagination */}
      <div className="space-y-2">
        {loading && allClusters.length === 0 ? (
          <div className="rounded-xl border border-border/60 bg-muted/30 p-4 text-xs text-muted-foreground">
            正在汇总关联告警...
          </div>
        ) : paginatedClusters.length === 0 ? (
          <div className="rounded-xl border border-border/60 bg-muted/30 p-4 text-xs text-muted-foreground">
            当前筛选条件下无告警记录。
          </div>
        ) : (
          <>
            {paginatedClusters.map((cluster) => {
              const order = orders.get(cluster.event_id);
              const sev = severityBadge(cluster.severity);
              const isExpanded = expandedIds.has(cluster.event_id);
              const validRoad = resolveClusterValidRoad(cluster);
              return (
                <div
                  key={cluster.event_id}
                  data-testid={`alarm-cluster-${cluster.event_id}`}
                  className={cn(
                    "rounded-xl border border-border/70 bg-muted/30 p-3 transition-opacity",
                    cluster.disposed && "opacity-60",
                  )}
                >
                  <div className="flex flex-col justify-between gap-2.5 sm:flex-row sm:items-start">
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex flex-wrap items-center gap-1.5 text-xs">
                        {!cluster.disposed && !cluster.recovered && cluster.kind !== "recovered" && (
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
                        <span className={cn("rounded px-2 py-0.5 font-semibold", sev.cls)}>{sev.label}</span>
                        <span className="rounded border border-border/70 bg-card px-2 py-0.5 text-foreground">
                          {kindLabel(cluster.kind)} | 聚合 {cluster.raw_count} 条原始告警
                        </span>
                        {cluster.road ? (
                          <span className="rounded bg-secondary px-2 py-0.5 text-secondary-foreground">
                            {cluster.road}
                          </span>
                        ) : null}
                        {cluster.disposed ? (
                          <span className="font-semibold text-emerald-600 dark:text-emerald-400">✓ 已处置归档</span>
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
                        <span>{cluster.title}</span>
                      </button>

                      {isExpanded ? (
                        <div data-testid={`alarm-body-${cluster.event_id}`} className="space-y-1.5 pt-1 text-xs">
                          {cluster.evidence ? (
                            <p className="text-muted-foreground">AI 证据链：{cluster.evidence}</p>
                          ) : null}
                          {cluster.sample_poles.length > 0 ? (
                            <div className="flex flex-wrap items-center gap-1">
                              <span className="text-[11px] text-muted-foreground">关联灯杆：</span>
                              {cluster.sample_poles.map((poleCode) => (
                                <button
                                  key={poleCode}
                                  type="button"
                                  onClick={() =>
                                    onNavigateTab("topology", {
                                      ...(validRoad ? { road: validRoad } : {}),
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

                    <div className="flex shrink-0 flex-wrap items-center gap-1.5 sm:flex-col sm:items-stretch">
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        data-testid={`alarm-locate-${cluster.event_id}`}
                        onClick={() => onNavigateTab("topology", buildTopologyFocusForCluster(cluster))}
                        className="h-7 gap-1 px-2 text-xs"
                      >
                        <Zap className="h-3 w-3" aria-hidden />
                        <span>定位拓扑</span>
                      </Button>
                      {order ? (
                        <button type="button" className="rounded-lg bg-primary/10 p-1.5 text-xs text-primary"
                          onClick={() => onOrders?.(order.order_id)}>
                          {order.order_id} / {repairStates[order.status]}
                        </button>
                      ) : onRepair && !cluster.disposed && !cluster.recovered && cluster.kind !== "recovered" ? (
                        <Button type="button" size="sm" variant="outline" className="h-7 px-2 text-xs"
                          onClick={() => onRepair({
                            source_kind: "alarm_cluster", source_ref: cluster.event_id, title: cluster.title.slice(0, 240),
                            road: resolveClusterValidRoad(cluster), severity: cluster.severity,
                            lng: cluster.lng, lat: cluster.lat,
                            cabinet_code: cluster.rtu_code || (cluster.kind === "cabinet" ? cluster.device_code : undefined),
                            pole_code: cluster.kind === "lamp" ? cluster.sample_poles[0] || (cluster.rtu_code ? undefined : cluster.device_code) : undefined,
                            diagnosis: [cluster.evidence, cluster.sample_poles.length ? "关联灯杆 " + cluster.sample_poles.join("、") : ""]
                              .filter(Boolean).join("。").slice(0, 2000),
                          })}>🔧 一键转抢修工单</Button>
                      ) : null}
                      {!cluster.disposed ? (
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
      </div>
    </div>
  );
}
