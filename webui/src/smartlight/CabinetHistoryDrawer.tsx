import { useEffect, useState } from "react";
import { Activity, Check, Copy, Download, MessageSquare } from "@/icons";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { useCopyFeedback } from "@/hooks/useCopyFeedback";
import { cn } from "@/lib/utils";
import { DailyChart, metric, Trace } from "./TrendChartsPanel";
import { triggerCsvDownload } from "./xlsx-download";
import type { CanvasTrends, CurrentHour } from "./types";

const lines = [
  ["a", "A 相", "text-yellow-700 dark:text-yellow-300", "bg-yellow-500"],
  ["b", "B 相", "text-emerald-700 dark:text-emerald-300", "bg-emerald-500"],
  ["c", "C 相", "text-rose-600 dark:text-rose-300", "bg-rose-500"],
  ["total", "进线合计", "text-blue-600 dark:text-blue-300", "bg-blue-500"],
  ["outgoing", "出线合计", "text-orange-700 dark:text-orange-300", "bg-orange-500"],
  ["leak_ma", "漏电", "text-violet-600 dark:text-violet-300", "bg-violet-500"],
] as const;

function selectedIndex(index: number | undefined, length: number) {
  return Math.max(0, Math.min(index ?? length - 1, length - 1));
}

function HourPlot({ hours, leakage, selected: index, onSelect }: {
  hours: CurrentHour[]; leakage: boolean; selected: number; onSelect: (index: number) => void;
}) {
  const series = lines.filter(([key]) => leakage === (key === "leak_ma") && hours.some((h) => h[key] !== undefined));
  const peak = Math.max(0.1, ...series.flatMap(([key]) => hours.map((h) => h[key] ?? 0)));
  const unit = leakage ? " mA" : " A";
  const x = (i: number) => (i + 0.5) * 700 / hours.length;
  if (!series.length) return leakage ? null : <p className="text-muted-foreground">暂无三相巡测数据</p>;
  const selected = selectedIndex(index, hours.length);
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg bg-muted/35 px-2.5 py-1.5 font-medium">
        {series.map(([k, label, color, dot]) => (
          <span key={k} className={cn("inline-flex items-center gap-1", color)}>
            <span className={cn("size-2 rounded-full", dot)} aria-hidden />
            {label} {metric(hours[selected][k], unit)}
          </span>
        ))}
        <span className="ml-auto text-[11px] font-normal text-muted-foreground">纵轴范围 0 至 {metric(peak, unit)}</span>
      </div>
      <div className="relative rounded-xl border border-border/60 bg-muted/20 p-1.5">
        <svg className={leakage ? "h-20 w-full" : "h-32 w-full"} viewBox="0 0 700 144" preserveAspectRatio="none" aria-hidden="true">
          {[6, 72, 138].map((y) => <path key={y} d={"M0 " + y + "H700"} stroke="currentColor" opacity=".13" />)}
          {series.map(([k, , color]) => <Trace key={k} values={hours.map((h) => h[k])} high={peak} color={color} />)}
          {leakage && hours.map((h, i) => h.over_limit && <rect key={i} x={x(i) - 5} width="10" height="144" fill="currentColor" className="text-destructive/30" />)}
          <path d={"M" + x(selected) + " 0V144"} stroke="currentColor" strokeDasharray="5 4" className="text-primary" />
        </svg>
        <input type="range" min={0} max={hours.length - 1} value={selected}
          aria-label={leakage ? "选择漏电时段" : "选择电流时段"} aria-valuetext={hours[selected].hour}
          className="absolute inset-0 h-full w-full cursor-crosshair opacity-0 focus-visible:opacity-30"
          onMouseMove={(e) => {
            const box = e.currentTarget.getBoundingClientRect();
            if (box.width) onSelect(Math.max(0, Math.min(hours.length - 1, Math.floor((e.clientX - box.left) / box.width * hours.length))));
          }}
          onChange={(e) => onSelect(Number(e.currentTarget.value))} />
      </div>
      <div className="flex justify-between px-1 text-[10.5px] font-mono text-muted-foreground">
        {Array.from(new Set([0, Math.floor(hours.length / 2), hours.length - 1])).map((i) => <span key={i}>{hours[i].hour.slice(5)}</span>)}
      </div>
    </div>
  );
}

