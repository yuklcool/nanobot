import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import { hasValidCoord } from "./map-geometry";
import type { CreateRepair, PatrolPoint } from "./types";

export type PatrolTarget = { pole_code: string; hours?: 24 | 48; event?: string; effect?: string };
type Arm = {
  alone_lamp_id: string; effect: string; rated_w: number | null;
  lamp_type_name?: string | null; undercurrent_a?: number | null; points: PatrolPoint[];
};
type Alarm = {
  alarm_id: string; event_id: string | null; archivable: boolean; alone_lamp_id: string | null;
  name: string; effect: string; historical: boolean; non_current?: boolean; first_at: string; last_at: string;
  cleared_at?: string; pending_days: number | null;
  trigger_snapshot: string; refresh_snapshot: string; clear_snapshot?: string;
  trigger_rule?: string | null; threshold_a?: number | null;
  nearest_point_ts: string | null; tag: string; reason: string;
  trigger_points: PatrolPoint[];
};
export type PatrolData = {
  pole_code: string; road: string; cabinet_code: string; cabinet_name: string; rtu_code: string;
  lng?: number; lat?: number; hours: number; arms: Arm[]; alarms: Alarm[]; past_alarms: Alarm[];
  verdict_tone: "ok" | "warn" | "err"; verdict_text: string;
};

const value = (n: number | null, unit = "") => n == null ? "缺测" : n + unit;
const time = (date: string) => Date.parse(date.replace(" ", "T") + "+08:00");
const factor = (p: PatrolPoint) => p.power_factor?.toFixed(2) ?? "-";
const switchText = (p: PatrolPoint) => p.switch_on == null ? "未知" : p.switch_on ? "开" : "关";
const pill = "rounded-md border border-border px-2 py-1.5 hover:bg-muted aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-primary";

