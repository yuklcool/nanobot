import { useEffect, useMemo, useState } from "react";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import type { NanobotClient } from "@/lib/nanobot-client";
import { cn } from "@/lib/utils";
import { healthLabels, normalizeCabinets, type CabinetHealth, type CabinetStatus, type DirectoryActions } from "./types";

const states = Object.keys(healthLabels) as CabinetStatus[];
const tone = {
  alarm: "bg-destructive/10 text-destructive", offline: "bg-orange-500/15 text-orange-800 dark:text-orange-300",
  downstream_warn: "bg-sky-500/10 text-sky-800 dark:text-sky-300",
  healthy: "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300", disabled: "bg-muted text-muted-foreground",
};
const action = "rounded-md border border-border bg-background px-2 py-1.5 hover:bg-accent";

export function CabinetMatrixModal({ client, onClose, onHistory, onNavigate }: DirectoryActions & { client: NanobotClient }) {
  const [data, setData] = useState<CabinetHealth[] | null>(null);
  const [filter, setFilter] = useState<CabinetStatus | "all">("all");
  const [keyword, setKeyword] = useState("");
  const [sort, setSort] = useState("risk");
  const begin = useToastAttempt("cabinet-matrix");
  useEffect(() => {
    let current = true;
    void client.requestMutation("smartlight.canvas.cabinet_matrix", {}).then((raw) => {
      if (current) setData(normalizeCabinets(raw));
    }).catch(() => {
      if (!current) return;
      setData([]);
      begin().show?.({ tone: "error", message: "无法加载配电箱健康矩阵，请稍后重试" });
    });
    return () => { current = false; };
  }, [client, begin]);

  const rows = useMemo(() => {
    const q = keyword.trim().toLowerCase();
    return (data ?? []).filter((c) => (filter === "all" || c.status === filter)
      && (!q || [c.cabinet_code, c.rtu_code, c.name, c.registered_road, ...c.roads].some((v) => v.toLowerCase().includes(q))))
      .sort((a, b) => {
        const order = a.cabinet_code.localeCompare(b.cabinet_code, "zh-CN", { numeric: true });
        if (sort === "current") return (b.total_current_a ?? -1) - (a.total_current_a ?? -1) || order;
        if (sort === "code") return order;
        return states.indexOf(a.status) - states.indexOf(b.status)
          || b.alarm_count - a.alarm_count || b.downstream_faults - a.downstream_faults || order;
      });
  }, [data, filter, keyword, sort]);

  return (
    <Sheet open onOpenChange={(open) => { if (!open) onClose(); }}>
      <SheetContent className="w-[calc(100vw-1rem)] gap-2 overflow-y-auto bg-card p-3 text-xs tabular-nums sm:max-w-[800px] sm:p-4">
        <SheetTitle className="pr-8 text-base">全城配电箱健康矩阵</SheetTitle>
        <SheetDescription className="text-xs">末次巡测按北京时间显示，离线和停用设备仅展示最后记录。</SheetDescription>
        {data && <div className="flex flex-wrap gap-1">
          {(["all", ...states] as const).map((s) => (
            <button type="button" key={s} aria-pressed={filter === s} onClick={() => setFilter(s)}
              className={cn("rounded-full px-2.5 py-1.5", filter === s ? "bg-primary text-primary-foreground" : "bg-muted hover:bg-accent")}>
              {s === "all" ? "全部" : healthLabels[s]} ({s === "all" ? data.length : data.filter((c) => c.status === s).length})
            </button>
          ))}
        </div>}
        <div className="flex flex-wrap items-center gap-2">
          <input aria-label="筛选配电箱" type="search" value={keyword} onChange={(e) => setKeyword(e.target.value)}
            placeholder="箱号、终端号、名称或道路" className="h-9 min-w-0 flex-1 basis-40 rounded-lg border bg-background px-2" />
          <select aria-label="配电箱排序" value={sort} onChange={(e) => setSort(e.target.value)}
            className="h-9 rounded-lg border bg-background px-2">
            <option value="risk">异常优先</option><option value="current">总电流降序</option><option value="code">箱号升序</option>
          </select>
        </div>
        <div key={filter + ":" + keyword + ":" + sort} className="min-h-40 space-y-2 overflow-y-auto overscroll-contain">
          <p role="status" className="text-muted-foreground">{!data ? "正在读取全城巡测数据…" : rows.length ? "显示 " + rows.length + " 座" : "暂无匹配的配电箱"}</p>
          {rows.map((c) => (
            <article key={c.rtu_code} className="space-y-2 rounded-xl border border-border/70 p-3">
              <header className="flex flex-wrap items-center justify-between gap-1">
                <strong className="min-w-0 break-words text-sm">{c.cabinet_code} {c.name}</strong>
                <span className={cn("rounded-md px-2 py-1 font-medium", tone[c.status])}>{healthLabels[c.status]}</span>
              </header>
              <p className="break-words text-muted-foreground">
                终端 {c.rtu_code} / 登记 {c.registered_road || "未登记"} / 供电 {c.roads.length} 条道路
              </p>
              <div className="flex flex-wrap gap-x-4 gap-y-1 rounded-lg bg-muted/50 p-2">
                <strong>总电流 {c.total_current_a === undefined ? "暂无" : c.total_current_a + " A"}</strong>
                <span>A/B/C 相电压 {[c.u_a, c.u_b, c.u_c].map((v) => v ?? "暂无").join(" / ")} V</span>
                <span>不平衡度 {c.imbalance_pct !== undefined && c.imbalance_pct + "% "}{c.imbalance_status}</span>
              </div>
              <div className="flex flex-wrap justify-between gap-1">
                <span>箱体告警 {c.alarm_count} 条 / 下游 {c.downstream_poles} 杆，异常 {c.downstream_faults} 杆</span>
                <span className="text-muted-foreground">巡测 {c.cop_date || "暂无"}</span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                <button type="button" className={action} onClick={() => onNavigate("topology", { cabinet_code: c.rtu_code, scope_mode: "cabinet" })}>定位拓扑</button>
                <button type="button" className={action} onClick={() => onHistory(c.rtu_code)}>历史曲线</button>
                <button type="button" className={action} onClick={() => onNavigate("control", { target_type: "cabinet", target: c.rtu_code, cabinet_code: c.rtu_code })}>送入控灯</button>
              </div>
            </article>
          ))}
        </div>
      </SheetContent>
    </Sheet>
  );
}
