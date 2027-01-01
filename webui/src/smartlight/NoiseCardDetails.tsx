import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import type { PatrolTarget } from "./PolePatrolDrawer";
import type {
  CanvasAlarmCluster as Row, NoiseCardAnalysis, NoiseRuleCalibrationConfig, SmartLightCanvasFocusTarget,
} from "./types";

const wrap = "flex flex-wrap items-center gap-2";
const between = wrap + " justify-between";
const green = "text-emerald-800 dark:text-emerald-300";
const warning = "text-orange-800 dark:text-orange-300";
const block = "min-w-0 space-y-2 rounded-xl border bg-background p-3";
const pill = "rounded-full border bg-card px-3 py-1 font-medium aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-primary";
const action = "h-auto max-w-full whitespace-normal py-2";
const subdivisions = [
  ["2A", "单灯瓦数登记偏小", "单灯台账 / 灯臂额定功率"],
  ["2B", "未接灯的备用空回路", "回路配置 / 确认未接灯后将额定电流改为零并关闭空载电流报警"],
  ["2C", "回路额定值偏小或接线待核", "核对线路容量、互感器采样和接线对应关系"],
  ["7A", "疑似已拆除待注销", "先核实设备确已拆除。工作台只做标记，不删除设备。"],
  ["7B", "疑似在用待补绑灯杆", "切勿删除！请核对设备位置，补绑实际灯杆。"],
];

type Daylight = Extract<NoiseCardAnalysis, { kind: "sunrise_daylit" }>;
function settings(a: Daylight) {
  const minutes = (v: number | null) => v == null ? "待核实" : v + " 分钟";
  const state = a.daylit_delay_enabled == null ? "状态待核实" : a.daylit_delay_enabled ? "已启用" : "未启用";
  return `关灯前后免报时段 ${minutes(a.grey_zone_min)}，异常亮灯延时 ${minutes(a.daylit_delay_min)}（${state}）`;
}

export function NoiseSummary({ data: a }: { data: NoiseCardAnalysis }) {
  let before: string, after: string;
  switch (a.kind) {
    case "ledger":
      before = [a.sub_2a_count && `单灯瓦数登记偏小 ${a.sub_2a_count} 条`, a.sub_2b_count && `未接灯的备用空回路 ${a.sub_2b_count} 条`,
        a.sub_2c_count && `回路额定值偏小或接线待核 ${a.sub_2c_count} 条`].filter(Boolean).join("，");
      after = [a.sub_2a_count && "校正参考瓦数", a.sub_2b_count && "只屏蔽已核实的空载回路",
        a.sub_2c_count > a.wiring_count && "核对线路容量后调整额定电流", a.wiring_count && `${a.wiring_count} 条只核查接线，保留保护`].filter(Boolean).join("，");
      break;
    case "switch_window":
      before = `${a.boxes.length} 座配电箱在开关灯时段共报 ${a.total_count} 条`;
      after = `按 ±${a.selected_buffer_min} 分钟核对时差，逐箱确认并导出校时清单`;
      break;
    case "lit_stale":
      before = a.alarm_types.map(t => t.name + " " + t.count + " 条").join("，");
      after = "只关闭已恢复旧告警，不改报警设置，后续故障照常报警";
      break;
    case "early_shutoff":
      before = `${a.total_count} 条清晨集中断电，涉及 ${a.boxes.length} 座配电箱`;
      after = "按箱确认断电时差，校准时钟并对齐关灯计划";
      break;
    case "sunrise_daylit":
      before = settings(a);
      after = (a.applied_delay_min == null ? "建议试算 " : "工作台已设置 ") +
        (a.applied_delay_min ?? a.default_delay_min) + " 分钟延时，超过延时，保留人工核查";
      break;
    case "orphan_ledger":
      before = [a.sub_7a_count && `疑似已拆除待注销 ${a.sub_7a_count} 条`, a.sub_7b_count && `疑似在用待补绑灯杆 ${a.sub_7b_count} 条`]
        .filter(Boolean).join("，");
      after = "分类标记后现场核实，仍有回传的单控切勿删除";
  }
  return <>
    <p className="text-muted-foreground">原设置：{before || "暂无符合条件的记录"}</p>
    <p className={cn(green, "font-semibold")}>↓ 改为：{after || "暂无需调整的台账"}</p>
  </>;
}

type Props = {
  data: NoiseCardAnalysis;
  rows: Row[];
  matchingIds?: Set<string>;
  disabled: boolean;
  change: (restore: boolean, config?: NoiseRuleCalibrationConfig) => Promise<boolean>;
  locate: (target: SmartLightCanvasFocusTarget) => void;
  onPatrol?: (target: PatrolTarget) => void;
};

