import { ShiftNotesCard } from "./ShiftNotesCard";
import { useState } from "react";
import {
  ArrowRight,
  CalendarClock,
  Check,
  Copy,
  Download,
  MessageSquare,
  Moon,
  Settings2,
  Sparkles,
  Sun,
} from "@/icons";
import { Button } from "@/components/ui/button";
import { useCopyFeedback } from "@/hooks/useCopyFeedback";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import type {
  CanvasBriefingResponse,
  CanvasExportXlsxResponse,
  CanvasInsight,
  GovernanceOverview,
  SmartLightCanvasFocusTarget,
  SmartLightCanvasTab,
} from "./types";
import { triggerBase64XlsxDownload } from "./xlsx-download";

const INSIGHT_BADGE_CLASS: Record<CanvasInsight["level"], string> = {
  critical: "bg-destructive text-destructive-foreground shadow-sm",
  saving: "bg-emerald-600 text-white shadow-sm dark:bg-emerald-500 dark:text-slate-950",
  subhealth: "border border-orange-500/30 bg-orange-500/15 text-orange-800 dark:text-orange-200",
};

const INSIGHT_ACTION_LABEL: Record<SmartLightCanvasTab, string> = {
  briefing: "查看值班总览",
  topology: "地图定位查看",
  control: "试算调光节电",
  alarms: "进入告警处置",
  audit: "查看异常清单",
};

function healthAccent(score?: number, grade?: string) {
  if (grade === "高风险" || (score !== undefined && score < 60)) {
    return { bar: "bg-destructive", dot: "bg-destructive", text: "text-destructive" };
  }
  if (grade === "需关注" || (score !== undefined && score < 75)) {
    return { bar: "bg-orange-500", dot: "bg-orange-500", text: "text-orange-700 dark:text-orange-300" };
  }
  if (score !== undefined && score < 90) {
    return { bar: "bg-primary", dot: "bg-primary", text: "text-primary" };
  }
  return { bar: "bg-emerald-500", dot: "bg-emerald-500", text: "text-emerald-700 dark:text-emerald-300" };
}

function resolveInsightFocus(insight: CanvasInsight): SmartLightCanvasFocusTarget {
  if (insight.target_tab === "audit" && !insight.focus.health_node) {
    return { ...insight.focus, health_node: "power_deviation" };
  }
  return insight.focus;
}

function BriefingCopyButton({ data, actionableEvents, pendingNoise }: {
  data: CanvasBriefingResponse; actionableEvents: number; pendingNoise?: number;
}) {
  const { kpis, scale, insights } = data;
  const reportDate = kpis.report_date || "日期待核";
  const rate = (value: number | null) => value == null ? "暂无数据" : value.toFixed(2) + "%";
  const plans = (count?: number | null) => count == null ? "待核实" : count + " 套";
  const reminder = [insights[0]?.title, insights[0]?.detail].filter(Boolean).join("，");
  const { copied, copy } = useCopyFeedback([
    "【智慧照明值班速报】",
    `日报亮灯率（${reportDate}）${rate(kpis.open_rate_pct)}，在线率（${kpis.online_report_date || reportDate}）${rate(kpis.online_rate_pct)}`,
    `待处置真故障 ${actionableEvents} 项（配电箱 ${kpis.root_cause_clusters} 项，独立单灯 ${kpis.isolated_faults} 项）`
      + `，疑似误报待处理 ${pendingNoise == null ? "待核实" : pendingNoise + " 条"}`,
    `节能方案：在运行 ${plans(scale.active_plans)}，已到期 ${plans(scale.expired_plans)}，即将到期 ${plans(scale.expiring_plans)}`,
    ...(reminder ? ["重点提醒：" + reminder] : []),
  ].join("\n"));
  return (
    <Button type="button" size="sm" variant="outline" className="h-8 gap-1.5 px-3 text-xs font-semibold"
      data-testid="briefing-copy-summary" onClick={copy}>
      {copied ? <Check className="h-3.5 w-3.5 text-emerald-600" aria-hidden /> : <Copy className="h-3.5 w-3.5 text-primary" aria-hidden />}
      {copied ? "已复制" : "复制值班速报"}
    </Button>
  );
}

