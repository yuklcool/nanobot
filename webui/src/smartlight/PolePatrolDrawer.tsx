import { useEffect, useMemo, useRef, useState } from "react";
import { Check, Copy, Download, MessageSquare, Wrench, Zap } from "@/icons";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { useCopyFeedback } from "@/hooks/useCopyFeedback";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import { hasValidCoord } from "./map-geometry";
import { triggerCsvDownload } from "./xlsx-download";
import type { CreateRepair, PatrolAlarm as Alarm, PatrolPoint } from "./types";

export type PatrolTarget = { pole_code: string; hours?: 24 | 48; event?: string; effect?: string };
type Arm = {
  alone_lamp_id: string; effect: string; rated_w: number | null;
  lamp_type_name?: string | null; undercurrent_a?: number | null; points: PatrolPoint[];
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
const pill = "rounded-lg border border-border/80 bg-card px-2.5 py-1.5 font-medium transition-colors hover:bg-accent aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:font-semibold aria-pressed:text-primary";

function exportPatrolCsv(code: string, effect: string, points: PatrolPoint[]) {
  triggerCsvDownload(code + "_监测记录.csv", [
    ["灯杆编号", "灯臂", "监测时间", "状态", "电压(V)", "电流(A)", "功率(W)", "功率因数", "调光(%)"],
    ...points.map(p => [
      code, effect, p.cop_date, switchText(p), p.voltage_v, p.current_a, p.active_w, p.power_factor, p.dimming,
    ]),
  ]);
}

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
    <div className="space-y-2 rounded-xl border border-border/75 bg-card p-3 shadow-sm" data-testid="patrol-plot">
      <div className="flex flex-wrap justify-between gap-1.5 text-[11px] font-medium">
        <span className="text-blue-700 dark:text-blue-300">实线 功率 0 至 {peak}W</span>
        <span className="text-violet-700 dark:text-violet-300">虚线 调光 0 至 100%</span>
        {!!rated && <span className="text-muted-foreground">灰线 额定 {rated}W</span>}
        {ticks.length > 0 && <span className="text-destructive">红线 告警触发或刷新</span>}
        {clearTicks.length > 0 && <span className="text-emerald-700 dark:text-emerald-300">绿线 自动消警</span>}
      </div>
      <div className="rounded-xl border border-border/60 bg-muted/25 p-1">
        <svg viewBox="0 0 600 180" className="h-40 w-full cursor-crosshair touch-pan-y rounded-lg"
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
          <line x1={x(stamps[index])} x2={x(stamps[index])} y1="5" y2="170" stroke="currentColor" className="text-primary" opacity=".75" />
        </svg>
      </div>
      <div className="flex justify-between font-mono text-[11px] text-muted-foreground">
        <span>{points[0].cop_date.slice(5, 16)}</span><span>{points[points.length - 1].cop_date.slice(5, 16)}</span>
      </div>
      <input type="range" aria-label="逐点查看巡测" className="block w-full accent-primary" min={0} max={points.length - 1}
        value={index} onChange={e => select(Number(e.target.value))} />
      <div className="rounded-xl border border-border/70 bg-muted/45 p-2.5" data-testid="patrol-cursor">
        <div className="flex flex-wrap items-center justify-between gap-1 border-b border-border/50 pb-1.5 font-semibold">
          <span className="font-mono text-foreground">{point.cop_date}</span>
          <span className={cn(
            "rounded-md px-2 py-0.5 text-[11px]",
            point.event_kind === "alarm" ? "bg-destructive/15 text-destructive" : "bg-primary/10 text-primary",
          )}>{point.event_tag || "常规巡测"}</span>
        </div>
        <div className="mt-1.5 grid grid-cols-2 gap-y-1 font-mono sm:grid-cols-3">
          <span>功率 {value(point.active_w, "W")}</span><span>调光 {value(point.dimming, "%")}</span>
          <span className={cn((point.voltage_v ?? 0) >= 300 && "font-semibold text-destructive")}>
            电压 {value(point.voltage_v, "V")}
          </span>
          <span>电流 {value(point.current_a, "A")}</span>
          <span>功率因数 {factor(point)}</span><span>开关 {switchText(point)}</span>
        </div>
      </div>
    </div>
  );
}

const isNonCurrent = (a: Alarm) => a.non_current || a.live_state === "non_current";
const lowTags = ["调光引起低电流", "有电但电流偏低", "功率因数偏低"];
const isLit = (p: PatrolPoint) => p.switch_on && (p.voltage_v ?? 0) > 100 && (p.active_w ?? 0) > 0;
const isOffSwitchPowered = (p: PatrolPoint) =>
  !isLit(p) && (p.voltage_v ?? 0) > 100 && (p.active_w ?? 0) >= 5 && (p.current_a ?? 0) > 0;

