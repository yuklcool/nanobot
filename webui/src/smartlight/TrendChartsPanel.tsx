import { useState } from "react";
import { Activity, Download } from "@/icons";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import type { CanvasTrends, TrendDay } from "./types";
import { triggerCsvDownload } from "./xlsx-download";

export function metric(value: number | undefined, unit = "") {
  return value === undefined ? "暂无" : Number(value.toFixed(2)) + unit;
}

function change(value: number | undefined, unit: string) {
  if (value === undefined) return "数据不足";
  return value === 0 ? "持平" : (value > 0 ? "+" : "") + metric(value, unit);
}

const colors = ["text-teal-700 dark:text-teal-300", "text-violet-600 dark:text-violet-300"];

// A missing hour or date interrupts the line, including at midnight.
export function Trace({ values, low = 0, high, color }: {
  values: (number | undefined)[]; low?: number; high: number; color: string;
}) {
  const points = values.map((v, i) => v === undefined ? null : {
    x: (i + 0.5) * 700 / values.length, y: 138 - 132 * (v - low) / (high - low),
  });
  const path = points.map((p, i) => p ? (points[i - 1] ? "L" : "M") + p.x + "," + p.y : "").join(" ");
  return (
    <g className={color}>
      <path d={path} fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
      {points.map((p, i) => p && (values.length <= 14 || (!points[i - 1] && !points[i + 1])) &&
        <circle key={i} cx={p.x} cy={p.y} r="3.5" fill="currentColor" />)}
    </g>
  );
}

export function DailyChart({ days, selected, onSelect, city = false, baseline, missingLabel = "未抄表" }: {
  days: TrendDay[]; selected: number; onSelect: (index: number) => void; city?: boolean; baseline?: number; missingLabel?: string;
}) {
  const step = 700 / days.length;
  const peak = Math.max(1, Math.ceil(baseline ?? 0), ...days.map((d) => Math.ceil(d.kwh ?? 0)));
  const low = Math.max(0, Math.min(99, ...days.flatMap((d) => [Math.floor(d.open_pct ?? 100), Math.floor(d.online_pct ?? 100)])) - 1);
  const height = (v: number) => 132 * v / peak;
  return (
    <div className="space-y-1 text-[11px] tabular-nums">
      <div className="flex flex-wrap justify-between gap-2 text-muted-foreground">
        <span>电量纵轴 0 至 {peak.toLocaleString()} kWh</span>
        {city && <span>比率纵轴 {low}% 至 100%</span>}
      </div>
      <div className="relative rounded-xl border border-border/60 bg-muted/20 p-1.5">
        <svg viewBox="0 0 700 144" preserveAspectRatio="none" className="h-36 w-full" aria-hidden="true">
          {[6, 50, 94, 138].map((y) => <path key={y} d={"M0 " + y + "H700"} stroke="currentColor" opacity=".11" />)}
          <rect x={step * selected} width={step} height="144" rx="6" fill="currentColor" className="text-primary" opacity=".08" />
          {days.map((d, i) => d.kwh === undefined ? (
            <rect key={d.day} x={step * (i + 0.16)} y="12" width={step * 0.68} height="126" rx="5"
              fill="none" className="text-muted-foreground/70" stroke="currentColor" strokeDasharray="5 4" />
          ) : (
            <rect key={d.day} x={step * (i + 0.19)} width={step * 0.62} y={138 - height(d.kwh)}
              height={height(d.kwh)} rx="4" fill="currentColor"
              className={cn("text-sky-500 transition-opacity", i === selected ? "opacity-85" : "opacity-35")} />
          ))}
          {baseline !== undefined && <path d={"M0 " + (138 - height(baseline)) + "H700"}
            stroke="currentColor" strokeWidth="1.6" strokeDasharray="7 5" className={colors[1]} />}
          {city && <>
            <Trace values={days.map((d) => d.open_pct)} low={low} high={100} color={colors[0]} />
            <Trace values={days.map((d) => d.online_pct)} low={low} high={100} color={colors[1]} />
          </>}
        </svg>
        <div className="absolute inset-1.5 flex">
          {days.map((d, i) => (
            <button key={d.day} type="button" aria-pressed={selected === i}
              aria-label={d.day + " " + (d.kwh === undefined ? (d.invalid ? "读数异常待查" : missingLabel) : metric(d.kwh, " kWh"))}
              onMouseEnter={() => onSelect(i)} onFocus={() => onSelect(i)} onClick={() => onSelect(i)}
              className="flex min-w-0 flex-1 items-center justify-center rounded focus-visible:outline-primary">
              {d.kwh === undefined && <span className="rounded bg-card/90 px-0.5 text-muted-foreground [writing-mode:vertical-rl]">{d.invalid ? "读数异常待查" : missingLabel}</span>}
              {d.kwh === 0 && <span className="self-end pb-2">0</span>}
            </button>
          ))}
        </div>
      </div>
      <div className="flex items-start px-1.5 text-muted-foreground [container-type:inline-size]">
        {days.map((d, i) => {
          const showMonth = d.day.length >= 10 && (i === 0 || d.day.slice(0, 7) !== days[i - 1].day.slice(0, 7));
          return <div key={d.day} className={cn("flex min-w-0 flex-1 justify-center",
            days.length > 7 && "[@container(max-width:490px)]:even:mt-4 [@container(max-width:490px)]:first:justify-start [@container(max-width:490px)]:last:justify-end")}>
            <span title={d.day} className={cn("whitespace-nowrap rounded px-1", selected === i && "bg-primary/10 font-bold text-primary")}>
              {showMonth ? d.day.slice(5, 10) : d.day.slice(-2)}
            </span>
          </div>;
        })}
      </div>
    </div>
  );
}

