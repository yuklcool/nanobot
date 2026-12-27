import { ShiftNotesCard } from "./ShiftNotesCard";
import { useState } from "react";
import { ArrowRight, Download, MessageSquare, Sparkles } from "@/icons";
import { Button } from "@/components/ui/button";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import type {
  CanvasBriefingResponse,
  CanvasExportXlsxResponse,
  CanvasInsight,
  SmartLightCanvasFocusTarget,
  SmartLightCanvasTab,
} from "./types";
import { triggerBase64XlsxDownload } from "./xlsx-download";

const INSIGHT_BADGE_CLASS: Record<CanvasInsight["level"], string> = {
  critical: "bg-destructive text-destructive-foreground",
  saving: "bg-primary text-primary-foreground",
  subhealth: "bg-orange-500/20 text-orange-800 dark:text-orange-200",
};

const INSIGHT_ACTION_LABEL: Record<SmartLightCanvasTab, string> = {
  briefing: "查看值班总览",
  topology: "定位拓扑根因",
  control: "仿真调光曲线",
  alarms: "进入告警处置",
  audit: "查看体检清单",
};

function resolveInsightFocus(insight: CanvasInsight): SmartLightCanvasFocusTarget {
  if (insight.target_tab === "audit" && !insight.focus.health_node) {
    return { ...insight.focus, health_node: "power_deviation" };
  }
  return insight.focus;
}