function Progress({ done, total }: { done: number; total: number }) {
  return <span className={cn("rounded-md px-2 py-0.5 font-medium", done === total ? [green, "bg-emerald-500/10"] : "bg-muted")}>
    已处理 {done} 条 / 剩余 {total - done} 条
  </span>;
}

export function NoiseCardDetails({ data, rows, matchingIds, disabled, change, locate, onPatrol }: Props) {
  const [pending, setPending] = useState(false);
  const selectedBuffer = data.kind === "switch_window" ? data.selected_buffer_min : undefined;
  const appliedDelay = data.kind === "sunrise_daylit" ? data.applied_delay_min : undefined;
  const defaultDelay = data.kind === "sunrise_daylit" ? data.default_delay_min : undefined;
  const [buffer, setBuffer] = useState(selectedBuffer);
  const [trialDelay, setDelay] = useState(appliedDelay ?? defaultDelay);
  const [limit, setLimit] = useState(30);
  const [groupLimits, setGroupLimits] = useState<Record<string, number>>({});
  useEffect(() => { setBuffer(selectedBuffer); }, [selectedBuffer]);
  useEffect(() => { setDelay(appliedDelay ?? defaultDelay); }, [appliedDelay, defaultDelay]);
  useEffect(() => {
    setLimit(30);
    setPending(false);
    setGroupLimits({});
  }, [data.kind]);
  const matches = (r: Row) => !matchingIds || matchingIds.has(r.event_id);
  const visible = rows.filter(matches);
  const byId = new Map(rows.map(r => [r.event_id, r]));
  const more = visible.length > limit && <Button variant="outline" size="sm" onClick={() => setLimit(limit + 30)}>
    查看更多（剩余 {visible.length - limit} 条）</Button>;
  function shortcuts(r: Row) {
    return <>
      {r.has_pole && onPatrol && <Button variant="outline" size="sm"
        onClick={() => onPatrol({ pole_code: r.device_code, event: r.event_id })}>查看监测记录</Button>}
      <Button variant="outline" size="sm" disabled={!r.has_pole && !r.rtu_code} onClick={() => locate({
        ...(r.road && { road: r.road }), ...(r.has_pole ? { pole_code: r.device_code }
          : { cabinet_code: r.rtu_code, scope_mode: "cabinet" }),
      })}>{r.has_pole || r.rtu_code ? "定位" : "无关联设备"}</Button>
    </>;
  }
  async function changeGroup(selected: Row[], undo: boolean) {
    for (let i = 0; i < selected.length; i += 500) {
      const event_ids = selected.slice(i, i + 500).map(r => r.event_id);
      if (!await change(undo, { event_ids })) break;
    }
  }
  function eventAction(r: Row, label: string, undo: string) {
    return <Button className={action} size="sm" variant={r.resolved ? "outline" : "default"}
      disabled={disabled || r.circuit_resolved} onClick={() => void change(!!r.resolved, { event_ids: [r.event_id] })}>
      {r.circuit_resolved ? "专项配置已处理" : r.resolved ? undo : label}
    </Button>;
  }
  function title(r: Row) {
    return <div className={between}>
      <strong className="text-sm">{r.controller_code ? `单控 ${r.controller_code} / ${r.alarm_name}` : r.title}</strong>
      <span className={r.resolved ? green : "text-muted-foreground"}>{r.resolved ? "已处理" : "待处理"}</span>
    </div>;
  }
  if (!rows.length) return <p className="text-muted-foreground">当前没有可处理的记录。</p>;
  if (data.kind === "ledger" || data.kind === "orphan_ledger") {
    const ledger = data.kind === "ledger";
    return <>
      <div className={wrap}>
        <span className="text-muted-foreground">按组操作覆盖本组全部设备</span>
        <label className={wrap}><input type="checkbox" checked={pending} onChange={e => setPending(e.target.checked)} />只看待处理</label>
      </div>
      {subdivisions.map(([code, label, hint]) => {
        const all = rows.filter(r => (ledger ? r.ledger_sub : r.orphan_sub) === code);
        if (!all.length) return null;
        const list = all.filter(r => matches(r) && (!pending || !r.resolved));
        const shown = groupLimits[code] ?? 20;
        const left = all.filter(r => !r.resolved);
        const undo = !left.length;
        const selected = undo ? all.filter(r => !r.circuit_resolved) : left;
        return <section key={code} data-testid={"noise-sub-" + code}
          className={cn(block, code === "7B" && "border-orange-500/50 bg-orange-500/5")}>
          <header className={between}>
            <div className={wrap}>
              <h4 className="text-sm font-bold">{label}</h4><Progress done={all.length - left.length} total={all.length} />
            </div>
            <Button size="sm" className={action} disabled={disabled || !selected.length}
              variant={undo ? "outline" : "default"}
              onClick={() => void changeGroup(selected, undo)}>
              {undo ? "撤销本组" : ledger ? "本组全部按建议更新（仅工作台）" : "本组一键标记"}（{selected.length} 条）
            </Button>
          </header>
          <p className={code === "7B" ? cn(warning, "font-semibold") : "text-muted-foreground"}>{hint}</p>
          {!list.length && <p>本组没有符合筛选条件的设备。</p>}
          {list.slice(0, shown).map(r => <article key={r.event_id} data-testid={"alarm-cluster-" + r.event_id} className="space-y-2 border-t pt-3">
            {title(r)}
            {!ledger && <p>{r.road} {r.rtu_code && "箱号 " + r.rtu_code}</p>}
            <div className="grid gap-2 [grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr))]">
              <p className="rounded-md bg-muted p-2">原设置：{r.original_setting}</p>
              <p className={cn("rounded-md bg-primary/5 p-2 font-medium", r.ledger_kind === "wiring" ? warning : "text-primary")}>
                {r.ledger_kind === "wiring" ? "只核查：" : "建议："}{r.recommendation}
              </p>
            </div>
            <p className="text-muted-foreground" data-testid={"alarm-body-" + r.event_id}>实测依据：{r.evidence}</p>
            <div className={cn(wrap, "justify-end")}>{shortcuts(r)}
              {eventAction(r, (ledger ? r.action_label : r.orphan_action_label) || "确认", ledger ? "撤销此台" : "撤销标记")}
            </div>
          </article>)}
          {list.length > shown && <Button type="button" variant="outline" size="sm"
            onClick={() => setGroupLimits(prev => ({ ...prev, [code]: shown + 30 }))}>
            展开本组更多（剩余 {list.length - shown} 条）
          </Button>}
        </section>;
      })}
    </>;
  }
  if (!visible.length) return <p>没有符合条件的明细。</p>;
  if (data.kind === "lit_stale") return <>
    <header className={wrap}><strong className={cn(green, "rounded bg-emerald-500/10 px-2 py-1")}>不改报警设置</strong>
      <span>逐单核对同一灯臂的最新夜间巡测</span><Progress done={data.done_count} total={data.total_count} />
    </header>
    {visible.slice(0, limit).map(r => <article key={r.event_id} className={block} data-testid={"alarm-cluster-" + r.event_id}>
      {title(r)}
      <div className="grid gap-2 [grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr))]">
        <div className="rounded-lg bg-muted p-3"><b>原告警</b><p>{r.alarm_first_at}</p>{r.alarm_type}</div>
        <div className={cn("rounded-lg bg-emerald-500/10 p-3", green)}>
          <b>最近一夜实测亮灯</b><p>{r.lit_sample_at}</p>{r.lit_v}V / {r.lit_w}W
        </div>
      </div>
      <div className={cn(wrap, "justify-end")}>{shortcuts(r)}{eventAction(r, "关闭此旧告警", "撤销关闭")}</div>
    </article>)}
    {more}
  </>;
  if (data.kind === "sunrise_daylit") {
    const delay = trialDelay ?? data.applied_delay_min ?? data.default_delay_min;
    const estimate = data.preset_counts.find(p => p.delay_min === delay);
    return <>
      <div className={block}>
        <div className={between}><b className="text-sm">全城异常亮灯延时</b>
          {data.applied_delay_min != null && <b className={green}>已生效：延时 {data.applied_delay_min} 分钟</b>}
        </div>
        <p>原设置：{settings(data)}</p>
        <div className={wrap}>{data.presets.map(m => <button type="button" key={m} className={pill}
          aria-pressed={m === delay} onClick={() => setDelay(m)}>{m} 分钟{m === data.default_delay_min && "（推荐）"}</button>)}</div>
        <p className="text-primary">基础设置 / 单灯报警参数 / 异常亮灯报警，启用延时并设为 {delay} 分钟</p>
        <p>试算可消除 <b className={green}>{estimate?.can_count} 条</b>，超过延时，保留人工核查 <b className={warning}>{estimate?.over_count} 条</b></p>
        <div className={wrap}>
          <Button size="sm" className={action} disabled={disabled || data.applied_delay_min === delay}
            onClick={() => void change(false, { delay_min: delay })}>
            {data.applied_delay_min != null ? "更新延时为 " : "按延时 "}{delay} 分钟{data.applied_delay_min == null && "应用"}（消除 {estimate?.can_count} 条）
          </Button>
          {data.applied_delay_min != null && <Button size="sm" variant="outline" disabled={disabled}
            onClick={() => void change(true)}>撤销延时设置</Button>}
        </div>
      </div>
      {visible.slice(0, limit).map(r => {
        const inside = r.after_off_min != null && r.after_off_min <= delay;
        return <article key={r.event_id} className={block} data-testid={"alarm-cluster-" + r.event_id}>
          {title(r)}
          <div className={between}><p>{r.alarm_time} 刷新（{r.off_ref}）</p>
            <b className={inside ? green : warning}>关灯后 +{r.after_off_min} 分钟 {inside ? "≤" : ">"} {delay} 分钟，{inside ? "可消除" : "超过延时，保留人工核查"}</b>
            <div className={wrap}>{shortcuts(r)}</div>
          </div>
        </article>;
      })}
      {more}
    </>;
  }
  const seen = new Set(visible.map(r => r.event_id));
  const inWindow = (r: Row) => buffer != null && r.diff_min != null && r.diff_min <= buffer;
  const inside = rows.filter(inWindow);
  return <>
    {data.kind === "switch_window" && <div className={block}>
      <div className={wrap}><b>开关灯缓冲</b>{data.presets.map(m => <button type="button" key={m}
        className={pill} aria-pressed={m === buffer} onClick={() => setBuffer(m)}>±{m} 分钟</button>)}</div>
      <p>缓冲时间内可消除 <b className={green}>{new Set(inside.map(r => r.rtu_code)).size} 座箱 / {inside.length} 条</b>，
        超过缓冲时间或时间不明，保留人工核查 <b className={warning}>{rows.length - inside.length} 条</b>。修改缓冲时间也会影响已确认的配电箱。</p>
    </div>}
    {data.boxes.filter(box => box.event_ids.some(id => seen.has(id))).map(box => {
      const events = box.event_ids.flatMap(id => byId.get(id) ?? []);
      const count = events.filter(inWindow).length;
      const timed = "window_label" in box;
      const over = timed ? box.alarm_count - count : 0;
      return <article className={cn(block, over > 0 && "border-orange-500/40")} key={box.rtu_code}
        data-testid={"noise-box-" + box.rtu_code}>
        <header className={between}><strong className="text-sm">{box.cabinet_name}（{box.rtu_code}）</strong>
          <span>{box.road}</span><Progress done={box.resolved_count} total={box.alarm_count} /></header>
        {timed ? <>
          <p className="font-semibold">{box.window_label}，偏差 {box.max_diff_min == null ? "待核实"
            : (box.min_diff_min === box.max_diff_min ? box.max_diff_min : box.min_diff_min + "~" + box.max_diff_min) + " 分钟"} / {box.alarm_count} 条</p>
          {over > 0 && <b className={warning}>超过缓冲时间或时间不明，保留人工核查 {over} 条，暂不过滤</b>}
          <p>{box.evidence_summary}</p><p className="text-muted-foreground">{box.recommendation}</p>
        </> : <>
          {(box.batches ?? [{ ...box, count: box.lamp_count }]).map(batch =>
            <div key={batch.shutoff_time + batch.plan_ref}>
              <p className="font-bold text-primary">提前 {batch.early_min} 分钟拉闸 / 同分钟报 {batch.count} 盏</p>
              <p>实际断电 {batch.shutoff_time}，{batch.plan_ref}</p>
            </div>)}
          <p>{box.action_note}</p>
        </>}
        <div className={cn(wrap, "justify-end")}>
          <Button size="sm" variant="outline" onClick={() => locate({ cabinet_code: box.rtu_code, scope_mode: "cabinet" })}>定位</Button>
          <Button size="sm" className={action} variant={box.applied ? "outline" : "default"}
            disabled={disabled || (timed && !count && !box.applied)}
            onClick={() => void change(box.applied, { box_codes: [box.rtu_code], ...(timed && !box.applied && { buffer_min: buffer }) })}>
            {box.applied ? "撤销此箱" : timed ? `确认过滤此箱（${count} 条）` : `确认此箱提前拉闸（${box.alarm_count} 条）`}
          </Button>
        </div>
        <details>
          <summary className="cursor-pointer font-medium text-primary">{timed ? `查看 ${events.length} 条明细` : `展开 ${box.lamp_count} 盏灯明细`}</summary>
          {events.map(r => <div key={r.event_id} className={cn(between, "border-t py-2")}>
            <div className="min-w-0 flex-1 basis-60"><b>{r.title}</b>
              <p>{timed ? r.evidence : `${r.shutoff_time} 断电，提前 ${r.early_min} 分钟`}</p>
            </div>
            <div className={wrap}>{shortcuts(r)}</div>
          </div>)}
        </details>
      </article>;
    })}
    {data.kind === "switch_window" && <Button size="sm" className={action} disabled={disabled || !inside.length}
      onClick={() => void change(false, { buffer_min: buffer })}>按 ±{buffer} 分钟一键处理缓冲时间内的全部告警</Button>}
  </>;
}
