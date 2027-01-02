import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Check,
  Clock,
  Download,
  Layers,
  MessageSquare,
  Moon,
  RotateCcw,
  Search,
  Sparkles,
  Sun,
  Zap,
} from "@/icons";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { triggerCsvDownload } from "./xlsx-download";
import { normalizePlansOverview, type CityPlans, type PlanRequest } from "./types";

const fmt = (v: number) => v.toLocaleString("zh-CN", { maximumFractionDigits: 1 });
const ratio = (part: number, total: number) => total ? fmt(100 * part / total) + "%" : "暂无";
const pctNum = (part: number, total: number) => total > 0 ? Math.min(100, Math.round((part / total) * 100)) : 0;
const pill = "rounded-lg px-3 py-1.5 text-xs font-medium transition-all";
const card = "sl-card min-w-0 space-y-2.5 rounded-xl p-3.5";
const warning = "rounded-md border border-orange-500/25 bg-orange-500/10 px-2 py-1 text-orange-800 dark:text-orange-300";

type Plan = CityPlans["plans"][number];
type PlanView = "timeline" | "gaps" | "expired";
type Save = (request: PlanRequest, confirmation?: string) => Promise<boolean>;
const input = "h-8 min-w-0 rounded-lg border border-border/80 bg-background px-2.5 text-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring";

function StepEditor({ plan, road, save }: { plan?: Plan; road?: string; save: Save }) {
  const [open, setOpen] = useState(false);
  const [sync, setSync] = useState(plan?.sync ?? true);
  const local = road || plan?.localRoad;
  const original = plan?.steps.filter(s => !local || !s.relative);
  const defaults = () => original?.map(s => ({ time: s.time, brightness: s.brightness })) ??
    [{ time: "22:00", brightness: 70 }, { time: "00:00", brightness: 50 }];
  const [steps, setSteps] = useState(defaults);
  const [half, setHalf] = useState(false);
  if (!open) return (
    <Button size="sm" variant="outline" className="h-8 text-xs" onClick={() => setOpen(true)}>
      {plan ? "编辑多时段" : "自定义时段配置"}
    </Button>
  );
  const update = (i: number, fields: Partial<typeof steps[number]>) => {
    setHalf(false);
    setSteps(steps.map((s, index) => index === i ? { ...s, ...fields } : s));
  };
  return (
    <form
      className="w-full space-y-2.5 rounded-xl border border-primary/25 bg-muted/35 p-3"
      onSubmit={async e => {
        e.preventDefault();
        const request: PlanRequest = local ? {
          action: plan ? "update_plan_steps" : "configure_road_plan", road: local, sync_dimming_rating: sync,
          ...(half ? { template_key: "half_night" } : { template_key: "custom", steps }),
        } : { action: "update_plan_steps", plan_id: plan?.plan_id, steps };
        if (await save(request)) setOpen(false);
      }}
    >
      {local ? (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-[11px] text-muted-foreground">日落全亮，日出关灯。中间档位按夜间顺序填写。</p>
          <Button
            size="sm"
            type="button"
            variant="outline"
            className="h-7 text-xs"
            onClick={() => { setHalf(true); setSteps([{ time: "23:00", brightness: 50 }]); }}
          >
            套用下半夜半功率
          </Button>
        </div>
      ) : (
        <p className="text-[11px] text-muted-foreground">仅调整时刻和亮度，沿用各动作的道路、灯臂和隔杆范围。0% 表示关灯。</p>
      )}

      <div className="space-y-1.5">
        {steps.map((s, i) => (
          <div key={i} className="flex flex-wrap items-center gap-2 rounded-lg border border-border/60 bg-card px-2.5 py-1.5">
            <span className="rounded bg-primary/10 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-primary">
              档位 {i + 1}
            </span>
            {!local && (
              <span className="w-full text-[11px] text-muted-foreground">
                {original?.[i]?.effects.join("、")} / {original?.[i]?.action}{" "}
                {original?.[i]?.sides.join("、")} {original?.[i]?.relative}
              </span>
            )}
            <input
              type="time"
              required
              className={cn(input, "font-mono")}
              aria-label={"动作时间" + (i + 1)}
              value={s.time}
              onChange={e => update(i, { time: e.target.value })}
            />
            <div className="inline-flex items-center gap-1">
              <input
                type="number"
                required
                min={0}
                max={100}
                className={cn(input, "w-16 font-mono")}
                aria-label={"动作亮度" + (i + 1)}
                value={Number.isFinite(s.brightness) ? s.brightness : ""}
                onChange={e => update(i, { brightness: e.target.valueAsNumber })}
              />
              <span className="text-muted-foreground">%</span>
            </div>
            {local && steps.length > 1 && (
              <button
                type="button"
                className="ml-auto rounded px-2 py-1 text-[11px] font-medium text-destructive hover:bg-destructive/10"
                onClick={() => { setHalf(false); setSteps(steps.filter((_, index) => index !== i)); }}
              >
                移除
              </button>
            )}
          </div>
        ))}
      </div>

      {local && (
        <div className="space-y-2">
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-7 text-xs"
            onClick={() => { setHalf(false); setSteps([...steps, { time: "", brightness: 50 }]); }}
          >
            增加档位
          </Button>
          <label className="flex cursor-pointer items-center gap-2 text-xs">
            <input type="checkbox" className="accent-primary" checked={sync} onChange={e => setSync(e.target.checked)} />
            <span>同步更新各时段正常电流标准（避免调暗后误报欠电流）</span>
          </label>
        </div>
      )}

      <div className="flex gap-2 border-t border-border/60 pt-2">
        <Button size="sm" type="submit" className="h-8 text-xs font-semibold">保存到工作台</Button>
        <Button
          size="sm"
          type="button"
          variant="outline"
          className="h-8 text-xs"
          onClick={() => { setHalf(false); setSteps(defaults()); setSync(plan?.sync ?? true); setOpen(false); }}
        >
          取消
        </Button>
      </div>
    </form>
  );
}