function headline(data: PatrolData) {
  const safety = [...new Set(data.alarms.filter(a => a.tag === "安全隐患").map(a => a.name))];
  if (safety.length) return "存在安全告警（" + safety[0] + (safety.length > 1 ? "等" : "") + "），请优先现场排查";
  const maxVolt = Math.max(0, ...data.arms.flatMap(a => a.points.map(p => p.voltage_v ?? 0)));
  if (maxVolt >= 300) return `实测最高电压达 ${maxVolt}V（接近 380V 线电压），请立即现场排查供电安全`;
  if (data.alarms.length) {
    if (data.alarms.every(a => lowTags.includes(a.tag))) {
      return data.arms.some(a => a.points.some(isLit))
        ? "巡测有亮灯记录，疑似调光或功率因数触发告警"
        : "疑似电流或功率因数触发告警，请核对亮灭";
    }
    return "存在 " + data.alarms.length + " 条未消告警，请结合时间轴核验";
  }
  if (!data.arms.length || data.arms.every(a => !a.points.length)) return "暂无巡测记录，亮灭待核";
  if (data.arms.some(a => !a.points.length)) return "部分灯臂缺少巡测，亮灭待核";
  if (data.arms.some(a => !a.points.some(isLit))) return "部分灯臂未见亮灯记录，请核验供电和灯具";
  if (data.verdict_tone === "err") return "巡测曾出现异常，请核对各灯臂的电压、电流和功率";
  const tailNoData = data.arms.some(a => {
    const tail = a.points.at(-1);
    return tail != null && tail.voltage_v == null && tail.current_a == null && tail.active_w == null && tail.dimming == null;
  });
  if (tailNoData) return "各臂均有亮灯记录，末次巡测无响应（当前无未消告警）";
  return data.arms.every(a => a.points.every(isLit))
    ? "巡测亮灯正常，当前无未消告警" : "各臂均有亮灯记录，当前无未消告警";
}

const dots = {
  danger: "bg-destructive", warning: "bg-orange-500", history: "bg-orange-400/60",
  clear: "bg-emerald-500", reading: "bg-blue-500",
};
type TimelineEntry = {
  at: string; armId: string | null; title: string; reading: string;
  tone: keyof typeof dots; priority: number; status?: string; alarm?: Alarm;
};

function snapshotReading(snapshot: string | undefined, pf: boolean, showVoltage = false) {
  const parts = snapshot?.split(" / ") ?? [];
  const voltPart = parts.find(part => /V$/.test(part));
  const extremeVolt = voltPart !== undefined && Number.parseFloat(voltPart) >= 300;
  const factor = pf && parts.find(part => part.startsWith("功率因数 "));
  if (factor) return extremeVolt ? `${voltPart} / ${factor}` : factor;
  const pattern = showVoltage || extremeVolt ? /[VAW%]$/ : /[AW%]$/;
  return parts.filter(part => pattern.test(part)).map(part => part.replace("调光 ", "")).join(" / ");
}

function alarmArm(arms: Arm[], alarm: Alarm) {
  if (alarm.alone_lamp_id) return arms.find(arm => arm.alone_lamp_id === alarm.alone_lamp_id);
  const matches = arms.filter(arm => alarm.effect && arm.effect === alarm.effect);
  return matches.length === 1 ? matches[0] : undefined;
}

const visibleNodes = 4;

