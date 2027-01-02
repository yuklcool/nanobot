import { ShieldCheck } from "@/icons";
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

function gradeBadgeClass(score?: number) {
  if (score === undefined) return "bg-muted text-muted-foreground";
  if (score < 60) return "bg-destructive/15 text-destructive";
  if (score < 75) return "bg-orange-500/15 text-orange-800 dark:text-orange-300";
  if (score < 90) return "bg-sky-500/15 text-sky-800 dark:text-sky-300";
  return "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300";
}

export function HealthScoreBanner({ report, filter, onFilter }: {
  report: HealthSummary; filter: string; onFilter: (category: string) => void;
}) {
  const partial = report.checked < report.total;
  return (
    <section aria-label="全城照明健康综合评分" className="sl-card space-y-3.5 rounded-xl p-3.5 text-xs tabular-nums sm:p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="flex items-center gap-1.5 text-sm font-bold text-foreground">
          <ShieldCheck className="size-4 text-primary" aria-hidden />
          <span>全城照明健康综合评分</span>
        </h3>
        <span className="rounded-full border border-border/70 bg-muted/50 px-2.5 py-0.5 font-medium text-muted-foreground">
          已检查 {report.checked} / {report.total} 项
        </span>
      </div>

      <div className="flex flex-wrap items-center justify-center gap-x-6 gap-y-4 rounded-xl border border-border/60 bg-muted/20 p-3.5">
        <div className={cn("relative size-32 shrink-0", tone(report.score))}>
          <svg viewBox="0 0 108 108" aria-hidden="true" className="size-full -rotate-90">
            <circle cx="54" cy="54" r="46" fill="none" strokeWidth="9" stroke="currentColor" className="text-muted" />
            <circle cx="54" cy="54" r="46" fill="none" strokeWidth="9" pathLength="100" strokeLinecap="round"
              strokeDasharray={(report.score ?? 0) + " 100"} stroke="currentColor" />
          </svg>
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-1">
            <strong className="font-mono text-3xl font-bold tracking-tight">{report.score ?? "待评"}</strong>
            <span className={cn("rounded-full px-2 py-0.5 text-[11px] font-semibold", gradeBadgeClass(report.score))}>
              {partial && report.score !== undefined ? "部分评分 / " : ""}{report.grade}
            </span>
          </div>
        </div>

        <div className="grid min-w-0 flex-1 basis-64 gap-2 sm:grid-cols-2">
          {report.dimensions.map((d) => {
            const active = filter === d.category;
            return (
              <button key={d.category} type="button" aria-pressed={active}
                onClick={() => onFilter(active ? "all" : d.category)}
                className={cn(
                  "space-y-1.5 rounded-xl border p-2.5 text-left transition-all",
                  active
                    ? "border-primary bg-primary/[0.08] shadow-sm ring-1 ring-primary/30"
                    : "border-border/70 bg-card hover:border-primary/40 hover:bg-accent/40",
                )}>
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-foreground">
                    {d.title}{d.checked < d.total ? " *" : ""}
                  </span>
                  <strong className={cn("font-mono text-sm", tone(d.score))}>
                    {d.score === undefined ? "待评" : d.score + " 分"}
                  </strong>
                </div>
                <div className="h-2 overflow-hidden rounded-full bg-muted">
                  <span className={cn("block h-full rounded-full bg-current transition-all", tone(d.score))} style={{ width: (d.score ?? 0) + "%" }} />
                </div>
                <div className="flex items-center justify-between text-[11px] text-muted-foreground">
                  <span>检查 {d.checked}/{d.total} 项</span>
                  <span className={cn("font-medium", active && "text-primary")}>{active ? "当前筛选" : "点击筛选"}</span>
                </div>
              </button>
            );
          })}
        </div>
      </div>

      {partial && (
        <p role="status" className="rounded-lg border border-orange-500/30 bg-orange-500/10 px-3 py-1.5 font-medium text-orange-800 dark:text-orange-300">
          * 部分检查未返回数据，结果仅供参考。任何一类检查完全没有数据时，暂不计算综合分。
        </p>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
        <div className="flex flex-wrap gap-1.5">
          {["all", ...report.dimensions.map((d) => d.category)].map((key) => (
            <button key={key} type="button" aria-pressed={key === filter} onClick={() => onFilter(key)}
              className={cn(
                "rounded-full px-3 py-1 font-medium transition-all",
                key === filter
                  ? "bg-primary font-semibold text-primary-foreground shadow-sm"
                  : "border border-border/70 bg-muted/55 text-foreground hover:bg-accent",
              )}>
              {key === "all" ? "全部检查项" : labels[key]}
            </button>
          ))}
        </div>

        <details className="text-muted-foreground">
          <summary className="cursor-pointer font-medium text-primary hover:underline">评分说明</summary>
          <p className="mt-1.5 rounded-lg border border-border/60 bg-muted/30 p-2.5 leading-relaxed text-muted-foreground">{report.rule}</p>
        </details>
      </div>
    </section>
  );
}