export function BriefingView({
  data,
  loading,
  notes,
  onMatrix,
  onOrders,
  onExportHandover,
  governance, onGovernance,
  onNavigateTab,
  onSendPrompt,
}: {
  data: CanvasBriefingResponse | null;
  loading: boolean;
  notes?: Parameters<typeof ShiftNotesCard>[0];
  governance?: GovernanceOverview;
  onGovernance?: () => void;
  onMatrix?: () => void;
  onOrders?: () => void;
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
          {Array.from({ length: 8 }).map((_, idx) => (
            <div key={idx} className="h-24 animate-pulse rounded-xl border border-border/60 bg-muted/40" />
          ))}
        </div>
      </div>
    );
  }

  if (!data) {
    return (
      <div className="p-4 text-xs text-muted-foreground">
        暂未获取到值班总览数据，请点击右上角刷新按钮重试。
      </div>
    );
  }

  const { clock, scale, kpis, insights, health_summary: health } = data;
  const expiring = scale.expiring_plans;
  const expired = scale.expired_plans ?? 0;
  const active = scale.active_plans ?? 0;
  const totalPlans = active + expired;
  const allExpired = expired > 0 && active === 0;
  const planColor = allExpired ? "bg-destructive" : "bg-orange-500";
  const activePct = totalPlans > 0 ? Math.round((active / totalPlans) * 100) : 0;
  const shift = clock.is_daytime_cut ? "早班" : "值班";
  const questions: [string, SmartLightCanvasTab, SmartLightCanvasFocusTarget][] = [
    [`${kpis.report_date || "最新日报"} 哪些路考核未亮盏数最多？`, "audit", { chart_mode: "rate" }],
    [`请汇总 ${kpis.root_cause_clusters} 项配电箱待办，按箱列出核查步骤与备件`, "alarms", { category: "cabinet" }],
    ["哪些高耗能道路未匹配有效节能方案？", "control", { category: "plan_gaps" }],
    [expiring ? `列出 ${expiring} 套即将到期的节能方案续期清单`
      : expired ? `列出 ${expired} 套已过期节能方案续期清单与影响道路` : "核查未来 7 天节能方案续期清单",
      "control", { category: !expiring && expired ? "expired_plans" : "plans_overview" }],
  ];
  const activeCabinets = scale.rtus_total - scale.rtus_disabled;
  const rtuOnlineNum = activeCabinets > 0 ? (scale.rtus_online / activeCabinets) * 100 : 0;
  const rtuOnlineRate = activeCabinets > 0 ? rtuOnlineNum.toFixed(1) + "%" : "暂无";
  const cabinetActiveRatio = scale.rtus_total > 0 ? Math.min(100, Math.round((activeCabinets / scale.rtus_total) * 100)) : 100;
  const actionableEvents = kpis.actionable_events ?? kpis.root_cause_clusters + kpis.isolated_faults;
  const alarmRatio = kpis.raw_alarms > 0 ? Math.min(100, Math.round((actionableEvents / kpis.raw_alarms) * 100)) : 0;
  const fullMonthKwh = (scale.rated_kw ?? 0) > 0 ? (scale.rated_kw ?? 0) * 11.5 * 30 : 0;
  const savingBarPct = kpis.saving_potential_kwh_month && fullMonthKwh > 0
    ? Math.min(100, Math.max(14, Math.round((kpis.saving_potential_kwh_month / fullMonthKwh) * 260)))
    : kpis.saving_potential_kwh_month ? 60 : 0;
  const totalOrders = notes?.board?.orders.length ?? 0;
  const pendingOrders = notes?.board?.pending ?? 0;
  const inProgressOrders = notes?.board?.orders.filter(o => o.status === "in_progress").length ?? 0;
  const doneOrders = notes?.board ? Math.max(0, totalOrders - pendingOrders) : 0;
  const orderBarPct = totalOrders > 0 ? Math.max(12, Math.round((pendingOrders / totalOrders) * 100)) : (pendingOrders > 0 ? 45 : 8);
  const hTone = healthAccent(health?.score, health?.grade);

  return (
    <div className="space-y-3.5 px-3.5 pb-20 pt-3.5 sm:px-4 sm:pt-4" data-testid="smartlight-view-briefing">
      {/* Cockpit Hero Banner */}
      <div className="sl-card flex flex-wrap items-center justify-between gap-3 rounded-xl border-primary/20 bg-gradient-to-r from-primary/[0.06] via-card to-card p-3.5 sm:px-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-primary/25 bg-primary/10 text-primary shadow-sm">
            <Sparkles className="h-5 w-5" aria-hidden />
          </div>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-sm font-bold text-foreground sm:text-base">全城照明值班简报</h2>
              <span
                className={cn(
                  "inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs font-medium",
                  clock.is_daytime_cut
                    ? "border-orange-500/30 bg-orange-500/10 text-orange-800 dark:text-orange-300"
                    : "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
                )}
              >
                {clock.is_daytime_cut ? <Sun className="size-3" aria-hidden /> : <Moon className="size-3" aria-hidden />}
                <span>{clock.is_daytime_cut ? "白天关灯值守" : "夜间亮灯运行"}</span>
              </span>
              <span className="rounded-full border border-border/80 bg-card/80 px-2.5 py-0.5 font-mono text-xs font-medium text-muted-foreground">
                日落 {clock.sunset} / 日出 {clock.sunrise}
              </span>
            </div>
            <p className="mt-0.5 text-xs text-muted-foreground">
              实时告警筛查、夜间亮灯监测与设备隐患巡检一屏联动
            </p>
          </div>
        </div>

        <div className="flex flex-wrap gap-2">
          <BriefingCopyButton data={data} actionableEvents={actionableEvents} pendingNoise={governance?.pending_noise} />
          <Button
            type="button" size="sm" variant="outline" className="h-8 gap-1.5 border-primary/30 bg-primary/5 px-3 text-xs font-semibold text-primary hover:bg-primary/10"
            onClick={() => onSendPrompt(
              `请生成 ${clock.date} ${clock.is_daytime_cut ? "早班" : "夜间值班"}交接汇报。亮灯率（${kpis.report_date || "日期待核"}）${kpis.open_rate_pct == null ? "暂无" : kpis.open_rate_pct + "%"}，`
              + `在线率（${kpis.online_report_date || kpis.report_date || "日期待核"}）${kpis.online_rate_pct == null ? "暂无" : kpis.online_rate_pct + "%"}，`
              + `待办 ${actionableEvents} 项（配电箱 ${kpis.root_cause_clusters}，独立单灯 ${kpis.isolated_faults}）。`
              + "请核对工单、交接备忘和电表抄表日期，分别列出用电异常与未抄表情况。模拟操作不计入现场控灯，缺少数据时标明待核实。",
            )}
          >
            <MessageSquare className="h-3.5 w-3.5" aria-hidden />
            让小羲生成{shift}交接汇报
          </Button>
          <Button
            type="button" size="sm" className="h-8 gap-1.5 px-3 text-xs font-semibold shadow-sm"
            disabled={exporting} onClick={() => { void exportHandover(); }}
          >
            <Download className="h-3.5 w-3.5" aria-hidden />
            {exporting ? "正在生成交接单..." : `导出${shift}交接单`}
          </Button>
        </div>
      </div>

      {/* 8 Elevated KPI Cards with Semantic Top Accent Bars & Data-Driven Progress */}
      <div className="sl-kpi-grid">
        <button
          type="button"
          data-testid="briefing-kpi-rtu"
          onClick={onMatrix ?? (() => onNavigateTab("topology"))}
          className="sl-card group relative flex flex-col justify-between overflow-hidden rounded-xl p-3 text-left transition-all hover:-translate-y-0.5 hover:border-primary/50 hover:shadow-md"
        >
          <span className="absolute inset-x-0 top-0 h-1 bg-emerald-500" aria-hidden />
          <div>
            <div className="flex items-center justify-between gap-1 text-xs font-medium text-muted-foreground">
              <span>在用配电箱在线 / 全部清单</span>
              <span className="h-2 w-2 shrink-0 rounded-full bg-emerald-500" aria-hidden />
            </div>
            <div className="mt-1 font-mono text-xl font-bold tabular-nums text-foreground">
              {scale.rtus_online.toLocaleString()}{" "}
              <span className="text-xs font-normal text-muted-foreground">/ {activeCabinets.toLocaleString()} 台</span>
            </div>
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-muted">
              <div className="h-full rounded-full bg-emerald-500 transition-all" style={{ width: `${Math.min(100, rtuOnlineNum)}%` }} />
            </div>
          </div>
          <div className="mt-1.5 text-xs leading-relaxed text-emerald-700 dark:text-emerald-300">
            在线率 {rtuOnlineRate}，离线 {scale.rtus_offline} 台<br />共 {scale.rtus_total} 台，停用 {scale.rtus_disabled} 台
          </div>
        </button>

        <button
          type="button"
          data-testid="briefing-kpi-rate"
          onClick={() => onNavigateTab("audit", { chart_mode: "rate" })}
          className="sl-card group relative flex flex-col justify-between overflow-hidden rounded-xl p-3 text-left transition-all hover:-translate-y-0.5 hover:border-primary/50 hover:shadow-md"
        >
          <span className="absolute inset-x-0 top-0 h-1 bg-primary" aria-hidden />
          <div>
            <div className="flex items-center justify-between gap-1 text-xs font-medium text-muted-foreground">
              <span>单灯亮灯率 {kpis.report_date?.slice(5)}</span>
              <span className="h-2 w-2 shrink-0 rounded-full bg-primary" aria-hidden />
            </div>
            <div className="mt-1 font-mono text-xl font-bold tabular-nums text-foreground">
              {kpis.open_rate_pct === null ? "暂无数据" : kpis.open_rate_pct.toFixed(2) + "%"}
            </div>
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-muted">
              <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${Math.min(100, kpis.open_rate_pct ?? 0)}%` }} />
            </div>
          </div>
          <div className="mt-1.5 text-xs leading-relaxed text-muted-foreground">
            在线率 {kpis.online_report_date && kpis.online_report_date !== kpis.report_date && kpis.online_report_date + " "}{kpis.online_rate_pct === null ? "暂无数据" : kpis.online_rate_pct.toFixed(2) + "%"}<br />共 {scale.lamps.toLocaleString()} 盏灯
          </div>
        </button>

        <button
          type="button"
          data-testid="briefing-kpi-alarms"
          onClick={() => onNavigateTab("alarms")}
          className="sl-card group relative flex flex-col justify-between overflow-hidden rounded-xl p-3 text-left transition-all hover:-translate-y-0.5 hover:border-primary/50 hover:shadow-md"
        >
          <span className="absolute inset-x-0 top-0 h-1 bg-destructive" aria-hidden />
          <div>
            <div className="flex items-center justify-between gap-1 text-xs font-medium text-muted-foreground">
              <span>全城告警</span>
              <span className="h-2 w-2 shrink-0 rounded-full bg-destructive" aria-hidden />
            </div>
            <div className="mt-1 font-mono text-xl font-bold tabular-nums">
              <span className="block text-destructive">待处置 {actionableEvents} 项</span>
            </div>
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-muted">
              <div className="h-full rounded-full bg-destructive transition-all" style={{ width: `${Math.max(12, alarmRatio)}%` }} />
            </div>
          </div>
          <div className="mt-1.5 text-xs leading-relaxed text-muted-foreground">
            合并重复告警后 {kpis.raw_alarms.toLocaleString()} 条<br />配电箱 {kpis.root_cause_clusters} 项 + 独立单灯 {kpis.isolated_faults} 项
          </div>
        </button>

        <button
          type="button"
          data-testid="briefing-kpi-plans"
          onClick={() => onNavigateTab("control", { category: allExpired ? "expired_plans" : "plans_overview" })}
          className="sl-card group relative flex flex-col justify-between overflow-hidden rounded-xl p-3 text-left transition-all hover:-translate-y-0.5 hover:border-primary/50 hover:shadow-md"
        >
          <span className={cn("absolute inset-x-0 top-0 h-1", planColor)} aria-hidden />
          <div>
            <div className="flex items-center justify-between gap-1 text-xs font-medium text-muted-foreground">
              <span>节能方案 / {allExpired ? "查看续期清单" : "查看有效期"}</span>
              <span className={cn("h-2 w-2 shrink-0 rounded-full", planColor)} aria-hidden />
            </div>
            <div className="mt-1 font-mono text-xl font-bold tabular-nums text-foreground">
              {scale.active_plans == null ? "暂无数据" : scale.active_plans + " 套"}
            </div>
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-muted"
              role="meter" aria-label="有效方案占比" aria-valuemin={0} aria-valuemax={100} aria-valuenow={activePct}>
              <div className={cn("h-full rounded-full transition-all", planColor)} style={{ width: (allExpired ? 8 : activePct) + "%" }} />
            </div>
          </div>
          <div className="mt-1.5 text-xs leading-relaxed text-muted-foreground">
            {expired > 0 && <strong className="block text-destructive">已过期 {expired} 套，{allExpired ? "待续期" : "请及时续期"}</strong>}
            {expiring === undefined ? "即将到期的方案数量待核实" : expiring > 0 ? (
              <strong className="text-orange-800 dark:text-orange-300">7 天内到期 {expiring} 套</strong>
            ) : allExpired ? "无即将到期的方案" : "7 天内无到期方案"}
            {(scale.expiring_today ?? 0) > 0 && (
              <span className="font-semibold text-destructive">（含今日到期 {scale.expiring_today} 套）</span>
            )}
            {!!(scale.renewed || scale.configured) && <span className="block">
              {(scale.native_expiring ?? 0) === 0 && (expired > 0 || (scale.renewed ?? 0) > 0)
                ? `原台账已到期 ${expired + (scale.renewed ?? 0)} 套，工作台续期 ${scale.renewed} 套、新配 ${scale.configured} 条路`
                : `原台账即将到期 ${scale.native_expiring ?? 0} 套，工作台续期 ${scale.renewed} 套、新配 ${scale.configured} 条路`}
            </span>}
          </div>
        </button>

        <button
          type="button"
          data-testid="briefing-kpi-saving"
          onClick={() => onNavigateTab("control")}
          className="sl-card group relative flex flex-col justify-between overflow-hidden rounded-xl p-3 text-left transition-all hover:-translate-y-0.5 hover:border-primary/50 hover:shadow-md"
        >
          <span className="absolute inset-x-0 top-0 h-1 bg-emerald-500" aria-hidden />
          <div>
            <div className="flex items-center justify-between gap-1 text-xs font-medium text-muted-foreground">
              <span>全城辅道节电潜力</span>
              <span className="h-2 w-2 shrink-0 rounded-full bg-emerald-500" aria-hidden />
            </div>
            <div className="mt-1 font-mono text-xl font-bold tabular-nums text-primary">
              {kpis.saving_potential_kwh_month === null ? "暂无数据" : (
                <>~{kpis.saving_potential_kwh_month.toLocaleString()} <span className="text-xs font-normal">kWh/月</span></>
              )}
            </div>
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-muted">
              <div className="h-full rounded-full bg-emerald-500 transition-all" style={{ width: `${savingBarPct}%` }} />
            </div>
          </div>
          <div className="mt-1.5 text-xs leading-relaxed text-muted-foreground">
            含未配方案道路，辅道 22:30 至日出调至 50%，对比满亮 30 晚
          </div>
        </button>

        <button
          type="button"
          data-testid="briefing-kpi-scale"
          onClick={() => onNavigateTab("topology", { category: "city_map" })}
          className="sl-card group relative flex flex-col justify-between overflow-hidden rounded-xl p-3 text-left transition-all hover:-translate-y-0.5 hover:border-primary/50 hover:shadow-md"
        >
          <span className="absolute inset-x-0 top-0 h-1 bg-primary" aria-hidden />
          <div>
            <div className="flex items-center justify-between gap-1 text-xs font-medium text-muted-foreground">
              <span>全城总览地图</span>
              <span className="h-2 w-2 shrink-0 rounded-full bg-primary" aria-hidden />
            </div>
            <div className="mt-1 font-mono text-xl font-bold tabular-nums text-foreground">
              {scale.cabinets ?? "暂无"} 座配电箱
            </div>
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-muted">
              <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${cabinetActiveRatio}%` }} />
            </div>
          </div>
          <div className="mt-1.5 text-xs leading-relaxed text-muted-foreground">
            {scale.roads ?? "暂无"} 路 / {scale.poles.toLocaleString()} 杆<br />额定 {scale.rated_kw?.toLocaleString() ?? "暂无"} kW
          </div>
        </button>

        <button
          type="button" data-testid="briefing-kpi-orders"
          onClick={onOrders ?? (() => onNavigateTab("alarms", { category: "work_orders" }))}
          className="sl-card group relative flex flex-col justify-between overflow-hidden rounded-xl p-3 text-left transition-all hover:-translate-y-0.5 hover:border-primary/50 hover:shadow-md"
        >
          <span className="absolute inset-x-0 top-0 h-1 bg-orange-500" aria-hidden />
          <div>
            <div className="flex items-center justify-between gap-1 text-xs font-medium text-muted-foreground">
              <span>待办抢修 / 工单看板</span>
              <span className="h-2 w-2 shrink-0 rounded-full bg-orange-500" aria-hidden />
            </div>
            <div className="mt-1 font-mono text-xl font-bold tabular-nums text-foreground">{notes?.board ? notes.board.pending + " 单" : "待核实"}</div>
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-muted">
              <div className="h-full rounded-full bg-orange-500 transition-all" style={{ width: `${orderBarPct}%` }} />
            </div>
          </div>
          <div className="mt-1.5 text-xs leading-relaxed text-muted-foreground">
            {notes?.board
              ? <>待派单与抢修中（抢修中 {inProgressOrders} 单）<br />已办结 {doneOrders} 单 / 共 {totalOrders} 单</>
              : "待派单与抢修中"}
          </div>
        </button>

        <button
          type="button" data-testid="briefing-kpi-health"
          onClick={() => onNavigateTab("audit", { category: "health_summary" })}
          className="sl-card group relative flex flex-col justify-between overflow-hidden rounded-xl p-3 text-left transition-all hover:-translate-y-0.5 hover:border-primary/50 hover:shadow-md"
        >
          <span className={cn("absolute inset-x-0 top-0 h-1", hTone.bar)} aria-hidden />
          <div>
            <div className="flex items-center justify-between gap-1 text-xs font-medium text-muted-foreground">
              <span>全城综合健康分</span>
              <span className={cn("h-2 w-2 shrink-0 rounded-full", hTone.dot)} aria-hidden />
            </div>
            <div className={cn("mt-1 font-mono text-xl font-bold tabular-nums", hTone.text)}>
              {health?.score === undefined ? "待评" : `${health.score} 分`}
              <span className="ml-1.5 rounded-full bg-muted px-2 py-0.5 font-sans text-[11px] font-semibold text-foreground">{health?.grade}</span>
            </div>
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-muted">
              <div
                className={cn("h-full rounded-full transition-all", hTone.bar)}
                style={{ width: `${Math.min(100, Math.max(8, health?.score ?? 50))}%` }}
              />
            </div>
          </div>
          <div className="mt-1.5 text-xs leading-relaxed text-muted-foreground">
            {health && (health.checked < health.total ? `已查 ${health.checked}/${health.total} 项 / ` : `${health.total} 项 / `)}
            查看分项检查
          </div>
        </button>
      </div>

      {governance && (
        <button
          type="button"
          onClick={onGovernance}
          data-testid="governance-summary"
          className="sl-card group flex w-full flex-wrap items-center gap-2 rounded-xl border-l-4 border-l-primary border-primary/25 bg-primary/[0.04] px-3.5 py-2.5 text-left text-xs transition-all hover:border-primary/50 hover:bg-primary/[0.08]"
        >
          <span className="inline-flex items-center gap-1.5 font-bold text-primary">
            <Settings2 className="size-3.5" aria-hidden />
            <span>一键修正配置 →</span>
          </span>
          <span className="rounded-md border border-primary/20 bg-card px-2 py-0.5 font-medium text-foreground shadow-sm">
            可清理无效告警 <strong className="font-mono text-primary">{governance.pending_noise ?? "待核"}</strong> 条
          </span>
          {governance.domains.filter(d => d.domain !== "alarms").map(d => (
            <span key={d.domain} className="rounded-md border border-border/70 bg-card/85 px-2 py-0.5 text-muted-foreground">
              {({ alarms: "告警", coords: "坐标", circuits: "回路配置", bindings: "灯具关联", plans: "方案", power: "灯臂瓦数" })[d.domain]}
              可配 <strong className="font-mono text-foreground">{d.automatic}</strong>
            </span>
          ))}
          <ArrowRight className="ml-auto hidden size-3.5 text-primary transition-transform group-hover:translate-x-0.5 sm:block" aria-hidden />
        </button>
      )}

      {/* Scheme 1 Bento 2-Column Split: Left AI Insights & Quick Prompts + Right Shift Handover Memo */}
      <div className="sl-bento-briefing">
        <div className="sl-card space-y-4 rounded-xl p-3.5 sm:p-4">
          <section aria-label="小羲 AI 快捷提问" className="space-y-2">
            <div className="flex items-center justify-between gap-2">
              <h3 className="flex items-center gap-1.5 text-xs font-bold text-foreground">
                <Sparkles aria-hidden className="size-3.5 text-primary" />
                <span>小羲 AI 快捷提问</span>
              </h3>
              <span className="text-[11px] text-muted-foreground">点击同步切换视图并提问</span>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {questions.map(([question, tab, focus]) => (
                <button key={question} type="button"
                  className="inline-flex items-center gap-1.5 rounded-full border border-primary/25 bg-primary/[0.04] px-3 py-1.5 text-left text-xs font-medium text-foreground transition-all hover:border-primary/50 hover:bg-primary/10 hover:text-primary"
                  onClick={() => { onNavigateTab(tab, focus); onSendPrompt(question); }}>
                  <span>{question}</span>
                  <ArrowRight className="size-3 shrink-0 text-primary/70" aria-hidden />
                </button>
              ))}
            </div>
          </section>

          <div className="space-y-2.5 border-t border-border/70 pt-3">
            <div className="flex items-center justify-between text-xs font-bold">
              <span className="flex items-center gap-1.5 text-foreground">
                <Sparkles className="h-3.5 w-3.5 text-primary" aria-hidden />
                <span>小羲 AI 重点提醒</span>
              </span>
              <span className="rounded-full bg-muted px-2 py-0.5 text-[11px] font-normal text-muted-foreground">
                按紧急度排序
              </span>
            </div>

            {insights.length === 0 ? (
              <div className="rounded-xl border border-dashed border-border/70 bg-muted/20 p-4 text-center text-xs text-muted-foreground">
                本次暂无重点提示。
              </div>
            ) : (
              <div className="sl-insights grid gap-2.5">
                {insights.map((insight) => {
                  const resolvedFocus = resolveInsightFocus(insight);
                  const expiredNotice = resolvedFocus.category === "expired_plans";
                  const topAccent = insight.level === "critical"
                    ? "border-t-2 border-t-destructive bg-destructive/[0.02]"
                    : insight.level === "saving"
                      ? "border-t-2 border-t-emerald-500 bg-emerald-500/[0.02]"
                      : "border-t-2 border-t-orange-500 bg-orange-500/[0.02]";
                  return (
                    <div
                      key={insight.id}
                      data-testid={`briefing-insight-${insight.level}`}
                      className={cn(
                        "flex flex-col justify-between gap-3 rounded-xl border border-border/80 p-3.5 transition-all hover:border-primary/40 hover:bg-muted/45 hover:shadow-sm",
                        topAccent, expiredNotice && "relative col-span-full",
                      )}
                    >
                      <div className="min-w-0 space-y-1.5">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className={cn("rounded-md px-2 py-0.5 text-[11px] font-semibold", INSIGHT_BADGE_CLASS[insight.level])}>
                            {expiredNotice && <CalendarClock className="mr-1 inline h-3.5 w-3.5" aria-hidden />}
                            {insight.badge}
                          </span>
                          <span className="text-xs font-bold text-foreground">{insight.title}</span>
                        </div>
                        <p className="text-xs leading-relaxed text-muted-foreground">{insight.detail}</p>
                      </div>

                      <div className="flex shrink-0 flex-wrap items-center justify-between gap-1.5 border-t border-border/50 pt-2">
                        <Button
                          type="button"
                          size="sm"
                          variant={insight.level === "critical" ? "default" : "outline"}
                          onClick={() => onNavigateTab(insight.target_tab, resolvedFocus)}
                          className={cn("h-7 gap-1 px-2.5 text-xs font-semibold",
                            expiredNotice && "after:absolute after:inset-0 after:cursor-pointer")}
                        >
                          {expiredNotice ? "查看已过期方案" : INSIGHT_ACTION_LABEL[insight.target_tab]}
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
                            className={cn("h-7 gap-1 px-2 text-xs font-medium text-primary hover:bg-primary/10 hover:text-primary",
                              expiredNotice && "relative")}
                          >
                            <MessageSquare className="h-3 w-3" aria-hidden />
                            让小羲分析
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

        {notes && <ShiftNotesCard {...notes} />}
      </div>
    </div>
  );
}
