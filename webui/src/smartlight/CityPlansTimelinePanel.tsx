import { useEffect, useState } from "react";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import { normalizePlansOverview, type CityPlans } from "./types";

const fmt = (v: number) => v.toLocaleString("zh-CN", { maximumFractionDigits: 1 });
const ratio = (part: number, total: number) => total ? fmt(100 * part / total) + "%" : "暂无";
const pill = "rounded-full px-2.5 py-1.5 font-medium";
const card = "min-w-0 space-y-2 rounded-xl border border-border/80 bg-card p-3";
const warning = "rounded-md bg-orange-500/10 px-2 py-1 text-orange-800 dark:text-orange-300";

function Timeline({ plan, sunset, sunrise }: { plan: CityPlans["plans"][number]; sunset: string; sunrise: string }) {
  const missing = plan.lamps - plan.same - plan.different - plan.uncertain;
  const moments = new Map<string, Set<string>>();
  for (const step of plan.steps) {
    const actions = moments.get(step.time) ?? new Set<string>();
    actions.add(step.effects.join("、") + " " + step.action);
    moments.set(step.time, actions);
  }
  return (
    <article className={card}>
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <h4 className="text-sm font-semibold">{plan.name}</h4>
        <span className={plan.expiring ? warning : "text-muted-foreground"}>
          {plan.end_date ? plan.end_date + " 到期" : "长期有效"}
          {plan.expiring && (plan.days_left === 0 ? "（今天）" : plan.days_left == null ? "（临期）" : "（临期，余 " + plan.days_left + " 天）")}
        </span>
      </div>
      <p className="text-muted-foreground">{plan.roads.join("、") || "未匹配道路"}</p>
      <div className="flex flex-wrap gap-x-3 gap-y-1">
        <span>{plan.poles} 杆 / {plan.lamps} 盏</span>
        <span>{plan.effects.join("、")}</span>
        <strong className="text-emerald-800 dark:text-emerald-300">
          {plan.monthly_kwh == null || plan.monthly_cny == null ? "暂无法估算" :
            `月省 ${fmt(plan.monthly_kwh)} kWh / ${fmt(plan.monthly_cny)} 元`}
        </strong>
      </div>
      {plan.lamps > 0 && <p className="flex flex-wrap gap-x-3 gap-y-1">
        <span>档位相符 {plan.same} 盏</span>
        <span className={plan.different ? "font-semibold text-orange-800 dark:text-orange-300" : ""}>不符 {plan.different} 盏</span>
        {plan.uncertain > 0 && <span>隔杆或重叠待核 {plan.uncertain} 盏</span>}
        {missing > 0 && <span>暂无可比巡测 {missing} 盏</span>}
      </p>}
      {plan.conflicts && <p className={warning}>同灯同刻指令不同，暂不估算</p>}
      {plan.unmatched_effects.length > 0 ? <p className={warning}>未匹配灯臂 / {plan.unmatched_effects.join("、")}</p> : plan.unmatched_roads.length > 0 && <p className={warning}>已选道路但未匹配灯具 / {plan.unmatched_roads.join("、")}</p>}
      {plan.overlap_roads.length > 0 && <p className={warning}>多方案共路，请核对控制范围 / {plan.overlap_roads.join("、")}</p>}
      <div>
        <div className="mb-1 flex justify-between text-[11px] text-muted-foreground">
          <span>日落 {sunset}</span><span>日出 {sunrise}</span>
        </div>
        <div role="img" aria-label={plan.name + " 夜间相对负荷"} className="flex h-5 overflow-hidden rounded-md bg-muted">
          {plan.segments.map(({ minutes, brightness }, i) => (
            <span key={i} style={{ flex: minutes }}
              title={`${minutes} 分钟 / ${brightness == null ? "功率未知" : brightness + "%"}`}
              className={cn("min-w-0 border-r border-background/70 last:border-0", brightness == null ? "bg-muted"
                : brightness === 0 ? "bg-slate-800" : brightness <= 40 ? "bg-indigo-500"
                  : brightness <= 65 ? "bg-sky-500" : brightness <= 85 ? "bg-teal-500" : "bg-yellow-400")} />
          ))}
        </div>
      </div>
      <ol className="flex flex-wrap gap-1.5">
        {Array.from(moments, ([clock, actions]) => (
          <li key={clock} className="min-w-0 rounded-md bg-muted/70 px-2 py-1">
            <strong>{clock}</strong>{" "}{Array.from(actions).join(" / ")}
          </li>
        ))}
      </ol>
      <details>
        <summary className="cursor-pointer py-1 font-medium text-primary">分时动作与适用范围（{plan.steps.length}）</summary>
        {plan.steps.map((step, index) => (
          <div key={index} className="space-y-1 border-t border-border/60 py-2">
            <p><strong>{step.time} {step.relative}</strong> / {step.effects.join("、")} / {step.action}</p>
            <p className="text-muted-foreground">{[step.roads.join("、") || "未匹配道路", step.sides.join("、"),
              step.numbers.length ? "杆序 " + step.numbers.join("、") : "", step.lamps + " 盏"].filter(Boolean).join(" / ")}</p>
          </div>
        ))}
      </details>
    </article>
  );
}

