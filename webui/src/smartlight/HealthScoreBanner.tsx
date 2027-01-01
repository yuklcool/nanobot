import { cn } from "@/lib/utils";
import type { HealthSummary } from "./types";

const labels: Record<string, string> = {
  safety: "安全与供电", hardware: "光源衰减", meter: "计量电表", records: "通信与档案",
};

function tone(score?: number) {
  if (score === undefined) return "text-muted-foreground";
  if (score < 60) return "text-destructive";
  if (score < 75) return "text-orange-700 dark:text-orange-300";
  return score < 90 ? "text-sky-700 dark:text-sky-300" : "text-emerald-700 dark:text-emerald-300";
}

export function HealthScoreBanner({ report, filter, onFilter }: {
  report: HealthSummary; filter: string; onFilter: (category: string) => void;
}) {
  const partial = report.checked < report.total;
  return (
    <section aria-label="全城照明健康综合评分" className="space-y-3 rounded-xl border bg-card p-3 text-xs tabular-nums">
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <h3 className="text-sm font-semibold">全城照明健康综合评分</h3>
        <span className="text-muted-foreground">已检查 {report.checked} / {report.total} 项</span>
      </div>
      <div className="flex flex-wrap items-center justify-center gap-x-5 gap-y-3">
        <div className={cn("relative size-28", tone(report.score))}>
          <svg viewBox="0 0 108 108" aria-hidden="true" className="size-full -rotate-90">
            <circle cx="54" cy="54" r="48" fill="none" strokeWidth="8" stroke="currentColor" className="text-muted" />
            <circle cx="54" cy="54" r="48" fill="none" strokeWidth="8" pathLength="100" strokeLinecap="round"
              strokeDasharray={(report.score ?? 0) + " 100"} stroke="currentColor" />
          </svg>
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-0.5">
            <strong className="text-3xl">{report.score ?? "待评"}</strong>
            <span className="font-semibold">{partial && report.score !== undefined ? "部分评分 / " : ""}{report.grade}</span>
          </div>
        </div>
        <div className="min-w-0 flex-1 basis-60 space-y-2">
          {report.dimensions.map((d) => (
            <button key={d.category} type="button" aria-pressed={filter === d.category}
              onClick={() => onFilter(filter === d.category ? "all" : d.category)}
              className={cn("grid w-full grid-cols-[auto_minmax(2rem,1fr)_3rem] items-center gap-2 rounded-lg border px-2 py-1.5 text-left transition-colors",
                filter === d.category ? "border-primary bg-primary/5 hover:bg-primary/10" : "border-transparent hover:bg-muted/60")}>
              <span>{d.title}{d.checked < d.total ? " *" : ""}</span>
              <span className="h-2 overflow-hidden rounded-full bg-muted">
                <span className={cn("block h-full rounded-full bg-current", tone(d.score))} style={{ width: (d.score ?? 0) + "%" }} />
              </span>
              <strong className={cn("text-right", tone(d.score))}>{d.score === undefined ? "待评" : d.score + " 分"}</strong>
            </button>
          ))}
        </div>
      </div>
      {partial && <p role="status" className="text-orange-700 dark:text-orange-300">* 部分检查未返回数据，结果仅供参考。任何一类检查完全没有数据时，暂不计算综合分。</p>}
      <details className="text-muted-foreground">
        <summary className="cursor-pointer">评分说明</summary>
        <p className="pt-1 leading-relaxed">{report.rule}</p>
      </details>
      <div className="flex flex-wrap gap-1.5">
        {["all", ...report.dimensions.map((d) => d.category)].map((key) => (
          <button key={key} type="button" aria-pressed={key === filter} onClick={() => onFilter(key)}
            className={cn("rounded-full px-2.5 py-1.5 font-medium", key === filter ? "bg-primary text-primary-foreground" : "bg-muted hover:bg-accent")}>
            {key === "all" ? "全部检查项" : labels[key]}
          </button>
        ))}
      </div>
    </section>
  );
}