export function TrendChartsPanel({ data }: { data: CanvasTrends }) {
  const [span, setSpan] = useState(7);
  const [day, setDay] = useState("");
  const days = data.days.slice(-span);
  const selected = days.findIndex((d) => d.day === day);
  const index = selected < 0 ? days.length - 1 : selected;
  const point = days[index];
  if (!point) return <p className="text-xs text-muted-foreground">{data.unavailable || "暂无全城趋势记录"}</p>;
  const isLatestDay = point === data.days.at(-1);
  const prev = data.days[data.days.indexOf(point) - 1];
  const delta = (k: keyof Omit<TrendDay, "day">, unit: string) => {
    const a = point[k], b = prev?.[k];
    if (a === undefined && b !== undefined && isLatestDay && (k === "open_pct" || k === "online_pct")) {
      return "待出报";
    }
    return a === undefined || b === undefined ? "暂无对比" : change(Number((a - b).toFixed(2)), unit);
  };
  const week = data.week_change;
  function exportTrends() {
    triggerCsvDownload(`全城运行趋势-近${span}日.csv`, [
      ["日期", "亮灯率(%)", "在线率(%)", "已抄电量(kWh)", "未抄表箱数", "读数异常待查箱数"],
      ...days.map(d => [d.day, d.open_pct, d.online_pct, d.kwh, d.missing, d.invalid]),
    ]);
  }
  return (
    <section aria-label="全城运行趋势" className="sl-card space-y-3 rounded-xl p-3.5 text-xs tabular-nums">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="flex items-center gap-1.5 text-sm font-bold text-foreground">
          <Activity className="size-4 text-primary" aria-hidden />
          <span>全城运行趋势</span>
        </h3>
        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-lg border border-border/70 bg-muted/60 p-0.5">
            {[7, 14].map((n) => <button type="button" key={n} aria-pressed={span === n}
              onClick={() => { setSpan(n); setDay(""); }}
              className={cn("rounded-md px-3 py-1 font-medium transition-all", span === n ? "bg-primary font-semibold text-primary-foreground shadow-sm" : "text-muted-foreground hover:text-foreground")}>{n}日</button>)}
          </div>
          <Button type="button" size="sm" variant="outline" className="h-8 gap-1 px-2.5 text-xs" onClick={exportTrends}>
            <Download className="size-3.5" aria-hidden />导出趋势 CSV
          </Button>
        </div>
      </div>

      {/* Selected Day Structured Metric Pills */}
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border/60 bg-muted/25 px-3 py-2">
        <strong className="rounded-md bg-card px-2 py-0.5 font-mono text-foreground shadow-sm">{point.day}</strong>
        <span className={cn("inline-flex items-center gap-1.5 font-semibold", colors[0])}>
          <span className="size-2 rounded-full bg-teal-600 dark:bg-teal-400" aria-hidden />
          亮灯率 {point.open_pct === undefined && isLatestDay ? "待出报" : metric(point.open_pct, "%")}
        </span>
        <span className={cn("inline-flex items-center gap-1.5 font-semibold", colors[1])}>
          <span className="size-2 rounded-full bg-violet-600 dark:bg-violet-400" aria-hidden />
          在线率 {point.online_pct === undefined && isLatestDay ? "待出报" : metric(point.online_pct, "%")}
        </span>
        <span className="inline-flex items-center gap-1.5 font-semibold text-sky-700 dark:text-sky-300">
          <span className="size-2 rounded-sm bg-sky-500" aria-hidden />
          已抄电量 {metric(point.kwh, " kWh")}
        </span>
        <span className="rounded bg-card px-2 py-0.5 text-muted-foreground">
          未抄表 {metric(point.missing, " 箱")}
        </span>
        {!!point.invalid && (
          <span className="rounded bg-destructive/10 px-2 py-0.5 font-semibold text-destructive">
            读数异常待查 {point.invalid} 箱
          </span>
        )}
      </div>

      <DailyChart days={days} selected={index} onSelect={(i) => setDay(days[i].day)} city />

      <div className="space-y-1 rounded-xl border border-border/50 bg-muted/35 p-2.5 text-[11px] leading-relaxed">
        {prev && <p>较前一日，亮灯率 {delta("open_pct", " 个百分点")}，在线率 {delta("online_pct", " 个百分点")}，电量 {delta("kwh", " kWh")}。</p>}
        <p>近 7 日均值较前 7 日，亮灯率 {change(week.open_pct, " 个百分点")}，在线率 {change(week.online_pct, " 个百分点")}，日均电量 {change(week.kwh, " kWh")}，日均未抄表 {change(week.missing, " 箱")}。</p>
        {data.days.some((d) => d.open_pct === undefined || d.online_pct === undefined) &&
          <p className="text-muted-foreground">部分日期尚缺考核数据，曲线留空，均值只计已出报日期。</p>}
        <p className="text-muted-foreground">电量只统计在用配电箱的正常每日抄表记录，未抄表或读数异常待查会影响合计。</p>
      </div>
    </section>
  );
}