export function BriefingView({
  data,
  loading,
  notes,
  onMatrix,
  onExportHandover,
  onNavigateTab,
  onSendPrompt,
}: {
  data: CanvasBriefingResponse | null;
  loading: boolean;
  notes?: Parameters<typeof ShiftNotesCard>[0];
  onMatrix?: () => void;
  onExportHandover: () => Promise<CanvasExportXlsxResponse>;
  onNavigateTab: (tab: SmartLightCanvasTab, focus?: SmartLightCanvasFocusTarget) => void;
  onSendPrompt: (prompt: string) => void;
}) {
  const [exporting, setExporting] = useState(false);
  const beginAttempt = useToastAttempt("smartlight-handover");

  async function exportHandover() {
    if (exporting) return;
    setExporting(true);
    const attempt = beginAttempt();
    try {
      const file = await onExportHandover();
      triggerBase64XlsxDownload(file);
      attempt.show?.({ tone: "success", message: "已导出《" + file.filename + "》" });
    } catch (err) {
      attempt.show?.({ tone: "error", message: err instanceof Error ? err.message : "交接单导出失败，请重试" });
    } finally {
      setExporting(false);
    }
  }

  if (!data && loading) {
    return (
      <div className="space-y-3 p-4 text-xs text-muted-foreground">
        <div className="h-20 animate-pulse rounded-xl border border-border/60 bg-muted/40" />
        <div className="sl-kpi-grid">
          {Array.from({ length: 6 }).map((_, idx) => (
            <div key={idx} className="h-20 animate-pulse rounded-xl border border-border/60 bg-muted/40" />
          ))}
        </div>
      </div>
    );
  }

  if (!data) {
    return (
      <div className="p-4 text-xs text-muted-foreground">
        暂未获取到值班总览态势数据，请点击右上角刷新按钮重试。
      </div>
    );
  }

  const { clock, scale, kpis, insights } = data;
  const rtuOnlineRate = scale.rtus_total > 0
    ? ((scale.rtus_online / Math.max(1, scale.rtus_total - scale.rtus_disabled)) * 100).toFixed(1)
    : "0.0";
  const actionableEvents = kpis.actionable_events ?? kpis.root_cause_clusters + kpis.isolated_faults;

  return (
    <div className="space-y-4 p-3.5 sm:p-4" data-testid="smartlight-view-briefing">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-foreground">昨晚至今晨 | 贺州全城照明 AI 态势简报</h2>
          <p className="text-xs text-muted-foreground">
            直连贺州实测运行数据、夜间亮灯监测与 28 项硬件亚健康诊断
          </p>
        </div>
        <span className="rounded-lg border border-border/70 bg-muted/40 px-2.5 py-1 font-mono text-xs text-muted-foreground">
          巡检窗口 {clock.sunset} ~ {clock.sunrise}
          {kpis.report_date ? ` (${kpis.report_date})` : ""}
        </span>
      </div>

      <div className="flex flex-wrap gap-1.5">
        <Button
          type="button" size="sm" className="h-8 gap-1 px-2.5 text-xs"
          disabled={exporting} onClick={() => { void exportHandover(); }}
        >
          <Download className="h-3.5 w-3.5" aria-hidden />
          {exporting ? "正在生成交接单..." : "导出早班交接单"}
        </Button>
        <Button
          type="button" size="sm" variant="outline" className="h-8 gap-1 px-2.5 text-xs"
          onClick={() => onSendPrompt(
            "请根据最新照明值班总览、告警和能耗数据生成早班交接汇报。列出巡检窗口、亮灯率与在线率、待抢修根因和单灯、能耗异动与缺抄表，按优先级给出接班建议。区分预演和实控，缺少数据的项目标明待核实。",
          )}
        >
          <MessageSquare className="h-3.5 w-3.5" aria-hidden />
          让小羲生成早班交接汇报
        </Button>
      </div>

      {/* 6 Live Hezhou KPI Cards (Container-Responsive) */}
      <div className="sl-kpi-grid">
        <button
          type="button"
          data-testid="briefing-kpi-rtu"
          onClick={onMatrix ?? (() => onNavigateTab("topology"))}
          className="rounded-xl border border-border/70 bg-muted/30 p-3 text-left transition-colors hover:bg-accent/50"
        >
          <div className="text-xs text-muted-foreground">配电箱在线 / 查看健康矩阵</div>
          <div className="mt-0.5 font-mono text-lg font-bold tabular-nums text-foreground">
            {scale.rtus_online.toLocaleString()}{" "}
            <span className="text-xs font-normal text-muted-foreground">/ {scale.rtus_total.toLocaleString()} 台</span>
          </div>
          <div className="mt-1 text-xs text-emerald-600 dark:text-emerald-400">
            ● 投运在线率 {rttuClamp(rtuOnlineRate)}%（{scale.rtus_disabled}停用 / {scale.rtus_offline}离线）
          </div>
        </button>

        <button
          type="button"
          data-testid="briefing-kpi-rate"
          onClick={() => onNavigateTab("audit", { chart_mode: "rate" })}
          className="rounded-xl border border-border/70 bg-muted/30 p-3 text-left transition-colors hover:bg-accent/50"
        >
          <div className="text-xs text-muted-foreground">{kpis.report_date ? "昨晚夜间单灯亮灯率" : "单灯亮灯率"}</div>
          <div className="mt-0.5 font-mono text-lg font-bold tabular-nums text-foreground">
            {kpis.open_rate_pct === null ? "暂无数据" : kpis.open_rate_pct.toFixed(2) + "%"}
          </div>
          <div className="mt-1 text-xs text-muted-foreground">
            控制器上线 {kpis.online_rate_pct === null ? "暂无数据" : kpis.online_rate_pct.toFixed(1) + "%"}（共 {scale.lamps.toLocaleString()} 盏灯）
          </div>
        </button>

        <button
          type="button"
          data-testid="briefing-kpi-alarms"
          onClick={() => onNavigateTab("alarms")}
          className="rounded-xl border border-border/70 bg-muted/30 p-3 text-left transition-colors hover:bg-accent/50"
        >
          <div className="text-xs text-muted-foreground">AI 告警因果降噪</div>
          <div className="mt-0.5 font-mono text-lg font-bold tabular-nums">
            <span className="text-destructive">待处置 {actionableEvents} 项</span>{" "}
            <span className="text-xs font-normal text-muted-foreground">
              &lt;- {kpis.raw_alarms.toLocaleString()} 条
            </span>
          </div>
          <div className="mt-1 text-xs text-muted-foreground">
            {kpis.noise_reduction_pct === null ? "未提供告警归并统计" : (
              <>配电箱根因 {kpis.root_cause_clusters} 起 + 零散单灯 {kpis.isolated_faults} 处（降噪{" "}
                {kpis.noise_reduction_pct.toFixed(1)}%）</>
            )}
          </div>
        </button>

        <button
          type="button"
          data-testid="briefing-kpi-plans"
          onClick={() => onNavigateTab("control")}
          className="rounded-xl border border-border/70 bg-muted/30 p-3 text-left transition-colors hover:bg-accent/50"
        >
          <div className="text-xs text-muted-foreground">在运行单灯节能方案</div>
          <div className="mt-0.5 font-mono text-lg font-bold tabular-nums text-foreground">
            {scale.active_plans ?? "暂无"} 套
          </div>
          <div className="mt-1 text-xs text-muted-foreground">
            全城额定总功率 {scale.rated_kw?.toLocaleString() ?? "暂无"} kW
          </div>
        </button>

        <button
          type="button"
          data-testid="briefing-kpi-saving"
          onClick={() => onNavigateTab("control")}
          className="rounded-xl border border-border/70 bg-muted/30 p-3 text-left transition-colors hover:bg-accent/50"
        >
          <div className="text-xs text-muted-foreground">AI 识别节能可挖潜</div>
          <div className="mt-0.5 font-mono text-lg font-bold tabular-nums text-primary">
            {kpis.saving_potential_kwh_month === null ? "暂无数据" : (
              <>~{Math.round(kpis.saving_potential_kwh_month).toLocaleString()} <span className="text-xs font-normal">kWh/月</span></>
            )}
          </div>
          <div className="mt-1 text-xs text-muted-foreground">
            辅道灯下半夜调至 50%，与满亮比较
          </div>
        </button>

        <button
          type="button"
          data-testid="briefing-kpi-scale"
          onClick={() => onNavigateTab("audit", { health_node: "power_deviation" })}
          className="rounded-xl border border-border/70 bg-muted/30 p-3 text-left transition-colors hover:bg-accent/50"
        >
          <div className="text-xs text-muted-foreground">全城设施台账规模</div>
          <div className="mt-0.5 font-mono text-lg font-bold tabular-nums text-foreground">
            {scale.roads ?? "暂无"} 路 / {scale.cabinets ?? "暂无"} 箱
          </div>
          <div className="mt-1 text-xs text-muted-foreground">
            纳管 {scale.poles.toLocaleString()} 根灯杆（点击体检台账）
          </div>
        </button>
      </div>

      {notes && <ShiftNotesCard {...notes} />}

      {/* Proactive AI Insights */}
      <div className="space-y-2.5">
        <div className="flex items-center justify-between text-xs font-semibold">
          <span className="flex items-center gap-1.5 text-foreground">
            <Sparkles className="h-3.5 w-3.5 text-primary" aria-hidden />
            <span>小羲 AI 主动巡航研判（开机即推结论与一键处置入口）</span>
          </span>
          <span className="font-normal text-muted-foreground">按紧急度排序</span>
        </div>

        {insights.length === 0 ? (
          <div className="rounded-xl border border-border/60 bg-muted/30 p-3 text-xs text-muted-foreground">
            当前全城路灯运行平稳，暂无需紧急干预的异常集群。
          </div>
        ) : (
          <div className="space-y-2.5">
            {insights.map((insight) => {
              const resolvedFocus = resolveInsightFocus(insight);
              return (
                <div
                  key={insight.id}
                  data-testid={`briefing-insight-${insight.level}`}
                  className="flex flex-col justify-between gap-3 rounded-xl border border-border/70 bg-muted/30 p-3 sm:flex-row sm:items-center"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className={cn("rounded px-2 py-0.5 text-xs font-semibold", INSIGHT_BADGE_CLASS[insight.level])}>
                        {insight.badge}
                      </span>
                      <span className="text-xs font-semibold text-foreground">{insight.title}</span>
                    </div>
                    <p className="text-xs leading-relaxed text-muted-foreground">{insight.detail}</p>
                  </div>

                  <div className="flex shrink-0 flex-wrap items-center gap-1.5 sm:flex-col sm:items-stretch">
                    <Button
                      type="button"
                      size="sm"
                      variant={insight.level === "critical" ? "default" : "outline"}
                      onClick={() => onNavigateTab(insight.target_tab, resolvedFocus)}
                      className="h-7 gap-1 px-2.5 text-xs"
                    >
                      <span>{INSIGHT_ACTION_LABEL[insight.target_tab]}</span>
                      <ArrowRight className="h-3 w-3" aria-hidden />
                    </Button>
                    {insight.ask_prompt ? (
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        onClick={() => {
                          onNavigateTab(insight.target_tab, resolvedFocus);
                          onSendPrompt(insight.ask_prompt);
                        }}
                        className="h-7 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
                      >
                        <MessageSquare className="h-3 w-3" aria-hidden />
                        <span>让小羲研判</span>
                      </Button>
                    ) : null}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

function rttuClamp(rateText: string): string {
  const num = Number(rateText);
  if (!Number.isFinite(num)) return "0.0";
  return Math.min(100, Math.max(0, num)).toFixed(1);
}
