import { useMemo, useState } from "react";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { triggerCsvDownload } from "./xlsx-download";
import { useCabinetMatrix } from "./useCabinetMatrix";
import type { NanobotClient } from "@/lib/nanobot-client";
import { cn } from "@/lib/utils";
import { cabinetIconSvg, resolveCabinetVisualKind } from "./map-icons";
import { cabinetGroup, cabinetLabels, cabinetReadings, type DirectoryActions } from "./types";

type MatrixGroup = keyof typeof cabinetLabels;
const states = Object.keys(cabinetLabels) as MatrixGroup[];
const filterLabels = {
  alarm: "箱体告警", offline: "通信离线", downstream_warn: "灯杆异常",
  healthy: "运行正常", disabled: "已停用", unmounted: cabinetLabels.unmounted,
};
const tone = {
  alarm: "bg-destructive/10 text-destructive", offline: "bg-slate-700 text-white",
  downstream_warn: "bg-orange-500/15 text-orange-800 dark:text-orange-300",
  unmounted: "bg-blue-500/10 text-blue-800 dark:text-blue-300",
  healthy: "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300",
  disabled: "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300",
};

function CabinetIcon({ group }: { group: MatrixGroup }) {
  return <span className="shrink-0" dangerouslySetInnerHTML={{ __html: cabinetIconSvg(resolveCabinetVisualKind(group), 16) }} />;
}
const action = "rounded-md border border-border bg-background px-2 py-1.5 hover:bg-accent";