export function CityPlansTimelinePanel({ load, revision, initialGaps = false, onImport, onSendPrompt }: {
  revision?: number;
  initialGaps?: boolean;
  load: () => Promise<unknown>;
  onImport: (road: string) => void;
  onSendPrompt: (prompt: string) => void;
}) {
  const [data, setData] = useState<CityPlans | null>(null);
  const [keyword, setKeyword] = useState("");
  const [gaps, setGaps] = useState(initialGaps);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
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

  if (failed) return <button type="button" className={pill} onClick={() => {
    setFailed(false); setRetry((v) => v + 1);
  }}>重新加载节能方案</button>;
  if (!data) return <p role="status" className="text-xs text-muted-foreground">正在核对全城节能方案...</p>;
  const q = keyword.trim().toLowerCase();
  const plans = data.plans.filter((p) => gaps || [p.name, ...p.roads, ...p.unmatched_roads, ...p.effects].some((v) => v.toLowerCase().includes(q)));
  const roads = data.gaps.filter((g) => !gaps || g.road.toLowerCase().includes(q));
  const tiles = [
    ["有效方案", data.plans.length + " 套", `停用 ${data.disabled} / 过期 ${data.expired}`],
    ["道路覆盖", ratio(data.covered_roads, data.total_roads), `${data.covered_roads} / ${data.total_roads} 条`],
    ["灯具覆盖", ratio(data.covered_lamps, data.total_lamps), `${fmt(data.covered_lamps)} / ${fmt(data.total_lamps)} 盏`],
    ["高潜空白道路", data.gaps.length + " 条", "月可省 " + fmt(data.potential_kwh) + " kWh" + (data.potential_cny == null ? "" : " / " + fmt(data.potential_cny) + " 元")],
  ];
  return (
    <section aria-label="节能策略全景" className="space-y-3 text-xs leading-relaxed tabular-nums [overflow-wrap:anywhere]">
      <div className="grid gap-2 [grid-template-columns:repeat(auto-fit,minmax(min(100%,8rem),1fr))]">
        {tiles.map(([label, value, detail]) => (
          <div key={label} className="rounded-xl border border-border/70 bg-muted/30 p-2.5">
            <p className="text-muted-foreground">{label}</p>
            <p className="text-lg font-semibold">{value}</p>
            <p className="text-[11px] text-muted-foreground">{detail}</p>
          </div>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-1">
        {["方案时间轴", "节能空白高潜道路榜"].map((label, i) => (
          <button key={label} type="button" aria-pressed={gaps === !!i} onClick={() => { setGaps(!!i); setKeyword(""); }}
            className={cn(pill, gaps === !!i ? "bg-primary text-primary-foreground" : "bg-muted hover:bg-accent")}>
            {label} ({i ? roads.length : plans.length})
          </button>
        ))}
        <input type="search" aria-label="筛选节能方案或道路" placeholder={gaps ? "查找空白道路" : "查找方案、道路或灯具用途"}
          className="min-w-0 flex-1 basis-44 rounded-lg border border-border bg-background px-2.5 py-1.5"
          value={keyword} onChange={(e) => setKeyword(e.target.value)} />
      </div>
      {gaps ? (
        <>
          <p className="text-muted-foreground">
            未覆盖且有辅道灯或额定至少 {data.gap_min_kw} kW。辅道 22:30 至日出调至 50%，比满亮省，按 30 晚、每度 {data.tariff} 元估算。已含在总览全城潜力中。
          </p>
          {roads.map((g) => (
            <article key={g.road} className={card}>
              <div className="flex flex-wrap items-center justify-between gap-1">
                <h4 className="text-sm font-semibold">{g.road}</h4>
                <strong className="text-emerald-800 dark:text-emerald-300">
                  {!g.aux_lamps ? "无辅道灯，建议另拟方案" : g.monthly_kwh == null ? "暂无法估算" : `月可省 ${fmt(g.monthly_kwh)} kWh${g.monthly_cny == null ? "" : " / " + fmt(g.monthly_cny) + " 元"}`}
                </strong>
              </div>
              {g.unmatched && <p className={warning}>方案已选该路，但未匹配灯具。请核对路侧、杆序和灯具用途。</p>}
              <p>{g.poles} 杆 / 主道 {g.main_lamps} 盏 / 辅道 {g.aux_lamps} 盏 / {g.kw == null ? "额定功率待核实" : g.kw + " kW"}</p>
              <div className="flex flex-wrap gap-2">
                <button type="button" className="rounded-lg bg-primary px-3 py-2 text-primary-foreground hover:opacity-90 disabled:opacity-50"
                  disabled={!g.aux_lamps} onClick={() => onImport(g.road)}>{g.aux_lamps ? "导入沙盘仿真" : "无辅道灯"}</button>
                <button type="button" className="rounded-lg border border-border px-3 py-2 hover:bg-accent"
                  onClick={() => onSendPrompt(`请为${g.road}定制夜间节能草案。${g.unmatched ? "已有方案但未匹配灯臂，请先核对路侧与绑定" : "该路未匹配有效节能方案"}，有主道灯${g.main_lamps}盏、辅道灯${g.aux_lamps}盏。${g.aux_lamps ? "评估22:30至日出主道100%、辅道50%的照度安全和节电收益。" : "没有辅道灯，请评估主道安全调光范围。"}请先核实当前运行情况，无照度实测不判断达标，只给草案，不执行控灯。`)}>
                  让小羲定制节能草案
                </button>
              </div>
            </article>
          ))}
          {!roads.length && <p>没有符合条件的节能空白道路</p>}
        </>
      ) : (
        <>
          <p className="text-muted-foreground">
            {data.as_of && <>北京时间 {data.as_of}。只比对最近一小时、夜间动作后的有效巡测。档位不符需复核。</>}
          </p>
          <p className="text-muted-foreground">
            对比满亮，按 30 晚、每度 {data.tariff} 元估算。首个动作前按满亮，隔一亮一按半数亮。共路方案勿相加。
          </p>
          <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px]">
            {["关灯", "至 40%", "至 65%", "至 85%", "至 100%"].map((label, i) => (
              <span key={label} className="inline-flex items-center gap-1">
                <span className={cn("size-2.5 rounded-sm", ["bg-slate-800", "bg-indigo-500", "bg-sky-500", "bg-teal-500", "bg-yellow-400"][i])} />
                {label}
              </span>
            ))}
            <span className="text-muted-foreground">按额定功率加权的相对负荷</span>
          </div>
          {plans.map((plan) => <Timeline key={plan.plan_id} plan={plan} sunrise={data.sunrise} sunset={data.sunset} />)}
          {!plans.length && <p>没有符合条件的有效方案</p>}
        </>
      )}
    </section>
  );
}