function patrolTimeline(arm: Arm | undefined, alarms: Alarm[]) {
  // Keep simultaneous events individually selectable under one time marker per arm.
  const groups = new Map<number, TimelineEntry[]>();
  function add(entry: TimelineEntry) {
    const stamp = time(entry.at);
    const second = Number.isFinite(stamp) ? Math.floor(stamp / 1000) : Infinity;
    const rows = groups.get(second) ?? [];
    rows.push(entry);
    groups.set(second, rows);
  }

  for (const a of alarms) {
    const base = { alarm: a, armId: arm?.alone_lamp_id ?? null };
    const safety = a.tag === "安全隐患";
    const warning = isNonCurrent(a) || lowTags.includes(a.tag);
    const historical = a.historical || !!a.cleared_at;
    const status = historical ? "历史已解除" : safety ? "安全隐患" : isNonCurrent(a) ? "当前无新上报"
      : warning ? "疑似" + a.tag : "未消";
    const tone = historical ? "history" : safety || !warning ? "danger" : "warning";
    const pf = a.tag === "功率因数偏低";
    const showVoltage = a.name.includes("压") || a.name.includes("无电");
    add({ ...base, at: a.first_at, title: a.name + "触发", status, tone,
      reading: snapshotReading(a.trigger_snapshot, pf, showVoltage), priority: safety && !historical ? 0 : 1 });
    if (a.cleared_at) {
      add({ ...base, at: a.cleared_at, title: a.name + " 自动消警", tone: "clear",
        reading: snapshotReading(a.clear_snapshot, false, showVoltage), priority: 1 });
    } else if (!historical && !isNonCurrent(a) && (safety || !warning) && time(a.last_at) - time(a.first_at) >= 60000) {
      add({ ...base, at: a.last_at, title: a.name + "刷新", status, tone,
        reading: snapshotReading(a.refresh_snapshot, pf, showVoltage), priority: 3 });
    }
  }
  if (arm) {
    const first = arm.points.find(isLit);
    const last = arm.points.at(-1);
    const sample = (p: PatrolPoint, title: string) => {
      const noData = p.voltage_v == null && p.current_a == null && p.active_w == null && p.dimming == null;
      const lineHazard = (p.voltage_v ?? 0) >= 300;
      const reading = noData
        ? (p.event_tag || "缺测")
        : [
            lineHazard && p.voltage_v + "V",
            p.dimming != null && p.dimming + "%",
            p.active_w != null && p.active_w + "W",
          ].filter(Boolean).join(" / ");
      add({
        at: p.cop_date,
        armId: arm.alone_lamp_id,
        title,
        reading,
        tone: lineHazard ? "danger" : noData ? "warning" : "reading",
        status: lineHazard ? "电压高危" : undefined,
        priority: 2,
      });
    };
    if (first) {
      const firstHour = Number.parseInt(first.cop_date.slice(11, 13), 10);
      const isWindowMidNightStart = first === arm.points[0] && Number.isFinite(firstHour) && firstHour < 9;
      sample(first, isWindowMidNightStart ? "窗口首条亮灯" : "开灯记录");
    }
    const lastLit = [...arm.points].reverse().find(isLit);
    if (lastLit && lastLit !== first && lastLit !== last
      && ![...groups.values()].some(rows => rows[0].at.slice(0, 16) === lastLit.cop_date.slice(0, 16))) {
      sample(lastLit, "末次亮灯");
    }
    if (last && ![...groups.values()].some(rows => rows[0].at.slice(0, 16) === last.cop_date.slice(0, 16))) {
      sample(last, "末次巡测");
    }
  }
  const ordered = [...groups.entries()].sort(([a], [b]) => a - b);
  const priority = (rows: TimelineEntry[]) => Math.min(...rows.map(r => r.priority));
  // At equal priority retain the actual end of the night before intermediate readings.
  const last = ordered.at(-1)?.[0];
  const keyTimes = new Set([...ordered].sort(([ta, a], [tb, b]) =>
    priority(a) - priority(b) || Number(tb === last) - Number(ta === last),
  ).slice(0, visibleNodes).map(([second]) => second));
  return { ordered, keyTimes };
}

