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
  onFilterChange,
  onDispose,
  onExportRepairXlsx,
  onNavigateTab,
  onSendPrompt,
}: {
  data: CanvasAlarmsResponse | null;
  loading: boolean;
  filter: CanvasAlarmFilter;
  onFilterChange: (next: CanvasAlarmFilter) => void;
  onDispose: (payload: { event_ids?: string[]; recovered_only?: boolean }) => Promise<CanvasAlarmsDisposeResponse>;
  onExportRepairXlsx: () => Promise<CanvasExportXlsxResponse>;
  onNavigateTab: (tab: SmartLightCanvasTab, focus?: SmartLightCanvasFocusTarget) => void;
  onSendPrompt: (prompt: string) => void;
}) {
  const beginAttempt = useToastAttempt("smartlight-alarms");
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
    if (filter === "disposed") {
      return allClusters.filter((c) => c.disposed);
    }
    if (filter === "recovered") {
      return allClusters.filter((c) => c.recovered || c.kind === "recovered");
    }
    if (filter === "cabinet") {
      return allClusters.filter(
        (c) => c.kind === "cabinet" && !c.recovered && (!c.disposed || justDisposedIds.has(c.event_id)),
      );
    }
    if (filter === "lamp") {
      return allClusters.filter(
        (c) => c.kind === "lamp" && !c.recovered && (!c.disposed || justDisposedIds.has(c.event_id)),
      );
    }
    // Default "all": 全部待办 (active undisposed cabinet + lamp items, plus items just disposed in this view)
    return allClusters.filter(
      (c) =>
        !(c.recovered || c.kind === "recovered")
        && (!c.disposed || justDisposedIds.has(c.event_id)),
    );
  }, [allClusters, filter, justDisposedIds]);

  const paginatedClusters = useMemo(
    () => filteredClusters.slice(0, visibleLimit),
    [filteredClusters, visibleLimit],
  );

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
    setJustDisposedIds(new Set());
    setVisibleLimit(PAGE_SIZE);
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

  async function handleDisposeOne(cluster: CanvasAlarmCluster) {
    if (busyKey) return;
    setBusyKey(cluster.event_id);
    const attempt = beginAttempt();
    try {
      setJustDisposedIds((prev) => {
        const next = new Set(prev);
        next.add(cluster.event_id);
        return next;
      });
      const res = await onDispose({ event_ids: [cluster.event_id] });
      if (!attempt.current()) return;
      attempt.show?.({
        tone: "success",
        message: `已标记处置事件 ${cluster.event_id}（同步归档 ${res.raw_archived || cluster.raw_count} 条关联告警）`,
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
        message:
          res.disposed_count > 0
            ? `已批量消警 ${res.disposed_count} 起自愈事件（共归档 ${res.raw_archived} 条原始告警）`
            : "当前已自愈恢复的告警均已处置归档完毕",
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
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={busyKey !== null}
            onClick={() => { void handleBatchDisposeRecovered(); }}
            className="h-8 gap-1 px-2.5 text-xs"
          >
            <Check className="h-3.5 w-3.5" aria-hidden />
            <span>{busyKey === "batch-recovered" ? "消警中..." : "批量消警已恢复项"}</span>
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

      {/* Collapsible Cluster Cards + 30-Item Pagination */}
      <div className="space-y-2">
        {loading && allClusters.length === 0 ? (
          <div className="rounded-xl border border-border/60 bg-muted/30 p-4 text-xs text-muted-foreground">
            正在执行贺州全库告警拓扑归并...
          </div>
        ) : paginatedClusters.length === 0 ? (
          <div className="rounded-xl border border-border/60 bg-muted/30 p-4 text-xs text-muted-foreground">
            当前筛选条件下无告警记录。
          </div>
        ) : (
          <>
            {paginatedClusters.map((cluster) => {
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
                      {!cluster.disposed ? (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          disabled={busyKey !== null}
                          onClick={() => { void handleDisposeOne(cluster); }}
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
