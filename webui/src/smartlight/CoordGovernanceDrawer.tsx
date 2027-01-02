import { useState } from "react";
import { Download, Globe2, Search } from "@/icons";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { cn } from "@/lib/utils";
import { triggerCsvDownload } from "./xlsx-download";
import type { CoordAction, CoordItem, CoordPreview } from "./types";

export interface CoordinateActions {
  open: () => void;
  act: (request: CoordAction) => void;
  pick: (target: CoordItem) => void;
  busy: boolean;
}

export function CoordGovernanceDrawer({ data, actions, close, message }: {
  data: CoordPreview | null;
  actions: CoordinateActions;
  close: () => void;
  message: string;
}) {
  const [query, setQuery] = useState("");
  const [expanded, setExpanded] = useState<string | null>(null);
  const [confirm, setConfirm] = useState("");
  const q = query.trim().toLowerCase();
  const counts = data?.summary;
  const { act, pick, busy } = actions;

  function undo(road: string, count: number) {
    if (!count) return null;
    const scope = road || "全城";
    if (confirm === scope) return (
      <span className="flex flex-wrap items-center gap-2 rounded-lg border border-destructive/30 bg-destructive/10 px-2.5 py-1.5 font-medium text-destructive">
        含人工选点，确认撤销{scope} {count} 杆？
        <Button size="sm" variant="destructive" className="h-7 text-xs" disabled={busy} onClick={() => {
          setConfirm("");
          act(road ? { action: "restore", scope: "road", road } : { action: "restore", scope: "all" });
        }}>确认撤销</Button>
        <Button variant="outline" size="sm" className="h-7 text-xs" onClick={() => setConfirm("")}>取消</Button>
      </span>
    );
    return <Button variant="outline" size="sm" className="h-8 text-xs" disabled={busy} onClick={() => setConfirm(scope)}>
      {road ? "撤销本路补录" : "撤销全部本地补录"}
    </Button>;
  }

  const byRoad = new Map<string, CoordItem[]>();
  for (const pole of data?.items ?? []) {
    if (q && ![pole.road, pole.pole_code, pole.cabinet_code].some(v => v?.toLowerCase().includes(q))) continue;
    const items = byRoad.get(pole.road) ?? [];
    items.push(pole);
    byRoad.set(pole.road, items);
  }
  const roads = (data?.roads ?? []).filter(r => byRoad.has(r.road));

  function exportPositions() {
    triggerCsvDownload("缺位置灯杆清单.csv", [
      ["所属道路", "灯杆编号", "配电箱", "补填状态", "当前经度", "当前纬度", "建议经度", "建议纬度", "位置依据"],
      ...roads.flatMap(r => byRoad.get(r.road) ?? []).map(p => [
        p.road, p.pole_code, p.cabinet_code,
        p.current_source === "map_picked" ? "已人工选点" : p.current_source === "interpolated" ? "已采用估算位置"
          : p.suggested_lng != null && p.suggested_lat != null ? "可估算" : "需地图选点",
        p.lng, p.lat, p.suggested_lng, p.suggested_lat, p.basis,
      ]),
    ]);
  }
  const totalPct = counts && counts.original > 0 ? Math.min(100, Math.round((counts.filled / counts.original) * 100)) : 0;

  return (
    <Sheet open onOpenChange={open => { if (!open) close(); }}>
      <SheetContent data-testid="coord-drawer"
        className="flex w-[calc(100vw-1rem)] flex-col gap-3 overflow-y-auto bg-card p-4 text-xs tabular-nums sm:max-w-[590px] sm:p-5 [&>*]:shrink-0">
        <SheetTitle className="flex items-center gap-2 pr-6 text-base font-bold">
          <Globe2 className="size-4 text-primary" aria-hidden />
          <span>缺失灯杆位置补填</span>
        </SheetTitle>
        <SheetDescription className="text-xs leading-relaxed">只补录到工作台。估算位置仅供参考，不覆盖人工选点和原台账。</SheetDescription>
        {counts && <>
          <section className="space-y-3 rounded-xl border border-primary/25 bg-gradient-to-br from-primary/[0.08] via-primary/[0.02] to-transparent p-3.5 shadow-sm">
            <div className="flex items-center justify-between gap-2">
              <p className="font-medium text-foreground">全城原台账缺失 <b className="font-mono">{counts.original}</b> 杆，已补录 <b className="font-mono text-emerald-700 dark:text-emerald-300">{counts.filled}</b> 杆</p>
              <span className="font-mono font-semibold text-primary">{totalPct}%</span>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
              <div className="h-full rounded-full bg-emerald-500 transition-all" style={{ width: `${totalPct}%` }} />
            </div>
            <div className="grid grid-cols-3 gap-2">
              {([["待补录", counts.remaining, "text-foreground"], ["可估算", counts.suggested, "text-primary"], ["需地图选点", counts.manual, "text-orange-700 dark:text-orange-300"]] as const)
                .map(([title, n, color]) => (
                  <div key={title} className="rounded-lg border border-border/70 bg-card/90 p-2 text-center">
                    <span className="text-[11px] text-muted-foreground">{title}</span>
                    <strong className={cn("mt-0.5 block font-mono text-lg font-bold", color)}>{n}</strong>
                  </div>
                ))}
            </div>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" className="h-auto flex-1 whitespace-normal py-2 font-semibold shadow-sm" disabled={busy || !counts.suggested}
                onClick={() => act({ action: "apply_suggested", scope: "all" })}>一键补填所有可估算的灯杆位置</Button>
              {undo("", counts.filled)}
            </div>
          </section>
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative min-w-0 flex-1 basis-36">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
              <input type="search" data-testid="coord-search" aria-label="搜索缺坐标灯杆" placeholder="搜道路或杆号..." value={query}
                onChange={e => { setQuery(e.target.value); setConfirm(""); setExpanded(null); }}
                className="h-8 w-full rounded-lg border border-border/80 bg-background pl-8 pr-2.5 text-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring" />
            </div>
            <Button type="button" size="sm" variant="outline" className="h-8 gap-1.5 px-2.5 text-xs"
              data-testid="coord-export-csv" disabled={busy || !roads.length} onClick={exportPositions}>
              <Download className="size-3.5" aria-hidden />导出缺位置 CSV
            </Button>
          </div>
        </>}
        {(message || busy || !roads.length) && (
          <div role="status" className={cn(
            "rounded-lg px-3 py-1.5 font-medium",
            message || busy ? "border border-primary/25 bg-primary/5 text-primary" : "border border-dashed border-border/70 bg-muted/20 text-center text-muted-foreground",
          )}>
            {message || (busy ? "正在读取坐标…" : "没有匹配的灯杆")}
          </div>
        )}
        {roads.map(r => {
          const open = expanded === r.road || (expanded === null && !!q && roads.length === 1);
          const roadPct = r.original > 0 ? Math.min(100, Math.round((r.filled / r.original) * 100)) : 0;
          return <section key={r.road} className={cn("shrink-0 overflow-hidden rounded-xl border transition-colors", open ? "border-primary/45 bg-card shadow-sm" : "border-border/75 bg-card")}>
            <button type="button" aria-expanded={open} className="w-full p-3 text-left transition-colors hover:bg-muted/45"
              onClick={() => { setExpanded(open ? "" : r.road); setConfirm(""); }}>
              <span className="flex items-center justify-between gap-2">
                <strong className="text-sm font-bold text-foreground">{r.road || "道路待核"}</strong>
                <span className="font-mono text-xs font-semibold text-primary">{r.filled} / {r.original} 已补录 {open ? "▴" : "▾"}</span>
              </span>
              <span className="mt-1.5 block h-1.5 w-full overflow-hidden rounded-full bg-muted" aria-hidden>
                <span className="block h-full rounded-full bg-emerald-500 transition-all" style={{ width: `${roadPct}%` }} />
              </span>
              <span className="mt-1.5 block text-muted-foreground">可估算 {r.suggested} 杆，需地图选点 {r.manual} 杆</span>
            </button>
            {open && <div className="border-t border-border/60 bg-muted/15 px-3 pb-2 pt-2.5">
              <div className="flex flex-wrap gap-2 pb-2.5">
                <Button size="sm" className="h-8 text-xs font-semibold" disabled={busy || !r.suggested} onClick={() =>
                  act({ action: "apply_suggested", scope: "road", road: r.road })}>一键补填本路可估算的灯杆位置</Button>
                {undo(r.road, r.filled)}
              </div>
              {byRoad.get(r.road)?.map(p =>
                <article key={p.pole_code} className="space-y-1.5 border-t border-border/50 py-2.5">
                  <p className="flex flex-wrap items-center justify-between gap-1 break-all font-semibold text-foreground">
                    <span>{p.pole_code}</span>
                    {p.cabinet_code && <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px] font-normal text-muted-foreground">{p.cabinet_code}</span>}
                  </p>
                  {p.lng && p.lat ? (
                    <p className="font-mono font-medium text-emerald-700 dark:text-emerald-300">
                      {p.current_source === "map_picked" ? "人工选点" : "估算位置"} {p.lng}, {p.lat}
                    </p>
                  ) : p.suggested_lng && (
                    <p className="font-mono font-medium text-primary">推荐 {p.suggested_lng}, {p.suggested_lat}</p>
                  )}
                  <p className="leading-relaxed text-muted-foreground">{p.basis}</p>
                  <div className="flex flex-wrap gap-1.5 pt-0.5">
                    <Button size="sm" variant="outline" className="h-7 text-xs" disabled={busy} onClick={() => pick(p)}>
                      {p.current_source ? "地图重新选点" : "地图选点"}
                    </Button>
                    {(p.current_source || p.suggested_lng) && <Button size="sm" variant="outline" className="h-7 text-xs" disabled={busy}
                      onClick={() => act({ action: p.current_source ? "restore" : "apply_suggested", scope: "pole", pole_code: p.pole_code })}>
                      {p.current_source ? "撤销补录" : "采用估算位置"}
                    </Button>}
                  </div>
                </article>)}
            </div>}
          </section>;
        })}
      </SheetContent>
    </Sheet>
  );
}