function Trace({ points, index, rated, events, select }: {
  points: PatrolPoint[]; index: number; rated: number | null; events: Alarm[]; select: (i: number) => void;
}) {
  const stamps = points.map(p => time(p.cop_date));
  const ticks = [...new Set(events.flatMap(a => [a.first_at, a.last_at]).filter(Boolean).map(time))]
    .filter(t => t >= stamps[0] - 1800000 && t <= stamps[stamps.length - 1] + 1800000);
  const clearTicks = [...new Set(events.flatMap(a => [a.cleared_at]).filter((s): s is string => Boolean(s)).map(time))]
    .filter(t => t >= stamps[0] - 1800000 && t <= stamps[stamps.length - 1] + 1800000);
  const start = Math.min(stamps[0], ...ticks, ...clearTicks);
  const end = Math.max(stamps[stamps.length - 1], ...ticks, ...clearTicks);
  const peak = Math.max(1, rated ?? 0, ...points.map(p => p.active_w ?? 0));
  const x = (t: number) => end === start ? 300 : 10 + 580 * (t - start) / (end - start);
  const y = (v: number, max: number) => 170 - 150 * v / max;
  const point = points[index];

  // Break both traces at missing data and overnight gaps. A zero is a real observation.
  function segments(key: "dimming" | "active_w") {
    const paths: number[][] = [];
    points.forEach((p, i) => {
      if (p[key] == null) return;
      if (points[i - 1]?.[key] == null || stamps[i] - stamps[i - 1] > 30 * 60000) paths.push([]);
      paths[paths.length - 1].push(i);
    });
    const watts = key === "active_w";
    return paths.map(ids => {
      const line = ids.map(i => x(stamps[i]) + "," + y(points[i][key]!, watts ? peak : 100)).join(" ");
      return <g key={ids[0]} className={watts ? "text-blue-600 dark:text-blue-400" : "text-violet-600 dark:text-violet-400"}>
        {watts && <polygon points={x(stamps[ids[0]]) + ",170 " + line + " " + x(stamps[ids[ids.length - 1]]) + ",170"}
          fill="currentColor" opacity=".12" />}
        <polyline points={line} stroke="currentColor" fill="none" strokeWidth="2.5" strokeDasharray={watts ? undefined : "7 5"} />
        {ids.filter(i => ids.length === 1 || i === index || points[i].event_kind !== "normal").map(i =>
          <circle key={i} cx={x(stamps[i])} cy={y(points[i][key]!, watts ? peak : 100)} r={index === i ? 5 : 3} fill="currentColor" />)}
      </g>;
    });
  }

  return (
    <div className="space-y-1.5" data-testid="patrol-plot">
      <div className="flex flex-wrap justify-between gap-1 text-[11px]">
        <span className="text-blue-700 dark:text-blue-300">实线 功率 0 至 {peak}W</span>
        <span className="text-violet-700 dark:text-violet-300">虚线 调光 0 至 100%</span>
        {!!rated && <span>灰线 额定 {rated}W</span>}
        {ticks.length > 0 && <span className="text-destructive">红线 告警触发或刷新</span>}
        {clearTicks.length > 0 && <span className="text-emerald-700 dark:text-emerald-300">绿线 自动消警</span>}
      </div>
      <svg viewBox="0 0 600 180" className="h-40 w-full cursor-crosshair touch-pan-y rounded-md bg-muted/40"
        preserveAspectRatio="none" aria-label="巡测功率与调光曲线" role="img"
        onPointerMove={e => {
          const box = e.currentTarget.getBoundingClientRect();
          const pos = (e.clientX - box.left) * 600 / box.width;
          select(stamps.reduce((best, t, i) => Math.abs(x(t) - pos) < Math.abs(x(stamps[best]) - pos) ? i : best, 0));
        }}>
        {[20, 95, 170].map(h => <line key={h} x1="10" x2="590" y1={h} y2={h} stroke="currentColor" opacity=".1" />)}
        {!!rated && <line x1="10" x2="590" y1={y(rated, peak)} y2={y(rated, peak)} stroke="currentColor" className="text-muted-foreground" />}
        {segments("active_w")}{segments("dimming")}
        {ticks.map(t =>
          <line key={t} x1={x(t)} x2={x(t)} y1="4" y2="170" className="text-destructive" stroke="currentColor" strokeDasharray="5 4" strokeWidth="2" />)}
        {clearTicks.map(t =>
          <line key={"clr-" + t} x1={x(t)} x2={x(t)} y1="4" y2="170" className="text-emerald-600 dark:text-emerald-400" stroke="currentColor" strokeDasharray="4 3" strokeWidth="2" />)}
        <line x1={x(stamps[index])} x2={x(stamps[index])} y1="5" y2="170" stroke="currentColor" opacity=".65" />
      </svg>
      <div className="flex justify-between text-[11px] text-muted-foreground">
        <span>{points[0].cop_date.slice(5, 16)}</span><span>{points[points.length - 1].cop_date.slice(5, 16)}</span>
      </div>
      <input type="range" aria-label="逐点查看巡测" className="block w-full accent-primary" min={0} max={points.length - 1}
        value={index} onChange={e => select(Number(e.target.value))} />
      <div className="rounded-lg bg-muted p-2" data-testid="patrol-cursor">
        <div className="flex flex-wrap justify-between gap-1 font-semibold">
          {point.cop_date} <span className={point.event_kind === "alarm" ? "text-destructive" : "text-primary"}>{point.event_tag || "常规巡测"}</span>
        </div>
        <div className="mt-1 grid grid-cols-2 gap-y-1 sm:grid-cols-3">
          <span>功率 {value(point.active_w, "W")}</span><span>调光 {value(point.dimming, "%")}</span>
          <span>电压 {value(point.voltage_v, "V")}</span><span>电流 {value(point.current_a, "A")}</span>
          <span>功率因数 {factor(point)}</span><span>开关 {switchText(point)}</span>
        </div>
      </div>
    </div>
  );
}