export function CabinetHistoryDrawer({ code, data, onClose, onSendPrompt }: {
  code: string; data: CanvasTrends | null; onClose: () => void; onSendPrompt: (prompt: string) => void;
}) {
  const [dayIndex, setDayIndex] = useState<number>();
  const [hourIndex, setHourIndex] = useState<number>();
  useEffect(() => {
    setDayIndex(undefined);
    setHourIndex(undefined);
  }, [code]);
  const dayPos = selectedIndex(dayIndex, data?.days.length ?? 0);
  const latestReportedHour = data?.hours
    ? (() => {
        for (let i = data.hours.length - 1; i >= 0; i -= 1) {
          if (lines.some(([key]) => data.hours[i]![key] !== undefined)) return i;
        }
        return undefined;
      })()
    : undefined;
  const hourPos = selectedIndex(hourIndex ?? latestReportedHour, data?.hours.length ?? 0);
  const day = data?.days[dayPos];
  const hour = data?.hours[hourPos];
  const hasPatrol = data?.hours.some((h) => lines.some(([key]) => h[key] !== undefined));
  const inactive = data?.cabinet_state === "disabled";
  const status = inactive ? "台账停用，历史数据不参与本次用电核查。" : data?.cabinet_state === "offline" ? "终端离线，没有数据不代表停电。" : "";
  const missing = inactive ? "无记录" : "未抄表";
  const kwh = (v?: number) => v === undefined ? missing : metric(v, " kWh");
  const dayReading = day?.invalid ? "读数异常待查" : kwh(day?.kwh);
  const hasReading = hour && lines.some(([key]) => hour[key] !== undefined);
  const skewedCt = Boolean(
    hour && !hour.feedback_mismatch
      && (hour.outgoing ?? 0) > 1
      && (hour.total ?? 0) > 0
      && (hour.total ?? 0) < (hour.outgoing ?? 0) * 0.25,
  );
  const tips = status + (data?.notes.join("；") ?? "");
  const { copied, copy } = useCopyFeedback(data ? [
    `【配电箱用电核查】${data.name}（${code}）`,
    `近 7 日日均基准：${metric(data.baseline_kwh, " kWh")}` + (day ? `；${day.day} 日用电：${dayReading}` : ""),
    hasReading ? hour.hour + "：" + lines
      .filter(([key]) => key !== "leak_ma" || hour.leak_ma !== undefined)
      .map(([key, label]) => label.replace(" ", "") + " " + metric(hour[key], key === "leak_ma" ? "mA" : "A"))
      .join(" / ") : "",
    tips && "提示：" + tips,
  ].filter(Boolean).join("\n") : "");

  function exportHistory() {
    if (!data) return;
    triggerCsvDownload(code + "_历史用电与电流.csv", [
      ["日期", "日用电量(kWh)", "状态"],
      ...data.days.map(d => [d.day, d.kwh, d.invalid ? "读数异常待查" : d.kwh === undefined ? missing : "已抄表"]),
      [],
      ["小时", "A相(A)", "B相(A)", "C相(A)", "总进线(A)", "总出线(A)", "最大漏电(mA)"],
      ...data.hours.map(h => [h.hour, h.a, h.b, h.c, h.total, h.outgoing, h.leak_ma]),
    ]);
  }
  function analyze() {
    if (!data) return;
    const daily = data.days.map((d) => d.day + " " + (d.invalid ? "读数异常待查" : kwh(d.kwh))).join("，");
    const current = hasReading ? hour.hour + " " + lines.map(([k, label]) =>
      label + " " + metric(hour[k], k === "leak_ma" ? " mA" : " A")).join("，")
      + (hour.feedback_mismatch ? "，本小时曾同时测到进线为零、支路出线有电流" : skewedCt ? "，本小时支路出线电流远大于进线总电流（疑似进线互感器未接全）" : "") : "本时段无数据";
    onClose();
    onSendPrompt(`请分析配电箱 ${data.name}（${code}）近期波动。${status}区分没有数据、上报零值与实际负载变化，不能仅凭零读数断定停电，并给出核查建议。最近一天之前 7 天的每日用电平均值 ${metric(data.baseline_kwh, " kWh")}（${data.baseline_days} 天）。近 7 日：${daily}。近 48 小时各项独立小时峰值与核查提示：${data.notes.join("，") || (hasPatrol ? "无峰值提示" : "无有效巡测")}。选中时段：${current}。`);
  }
  return (
    <Sheet open onOpenChange={(open) => { if (!open) onClose(); }}>
      <SheetContent className="w-[calc(100vw-1rem)] gap-3 overflow-y-auto bg-card p-4 text-xs tabular-nums sm:max-w-[640px] sm:p-5 [&>*]:shrink-0">
        <SheetTitle className="flex items-center gap-2 pr-8 text-base font-bold">
          <Activity className="size-4 text-primary" aria-hidden />
          <span>配电箱历史用电与电流</span>
        </SheetTitle>
        <SheetDescription className="text-xs leading-relaxed">
          <span className="font-mono font-semibold text-foreground">{code}</span> {data?.name} {status && <span className="text-orange-800 dark:text-orange-300">{status}</span>}
        </SheetDescription>

        {(day || hasPatrol) && (
          <div className="flex flex-wrap items-center gap-1.5 border-b border-border/60 pb-2.5">
            <Button type="button" size="sm" variant="outline" className="h-8 gap-1 px-2.5 text-xs" data-testid="cabinet-history-copy-summary"
              onClick={copy}>
              {copied ? <Check className="size-3.5 text-emerald-600" aria-hidden /> : <Copy className="size-3.5 text-primary" aria-hidden />}
              {copied ? "已复制" : "复制用电摘要"}
            </Button>
            <Button type="button" size="sm" variant="outline" className="h-8 gap-1 px-2.5 text-xs" data-testid="cabinet-history-export-csv"
              onClick={exportHistory}>
              <Download className="size-3.5" aria-hidden />导出历史 CSV
            </Button>
            {day && (
              <Button size="sm" className="ml-auto h-8 gap-1.5 px-3 text-xs font-semibold shadow-sm" onClick={analyze}>
                <MessageSquare className="size-3.5" aria-hidden />让小羲分析该箱近期波动
              </Button>
            )}
          </div>
        )}

        {!data ? (
          <p role="status" className="rounded-xl border border-border/60 bg-muted/30 p-4 text-muted-foreground">正在读取每日用电和监测数据…</p>
        ) : !day ? (
          <p className="rounded-xl border border-dashed border-border/70 bg-muted/20 p-5 text-center text-muted-foreground">{data.unavailable || "暂无每日用电记录"}</p>
        ) : (
          <>
            <section className="space-y-2.5 rounded-xl border border-border/75 bg-card p-3.5 shadow-sm">
              <h3 className="flex flex-wrap items-center justify-between gap-1 font-bold text-foreground">
                <span>近 7 日用电量</span>
                <span className="rounded-md bg-primary/10 px-2 py-0.5 font-mono text-primary">{day.day} / {dayReading}</span>
              </h3>
              <p className="font-medium text-violet-700 dark:text-violet-300">最近一天的前 7 日均值 {metric(data.baseline_kwh, " kWh")}（已抄 {data.baseline_days} 天）</p>
              <DailyChart days={data.days} selected={dayPos} onSelect={setDayIndex} baseline={data.baseline_kwh} missingLabel={missing} />
              <p className="text-[11px] text-muted-foreground">虚线框表示无记录或读数异常待查。</p>
            </section>
            <section className="space-y-3 rounded-xl border border-border/75 bg-card p-3.5 shadow-sm">
              <h3 className="flex flex-wrap items-center justify-between gap-1 font-bold text-foreground">
                <span>近 48 小时监测最高值</span>
                {hour && hasPatrol && <span className="rounded-md bg-muted px-2 py-0.5 font-mono text-muted-foreground">{hour.hour}（北京时间）</span>}
              </h3>
              {hour && hasPatrol ? <>
                <HourPlot hours={data.hours} selected={hourPos} onSelect={setHourIndex} leakage={false} />
                <HourPlot hours={data.hours} selected={hourPos} onSelect={setHourIndex} leakage />
                {hour.feedback_mismatch ? (
                  <p className="rounded-lg border border-orange-500/30 bg-orange-500/10 px-2.5 py-1.5 font-medium text-orange-800 dark:text-orange-300">
                    此小时内曾测到进线 0 A、支路出线有电流，请检查采集模块。
                  </p>
                ) : skewedCt ? (
                  <p className="rounded-lg border border-orange-500/30 bg-orange-500/10 px-2.5 py-1.5 font-medium text-orange-800 dark:text-orange-300">
                    此小时支路出线电流远大于进线总电流，疑似进线互感器未接全或变比异常，请以出线电流为准。
                  </p>
                ) : null}
                {hour.over_limit && (
                  <p className="rounded-lg border border-destructive/30 bg-destructive/10 px-2.5 py-1.5 font-semibold text-destructive">
                    此时段有支路漏电超限
                  </p>
                )}
                <p className="text-[11px] text-muted-foreground">每条曲线取每小时最高值，曲线中断表示该时段无数据；漏电取各支路最大值。</p>
              </> : <p className="text-muted-foreground">近 48 小时暂无有效监测记录，无法判断供电状态</p>}
            </section>
            {!!data.notes.length && <ul className="grid list-inside list-disc gap-1.5 rounded-xl border border-border/60 bg-muted/40 p-3">
              {data.notes.map((note) => <li key={note} className="leading-relaxed text-foreground">{note}</li>)}
            </ul>}
          </>
        )}
      </SheetContent>
    </Sheet>
  );
}
