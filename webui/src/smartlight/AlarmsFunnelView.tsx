import { useMemo, useState } from "react";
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

const FILTER_OPTIONS: ReadonlyArray<{ id: CanvasAlarmFilter; label: string }> = [
  { id: "all", label: "全部" },
  { id: "cabinet", label: "配电箱根因" },
  { id: "lamp", label: "零散单灯" },
  { id: "recovered", label: "已自愈" },
];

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
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const visibleClusters = useMemo(() => {
    const all = data?.clusters ?? [];
    if (filter === "all") return all;
    if (filter === "recovered") return all.filter((c) => c.recovered || c.kind === "recovered");
    return all.filter((c) => c.kind === filter);
  }, [data?.clusters, filter]);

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

      {/* 4-Stage AI Noise-Reduction Funnel */}
      <div className="grid grid-cols-2 gap-2 text-xs xl:grid-cols-4" data-testid="alarms-funnel-cards">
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
            {(funnel?.chronic_comm_offline ?? 0).toLocaleString()} 条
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

      {/* Filter Pills */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="告警分类筛选">
          {FILTER_OPTIONS.map((opt) => {
            const active = filter === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                aria-pressed={active}
                onClick={() => onFilterChange(opt.id)}
                className={cn(
                  "rounded-full px-3 py-1 text-xs font-medium transition-colors",
                  active
                    ? "bg-primary text-primary-foreground"
                    : "border border-border/70 bg-card text-muted-foreground hover:bg-accent hover:text-foreground",
                )}
              >
                {opt.label}
              </button>
            );
          })}
        </div>
        <span className="text-xs text-muted-foreground">
          当前列表 {visibleClusters.length} 项
        </span>
      </div>

      {/* Expandable Cluster Cards */}
      <div className="space-y-2">
        {loading && visibleClusters.length === 0 ? (
          <div className="rounded-xl border border-border/60 bg-muted/30 p-4 text-xs text-muted-foreground">
            正在执行贺州全库告警拓扑归并...
          </div>
        ) : visibleClusters.length === 0 ? (
          <div className="rounded-xl border border-border/60 bg-muted/30 p-4 text-xs text-muted-foreground">
            当前筛选条件下无待办告警事件包。
          </div>
        ) : (
          visibleClusters.map((cluster, idx) => {
            const sev = severityBadge(cluster.severity);
            const isExpanded = expandedIds.has(cluster.event_id) || idx < 2;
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
                      <div className="space-y-1.5 pt-1 text-xs">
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
                                    road: cluster.road || undefined,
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
                      onClick={() =>
                        onNavigateTab("topology", {
                          road: cluster.road || undefined,
                          ...(cluster.kind === "cabinet" && cluster.device_code
                            ? { cabinet_code: cluster.device_code }
                            : cluster.device_code
                              ? { pole_code: cluster.device_code }
                              : {}),
                        })
                      }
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
          })
        )}
      </div>
    </div>
  );
}