function Verification({ data, target, archive, busy, repair }: {
  data: PatrolData; target: PatrolTarget; archive: (ids: string[]) => void; busy: boolean; repair: () => void;
}) {
  const events = [...data.alarms, ...data.past_alarms];
  const requested = events.find(a => (a.event_id === target.event || a.name === target.event)
    && (!target.effect || a.effect === target.effect));
  const initial = requested ?? (target.event ? undefined : data.alarms[0]);
  const [alarm, setAlarm] = useState(initial);
  const [armId, setArmId] = useState(initial?.alone_lamp_id ?? data.arms[0]?.alone_lamp_id);
  const [stamp, setStamp] = useState(initial?.nearest_point_ts);
  const [old, setOld] = useState(Boolean(initial?.trigger_points.some(p => p.cop_date === initial.nearest_point_ts)));
  const [onlyEvents, setOnlyEvents] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const chart = useRef<HTMLElement>(null);
  const arm = data.arms.find(a => a.alone_lamp_id === armId);
  const points = old && alarm ? alarm.trigger_points : arm?.points ?? [];
  const cursor = points.findIndex(p => p.cop_date === stamp);
  const related = events.filter(a => a.alone_lamp_id === armId);
  const archiveIds = data.alarms.flatMap(a => a.archivable && a.event_id ? [a.event_id] : []);
  const visible = onlyEvents ? points.filter(p => p.event_kind !== "normal") : points;

  function locate(a: Alarm, trigger = false) {
    const past = trigger || a.trigger_points.some(p => p.cop_date === a.nearest_point_ts);
    setAlarm(a);
    setOld(past);
    setArmId(a.alone_lamp_id ?? "");
    setStamp(past ? a.trigger_points.reduce((best, p) => Math.abs(time(p.cop_date) - time(a.first_at))
      < Math.abs(time(best.cop_date) - time(a.first_at)) ? p : best).cop_date : a.nearest_point_ts);
    chart.current?.scrollIntoView?.({ block: "nearest" });
  }

  function card(a: Alarm) {
    const selected = alarm === a;
    return (
      <article key={a.alarm_id} className={cn("rounded-lg border", selected ? "border-primary bg-primary/5" : "border-border")}>
        <button type="button" className="block w-full space-y-1 break-words p-2.5 text-left hover:bg-muted/60"
          aria-pressed={selected} onClick={() => locate(a)}>
          <span className="flex flex-wrap items-center gap-1.5">
            <strong className={a.historical ? "" : a.non_current ? "text-orange-700 dark:text-orange-300" : "text-destructive"}>{a.name}</strong>{a.effect}
            {a.non_current && (
              <span className="rounded bg-orange-500/15 px-1.5 py-0.5 text-[11px] font-medium text-orange-800 dark:text-orange-200">
                非当前（未解除）
              </span>
            )}
            {a.historical && (
              <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300">
                已解除
              </span>
            )}
            {a.pending_days != null && <span>{a.pending_days ? "持续 " + a.pending_days + " 天" : "不足 1 天"}</span>}
            <span className="ml-auto rounded bg-muted px-1.5 py-0.5 font-medium">{a.tag}</span>
          </span>
          <span className="block text-muted-foreground">
            首次 {a.first_at || "未知"} / 刷新 {a.last_at || "未知"}{a.cleared_at ? " / 解除 " + a.cleared_at : ""}
          </span>
          <span className="block">触发附近 {a.trigger_snapshot}</span>
          {a.last_at && a.last_at !== a.first_at && <span className="block">刷新附近 {a.refresh_snapshot}</span>}
          {a.cleared_at && a.clear_snapshot && (
            <span className="block text-emerald-700 dark:text-emerald-300">解除附近 {a.clear_snapshot}</span>
          )}
          {a.trigger_rule && <span className="block leading-relaxed">
            <strong className="text-primary">触发条件</strong> {a.trigger_rule}
          </span>}
          <span className="block font-medium">{a.reason}</span>
        </button>
        {a.trigger_points.length > 0 && <button type="button" className="px-2.5 pb-2 text-primary hover:underline"
          onClick={() => locate(a, true)}>查看首次触发前后 30 分钟</button>}
      </article>
    );
  }

  return <>
    <section className="space-y-2">
      <h3 className="font-semibold">① 未消告警触发时刻对照（{data.alarms.length} 条）</h3>
      {target.event && !requested && <p>指定告警已不在本次记录中，请核对时间范围或归档状态。</p>}
      {data.alarms.map(card)}
      {!data.alarms.length && <p className="text-muted-foreground">该杆暂无未消告警</p>}
      {data.past_alarms.length > 0 && <><p className="text-muted-foreground">本时段已解除历史记录</p>{data.past_alarms.map(card)}</>}
    </section>
    <section ref={chart} className="space-y-2">
      <h3 className="font-semibold">② {old ? "首次触发附近" : "近 " + data.hours + " 小时"}分臂巡测曲线</h3>
      <div className="flex flex-wrap gap-1">
        {data.arms.map((a, i) => <button type="button" key={a.alone_lamp_id || i} className={pill}
          aria-pressed={!old && arm === a} onClick={() => { setArmId(a.alone_lamp_id); setAlarm(undefined); setOld(false); setStamp(null); }}>
          {old && arm === a && "返回近 " + data.hours + " 小时 "}{a.effect}
          {data.arms.filter(b => b.effect === a.effect).length > 1 && " " + (i + 1)}
        </button>)}
      </div>
      {alarm && cursor < 0 && <p className="text-muted-foreground">未匹配到对应采样，不能据此判断告警时的亮灭。</p>}
      {arm && points.length > 0 ? <Trace points={points} index={cursor < 0 ? points.length - 1 : cursor} rated={arm.rated_w}
        events={related} select={i => setStamp(points[i].cop_date)} /> : <p>暂无对应巡测记录</p>}
    </section>
    <section className="space-y-2">
      <h3 className="font-semibold">③ 原始巡测记录明细表</h3>
      <div className="flex flex-wrap gap-1">
        <button type="button" className={pill} aria-pressed={!onlyEvents} onClick={() => setOnlyEvents(false)}>全部采样 ({points.length})</button>
        <button type="button" className={pill} aria-pressed={onlyEvents} onClick={() => setOnlyEvents(true)}>仅调光切换与告警点</button>
      </div>
      <div className="max-h-64 overflow-y-auto rounded-lg border border-border">
        <table className="w-full table-fixed text-center text-[11px]">
          <thead className="sticky top-0 bg-muted">
            <tr>{["时间", "开关/调光", "电压/电流", "功率 / PF", "事件标记"].map(h => <th className="py-2" key={h}>{h}</th>)}</tr>
          </thead>
          <tbody>{visible.map(p => <tr key={p.cop_date} className={cn("border-t border-border", p.cop_date === stamp && "bg-primary/10")}>
            <td><button type="button" className="py-1.5 hover:underline" onClick={() => setStamp(p.cop_date)}>
              {p.cop_date.slice(5, 10)}<br />{p.cop_date.slice(11)}
            </button></td>
            <td>{switchText(p)}<br />{value(p.dimming, "%")}</td>
            <td>{value(p.voltage_v, "V")}<br />{value(p.current_a, "A")}</td>
            <td className="tabular-nums">{value(p.active_w, "W")}<br />
              <span className={(p.active_w ?? 0) >= 5 && p.power_factor != null && p.power_factor < 0.5
                ? "font-semibold text-orange-700 dark:text-orange-300" : "text-muted-foreground"}>
                PF {factor(p)}
              </span>
            </td>
            <td className={p.event_kind === "alarm" ? "text-destructive" : "text-muted-foreground"}>{p.event_tag || "常规"}</td>
          </tr>)}</tbody>
        </table>
        {!visible.length && <p className="py-3 text-center text-muted-foreground">暂无匹配记录</p>}
      </div>
    </section>
    <footer className="sticky bottom-0 z-10 space-y-2 border-t border-border bg-card py-3">
      {confirm && <p>仅在本地归档该杆 {archiveIds.length} 条独立告警，现场记录不变。已核实均为误报？</p>}
      {archiveIds.length < data.alarms.length && <p>合并处置或只读告警请到告警台复核。</p>}
      <div className="flex flex-wrap gap-2">
        {!!archiveIds.length && <Button size="sm" type="button" variant="outline" disabled={busy}
          onClick={() => confirm ? archive(archiveIds) : setConfirm(true)}>{confirm ? "确认本地归档" : "确认误报并本地归档"}</Button>}
        {confirm ? <Button size="sm" type="button" variant="ghost" disabled={busy} onClick={() => setConfirm(false)}>取消</Button>
          : <Button size="sm" type="button" disabled={busy} onClick={repair}>建抢修单</Button>}
      </div>
    </footer>
  </>;
}