export function CabinetMatrixModal({ client, revision, replay, missing = false, onClose, onHistory, onNavigate }:
  DirectoryActions & { client: NanobotClient; revision?: number; replay?: boolean; missing?: boolean }) {
  const { data, failed, retry, label } = useCabinetMatrix(client, revision, replay);
  const [filter, setFilter] = useState<MatrixGroup | "all" | "missing">(missing ? "missing" : "all");
  const [keyword, setKeyword] = useState("");
  const [sort, setSort] = useState("risk");
  const rows = useMemo(() => {
    const q = keyword.trim().toLowerCase();
    return (data ?? []).filter((c) => (filter === "all" || (filter === "missing" ? !c.coord_valid : cabinetGroup(c) === filter))
      && (!q || [c.cabinet_code, c.rtu_code, c.name, c.registered_road, ...c.roads].some((v) => v.toLowerCase().includes(q))))
      .sort((a, b) => {
        const order = a.cabinet_code.localeCompare(b.cabinet_code, "zh-CN", { numeric: true });
        if (sort === "current") return (b.total_current_a ?? -1) - (a.total_current_a ?? -1) || order;
        if (sort === "code") return order;
        return states.indexOf(a.status) - states.indexOf(b.status)
          || b.alarm_count - a.alarm_count || b.downstream_faults - a.downstream_faults || order;
      });
  }, [data, filter, keyword, sort]);

  function exportRows() {
    triggerCsvDownload("全城配电箱运行总表.csv", [
      ["箱号", "终端编号", "名称", "所属路段", "状态", "总电流(A)", "下挂灯杆", "异常灯杆", "最新采集时间"],
      ...rows.map(c => [
        c.cabinet_code, c.rtu_code, c.name, [...new Set([c.registered_road, ...c.roads].filter(Boolean))].join("、"),
        filterLabels[cabinetGroup(c)], c.total_current_a, c.downstream_poles, c.downstream_faults, c.cop_date,
      ]),
    ]);
  }

  return (
    <Sheet open onOpenChange={(open) => { if (!open) onClose(); }}>
      <SheetContent className="w-[calc(100vw-1rem)] gap-2 overflow-y-auto bg-card p-3 text-xs tabular-nums sm:max-w-[800px] sm:p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 pr-8">
          <SheetTitle className="text-base">全城配电箱运行总表</SheetTitle>
          <button type="button" data-testid="matrix-export-csv" disabled={!rows.length} onClick={exportRows}
            className={cn(action, "disabled:opacity-50")}>导出 CSV</button>
        </div>
        <SheetDescription className="text-xs">{replay
          ? label ? `昨夜回看 ${label}，电压、电流和亮灭取自历史记录，告警和箱体通信为当前信息。` : "昨夜回看，正在读取历史监测记录…"
          : "按告警和下游异常分组，巡测时间为北京时间。"}</SheetDescription>
        <div className="flex flex-wrap items-center gap-2">
          <input aria-label="筛选配电箱" type="search" value={keyword} onChange={(e) => setKeyword(e.target.value)}
            placeholder="箱号、终端号、名称或道路" className="h-9 min-w-0 flex-1 basis-40 rounded-lg border bg-background px-2" />
          <select aria-label="配电箱排序" value={sort} onChange={(e) => setSort(e.target.value)}
            className="h-9 rounded-lg border bg-background px-2">
            <option value="risk">异常优先</option><option value="current">按总电流从大到小</option><option value="code">按箱号从小到大</option>
          </select>
        </div>
        {data && <div data-testid="matrix-health-filters" className="flex flex-wrap gap-1">
          {(["all", ...states, "missing"] as const).map((s) => {
            const count = s === "all" ? data.length : data.filter(c => s === "missing" ? !c.coord_valid : cabinetGroup(c) === s).length;
            return (
              <button type="button" key={s} aria-pressed={filter === s} disabled={!count} onClick={() => setFilter(s)}
                className={cn("inline-flex items-center gap-1 rounded-full px-2.5 py-1.5 disabled:opacity-50",
                  filter === s ? "bg-primary text-primary-foreground" : "bg-muted hover:bg-accent")}>
                {s !== "all" && s !== "missing" && <CabinetIcon group={s} />}
                {s === "all" ? "全部" : s === "missing" ? "缺坐标" : filterLabels[s]} ({count})
              </button>
            );
          })}
        </div>}
        <div key={filter + ":" + keyword + ":" + sort} className="min-h-40 space-y-2 overflow-y-auto overscroll-contain pb-4">
          <p role="status" className="text-muted-foreground">{failed ? <button type="button" onClick={retry}>配电箱数据暂不可用，点击重试</button> : !data ? "正在读取全城巡测数据…" : rows.length ? "显示 " + rows.length + " 座" : "暂无匹配的配电箱"}</p>
          {rows.map((c) => (
            <article key={c.rtu_code} className="space-y-2 rounded-xl border border-border/70 p-3">
              <header className="flex flex-wrap items-center justify-between gap-1">
                <strong className="min-w-0 break-words text-sm">{c.cabinet_code} {c.name}</strong>
                <span className={cn("inline-flex items-center gap-1 rounded-md px-2 py-1 font-medium", tone[cabinetGroup(c)])}>
                  <CabinetIcon group={cabinetGroup(c)} />{cabinetLabels[cabinetGroup(c)]}
                  {c.status === "alarm" && " " + c.alarm_count + " 条"}</span>
              </header>
              <p className="break-words text-muted-foreground">
                终端 {c.rtu_code} / 登记 {c.registered_road || "未登记"} / 供电 {c.roads.length} 条道路
              </p>
              <div className="flex flex-wrap gap-x-4 gap-y-1 rounded-lg bg-muted/50 p-2">
                {cabinetReadings(c).map((line) => <span key={line} className="font-medium">{line}</span>)}
              </div>
              <div className="flex flex-wrap justify-between gap-1">
                <span>{c.status !== "alarm" && c.alarm_count > 0 && "箱体告警 " + c.alarm_count + " 条 / "}下游 {c.downstream_poles} 杆，异常 {c.downstream_faults} 杆</span>
                <span className="text-muted-foreground">巡测 {c.cop_date || "暂无"}</span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                <button type="button" className={action} onClick={() => onNavigate("topology", { cabinet_code: c.rtu_code, scope_mode: "cabinet" })}>查看供电地图</button>
                <button type="button" className={action} onClick={() => onHistory(c.rtu_code)}>历史曲线</button>
                <button type="button" className={action} onClick={() => onNavigate("control", { target_type: "cabinet", target: c.rtu_code, cabinet_code: c.rtu_code })}>去控灯</button>
              </div>
            </article>
          ))}
        </div>
      </SheetContent>
    </Sheet>
  );
}