function ArmTimeline({ id, timeline, onEvent }: {
  id: string | number; timeline: ReturnType<typeof patrolTimeline>; onEvent: (entry: TimelineEntry) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const { ordered, keyTimes } = timeline;
  return (
    <div data-testid={"patrol-arm-timeline-" + id} className="border-t border-border/60 px-2.5 py-1.5">
      {!ordered.length && <p className="text-[11px] text-muted-foreground">暂无可核验的时间节点</p>}
      <ol className="space-y-0.5">
        {ordered.map(([second, rows]) => (expanded || keyTimes.has(second)) && (
          <li key={second} className="relative pl-3 before:absolute before:inset-y-0 before:left-1 before:w-px before:bg-border">
            {rows.map((entry, i) => <button key={i} type="button" onClick={() => onEvent(entry)}
              className="relative flex w-full items-baseline gap-2 rounded px-1 py-1 text-left text-[11px] hover:bg-muted focus-visible:bg-muted sm:text-xs">
              <span className={cn("absolute top-2.5 -left-3 size-2 rounded-full ring-2 ring-card", dots[entry.tone])} />
              <span className="w-[11ch] shrink-0 font-mono whitespace-nowrap text-muted-foreground">
                {i === 0 && (Number.isFinite(second)
                  ? <time dateTime={entry.at.replace(" ", "T")} title={entry.at}>{entry.at.slice(5, 16)}</time>
                  : "时间待核")}
              </span>
              <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-1.5 gap-y-0.5">
                <span className={cn("font-medium sm:min-w-28", entry.tone === "clear" && "text-emerald-700 dark:text-emerald-300")}>{entry.title}</span>
                <span className={cn("font-mono", entry.status === "电压高危" ? "font-semibold text-destructive" : "text-muted-foreground")}>
                  {entry.reading}
                </span>
                {entry.alarm?.report_first_at && entry.at === entry.alarm.first_at && (
                  <span className="rounded bg-muted px-1 text-[11px] text-muted-foreground">
                    最早记录于 {entry.alarm.report_first_at.slice(5, 10)}
                  </span>
                )}
                {entry.status && <span className={cn("rounded px-1 font-medium sm:ml-auto sm:text-[11px]",
                  entry.tone === "danger" ? "bg-destructive/10 text-destructive"
                    : entry.tone === "history" ? "bg-muted text-muted-foreground"
                    : "bg-orange-500/10 text-orange-800 dark:text-orange-300")}>{entry.status}</span>}
              </span>
            </button>)}
          </li>
        ))}
      </ol>
      {ordered.length > visibleNodes && <button type="button" className="mt-1 text-[11px] font-medium text-primary hover:underline"
        aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        {expanded ? "收起" : "展开全部 " + ordered.length + " 个节点"}
      </button>}
    </div>
  );
}

function VisualSummary({ data, armId, onArm, onEvent }: {
  data: PatrolData; armId?: string | null; onArm: (arm: Arm) => void; onEvent: (entry: TimelineEntry) => void;
}) {
  const [showText, setShowText] = useState(false);
  const { timelines, unmatched } = useMemo(() => {
    const grouped = new Map<Arm | undefined, Alarm[]>();
    for (const alarm of [...data.alarms, ...data.past_alarms]) {
      const arm = alarmArm(data.arms, alarm);
      const alarms = grouped.get(arm) ?? [];
      alarms.push(alarm);
      grouped.set(arm, alarms);
    }
    const other = grouped.get(undefined);
    return {
      timelines: data.arms.map(arm => patrolTimeline(arm, grouped.get(arm) ?? [])),
      unmatched: other && patrolTimeline(undefined, other),
    };
  }, [data]);
  const nonCurrent = data.alarms.filter(isNonCurrent).length;
  return (
    <section data-testid="patrol-visual-summary" className="space-y-2.5">
      <div className={cn("flex flex-wrap items-center gap-x-2 gap-y-1 rounded-xl border border-l-4 px-3 py-2.5 shadow-sm",
        data.verdict_tone === "err" ? "border-destructive/40 border-l-destructive bg-destructive/5"
          : data.verdict_tone === "warn" ? "border-orange-500/40 border-l-orange-500 bg-orange-500/5" : "border-emerald-500/40 border-l-emerald-500 bg-emerald-500/5")}>
        <h3 className="font-bold text-foreground">AI 综合核查结论</h3>
        <span className="order-last w-full font-medium text-foreground sm:order-none sm:w-auto">{headline(data)}</span>
        <span className="ml-auto flex flex-wrap gap-1 text-[11px] font-medium">
          <span className="rounded-md border border-border/60 bg-card px-2 py-0.5">未解除 {data.alarms.length}{nonCurrent > 0 && "（其中无新上报 " + nonCurrent + "）"}</span>
          {data.past_alarms.length > 0 && <span className="rounded-md bg-emerald-500/15 px-2 py-0.5 text-emerald-800 dark:text-emerald-300">
            已解除 {data.past_alarms.length}
          </span>}
        </span>
      </div>
      <div data-testid="patrol-event-timeline" className="space-y-2">
        {data.arms.map((arm, i) => {
          const lit = arm.points.filter(isLit).length;
          const offPowered = arm.points.filter(isOffSwitchPowered).length;
          const total = arm.points.length;
          const showOffPowered = total > 0 && lit === 0 && offPowered > 0;
          const barRatio = total ? (showOffPowered ? offPowered : lit) / total * 100 : 0;
          const levels: number[] = [];
          for (const p of arm.points) {
            if (p.dimming != null && levels.at(-1) !== p.dimming) levels.push(p.dimming);
          }
          const id = arm.alone_lamp_id || i;
          return <div key={id} className={cn("overflow-hidden rounded-xl border transition-colors",
            armId === arm.alone_lamp_id ? "border-primary/60 bg-primary/[0.04] shadow-sm" : "border-border/80 bg-card")}>
            <button type="button" aria-pressed={armId === arm.alone_lamp_id} onClick={() => onArm(arm)}
              className="block w-full px-3 py-2.5 text-left transition-colors hover:bg-muted/45">
              <span className="flex items-center gap-2">
                <strong className="text-foreground">{arm.effect} {arm.rated_w != null && arm.rated_w > 0 && arm.rated_w + "W"}</strong>
                <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted" aria-hidden>
                  <span className={cn("block h-full rounded-full transition-all",
                    showOffPowered ? "bg-orange-500" : lit === total ? "bg-emerald-500" : "bg-blue-500")}
                    style={{ width: barRatio + "%" }} />
                </span>
                <span className="text-[11px] font-medium text-foreground">
                  {total
                    ? showOffPowered
                      ? `带载 ${offPowered}（开关位关） / 共 ${total} 次巡测`
                      : `亮灯 ${lit} / 共 ${total} 次巡测`
                    : "暂无巡测"}
                </span>
              </span>
              {levels.length > 0 && <span className="mt-1.5 flex flex-wrap items-center gap-1 text-[11px] text-muted-foreground">
                调光{levels.map((level, index) => <span key={index} className="inline-flex items-center gap-1">
                  {index > 0 && "→"}<span className="rounded bg-muted px-1.5 py-0.5 font-mono text-foreground">{levels.length === 1 && "恒定 "}{level}%</span>
                </span>)}
              </span>}
            </button>
            <ArmTimeline id={id} timeline={timelines[i]} onEvent={onEvent} />
          </div>;
        })}
        {unmatched && <div className="rounded-xl border border-border/80 bg-card">
          <h4 className="px-3 py-2 font-semibold">其他未匹配灯臂事件</h4>
          <ArmTimeline id="unmatched" timeline={unmatched} onEvent={onEvent} />
        </div>}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-1 text-[11px]">
        <span className="text-muted-foreground">点击灯臂或时间节点可联动下方曲线</span>
        {data.verdict_text && <button type="button" aria-expanded={showText} className="ml-auto font-medium text-primary hover:underline"
          onClick={() => setShowText(!showText)}>{showText ? "收起文字版结论" : "查看文字版结论"}</button>}
      </div>
      {showText && <p className="rounded-lg border border-border/60 bg-muted/25 p-2.5 text-muted-foreground">{data.verdict_text}</p>}
    </section>
  );
}

function Verification({ data, target, archive, busy, repair }: {
  data: PatrolData; target: PatrolTarget; archive: (ids: string[]) => void; busy: boolean; repair: () => void;
}) {
  const events = [...data.alarms, ...data.past_alarms];
  const requested = events.find(a => target.event
    && (a.event_id === target.event || a.live_event_id === target.event || a.name === target.event)
    && (!target.effect || a.effect === target.effect));
  const initial = requested ?? (target.event ? undefined : data.alarms[0]);
  const [alarm, setAlarm] = useState(initial);
  const [armId, setArmId] = useState(() =>
    (initial ? alarmArm(data.arms, initial) : data.arms[0])?.alone_lamp_id);
  const [stamp, setStamp] = useState(initial?.nearest_point_ts);
  const [old, setOld] = useState(Boolean(initial?.trigger_points.some(p => p.cop_date === initial.nearest_point_ts)));
  const [onlyEvents, setOnlyEvents] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const chart = useRef<HTMLElement>(null);
  const arm = data.arms.find(a => a.alone_lamp_id === armId);
  const points = old && alarm ? alarm.trigger_points : arm?.points ?? [];
  const cursor = points.findIndex(p => p.cop_date === stamp);
  const pointIndex = cursor < 0 && !alarm ? points.length - 1 : cursor;
  const point = points[pointIndex];
  const { copied, copy } = useCopyFeedback([
    `【单灯巡测核查】${data.pole_code}（${data.road || "道路待核"} / ${data.cabinet_code ? "配电箱 " + data.cabinet_code : "未绑定配电箱"}）`,
    `结论：${data.verdict_text || headline(data)}`,
    arm && point ? `${arm.effect}（额定 ${value(arm.rated_w, "W")}）：${point.cop_date} 状态${switchText(point)}，`
      + `${value(point.voltage_v, "V")} / ${value(point.current_a, "A")} / ${value(point.active_w, "W")} / PF ${factor(point)} / 调光 ${value(point.dimming, "%")}` : "",
    `当前告警：${data.alarms.map(a => a.name).join("、") || "无"}`,
  ].filter(Boolean).join("\n"));
  const related = events.filter(a => alarmArm(data.arms, a) === arm);
  const archiveIds = data.alarms.flatMap(a => a.archivable && a.event_id ? [a.event_id] : []);
  const visible = onlyEvents ? points.filter(p => p.event_kind !== "normal") : points;

  function showChart() {
    requestAnimationFrame(() => chart.current?.scrollIntoView?.({ block: "start", behavior: "smooth" }));
  }

  function selectArm(id: string, at: string | null = null) {
    setArmId(id);
    setAlarm(undefined);
    setOld(false);
    setStamp(at);
  }

  function locate(a: Alarm, at?: string) {
    const past = at ? at === a.first_at && a.trigger_points.length > 0
      : a.trigger_points.some(p => p.cop_date === a.nearest_point_ts);
    setAlarm(a);
    setOld(past);
    const matched = alarmArm(data.arms, a);
    setArmId(matched?.alone_lamp_id);
    if (at) {
      const samples = past ? a.trigger_points : matched?.points;
      // Match the server's 30-minute radius, never substituting a refresh for an old trigger.
      const distance = (p: PatrolPoint) => Math.abs(time(p.cop_date) - time(at));
      const nearest = samples?.reduce<PatrolPoint | undefined>((best, p) => !best || distance(p) < distance(best) ? p : best, undefined);
      setStamp(nearest && distance(nearest) <= 30 * 60000 ? nearest.cop_date : null);
    } else {
      setStamp(a.nearest_point_ts);
    }
    showChart();
  }

  function card(a: Alarm) {
    const selected = alarm === a;
    // The first sentence repeats the current rule. Keep the follow-up advice or clearance evidence.
    const reason = a.trigger_rule && (a.tag === "调光引起低电流" || a.tag === "有电但电流偏低")
      ? a.reason.replace(/^[^。]*现行欠流阈值[^。]*。(?=.)/, first =>
        first.includes("已高于") ? "告警时附近电流已高于现行阈值。" : "") : a.reason;
    return (
      <article key={a.alarm_id} className={cn("rounded-lg border",
        selected ? "border-primary bg-primary/5" : a.historical ? "border-border/50" : "border-border")}>
        <button type="button" className={cn("block w-full space-y-1 break-words px-2.5 text-left hover:bg-muted/60",
          a.historical ? "py-1.5 text-[11px]" : "py-2")}
          aria-pressed={selected} onClick={() => locate(a)}>
          <span className="flex flex-wrap items-center gap-1.5">
            <strong className={a.historical ? "" : isNonCurrent(a) ? "text-orange-700 dark:text-orange-300" : "text-destructive"}>{a.name}</strong>{a.effect}
            {isNonCurrent(a) && (
              <span className="rounded bg-orange-500/15 px-1.5 py-0.5 text-[11px] font-medium text-orange-800 dark:text-orange-200">
                当前无新上报（仍未解除）
              </span>
            )}
            {a.source_mode === "report_only" && (
              <span className="rounded bg-muted px-1.5 text-[11px] text-muted-foreground">仅报表中未解除</span>
            )}
            {a.historical && (
              <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300">
                已解除
              </span>
            )}
            {a.pending_days != null && <span>{a.source_mode === "both" && "本轮"}{a.pending_days ? "持续 " + a.pending_days + " 天" : "不足 1 天"}</span>}
            <span className="ml-auto rounded bg-muted px-1.5 py-0.5 font-medium">{a.tag}</span>
          </span>
          <span className="block space-y-0.5 rounded-md bg-muted/40 px-2 py-1 font-mono text-[11px] leading-4 tabular-nums">
            {a.report_first_at ? <>
              <span className="block font-medium">本轮首次 {a.first_at} / 刷新 {a.last_at || "未知"}</span>
              <span className="block text-muted-foreground">
                最早告警时间 {a.report_first_at}（报表一直未解除{a.report_pending_days != null && "，累计 " + a.report_pending_days + " 天"}）
              </span>
            </> : (
              <span className="block text-muted-foreground">
                首次 {a.first_at || "未知"} / 刷新 {a.last_at || "未知"}{a.cleared_at ? " / 解除 " + a.cleared_at : ""}
              </span>
            )}
            <span className="block">告警时附近 {a.trigger_snapshot}</span>
            {a.last_at && a.last_at !== a.first_at && <span className="block">刷新时附近 {a.refresh_snapshot}</span>}
            {a.cleared_at && a.clear_snapshot && (
              <span className="block text-emerald-700 dark:text-emerald-300">解除时附近 {a.clear_snapshot}</span>
            )}
          </span>
          {a.trigger_rule && <span className="block leading-relaxed">
            <strong className="text-primary">触发条件</strong> {a.trigger_rule}
          </span>}
          <span className="block font-medium">{reason}</span>
        </button>
        {a.trigger_points.length > 0 && <button type="button" className="px-2.5 pb-2 text-primary hover:underline"
          onClick={() => locate(a, a.first_at)}>查看首次触发前后 30 分钟</button>}
      </article>
    );
  }

  return <>
    <VisualSummary data={data} armId={armId} onArm={a => { selectArm(a.alone_lamp_id); showChart(); }}
      onEvent={entry => {
        if (entry.alarm) locate(entry.alarm, entry.at);
        else if (entry.armId) { selectArm(entry.armId, entry.at); showChart(); }
      }} />
    <section className="space-y-2">
      <h3 className="font-semibold">① 未解除告警时间对照（{data.alarms.length} 条）</h3>
      {target.event && !requested && <p>指定告警已不在本次记录中，请核对时间范围或归档状态。</p>}
      {data.alarms.map(card)}
      {!data.alarms.length && <p className="text-muted-foreground">该杆暂无未消告警</p>}
      {data.past_alarms.length > 0 && <><p className="text-muted-foreground">本时段已解除历史记录</p>{data.past_alarms.map(card)}</>}
    </section>
    <section ref={chart} className="scroll-mt-3 space-y-2">
      <h3 className="font-semibold">② {old ? "首次告警时附近" : "近 " + data.hours + " 小时"}分臂巡测曲线</h3>
      <div className="flex flex-wrap gap-1">
        {data.arms.map((a, i) => <button type="button" key={a.alone_lamp_id || i} className={pill}
          aria-pressed={!old && arm === a} onClick={() => selectArm(a.alone_lamp_id)}>
          {old && arm === a && "返回近 " + data.hours + " 小时 "}{a.effect}
          {data.arms.filter(b => b.effect === a.effect).length > 1 && " " + (i + 1)}
        </button>)}
      </div>
      {alarm && cursor < 0 && <p className="text-muted-foreground">未匹配到对应采样，不能据此判断告警时的亮灭。请选择灯臂查看全部巡测。</p>}
      {arm && point ? <Trace points={points} index={pointIndex} rated={arm.rated_w}
        events={related} select={i => setStamp(points[i].cop_date)} /> : !alarm && <p>暂无对应巡测记录</p>}
    </section>
    <section className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <h3 className="font-bold text-foreground">③ 监测记录明细表</h3>
        <div className="flex flex-wrap gap-1.5">
          <button type="button" data-testid="patrol-copy-summary" className={cn(pill, "inline-flex items-center gap-1")} onClick={copy}>
            {copied ? <Check className="size-3 text-emerald-600" aria-hidden /> : <Copy className="size-3 text-primary" aria-hidden />}
            {copied ? "已复制" : "复制核查摘要"}
          </button>
          {points.length > 0 && <button type="button" data-testid="patrol-export-csv" className={cn(pill, "inline-flex items-center gap-1")}
            title="导出当前灯臂在所选时段的全部采样"
            onClick={() => exportPatrolCsv(data.pole_code, arm?.effect || alarm?.effect || "待核实", points)}>
            <Download className="size-3" aria-hidden />
            导出监测 CSV
          </button>}
        </div>
      </div>
      <div className="inline-flex flex-wrap gap-1 rounded-xl border border-border/60 bg-muted/60 p-1">
        <button type="button" className={cn("rounded-lg px-2.5 py-1 font-medium transition-all", !onlyEvents ? "bg-primary font-semibold text-primary-foreground shadow-sm" : "text-muted-foreground hover:text-foreground")} aria-pressed={!onlyEvents} onClick={() => setOnlyEvents(false)}>全部采样 ({points.length})</button>
        <button type="button" className={cn("rounded-lg px-2.5 py-1 font-medium transition-all", onlyEvents ? "bg-primary font-semibold text-primary-foreground shadow-sm" : "text-muted-foreground hover:text-foreground")} aria-pressed={onlyEvents} onClick={() => setOnlyEvents(true)}>仅调光切换与告警点</button>
      </div>
      <div className="max-h-64 overflow-y-auto rounded-xl border border-border/80">
        <table className="w-full table-fixed text-center text-[11px]">
          <thead className="sticky top-0 bg-muted/95 font-semibold text-muted-foreground">
            <tr>{["时间", "开关/调光", "电压/电流", "功率 / 功率因数", "事件标记"].map(h => <th className="py-2" key={h}>{h}</th>)}</tr>
          </thead>
          <tbody>{visible.map(p => <tr key={p.cop_date} className={cn("border-t border-border/60 transition-colors hover:bg-muted/35", p.cop_date === stamp && "bg-primary/10")}>
            <td><button type="button" className="py-1.5 font-mono hover:text-primary hover:underline" onClick={() => setStamp(p.cop_date)}>
              {p.cop_date.slice(5, 10)}<br />{p.cop_date.slice(11)}
            </button></td>
            <td className="font-mono">{switchText(p)}<br />{value(p.dimming, "%")}</td>
            <td className="font-mono">{value(p.voltage_v, "V")}<br />{value(p.current_a, "A")}</td>
            <td className="font-mono tabular-nums">{value(p.active_w, "W")}<br />
              <span className={cn("font-sans", (p.active_w ?? 0) >= 5 && p.power_factor != null && p.power_factor < 0.5
                ? "font-semibold text-orange-700 dark:text-orange-300" : "text-muted-foreground")}>
                功率因数 {factor(p)}
              </span>
            </td>
            <td className={p.event_kind === "alarm" ? "font-semibold text-destructive" : "text-muted-foreground"}>{p.event_tag || "常规"}</td>
          </tr>)}</tbody>
        </table>
        {!visible.length && <p className="py-4 text-center text-muted-foreground">暂无匹配记录</p>}
      </div>
    </section>
    <footer className="sticky bottom-0 z-10 space-y-2 border-t border-border/80 bg-card/95 py-3 backdrop-blur-sm">
      {confirm && <p className="rounded-lg border border-orange-500/30 bg-orange-500/10 px-2.5 py-1.5 font-medium text-orange-800 dark:text-orange-300">已核实该杆的 {archiveIds.length} 条独立告警均为误报？将在本页归档隐藏，不影响原平台。</p>}
      {archiveIds.length < data.alarms.length && <p className="text-muted-foreground">关联配电箱或不可直接消警的告警，请到「告警筛查与处置」核查。</p>}
      <div className="flex flex-wrap gap-2">
        {!!archiveIds.length && <Button size="sm" type="button" variant="outline" className="h-auto whitespace-normal py-1.5" disabled={busy}
          onClick={() => confirm ? archive(archiveIds) : setConfirm(true)}>{confirm ? "确认归档隐藏" : "确认误报并在本页归档隐藏（不影响原平台）"}</Button>}
        {confirm ? <Button size="sm" type="button" variant="ghost" disabled={busy} onClick={() => setConfirm(false)}>取消</Button>
          : <Button size="sm" type="button" className="gap-1.5 font-semibold shadow-sm" disabled={busy} onClick={repair}>
              <Wrench className="size-3.5" aria-hidden />建抢修单
            </Button>}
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
        load.show?.({ tone: "error", message: "未获取到该杆的监测记录，请重试。" });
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
      task.show?.({ tone: "success", message: "该杆告警已在本页归档隐藏（不影响原平台）" });
      setData(null);
      setRevision(r => r + 1);
    } catch {
      task.show?.({ tone: "error", message: "归档未确认，请重新核对该杆告警。" });
    } finally {
      setBusy(false);
    }
  }

  const summary = data && [data.verdict_text, ...data.alarms.map(a => a.name + (isNonCurrent(a) ? "（当前无新上报，仍未解除）" : "") + " " + a.effect + "，告警时附近 " + a.trigger_snapshot)].join(" ");
  return (
    <Sheet open onOpenChange={open => { if (!open) onClose(); }}>
      <SheetContent className="w-[calc(100vw-1rem)] gap-3 overflow-y-auto bg-card px-3.5 pt-4 pb-0 text-xs leading-relaxed tabular-nums sm:max-w-[680px] sm:px-5 [&>*]:shrink-0"
        data-testid="pole-patrol-drawer">
        <SheetTitle className="flex items-center gap-2 break-all pr-8 text-base font-bold">
          <Zap className="size-4 shrink-0 text-primary" aria-hidden />
          <span>{code} / 单灯监测与告警核查</span>
        </SheetTitle>
        <SheetDescription className="text-xs">
          {data ? [data.road, data.cabinet_code ? "配电箱 " + data.cabinet_code : "未绑定配电箱", data.cabinet_name, "北京时间"].filter(Boolean).join(" / ")
            : failed ? "单灯监测与告警" : "正在读取监测记录与告警…"}
        </SheetDescription>
        <div className="flex flex-wrap items-center gap-2 border-b border-border/60 pb-2.5">
          {failed && <Button size="sm" onClick={() => { setFailed(false); setRevision(r => r + 1); }}>重新加载</Button>}
          <div className="inline-flex rounded-xl border border-border/70 bg-muted/60 p-1">
            {[24, 48].map(h => <button key={h} type="button" aria-pressed={h === hours} disabled={busy || failed}
              className={cn("rounded-lg px-3 py-1 font-medium transition-all disabled:opacity-50", h === hours ? "bg-primary font-semibold text-primary-foreground shadow-sm" : "text-muted-foreground hover:text-foreground")}
              onClick={() => { if (hours !== h) { setData(null); setHours(h); } }}>{h} 小时</button>)}
          </div>
          {data && <Button size="sm" type="button" variant="outline" className="ml-auto h-8 gap-1.5 border-primary/30 bg-primary/5 text-xs font-semibold text-primary hover:bg-primary/10" onClick={() => {
            onClose();
            onSendPrompt("请核验" + code + "近 " + hours + " 小时分臂巡测，区分首次告警和末次刷新，缺测不推断亮灭。"
              + summary + " 请给出现场核查建议。");
          }}><MessageSquare className="size-3.5" aria-hidden />让小羲深度诊断此杆巡测</Button>}
        </div>
        {data && (
          <Verification data={data} target={revision ? { pole_code: code } : target} archive={archive} busy={busy}
            repair={() => {
              onClose();
              onRepair({ source_kind: "pole", source_ref: code, title: code + " 监测核查", pole_code: code,
                road: data.road, cabinet_code: data.rtu_code || data.cabinet_code,
                ...(data.lng && data.lat && hasValidCoord(data.lng, data.lat) ? { lng: data.lng, lat: data.lat } : {}),
                diagnosis: (summary ?? data.verdict_text).slice(0, 2000) });
            }} />
        )}
      </SheetContent>
    </Sheet>
  );
}
