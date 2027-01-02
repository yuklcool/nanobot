import { useMemo, useState } from "react";
import { Download, Search } from "@/icons";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { triggerCsvDownload } from "./xlsx-download";
import { replayTitle } from "./types";
import { useCabinetMatrix } from "./useCabinetMatrix";
import type { NanobotClient } from "@/lib/nanobot-client";
import { cn } from "@/lib/utils";
import { cabinetIconSvg, resolveCabinetVisualKind } from "./map-icons";
import { cabinetGroup, cabinetLabels, cabinetReadings, isCabinetReadingWarning, type DirectoryActions } from "./types";

type MatrixGroup = keyof typeof cabinetLabels;
const states = Object.keys(cabinetLabels) as MatrixGroup[];
const filterLabels = {
  alarm: "箱体告警", offline: "通信离线", downstream_warn: "灯杆异常",
  healthy: "运行正常", disabled: "已停用", unmounted: cabinetLabels.unmounted,
};
const tone = {
  alarm: "bg-destructive/10 text-destructive",
  offline: "bg-slate-700 text-white",
  downstream_warn: "bg-orange-500/15 text-orange-800 dark:text-orange-300",
  unmounted: "bg-blue-500/10 text-blue-800 dark:text-blue-300",
  healthy: "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300",
  disabled: "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300",
};
const leftStripe: Record<MatrixGroup, string> = {
  alarm: "border-l-4 border-l-destructive",
  offline: "border-l-4 border-l-slate-600",
  downstream_warn: "border-l-4 border-l-orange-500",
  unmounted: "border-l-4 border-l-sky-500",
  healthy: "border-l-4 border-l-emerald-500",
  disabled: "border-l-4 border-l-slate-300 dark:border-l-slate-600",
};

function CabinetIcon({ group }: { group: MatrixGroup }) {
  return <span className="shrink-0" dangerouslySetInnerHTML={{ __html: cabinetIconSvg(resolveCabinetVisualKind(group), 16) }} />;
}
const action = "rounded-lg border border-border/80 bg-background px-2.5 py-1.5 font-medium transition-colors hover:border-primary/40 hover:bg-accent hover:text-primary";