type Launch = (seed: { plan_id?: string; roads?: string[]; verify?: boolean; intent?: string }) => void;

function Timeline({ plan, sunset, sunrise, save, launch }: { launch?: Launch; plan: Plan; sunset: string; sunrise: string; save: Save }) {
  const missing = plan.lamps - plan.same - plan.different - plan.uncertain;
  const moments = new Map<string, Set<string>>();
  for (const step of plan.steps) {
    const actions = moments.get(step.time) ?? new Set<string>();
    actions.add(step.effects.join("、") + " " + step.action);
    moments.set(step.time, actions);
  }
  return (
    <article className={card}>
      {/* Plan Header */}
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="text-sm font-bold text-foreground">{plan.name}</h4>
            {plan.localRoad && (
              <strong className="rounded-full border border-primary/25 bg-primary/10 px-2 py-0.5 text-[11px] font-semibold text-primary">
                工作台新配方案{plan.sync && " / 已勾选同步更新各时段正常电流标准"}
              </strong>
            )}
          </div>
          <p className="text-xs text-muted-foreground">{plan.roads.join("、") || "未匹配道路"}</p>
        </div>

        <span
          className={cn(
            "shrink-0 rounded-full px-2.5 py-0.5 text-[11px] font-medium",
            plan.expiring
              ? "border border-orange-500/30 bg-orange-500/10 text-orange-800 dark:text-orange-300"
              : plan.renewed
                ? "border border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                : "border border-border/70 bg-muted/50 text-muted-foreground",
          )}
        >
          {plan.end_date ? plan.end_date + " 到期" : "长期有效"}
          {plan.renewed && "（工作台已续期）"}
          {plan.expiring && (plan.days_left === 0 ? "（今天）" : plan.days_left == null ? "（即将到期）" : "（即将到期，余 " + plan.days_left + " 天）")}
        </span>
      </div>

      {/* Metrics & Savings Strip */}
      <div className="flex flex-wrap items-center gap-1.5 rounded-lg border border-border/60 bg-muted/25 px-2.5 py-2 text-[11px]">
        <span className="rounded bg-card px-2 py-0.5 font-medium text-foreground shadow-sm">
          {plan.poles} 杆 / {plan.lamps} 盏
        </span>
        {plan.effects.length > 0 && (
          <span className="rounded bg-card px-2 py-0.5 text-muted-foreground shadow-sm">
            {plan.effects.join("、")}
          </span>
        )}
        <strong className="ml-auto font-semibold text-emerald-700 dark:text-emerald-300">
          {plan.monthly_kwh == null || plan.monthly_cny == null
            ? "暂无法估算"
            : `月省 ${fmt(plan.monthly_kwh)} kWh / ${fmt(plan.monthly_cny)} 元`}
        </strong>
      </div>

      {/* Telemetry Verification Badges */}
      {plan.lamps > 0 && (
        <div className="flex flex-wrap gap-1.5 text-[11px]">
          <span className="rounded-md bg-emerald-500/10 px-2 py-0.5 font-medium text-emerald-700 dark:text-emerald-300">
            亮度一致 {plan.same} 盏
          </span>
          <span
            className={cn(
              "rounded-md px-2 py-0.5",
              plan.different
                ? "bg-orange-500/15 font-semibold text-orange-800 dark:text-orange-300"
                : "bg-muted/60 text-muted-foreground",
            )}
          >
            亮度不一致 {plan.different} 盏
          </span>
          {plan.uncertain > 0 && (
            <span className="rounded-md bg-muted/60 px-2 py-0.5 text-muted-foreground">
              隔杆或重叠待核 {plan.uncertain} 盏
            </span>
          )}
          {missing > 0 && (
            <span className="rounded-md bg-muted/60 px-2 py-0.5 text-muted-foreground">
              暂无可比巡测 {missing} 盏
            </span>
          )}
        </div>
      )}

      {/* Warnings & Conflict Resolution */}
      {plan.conflicts && <p className={warning}>同一盏灯在同一时间有两条冲突指令，暂不估算</p>}
      {plan.preview && (
        <section className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-orange-500/30 bg-orange-500/10 p-2.5">
          <p className="font-medium text-orange-900 dark:text-orange-200">{plan.preview}</p>
          <Button size="sm" className="h-7 text-xs" onClick={() => void save({ action: "resolve_conflict", plan_id: plan.plan_id })}>
            一键解决时间冲突
          </Button>
        </section>
      )}
      {plan.resolution && (
        <p className="rounded-md bg-emerald-500/10 px-2.5 py-1 font-medium text-emerald-800 dark:text-emerald-300">
          工作台已合并 / {plan.resolution}
        </p>
      )}
      {plan.localRoad && !plan.lamps && <p className={warning}>近 48 小时没有单灯控制器在线回复，暂停估算。</p>}
      {plan.unmatched_effects.length > 0 ? (
        <p className={warning}>未匹配灯臂 / {plan.unmatched_effects.join("、")}</p>
      ) : plan.unmatched_roads.length > 0 && (
        <p className={warning}>已选道路但未匹配灯具 / {plan.unmatched_roads.join("、")}</p>
      )}
      {plan.overlap_roads.length > 0 && (
        <p className={warning}>同一路段有多套方案，请核对控制范围 / {plan.overlap_roads.join("、")}</p>
      )}

      {/* 24h Night Load Profile Bar */}
      <div className="space-y-1.5 rounded-lg border border-border/60 bg-muted/20 p-2.5">
        <div className="flex justify-between text-[11px] font-medium text-muted-foreground">
          <span className="inline-flex items-center gap-1"><Moon className="size-3 text-primary" aria-hidden />日落 {sunset}</span>
          <span className="inline-flex items-center gap-1"><Sun className="size-3 text-orange-500" aria-hidden />日出 {sunrise}</span>
        </div>
        <div
          role="img"
          aria-label={plan.name + " 夜间相对负荷"}
          className="flex h-5 overflow-hidden rounded-md bg-muted ring-1 ring-inset ring-black/5 dark:ring-white/10"
        >
          {plan.segments.map(({ minutes, brightness }, i) => (
            <span
              key={i}
              style={{ flex: minutes }}
              title={`${minutes} 分钟 / ${brightness == null ? "功率未知" : brightness + "%"}`}
              className={cn(
                "min-w-0 border-r border-background/70 transition-opacity last:border-0 hover:opacity-90",
                brightness == null
                  ? "bg-muted"
                  : brightness === 0
                    ? "bg-slate-800"
                    : brightness <= 40
                      ? "bg-indigo-500"
                      : brightness <= 65
                        ? "bg-sky-500"
                        : brightness <= 85
                          ? "bg-teal-500"
                          : "bg-yellow-400",
              )}
            />
          ))}
        </div>
        <ol className="flex flex-wrap gap-1.5 pt-0.5">
          {Array.from(moments, ([clock, actions]) => (
            <li key={clock} className="min-w-0 rounded-md border border-border/60 bg-card px-2 py-0.5 text-[11px] shadow-sm">
              <strong className="font-mono text-primary">{clock}</strong>{" "}
              {Array.from(actions).join(" / ")}
            </li>
          ))}
        </ol>
      </div>

      {/* Action Toolbar & Step Details */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-2.5">
        <details className="w-full sm:w-auto">
          <summary className="cursor-pointer py-1 text-xs font-medium text-primary hover:underline">
            分时动作与适用范围（{plan.steps.length}）
          </summary>
          <div className="mt-2 space-y-1.5 rounded-lg border border-border/60 bg-muted/20 p-2.5">
            {plan.steps.map((step, index) => (
              <div key={index} className="space-y-0.5 border-b border-border/50 pb-1.5 last:border-0 last:pb-0">
                <p>
                  <strong className="font-mono text-primary">{step.time} {step.relative}</strong> / {step.effects.join("、")} / {step.action}
                </p>
                <p className="text-[11px] text-muted-foreground">
                  {[step.roads.join("、") || "未匹配道路", step.sides.join("、"),
                    step.numbers.length ? "杆序 " + step.numbers.join("、") : "", step.lamps + " 盏"].filter(Boolean).join(" / ")}
                </p>
              </div>
            ))}
          </div>
        </details>

        <div className="ml-auto flex flex-wrap items-center gap-1.5">
          {launch && (
            <>
              <Button size="sm" variant="outline" className="h-8 text-xs" onClick={() => launch({ plan_id: plan.plan_id })}>
                {plan.unmatched_effects.length || plan.unmatched_roads.length ? "AI 修复匹配问题" : "去 AI 方案页编辑与预览"}
              </Button>
              <Button size="sm" variant="outline" className="h-8 text-xs" onClick={() => launch({ plan_id: plan.plan_id, verify: true })}>
                昨夜实际亮灯核对
              </Button>
            </>
          )}
          {plan.expiring && !plan.localRoad && (
            <Button size="sm" className="h-8 text-xs" onClick={() => void save({ action: "renew", plan_id: plan.plan_id })}>
              一键续期
            </Button>
          )}
          {plan.modified && (
            <Button
              size="sm"
              variant="outline"
              className="h-8 text-xs"
              onClick={() => void save({
                action: "restore", ...(plan.localRoad ? { road: plan.localRoad } : { plan_id: plan.plan_id }),
              }, "撤销《" + plan.name + "》的全部工作台修改？")}
            >
              撤销修改
            </Button>
          )}
          <StepEditor plan={plan} save={save} />
        </div>
      </div>
    </article>
  );
}

export function CityPlansTimelinePanel({ load, act, launch, revision, initialView, initialGaps = false, onImport, onSendPrompt }: {
  launch?: Launch;
  act?: (request: PlanRequest) => Promise<unknown>;
  revision?: number;
  initialGaps?: boolean;
  initialView?: PlanView;
  load: () => Promise<unknown>;
  onImport: (road: string) => void;
  onSendPrompt: (prompt: string) => void;
}) {
  const [data, setData] = useState<CityPlans | null>(null);
  const [keyword, setKeyword] = useState("");
  const listTabs = useRef<HTMLDivElement>(null);
  const [selection, setSelection] = useState<PlanView | null>(initialView ?? (initialGaps ? "gaps" : null));
  const [eligibleOnly, setEligibleOnly] = useState(false);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState(false);
  const [version, setVersion] = useState(0);
  const [notice, setNotice] = useState("");
  const save: Save = async (request, confirmation) => {
    if (!act || busy || (confirmation && !window.confirm(confirmation))) return false;
    setBusy(true);
    setNotice("正在核对方案和单灯控制器状态…");
    try {
      const next = normalizePlansOverview(await act(request));
      setData(next);
      setVersion(v => v + 1);
      setNotice("工作台配置已更新，现场指令未改变。");
      if (request.action === "configure_road_plan" || request.action === "renew") {
        setSelection("timeline");
        setKeyword(request.road ?? "");
      } else if (request.action === "restore" && !next.plans.length && next.expired_plans.length) {
        setSelection("expired");
        setKeyword("");
      }
      return true;
    } catch {
      setNotice("未能更新。请核对单灯控制器回复情况、方案范围和夜间时刻，刷新后重试。");
      return false;
    } finally {
      setBusy(false);
    }
  };
  const begin = useToastAttempt("city-plans");
  useEffect(() => {
    let current = true;
    void load().then((raw) => {
      if (current) { setData(normalizePlansOverview(raw)); setFailed(false); }
    }).catch(() => {
      if (!current) return;
      setFailed(true);
      begin().show?.({ tone: "error", message: "节能方案加载失败，请稍后重试" });
    });
    return () => { current = false; };
  }, [load, begin, retry, revision]);

  if (failed) return (
    <div className="sl-card flex items-center justify-between gap-3 rounded-xl p-4 text-xs">
      <span className="text-muted-foreground">全城节能方案列表加载未成功</span>
      <Button size="sm" variant="outline" onClick={() => { setFailed(false); setRetry((v) => v + 1); }}>
        重新加载节能方案
      </Button>
    </div>
  );
  if (!data) return (
    <div role="status" className="sl-card rounded-xl p-4 text-xs text-muted-foreground">
      正在核对全城节能方案...
    </div>
  );

  const q = keyword.trim().toLowerCase();
  const expiredPlans = data.expired_plans;
  const renewTarget = data.checks.renew_target;
  const allExpired = !data.plans.length && expiredPlans.length > 0;
  const guideRenewal = allExpired && !initialView && !initialGaps;
  const view = selection === "expired" && !expiredPlans.length
    ? "timeline" : selection ?? (allExpired ? "expired" : "timeline");
  const gaps = view === "gaps";
  const plans = data.plans.filter((p) => view !== "timeline" || [p.name, ...p.roads, ...p.unmatched_roads, ...p.effects].some((v) => v.toLowerCase().includes(q)));
  const matchingRoads = data.gaps.filter((g) => !gaps || g.road.toLowerCase().includes(q));
  const eligibleRoads = matchingRoads.filter(g => g.eligible);
  const roads = gaps && eligibleOnly ? eligibleRoads : matchingRoads;
  const expiredRows = expiredPlans.filter(p => [p.name, ...p.roads].some(v => v.toLowerCase().includes(q)));
  const currentRows = view === "expired" ? expiredRows : gaps ? roads : plans;

  function exportList() {
    if (view === "expired") {
      triggerCsvDownload("已过期节能方案清单.csv", [
        ["方案名称", "覆盖道路", "到期日期", "已过期天数"],
        ...expiredRows.map(p => [p.name, p.roads.join("、"), p.end_date, p.days_expired]),
      ]);
    } else if (gaps) {
      triggerCsvDownload("未配方案路段清单.csv", [
        ["道路名称", "灯杆数", "总灯数", "主道灯", "辅道灯", "额定功率(kW)", "近48小时在线回复率", "支持单灯调光", "月可省电量(kWh)", "月可省电费(元)"],
        ...roads.map(g => [g.road, g.poles, g.lamps, g.main_lamps, g.aux_lamps, g.kw,
          ratio(g.online, g.controllers), g.eligible ? "是" : "否", g.monthly_kwh, g.monthly_cny]),
      ]);
    } else {
      triggerCsvDownload("现行控灯方案清单.csv", [
        ["方案名称", "覆盖道路", "灯杆数", "灯具数", "灯具用途", "到期日期", "月省电量(kWh)", "月省电费(元)", "亮度一致(盏)", "亮度不一致(盏)"],
        ...plans.map(p => [p.name, p.roads.join("、"), p.poles, p.lamps, p.effects.join("、"), p.end_date || "长期有效",
          p.monthly_kwh, p.monthly_cny, p.same, p.different]),
      ]);
    }
  }

  const tabs: [PlanView, string, number][] = [
    ["timeline", "现行控灯方案", plans.length],
    ["gaps", "未配方案路段", matchingRoads.length],
  ];
  if (expiredPlans.length) tabs.push(["expired", "已过期可续期", expiredPlans.length]);

  const hasAlert = Boolean(data.checks.expiring || data.expired || allExpired);
  const roadPct = pctNum(data.covered_roads, data.total_roads);
  const lampPct = pctNum(data.covered_lamps, data.total_lamps);

  const tiles: { label: string; value: string; detail: string; pct?: number; accent?: string }[] = [
    {
      label: "有效方案",
      value: data.plans.length + " 套",
      detail: `停用 ${data.disabled} / 过期 ${data.expired}`,
      accent: !data.plans.length && data.expired > 0 ? "text-orange-700 dark:text-orange-300" : "text-foreground",
    },
    {
      label: "道路覆盖",
      value: ratio(data.covered_roads, data.total_roads),
      detail: `${data.covered_roads} / ${data.total_roads} 条`,
      pct: roadPct,
      accent: "text-primary",
    },
    {
      label: "灯具覆盖",
      value: ratio(data.covered_lamps, data.total_lamps),
      detail: `${fmt(data.covered_lamps)} / ${fmt(data.total_lamps)} 盏`,
      pct: lampPct,
      accent: "text-primary",
    },
    {
      label: "未配方案道路",
      value: data.gaps.length + " 条",
      detail: "可配置 " + data.checks.eligible + " 条，月可省 " + fmt(data.potential_kwh) + " kWh",
      accent: "text-emerald-700 dark:text-emerald-300",
    },
  ];

  return (
    <section aria-label="全城控灯方案总览" className="space-y-3.5 text-xs leading-relaxed tabular-nums [overflow-wrap:anywhere]">
      <fieldset className="min-w-0 space-y-3.5" disabled={busy}>
        {/* 1. Status & Renewal Governance Banner */}
        <section
          className={cn(
            "sl-card space-y-2.5 rounded-xl border-l-4 p-3.5",
            hasAlert ? "border-l-orange-500 bg-orange-500/[0.06]" : "border-l-emerald-500",
          )}
        >
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div className="flex items-start gap-2.5">
              <div
                className={cn(
                  "mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-lg",
                  hasAlert ? "bg-orange-500/15 text-orange-700 dark:text-orange-300" : "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
                )}
              >
                {hasAlert ? <AlertTriangle className="size-4" aria-hidden /> : <Check className="size-4" aria-hidden />}
              </div>
              <div className="space-y-1">
                {data.checks.expiring > 0 && (
                  <strong className="block text-sm font-bold text-foreground">
                    全城 {data.checks.expiring} 套控灯节能方案即将到期
                  </strong>
                )}
                {guideRenewal ? (
                  <strong className="block text-sm font-bold text-orange-900 dark:text-orange-200">
                    全城原有 {expiredPlans.length} 套方案均已到期，当前无在运行方案
                  </strong>
                ) : data.expired > 0 && (
                  <strong className="block text-sm font-bold text-orange-900 dark:text-orange-200">
                    全城有 {data.expired} 套已启用方案已过期{data.checks.recent_expired > 0 && `（其中近 30 天内到期 ${data.checks.recent_expired} 套）`}
                  </strong>
                )}
                {!data.checks.expiring && !data.expired && !allExpired && (
                  <strong className="block text-sm font-bold text-foreground">未来 7 天无到期方案</strong>
                )}
                <p className="text-muted-foreground">
                  {data.checks.native_expiring === 0 && (data.expired > 0 || data.checks.renewed > 0)
                    ? `原台账已到期 ${data.expired + data.checks.renewed} 套，工作台已续期 ${data.checks.renewed} 套、新配 ${data.checks.configured} 条路。`
                    : `原台账即将到期 ${data.checks.native_expiring} 套，工作台已续期 ${data.checks.renewed} 套、新配 ${data.checks.configured} 条路。`}
                  <span className="ml-1.5">仅保存在工作台，不下发现场。现场系统仍需单独续期。</span>
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {guideRenewal && (
                <Button
                  size="sm"
                  variant="outline"
                  className="h-8 bg-card text-xs"
                  onClick={() => {
                    setSelection("expired");
                    setKeyword("");
                    listTabs.current?.scrollIntoView?.({ block: "start" });
                  }}
                >
                  查看已过期方案
                </Button>
              )}
              {expiredPlans.length > 0 && (
                <Button
                  size="sm"
                  disabled={!act}
                  className="h-auto min-h-8 max-w-full whitespace-normal py-1.5 text-xs font-semibold shadow-sm dark:bg-blue-700 dark:text-white"
                  onClick={() => void save({ action: "renew", scope: "all_expired" },
                    `确认将全部 ${expiredPlans.length} 套已过期方案续期至 ${renewTarget}？仅在工作台生效。`)}
                >
                  {guideRenewal ? "批量续期全部已过期方案" : "一键续期已过期方案至 " + renewTarget}
                </Button>
              )}
              {data.checks.expiring > 0 && (
                <Button
                  size="sm"
                  className="h-8 text-xs font-semibold"
                  onClick={() => void save({ action: "renew", scope: "all_expiring" },
                    `确认把即将到期的方案批量续期至 ${renewTarget}？仅在工作台生效。`)}
                >
                  一键批量续期至 {renewTarget}
                </Button>
              )}
              {data.checks.renewed > 0 && (
                <Button
                  size="sm"
                  variant="outline"
                  className="h-8 bg-card text-xs"
                  onClick={() => void save({ action: "restore", scope: "renewals" }, "撤销全部续期，保留其他更改？")}
                >
                  撤销全部续期
                </Button>
              )}
              {data.checks.overrides > 0 && (
                <Button
                  size="sm"
                  variant="outline"
                  className="h-8 bg-card text-xs"
                  onClick={() => void save({ action: "restore", scope: "all" }, "撤销所有续期、冲突合并、多时段修改和新配方案？")}
                >
                  恢复全部原方案
                </Button>
              )}
            </div>
          </div>
          {notice && (
            <p className="rounded-lg bg-primary/10 px-2.5 py-1.5 font-medium text-primary" role="status">
              {notice}
            </p>
          )}
        </section>

        {/* 2. KPI Overview Cards */}
        <div className="grid gap-2.5 [grid-template-columns:repeat(auto-fit,minmax(min(100%,11rem),1fr))]">
          {tiles.map((t) => (
            <div key={t.label} className="sl-card flex flex-col justify-between gap-1.5 rounded-xl p-3">
              <div className="flex items-center justify-between gap-1">
                <p className="font-medium text-muted-foreground">{t.label}</p>
              </div>
              <p className={cn("font-mono text-xl font-bold tracking-tight", t.accent)}>{t.value}</p>
              {t.pct !== undefined && (
                <div className="h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden>
                  <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${t.pct}%` }} />
                </div>
              )}
              <p className="text-[11px] text-muted-foreground">{t.detail}</p>
            </div>
          ))}
        </div>

        {/* 3. Unified Segmented Tabs, Search & CSV Export Toolbar */}
        <div ref={listTabs} className="sl-card flex flex-wrap items-center gap-2 rounded-xl p-2.5">
          <div className="inline-flex flex-wrap gap-1 rounded-lg border border-border/60 bg-muted/60 p-1">
            {tabs.map(([key, label, count]) => (
              <button
                key={key}
                type="button"
                aria-pressed={view === key}
                onClick={() => { setSelection(key); setKeyword(""); }}
                className={cn(
                  pill,
                  view === key
                    ? "bg-primary font-semibold text-primary-foreground shadow-sm dark:bg-blue-700 dark:text-white"
                    : "text-muted-foreground hover:bg-background/70 hover:text-foreground",
                )}
              >
                {label} ({count})
              </button>
            ))}
          </div>

          <div className="relative min-w-0 flex-1 basis-48">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <input
              type="search"
              aria-label="筛选节能方案或道路"
              placeholder={gaps ? "查找未配方案路段..." : view === "expired" ? "查找过期方案或道路..." : "查找方案、道路或灯具用途..."}
              className="h-8 w-full rounded-lg border border-border/80 bg-background pl-8 pr-2.5 text-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
            />
          </div>

          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-8 gap-1.5 px-2.5 text-xs"
            data-testid="plans-export-csv"
            disabled={!currentRows.length}
            onClick={exportList}
          >
            <Download className="size-3.5" aria-hidden />
            <span>导出当前清单 CSV</span>
          </Button>
        </div>

        {/* 4. View Content */}
        {view === "expired" ? (
          <div className="sl-plan-grid grid gap-3">
            {expiredRows.map(p => (
              <article key={p.plan_id} className={cn(card, "flex flex-col justify-between")}>
                <div className="space-y-2">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <h4 className="text-sm font-bold text-foreground">{p.name}</h4>
                    <strong className={cn(warning, "shrink-0 text-[11px]")}>已过期 {p.days_expired} 天</strong>
                  </div>
                  <p className="rounded-lg bg-muted/40 px-2.5 py-1.5 text-xs text-muted-foreground">
                    覆盖道路：<span className="font-medium text-foreground">{p.roads.join("、") || "未匹配道路"}</span>
                  </p>
                </div>
                <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border/60 pt-2.5">
                  <span className="inline-flex items-center gap-1.5 text-muted-foreground">
                    <Clock className="size-3.5" aria-hidden />
                    <span>{p.end_date} 到期</span>
                  </span>
                  <Button
                    size="sm"
                    className="h-8 gap-1 text-xs font-semibold dark:bg-blue-700 dark:text-white"
                    onClick={() => void save({ action: "renew", plan_id: p.plan_id })}
                  >
                    <RotateCcw className="size-3" aria-hidden />
                    一键续期
                  </Button>
                </div>
              </article>
            ))}
            {!expiredRows.length && (
              <p className="sl-card col-span-full rounded-xl p-6 text-center text-muted-foreground">
                没有符合条件的已过期方案
              </p>
            )}
          </div>
        ) : gaps ? (
          <div className="space-y-3">
            <div className="sl-card space-y-2.5 rounded-xl p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div role="group" aria-label="按是否支持单灯调光筛选" className="inline-flex flex-wrap gap-1 rounded-lg border border-border/60 bg-muted/60 p-1">
                  {[false, true].map(only => (
                    <button
                      key={String(only)}
                      type="button"
                      aria-pressed={eligibleOnly === only}
                      className={cn(
                        pill,
                        eligibleOnly === only
                          ? "bg-primary font-semibold text-primary-foreground shadow-sm dark:bg-blue-700 dark:text-white"
                          : "text-muted-foreground hover:bg-background/70 hover:text-foreground",
                      )}
                      onClick={() => setEligibleOnly(only)}
                    >
                      {only ? `可配单灯调光（控制器在线） (${eligibleRoads.length})` : `全部未配方案路段 (${matchingRoads.length})`}
                    </button>
                  ))}
                </div>

                <Button
                  size="sm"
                  className="h-auto min-h-8 whitespace-normal py-1.5 text-xs font-semibold"
                  disabled={!data.checks.eligible}
                  onClick={() => void save({ action: "configure_road_plan", scope: "all_online_gaps" },
                    "为全城 " + data.checks.eligible + " 条可调光的未配方案路段配置三段式方案？")}
                >
                  <Zap className="mr-1 size-3.5" aria-hidden />
                  一键为可调光路段配齐方案（{data.checks.eligible} 条）
                </Button>
              </div>
              <p className="text-[11px] text-muted-foreground">
                只估算近 48 小时内控制器有在线回复的灯具。日落全亮，22:00 调至 70%，零点调至 50%，日出关灯。按 30 晚、每度 {data.tariff} 元计算，默认同步更新各时段正常电流标准。
              </p>
            </div>

            <div className="sl-plan-grid grid gap-3">
              {roads.map((g) => {
                const onlinePct = pctNum(g.online, g.controllers);
                return (
                  <article key={g.road} className={card}>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h4 className="inline-flex items-center gap-1.5 text-sm font-bold text-foreground">
                        <Layers className="size-3.5 text-primary" aria-hidden />
                        <span>{g.road}</span>
                      </h4>
                      <strong className="rounded-full bg-emerald-500/10 px-2.5 py-0.5 text-xs font-semibold text-emerald-800 dark:text-emerald-300">
                        {g.monthly_kwh == null ? "暂不估算" : `月可省 ${fmt(g.monthly_kwh)} kWh${g.monthly_cny == null ? "" : " / " + fmt(g.monthly_cny) + " 元"}`}
                      </strong>
                    </div>

                    {g.unmatched && <p className={warning}>方案已选该路，但未匹配灯具。请核对路侧、杆序和灯具用途。</p>}

                    <div className="space-y-1.5 rounded-lg border border-border/60 bg-muted/25 p-2.5 text-[11px]">
                      <p className="font-medium text-foreground">
                        {g.poles} 杆 / {g.lamps} 盏 / 主道 {g.main_lamps} 盏 / 辅道 {g.aux_lamps} 盏 / {g.kw == null ? "额定功率待核实" : g.kw + " kW"}
                      </p>
                      <div className="space-y-1">
                        <p className="text-muted-foreground">
                          近 48 小时单灯控制器在线回复率 {ratio(g.online, g.controllers)}（{g.online}/{g.controllers}） / 有回复的灯具 {g.onlineLamps} 盏
                        </p>
                        {g.controllers > 0 && (
                          <div className="h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden>
                            <div
                              className={cn("h-full rounded-full transition-all", g.online > 0 ? "bg-emerald-500" : "bg-orange-400")}
                              style={{ width: `${onlinePct}%` }}
                            />
                          </div>
                        )}
                      </div>
                    </div>

                    {!g.online && <p className={warning}>近 48 小时没有单灯控制器在线回复，建议改用配电箱定时开关管理。</p>}

                    {g.eligible && (
                      <div className="flex flex-wrap gap-2">
                        <Button size="sm" className="h-8 text-xs font-semibold" onClick={() => void save({ action: "configure_road_plan", road: g.road })}>
                          一键配置三段式节能方案
                        </Button>
                        <StepEditor road={g.road} save={save} />
                      </div>
                    )}

                    <div className="flex flex-wrap items-center gap-2 border-t border-border/60 pt-2.5">
                      <Button
                        type="button"
                        size="sm"
                        className="h-8 text-xs"
                        disabled={!g.aux_lamps || !g.online}
                        onClick={() => onImport(g.road)}
                      >
                        {g.aux_lamps ? "导入调光试算" : "无辅道灯"}
                      </Button>
                      {launch && (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-8 text-xs"
                          onClick={() => launch({ roads: [g.road], intent: "日落全亮，22:00调光70%，00:00调光50%，日出关灯" })}
                        >
                          <Sparkles className="mr-1 size-3 text-primary" aria-hidden />
                          AI 生成多时段方案
                        </Button>
                      )}
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-8 text-xs"
                        onClick={() => onSendPrompt(`请为${g.road}定制夜间节能草案。${g.unmatched ? "已有方案但未匹配灯臂，请先核对路侧与绑定" : "该路未匹配有效节能方案"}，有主道灯${g.main_lamps}盏、辅道灯${g.aux_lamps}盏。${g.aux_lamps ? "评估22:30至日出主道100%、辅道50%的照度安全和节电收益。" : "没有辅道灯，请评估主道安全调光范围。"}请先核实当前运行情况，无照度实测不判断达标，只给草案，不执行控灯。`)}
                      >
                        <MessageSquare className="mr-1 size-3 text-primary" aria-hidden />
                        让小羲定制节能草案
                      </Button>
                    </div>
                  </article>
                );
              })}
            </div>
            {!roads.length && (
              <p className="sl-card rounded-xl p-6 text-center text-muted-foreground">
                没有符合条件的未配方案路段
              </p>
            )}
          </div>
        ) : (
          <div className="space-y-3">
            <div className="sl-card flex flex-wrap items-center justify-between gap-2 rounded-xl px-3.5 py-2.5 text-[11px]">
              <div className="space-y-0.5 text-muted-foreground">
                {data.as_of && <p>北京时间 {data.as_of}。按最近一小时夜间巡测比对，工作台配置不代表现场已执行。</p>}
                <p>对比满亮，按 30 晚、每度 {data.tariff} 元估算。首个动作前按满亮，隔一亮一按半数亮。同一路段的方案不能重复计算。</p>
              </div>
              <div className="flex flex-wrap items-center gap-2.5">
                {["关灯", "至 40%", "至 65%", "至 85%", "至 100%"].map((label, i) => (
                  <span key={label} className="inline-flex items-center gap-1 font-medium text-foreground">
                    <span className={cn("size-2.5 rounded-sm", ["bg-slate-800", "bg-indigo-500", "bg-sky-500", "bg-teal-500", "bg-yellow-400"][i])} />
                    {label}
                  </span>
                ))}
                <span className="text-muted-foreground">色条表示各时段整路平均用电负荷比例</span>
              </div>
            </div>

            <div className="sl-plan-grid grid gap-3">
              {plans.map((plan) => (
                <Timeline launch={launch} key={version + plan.plan_id} plan={plan} save={save} sunrise={data.sunrise} sunset={data.sunset} />
              ))}
            </div>

            {allExpired && !guideRenewal ? (
              <div className="sl-card flex items-center justify-center rounded-xl p-5">
                <Button size="sm" variant="outline" onClick={() => { setSelection("expired"); setKeyword(""); }}>
                  查看并续期已过期方案
                </Button>
              </div>
            ) : !plans.length && !guideRenewal && (
              <p className="sl-card rounded-xl p-6 text-center text-muted-foreground">
                没有符合条件的有效方案
              </p>
            )}
          </div>
        )}
      </fieldset>
    </section>
  );
}
