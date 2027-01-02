import { useEffect, useRef, useState } from "react";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { triggerCsvDownload } from "./xlsx-download";
import { normalizePlansOverview, type CityPlans, type PlanRequest } from "./types";

const fmt = (v: number) => v.toLocaleString("zh-CN", { maximumFractionDigits: 1 });
const ratio = (part: number, total: number) => total ? fmt(100 * part / total) + "%" : "暂无";
const pill = "rounded-full px-2.5 py-1.5 font-medium";
const card = "min-w-0 space-y-2 rounded-xl border border-border/80 bg-card p-3";
const warning = "rounded-md bg-orange-500/10 px-2 py-1 text-orange-800 dark:text-orange-300";

type Plan = CityPlans["plans"][number];
type PlanView = "timeline" | "gaps" | "expired";
type Save = (request: PlanRequest, confirmation?: string) => Promise<boolean>;
const input = "min-w-0 rounded-md border bg-background px-2 py-1.5";

function StepEditor({ plan, road, save }: { plan?: Plan; road?: string; save: Save }) {
  const [open, setOpen] = useState(false);
  const [sync, setSync] = useState(plan?.sync ?? true);
  const local = road || plan?.localRoad;
  const original = plan?.steps.filter(s => !local || !s.relative);
  const defaults = () => original?.map(s => ({ time: s.time, brightness: s.brightness })) ??
    [{ time: "22:00", brightness: 70 }, { time: "00:00", brightness: 50 }];
  const [steps, setSteps] = useState(defaults);
  const [half, setHalf] = useState(false);
  if (!open) return <Button size="sm" variant="outline" onClick={() => setOpen(true)}>
    {plan ? "编辑多时段" : "自定义时段配置"}
  </Button>;
  const update = (i: number, fields: Partial<typeof steps[number]>) => {
    setHalf(false);
    setSteps(steps.map((s, index) => index === i ? { ...s, ...fields } : s));
  };
  return <form className="w-full space-y-2 rounded-lg border bg-muted/30 p-2" onSubmit={async e => {
    e.preventDefault();
    const request: PlanRequest = local ? {
      action: plan ? "update_plan_steps" : "configure_road_plan", road: local, sync_dimming_rating: sync,
      ...(half ? { template_key: "half_night" } : { template_key: "custom", steps }),
    } : { action: "update_plan_steps", plan_id: plan?.plan_id, steps };
    if (await save(request)) setOpen(false);
  }}>
    {local ? <>
      <p>日落全亮，日出关灯。中间档位按夜间顺序填写。</p>
      <Button size="sm" type="button" variant="outline" onClick={() => {
        setHalf(true); setSteps([{ time: "23:00", brightness: 50 }]);
      }}>套用下半夜半功率</Button>
    </> : <p>仅调整时刻和亮度，沿用各动作的道路、灯臂和隔杆范围。0% 表示关灯。</p>}
    {steps.map((s, i) => <div key={i} className="flex flex-wrap items-center gap-1.5">
      {!local && <span className="w-full">{original?.[i]?.effects.join("、")} / {original?.[i]?.action}
        {" "}{original?.[i]?.sides.join("、")} {original?.[i]?.relative}</span>}
      <input type="time" required className={input} aria-label={"动作时间" + (i + 1)} value={s.time}
        onChange={e => update(i, { time: e.target.value })} />
      <input type="number" required min={0} max={100} className={input + " w-16"} aria-label={"动作亮度" + (i + 1)}
        value={Number.isFinite(s.brightness) ? s.brightness : ""} onChange={e => update(i, { brightness: e.target.valueAsNumber })} />%
      {local && steps.length > 1 && <button type="button" className="p-1 text-destructive"
        onClick={() => { setHalf(false); setSteps(steps.filter((_, index) => index !== i)); }}>移除</button>}
    </div>)}
    {local && <>
      <Button type="button" size="sm" variant="outline" onClick={() => {
        setHalf(false); setSteps([...steps, { time: "", brightness: 50 }]);
      }}>增加档位</Button>
      <label className="flex items-center gap-1"><input type="checkbox" checked={sync} onChange={e => setSync(e.target.checked)} />
        同步更新各时段正常电流标准（避免调暗后误报欠电流）</label>
    </>}
    <div className="flex gap-2">
      <Button size="sm" type="submit">保存到工作台</Button>
      <Button size="sm" type="button" variant="outline" onClick={() => {
        setHalf(false); setSteps(defaults()); setSync(plan?.sync ?? true); setOpen(false);
      }}>取消</Button>
    </div>
  </form>;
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
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <h4 className="text-sm font-semibold">{plan.name}</h4>
        <span className={plan.expiring ? warning : "text-muted-foreground"}>
          {plan.end_date ? plan.end_date + " 到期" : "长期有效"}
          {plan.renewed && "（工作台已续期）"}
          {plan.expiring && (plan.days_left === 0 ? "（今天）" : plan.days_left == null ? "（即将到期）" : "（即将到期，余 " + plan.days_left + " 天）")}
        </span>
      </div>
      <div className="flex flex-wrap items-center justify-end gap-2">
        {launch && <>
          <Button size="sm" variant="outline" onClick={() => launch({ plan_id: plan.plan_id })}>
            {plan.unmatched_effects.length || plan.unmatched_roads.length ? "AI 修复匹配问题" : "去 AI 方案页编辑与预览"}
          </Button>
          <Button size="sm" variant="outline" onClick={() => launch({ plan_id: plan.plan_id, verify: true })}>昨夜实际亮灯核对</Button>
        </>}
        {plan.localRoad && <strong className="mr-auto text-primary">工作台新配方案{plan.sync && " / 已勾选同步更新各时段正常电流标准"}</strong>}
        {plan.expiring && !plan.localRoad && <Button size="sm"
          onClick={() => void save({ action: "renew", plan_id: plan.plan_id })}>一键续期</Button>}
        {plan.modified && <Button size="sm" variant="outline" onClick={() => void save({
          action: "restore", ...(plan.localRoad ? { road: plan.localRoad } : { plan_id: plan.plan_id }),
        }, "撤销《" + plan.name + "》的全部工作台修改？")}>撤销修改</Button>}
        <StepEditor plan={plan} save={save} />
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
        <span>亮度一致 {plan.same} 盏</span>
        <span className={plan.different ? "font-semibold text-orange-800 dark:text-orange-300" : ""}>亮度不一致 {plan.different} 盏</span>
        {plan.uncertain > 0 && <span>隔杆或重叠待核 {plan.uncertain} 盏</span>}
        {missing > 0 && <span>暂无可比巡测 {missing} 盏</span>}
      </p>}
      {plan.conflicts && <p className={warning}>同一盏灯在同一时间有两条冲突指令，暂不估算</p>}
      {plan.preview && <section className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-orange-500/10 p-2">
        <p>{plan.preview}</p>
        <Button size="sm" onClick={() => void save({ action: "resolve_conflict", plan_id: plan.plan_id })}>
          一键解决时间冲突
        </Button>
      </section>}
      {plan.resolution && <p className="text-emerald-800 dark:text-emerald-300">工作台已合并 / {plan.resolution}</p>}
      {plan.localRoad && !plan.lamps && <p className={warning}>近 48 小时没有单灯控制器在线回复，暂停估算。</p>}
      {plan.unmatched_effects.length > 0 ? <p className={warning}>未匹配灯臂 / {plan.unmatched_effects.join("、")}</p> : plan.unmatched_roads.length > 0 && <p className={warning}>已选道路但未匹配灯具 / {plan.unmatched_roads.join("、")}</p>}
      {plan.overlap_roads.length > 0 && <p className={warning}>同一路段有多套方案，请核对控制范围 / {plan.overlap_roads.join("、")}</p>}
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

  if (failed) return <button type="button" className={pill} onClick={() => {
    setFailed(false); setRetry((v) => v + 1);
  }}>重新加载节能方案</button>;
  if (!data) return <p role="status" className="text-xs text-muted-foreground">正在核对全城节能方案...</p>;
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
  const tabs: [PlanView, string, number][] = [["timeline", "现行控灯方案", plans.length], ["gaps", "未配方案路段", matchingRoads.length]];
  if (expiredPlans.length) tabs.push(["expired", "已过期可续期", expiredPlans.length]);
  const tiles = [
    ["有效方案", data.plans.length + " 套", `停用 ${data.disabled} / 过期 ${data.expired}`],
    ["道路覆盖", ratio(data.covered_roads, data.total_roads), `${data.covered_roads} / ${data.total_roads} 条`],
    ["灯具覆盖", ratio(data.covered_lamps, data.total_lamps), `${fmt(data.covered_lamps)} / ${fmt(data.total_lamps)} 盏`],
    ["未配方案道路", data.gaps.length + " 条", "可配置 " + data.checks.eligible + " 条，月可省 " + fmt(data.potential_kwh) + " kWh"],
  ];
  return (
    <section aria-label="全城控灯方案总览" className="space-y-3 text-xs leading-relaxed tabular-nums [overflow-wrap:anywhere]">
      <fieldset className="min-w-0 space-y-3" disabled={busy}>
      <section className={cn("space-y-2 rounded-xl border p-3", data.checks.expiring || data.expired || allExpired ? "bg-orange-500/10" : "bg-muted/40")}>
        {data.checks.expiring > 0 && <strong className="block text-sm">全城 {data.checks.expiring} 套控灯节能方案即将到期</strong>}
        {guideRenewal ? <strong className="block text-sm text-orange-900 dark:text-orange-200">
          全城原有 {expiredPlans.length} 套方案均已到期，当前无在运行方案
        </strong> : data.expired > 0 && <strong className="block text-sm text-orange-900 dark:text-orange-200">
          全城有 {data.expired} 套已启用方案已过期{data.checks.recent_expired > 0 && `（其中近 30 天内到期 ${data.checks.recent_expired} 套）`}
        </strong>}
        {!data.checks.expiring && !data.expired && !allExpired && <strong className="text-sm">未来 7 天无到期方案</strong>}
        <p>原台账即将到期 {data.checks.native_expiring} 套，工作台已续期 {data.checks.renewed} 套、新配 {data.checks.configured} 条路。</p>
        <p>仅保存在工作台，不下发现场。现场系统仍需单独续期。</p>
        <div className="flex flex-wrap gap-2">
          {guideRenewal && <Button size="sm" variant="outline" onClick={() => {
            setSelection("expired");
            setKeyword("");
            listTabs.current?.scrollIntoView?.({ block: "start" });
          }}>查看已过期方案</Button>}
          {expiredPlans.length > 0 && <Button size="sm" disabled={!act} className="h-auto max-w-full whitespace-normal py-2 dark:bg-blue-700 dark:text-white"
            onClick={() => void save({ action: "renew", scope: "all_expired" },
              `确认将全部 ${expiredPlans.length} 套已过期方案续期至 ${renewTarget}？仅在工作台生效。`)}>
            {guideRenewal ? "批量续期全部已过期方案" : "一键续期已过期方案至 " + renewTarget}
          </Button>}
          {data.checks.expiring > 0 && <Button size="sm" onClick={() => void save({ action: "renew", scope: "all_expiring" },
            `确认把即将到期的方案批量续期至 ${renewTarget}？仅在工作台生效。`)}>一键批量续期至 {renewTarget}</Button>}
          {data.checks.renewed > 0 && <Button size="sm" variant="outline" onClick={() => void save({ action: "restore", scope: "renewals" },
            "撤销全部续期，保留其他更改？")}>撤销全部续期</Button>}
          {data.checks.overrides > 0 && <Button size="sm" variant="outline" onClick={() => void save({ action: "restore", scope: "all" },
            "撤销所有续期、冲突合并、多时段修改和新配方案？")}>恢复全部原方案</Button>}
        </div>
        {notice && <p className="text-primary" role="status">{notice}</p>}
      </section>
      <div className="grid gap-2 [grid-template-columns:repeat(auto-fit,minmax(min(100%,8rem),1fr))]">
        {tiles.map(([label, value, detail]) => (
          <div key={label} className="rounded-xl border border-border/70 bg-muted/30 p-2.5">
            <p className="text-muted-foreground">{label}</p>
            <p className="text-lg font-semibold">{value}</p>
            <p className="text-[11px] text-muted-foreground">{detail}</p>
          </div>
        ))}
      </div>
      <div ref={listTabs} className="flex flex-wrap items-center gap-1">
        {tabs.map(([key, label, count]) => (
          <button key={key} type="button" aria-pressed={view === key} onClick={() => { setSelection(key); setKeyword(""); }}
            className={cn(pill, view === key ? "bg-primary text-primary-foreground dark:bg-blue-700 dark:text-white" : "bg-muted hover:bg-accent")}>
            {label} ({count})
          </button>
        ))}
        <input type="search" aria-label="筛选节能方案或道路" placeholder={gaps ? "查找未配方案路段" : view === "expired" ? "查找过期方案或道路" : "查找方案、道路或灯具用途"}
          className="min-w-0 flex-1 basis-44 rounded-lg border border-border bg-background px-2.5 py-1.5"
          value={keyword} onChange={(e) => setKeyword(e.target.value)} />
        <Button type="button" size="sm" variant="outline" className="h-8 px-2 text-xs"
          data-testid="plans-export-csv" disabled={!currentRows.length} onClick={exportList}>导出当前清单 CSV</Button>
      </div>
      {view === "expired" ? (
        <div className="sl-plan-grid grid gap-3">
          {expiredRows.map(p => (
            <article key={p.plan_id} className={card}>
              <div className="flex flex-wrap items-center gap-2">
                <h4 className="text-sm font-semibold">{p.name}</h4>
                <strong className={warning}>已过期 {p.days_expired} 天</strong>
              </div>
              <p>覆盖道路：{p.roads.join("、") || "未匹配道路"}</p>
              <div className="flex flex-wrap items-center gap-3">
                <span className="text-muted-foreground">{p.end_date} 到期</span>
                <Button size="sm" className="dark:bg-blue-700 dark:text-white"
                  onClick={() => void save({ action: "renew", plan_id: p.plan_id })}>一键续期</Button>
              </div>
            </article>
          ))}
          {!expiredRows.length && <p>没有符合条件的已过期方案</p>}
        </div>
      ) : gaps ? (
        <>
          <div role="group" aria-label="按是否支持单灯调光筛选" className="flex flex-wrap gap-1.5">
            {[false, true].map(only => <button key={String(only)} type="button" aria-pressed={eligibleOnly === only}
              className={cn(pill, eligibleOnly === only ? "bg-primary text-primary-foreground dark:bg-blue-700 dark:text-white" : "bg-muted hover:bg-accent")}
              onClick={() => setEligibleOnly(only)}>
              {only ? `可配单灯调光（控制器在线） (${eligibleRoads.length})` : `全部未配方案路段 (${matchingRoads.length})`}
            </button>)}
          </div>
          <p className="text-muted-foreground">
            只估算近 48 小时内控制器有在线回复的灯具。日落全亮，22:00 调至 70%，零点调至 50%，日出关灯。按 30 晚、每度 {data.tariff} 元计算，默认同步更新各时段正常电流标准。
          </p>
          <Button size="sm" className="h-auto whitespace-normal py-2" disabled={!data.checks.eligible}
            onClick={() => void save({ action: "configure_road_plan", scope: "all_online_gaps" },
              "为全城 " + data.checks.eligible + " 条可调光的未配方案路段配置三段式方案？")}>
            一键为可调光路段配齐方案（{data.checks.eligible} 条）
          </Button>
          <div className="sl-plan-grid grid gap-3">
            {roads.map((g) => (
              <article key={g.road} className={card}>
                <div className="flex flex-wrap items-center justify-between gap-1">
                  <h4 className="text-sm font-semibold">{g.road}</h4>
                  <strong className="text-emerald-800 dark:text-emerald-300">
                    {g.monthly_kwh == null ? "暂不估算" : `月可省 ${fmt(g.monthly_kwh)} kWh${g.monthly_cny == null ? "" : " / " + fmt(g.monthly_cny) + " 元"}`}
                  </strong>
                </div>
                {launch && <Button size="sm" variant="outline" onClick={() => launch({ roads: [g.road],
                  intent: "日落全亮，22:00调光70%，00:00调光50%，日出关灯" })}>AI 生成多时段方案</Button>}
                {g.unmatched && <p className={warning}>方案已选该路，但未匹配灯具。请核对路侧、杆序和灯具用途。</p>}
                <p>{g.poles} 杆 / {g.lamps} 盏 / 主道 {g.main_lamps} 盏 / 辅道 {g.aux_lamps} 盏 / {g.kw == null ? "额定功率待核实" : g.kw + " kW"}</p>
                <p>近 48 小时单灯控制器在线回复率 {ratio(g.online, g.controllers)}（{g.online}/{g.controllers}） / 有回复的灯具 {g.onlineLamps} 盏</p>
                {!g.online && <p className={warning}>近 48 小时没有单灯控制器在线回复，建议改用配电箱定时开关管理。</p>}
                {g.eligible && <div className="flex flex-wrap gap-2">
                  <Button size="sm" onClick={() => void save({ action: "configure_road_plan", road: g.road })}>
                    一键配置三段式节能方案
                  </Button>
                  <StepEditor road={g.road} save={save} />
                </div>}
                <div className="flex flex-wrap gap-2">
                  <button type="button" className="rounded-lg bg-primary px-3 py-2 text-primary-foreground hover:opacity-90 disabled:opacity-50"
                    disabled={!g.aux_lamps || !g.online} onClick={() => onImport(g.road)}>{g.aux_lamps ? "导入调光试算" : "无辅道灯"}</button>
                  <button type="button" className="rounded-lg border border-border px-3 py-2 hover:bg-accent"
                    onClick={() => onSendPrompt(`请为${g.road}定制夜间节能草案。${g.unmatched ? "已有方案但未匹配灯臂，请先核对路侧与绑定" : "该路未匹配有效节能方案"}，有主道灯${g.main_lamps}盏、辅道灯${g.aux_lamps}盏。${g.aux_lamps ? "评估22:30至日出主道100%、辅道50%的照度安全和节电收益。" : "没有辅道灯，请评估主道安全调光范围。"}请先核实当前运行情况，无照度实测不判断达标，只给草案，不执行控灯。`)}>
                    让小羲定制节能草案
                  </button>
                </div>
              </article>
            ))}
          </div>
          {!roads.length && <p>没有符合条件的未配方案路段</p>}
        </>
      ) : (
        <>
          <p className="text-muted-foreground">
            {data.as_of && <>北京时间 {data.as_of}。按最近一小时夜间巡测比对，工作台配置不代表现场已执行。</>}
          </p>
          <p className="text-muted-foreground">
            对比满亮，按 30 晚、每度 {data.tariff} 元估算。首个动作前按满亮，隔一亮一按半数亮。同一路段的方案不能重复计算。
          </p>
          <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px]">
            {["关灯", "至 40%", "至 65%", "至 85%", "至 100%"].map((label, i) => (
              <span key={label} className="inline-flex items-center gap-1">
                <span className={cn("size-2.5 rounded-sm", ["bg-slate-800", "bg-indigo-500", "bg-sky-500", "bg-teal-500", "bg-yellow-400"][i])} />
                {label}
              </span>
            ))}
            <span className="text-muted-foreground">色条表示各时段整路平均用电负荷比例</span>
          </div>
          <div className="sl-plan-grid grid gap-3">
            {plans.map((plan) => <Timeline launch={launch} key={version + plan.plan_id} plan={plan} save={save} sunrise={data.sunrise} sunset={data.sunset} />)}
          </div>
          {allExpired && !guideRenewal
            ? <Button size="sm" variant="outline" onClick={() => { setSelection("expired"); setKeyword(""); }}>查看并续期已过期方案</Button>
            : !plans.length && !guideRenewal && <p>没有符合条件的有效方案</p>}
        </>
      )}
      </fieldset>
    </section>
  );
}