export function CabinetMatrixModal({ client, revision, replay, today, missing = false, onClose, onHistory, onNavigate }:
  DirectoryActions & { client: NanobotClient; revision?: number; replay?: boolean; today?: string; missing?: boolean }) {
  const { data, failed, retry, label } = useCabinetMatrix(client, revision, replay);
  const replayPrefix = replayTitle(label, today);
  const [filter, setFilter] = useState<MatrixGroup | "all" | "missing">(missing ? "missing" : "all");
  const [keyword, setKeyword] = useState("");
  const [sort, setSort] = useState("risk");
  const rows = useMemo(() => {
    const q = keyword.trim().toLowerCase();
    const loadAmps = (c: typeof data extends (infer T)[] | null ? T : never) =>
      Math.max(c.total_current_a ?? -1, c.outgoing_a ?? -1);
    return (data ?? []).filter((c) => (filter === "all" || (filter === "missing" ? !c.coord_valid : cabinetGroup(c) === filter))
      && (!q || [c.cabinet_code, c.rtu_code, c.name, c.registered_road, ...c.roads].some((v) => v.toLowerCase().includes(q))))
      .sort((a, b) => {
        const order = a.cabinet_code.localeCompare(b.cabinet_code, "zh-CN", { numeric: true });
        if (sort === "current") return loadAmps(b) - loadAmps(a) || order;
        if (sort === "code") return order;
        return states.indexOf(a.status) - states.indexOf(b.status)
          || b.alarm_count - a.alarm_count || b.downstream_faults - a.downstream_faults || order;
      });
  }, [data, filter, keyword, sort]);

  function exportRows() {
    triggerCsvDownload("全城配电箱运行总表.csv", [
      ["箱号", "终端编号", "名称", "所属路段", "状态", "总电流(A)", "出线电流(A)", "下挂灯杆", "异常灯杆", "最新采集时间"],
      ...rows.map(c => [
        c.cabinet_code, c.rtu_code, c.name, [...new Set([c.registered_road, ...c.roads].filter(Boolean))].join("、"),
        filterLabels[cabinetGroup(c)], c.total_current_a, c.outgoing_a, c.downstream_poles, c.downstream_faults, c.cop_date,
      ]),
    ]);
  }

  return (
    <Sheet open onOpenChange={(open) => { if (!open) onClose(); }}>
      <SheetContent className="w-[calc(100vw-1rem)] gap-2.5 overflow-y-auto bg-card p-3.5 text-xs tabular-nums sm:max-w-[820px] sm:p-5 [&>*]:shrink-0">
        <div className="flex flex-wrap items-center justify-between gap-2 pr-8">
          <SheetTitle className="text-base font-bold">全城配电箱运行总表</SheetTitle>
          <Button type="button" size="sm" variant="outline" data-testid="matrix-export-csv" disabled={!rows.length} onClick={exportRows}
            className="h-8 gap-1.5 px-2.5 text-xs">
            <Download className="size-3.5" aria-hidden />导出 CSV
          </Button>
        </div>
        <SheetDescription className="text-xs leading-relaxed">{replay
          ? label ? `${replayPrefix} ${label}，电压、电流和亮灭取自历史记录，告警和箱体通信为当前信息。` : `${replayPrefix}，正在读取历史监测记录…`
          : "按告警和下游异常分组，巡测时间为北京时间。"}</SheetDescription>
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-0 flex-1 basis-44">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <input aria-label="筛选配电箱" type="search" value={keyword} onChange={(e) => setKeyword(e.target.value)}
              placeholder="箱号、终端号、名称或道路" className="h-9 w-full rounded-lg border border-border/80 bg-background pl-8 pr-2.5 text-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring" />
          </div>
          <select aria-label="配电箱排序" value={sort} onChange={(e) => setSort(e.target.value)}
            className="h-9 rounded-lg border border-border/80 bg-background px-2.5 text-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring">
            <option value="risk">异常优先</option><option value="current">按进出线电流从大到小</option><option value="code">按箱号从小到大</option>
          </select>
        </div>
        {data && <div data-testid="matrix-health-filters" className="flex flex-wrap gap-1.5 rounded-xl border border-border/60 bg-muted/40 p-1.5">
          {(["all", ...states, "missing"] as const).map((s) => {
            const count = s === "all" ? data.length : data.filter(c => s === "missing" ? !c.coord_valid : cabinetGroup(c) === s).length;
            return (
              <button type="button" key={s} aria-pressed={filter === s} disabled={!count} onClick={() => setFilter(s)}
                className={cn("inline-flex items-center gap-1 rounded-lg px-2.5 py-1 font-medium transition-all disabled:opacity-45",
                  filter === s ? "bg-primary font-semibold text-primary-foreground shadow-sm" : "bg-card/80 text-foreground hover:bg-accent")}>
                {s !== "all" && s !== "missing" && <CabinetIcon group={s} />}
                {s === "all" ? "全部" : s === "missing" ? "缺坐标" : filterLabels[s]} ({count})
              </button>
            );
          })}
        </div>}
        <div key={filter + ":" + keyword + ":" + sort} className="min-h-40 space-y-2.5 pb-4">
          <p role="status" className="font-medium text-muted-foreground">
            {failed ? <button type="button" className="text-primary underline" onClick={retry}>配电箱数据暂不可用，点击重试</button>
              : !data ? "正在读取全城巡测数据…" : rows.length ? "显示 " + rows.length + " 座" : "暂无匹配的配电箱"}
          </p>
          {rows.map((c) => {
            const grp = cabinetGroup(c);
            return (
              <article key={c.rtu_code} className={cn(
                "space-y-2 rounded-xl border border-border/75 bg-card p-3 shadow-sm transition-colors hover:border-primary/45",
                leftStripe[grp],
              )}>
                <header className="flex flex-wrap items-center justify-between gap-1.5">
                  <strong className="min-w-0 break-words text-sm font-bold text-foreground">{c.cabinet_code} {c.name}</strong>
                  <span className={cn("inline-flex items-center gap-1 rounded-md px-2 py-0.5 font-semibold", tone[grp])}>
                    <CabinetIcon group={grp} />{cabinetLabels[grp]}
                    {c.status === "alarm" && " " + c.alarm_count + " 条"}
                  </span>
                </header>
                <p className="break-words text-muted-foreground">
                  终端 <span className="font-mono text-foreground">{c.rtu_code}</span> / 登记 {c.registered_road || "未登记"} / 供电 {c.roads.length} 条道路
                </p>
                <div className="flex flex-wrap gap-x-4 gap-y-1 rounded-lg border border-border/60 bg-muted/35 px-2.5 py-2 font-mono">
                  {cabinetReadings(c).map((line) => (
                    <span
                      key={line}
                      className={cn(
                        isCabinetReadingWarning(line, c.imbalance_status)
                          ? "font-semibold text-orange-700 dark:text-orange-300"
                          : "font-medium text-foreground",
                      )}
                    >
                      {line}
                    </span>
                  ))}
                </div>
                <div className="flex flex-wrap items-center justify-between gap-1">
                  <span>
                    {c.status !== "alarm" && c.alarm_count > 0 && <strong className="text-destructive">箱体告警 {c.alarm_count} 条 / </strong>}
                    下游 {c.downstream_poles} 杆，异常 <strong className={cn(c.downstream_faults > 0 && "text-orange-700 dark:text-orange-300")}>{c.downstream_faults}</strong> 杆
                  </span>
                  <span className="font-mono text-muted-foreground">巡测 {c.cop_date || "暂无"}</span>
                </div>
                <div className="flex flex-wrap gap-1.5 border-t border-border/50 pt-2">
                  <button type="button" className={action} onClick={() => onNavigate("topology", { cabinet_code: c.rtu_code, scope_mode: "cabinet" })}>查看供电地图</button>
                  <button type="button" className={action} onClick={() => onHistory(c.rtu_code)}>历史曲线</button>
                  <button type="button" className={action} onClick={() => onNavigate("control", { target_type: "cabinet", target: c.rtu_code, cabinet_code: c.rtu_code })}>去控灯</button>
                </div>
              </article>
            );
          })}
        </div>
      </SheetContent>
    </Sheet>
  );
}