export function PolePatrolDrawer({ target, onLoad, onClose, onSendPrompt, onArchive, onRepair }: {
  target: PatrolTarget; onLoad: (code: string, hours: number) => Promise<PatrolData>;
  onClose: () => void; onSendPrompt: (prompt: string) => void; onRepair: CreateRepair;
  onArchive: (request: { event_ids: string[]; local_pole: string }) => Promise<unknown>;
}) {
  const [hours, setHours] = useState<number>(target.hours ?? 24);
  const [data, setData] = useState<PatrolData | null>(null);
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const attempt = useToastAttempt("smartlight-pole-patrol");
  const code = target.pole_code;

  useEffect(() => {
    let current = true;
    const load = attempt();
    void onLoad(code, hours).then(result => {
      if (!current) return;
      if (result?.pole_code !== code || result.hours !== hours || !Array.isArray(result.arms)) throw Error();
      setData(result);
    }).catch(() => {
      if (current) {
        setFailed(true);
        load.show?.({ tone: "error", message: "未取得该杆巡测，请重试。" });
      }
    });
    return () => { current = false; };
  }, [code, onLoad, hours, revision, attempt]);

  async function archive(event_ids: string[]) {
    const task = attempt();
    setBusy(true);
    try {
      await onArchive({ event_ids, local_pole: code });
      if (!task.current()) return;
      task.show?.({ tone: "success", message: "该杆告警已在本地归档" });
      setData(null);
      setRevision(r => r + 1);
    } catch {
      task.show?.({ tone: "error", message: "归档未确认，请重新核对该杆告警。" });
    } finally {
      setBusy(false);
    }
  }

  const summary = data && [data.verdict_text, ...data.alarms.map(a => a.name + (a.non_current ? "（非当前未解除）" : "") + " " + a.effect + "，触发附近 " + a.trigger_snapshot)].join(" ");
  return (
    <Sheet open onOpenChange={open => { if (!open) onClose(); }}>
      <SheetContent className="w-[calc(100vw-1rem)] gap-4 overflow-y-auto bg-card px-3 pt-4 pb-0 text-xs leading-relaxed tabular-nums sm:max-w-[660px] sm:px-5"
        data-testid="pole-patrol-drawer">
        <SheetTitle className="break-all pr-8 text-base">{code} / 单灯巡测与告警核验</SheetTitle>
        <SheetDescription className="text-xs">
          {data ? [data.road, data.cabinet_code ? "配电箱 " + data.cabinet_code : "未绑定配电箱", data.cabinet_name, "北京时间"].filter(Boolean).join(" / ")
            : failed ? "单灯巡测与告警" : "正在读取巡测与告警…"}
        </SheetDescription>
        <div className="flex flex-wrap items-center gap-1.5">
          {failed && <Button size="sm" onClick={() => { setFailed(false); setRevision(r => r + 1); }}>重新加载</Button>}
          {[24, 48].map(h => <button key={h} type="button" className={pill} aria-pressed={h === hours} disabled={busy || failed}
            onClick={() => { if (hours !== h) { setData(null); setHours(h); } }}>{h} 小时</button>)}
          {data && <Button size="sm" type="button" variant="outline" className="ml-auto text-xs" onClick={() => {
            onClose();
            onSendPrompt("请核验" + code + "近 " + hours + " 小时分臂巡测，区分首次告警和末次刷新，缺测不推断亮灭。"
              + summary + " 请给出现场核查建议。");
          }}>让小羲深度诊断此杆巡测</Button>}
        </div>
        {data && <>
          <section className={cn("rounded-lg border p-3", data.verdict_tone === "ok" ? "border-emerald-500/50 bg-emerald-500/10"
            : data.verdict_tone === "err" ? "border-destructive/50 bg-destructive/10" : "border-orange-500/50 bg-orange-500/10")}>
            <h3 className="mb-1 font-semibold">AI 同轴核验结论</h3>{data.verdict_text}
          </section>
          <Verification data={data} target={revision ? { pole_code: code } : target} archive={archive} busy={busy}
            repair={() => {
              onClose();
              onRepair({ source_kind: "pole", source_ref: code, title: code + " 巡测核验", pole_code: code,
                road: data.road, cabinet_code: data.rtu_code || data.cabinet_code,
                ...(data.lng && data.lat && hasValidCoord(data.lng, data.lat) ? { lng: data.lng, lat: data.lat } : {}),
                diagnosis: (summary ?? data.verdict_text).slice(0, 2000) });
            }} />
        </>}
      </SheetContent>
    </Sheet>
  );
}
