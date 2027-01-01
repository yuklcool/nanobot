import { useState } from "react";
import { Download } from "@/icons";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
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
      <span className="flex flex-wrap items-center gap-2">
        含人工选点，确认撤销{scope} {count} 杆？
        <Button size="sm" variant="destructive" disabled={busy} onClick={() => {
          setConfirm("");
          act(road ? { action: "restore", scope: "road", road } : { action: "restore", scope: "all" });
        }}>确认撤销</Button>
        <Button variant="outline" size="sm" onClick={() => setConfirm("")}>取消</Button>
      </span>
    );
    return <Button variant="outline" size="sm" disabled={busy} onClick={() => setConfirm(scope)}>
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
  return (
    <Sheet open onOpenChange={open => { if (!open) close(); }}>
      <SheetContent data-testid="coord-drawer"
        className="flex w-[calc(100vw-1rem)] flex-col gap-3 overflow-y-auto bg-card p-4 text-xs tabular-nums sm:max-w-[570px]">
        <SheetTitle>缺失灯杆位置补填</SheetTitle>
        <SheetDescription className="text-xs">只补录到工作台。估算位置仅供参考，不覆盖人工选点和原台账。</SheetDescription>
        {counts && <>
          <section className="space-y-3 rounded-xl border bg-muted/40 p-3">
            <p>全城原台账缺失 <b>{counts.original}</b> 杆，已补录 {counts.filled} 杆</p>
            <div className="grid grid-cols-3 gap-1">
              {([["待补录", counts.remaining], ["可估算", counts.suggested], ["需地图选点", counts.manual]] as const)
                .map(([title, n]) => <div key={title}><span className="text-muted-foreground">{title}</span>
                  <strong className="block text-xl">{n}</strong></div>)}
            </div>
            <Button size="sm" className="h-auto w-full whitespace-normal py-2" disabled={busy || !counts.suggested}
              onClick={() => act({ action: "apply_suggested", scope: "all" })}>一键补填所有可估算的灯杆位置</Button>
            {undo("", counts.filled)}
          </section>
          <div className="flex flex-wrap items-center gap-2">
            <input type="search" data-testid="coord-search" aria-label="搜索缺坐标灯杆" placeholder="搜道路或杆号..." value={query}
              onChange={e => { setQuery(e.target.value); setConfirm(""); setExpanded(null); }}
              className="h-8 min-w-0 flex-1 basis-36 rounded-lg border bg-background px-2 text-sm" />
            <Button type="button" size="sm" variant="outline" className="h-8 gap-1 px-2 text-xs"
              data-testid="coord-export-csv" disabled={busy || !roads.length} onClick={exportPositions}>
              <Download className="size-3.5" aria-hidden />导出缺位置 CSV
            </Button>
          </div>
        </>}
        <div role="status">{message || (busy ? "正在读取坐标…" : !roads.length && "没有匹配的灯杆")}</div>
        {roads.map(r => {
          const open = expanded === r.road || (expanded === null && !!q && roads.length === 1);
          return <section key={r.road} className="rounded-xl border">
            <button type="button" aria-expanded={open} className="w-full rounded-xl p-3 text-left hover:bg-muted"
              onClick={() => { setExpanded(open ? "" : r.road); setConfirm(""); }}>
              <span className="flex items-center justify-between gap-2">
                <strong className="text-sm">{r.road || "道路待核"}</strong>
                <span>{r.filled} / {r.original} 已补录 {open ? "▴" : "▾"}</span>
              </span>
              <span className="mt-1 block text-muted-foreground">可估算 {r.suggested} 杆，需地图选点 {r.manual} 杆</span>
            </button>
            {open && <div className="px-3">
              <div className="flex flex-wrap gap-2 pb-3">
                <Button size="sm" disabled={busy || !r.suggested} onClick={() =>
                  act({ action: "apply_suggested", scope: "road", road: r.road })}>一键补填本路可估算的灯杆位置</Button>
                {undo(r.road, r.filled)}
              </div>
              {byRoad.get(r.road)?.map(p =>
                <article key={p.pole_code} className="space-y-1.5 border-t py-3">
                  <p className="break-all font-medium">{p.pole_code} <span className="text-muted-foreground">{p.cabinet_code}</span></p>
                  {p.lng && p.lat ? <p>{p.current_source === "map_picked" ? "人工选点" : "估算位置"} {p.lng}, {p.lat}</p>
                    : p.suggested_lng && <p className="font-medium text-primary">推荐 {p.suggested_lng}, {p.suggested_lat}</p>}
                  <p className="text-muted-foreground">{p.basis}</p>
                  <div className="flex flex-wrap gap-2">
                    <Button size="sm" variant="outline" disabled={busy} onClick={() => pick(p)}>
                      {p.current_source ? "地图重新选点" : "地图选点"}
                    </Button>
                    {(p.current_source || p.suggested_lng) && <Button size="sm" variant="outline" disabled={busy}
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
