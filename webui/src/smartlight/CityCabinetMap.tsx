import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import type { NanobotClient } from "@/lib/nanobot-client";
import { cn } from "@/lib/utils";
import { LeafletMapCanvas, type CityPoint } from "./LeafletMapCanvas";
import { CopyCoordinatesButton } from "./CopyCoordinatesButton";
import { type GisBasemapLayer } from "./map-geometry";
import { cabinetIconSvg, resolveCabinetVisualKind } from "./map-icons";
import { cabinetGroup, cabinetLabels, cabinetReadings, hasHezhouCoord, isCabinetReadingWarning } from "./types";
import { replayTitle } from "./types";
import { useCabinetMatrix } from "./useCabinetMatrix";

const filters = ["全部配电箱", "仅箱体告警", "全部异常（含离线和灯杆异常）"] as const;
const empty = [] as const;
const summaryBadgeTone: Record<keyof typeof cabinetLabels, string> = {
  alarm: "bg-destructive/10 text-destructive",
  offline: "bg-slate-700 text-white",
  downstream_warn: "bg-orange-500/15 text-orange-800 dark:text-orange-300",
  unmounted: "bg-blue-500/10 text-blue-800 dark:text-blue-300",
  healthy: "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300",
  disabled: "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300",
};

export function CityCabinetMap({ client, replay, today, revision, layer, onLayer, isActive, onMissing, onDrill }: {
  client: NanobotClient;
  revision: number;
  replay?: boolean;
  today?: string;
  layer: GisBasemapLayer;
  onLayer: (layer: GisBasemapLayer) => void;
  isActive: boolean;
  onMissing: () => void;
  onDrill: (code: string) => void;
}) {
  const { data: rows, failed, retry, label } = useCabinetMatrix(client, revision, replay);
  const [filter, setFilter] = useState<typeof filters[number]>(filters[0]);
  const [selected, setSelected] = useState("");
  const [expanded, setExpanded] = useState(false);
  const mapped = useMemo(() => (rows ?? []).filter((c): c is CityPoint => c.coord_valid && hasHezhouCoord(c)), [rows]);
  const points = useMemo(() => mapped.filter((c) => filter === filters[0] || c.status === "alarm"
    || (filter === filters[2] && (c.status === "offline" || c.status === "downstream_warn"))), [mapped, filter]);
  const box = points.find((c) => (c.rtu_code || c.cabinet_code) === selected);
  if (failed) return <button type="button" onClick={retry} className="sl-card rounded-xl p-4 text-sm font-medium text-primary">全城配电箱数据暂不可用，点击重试</button>;
  if (!rows) return <p role="status" className="sl-card rounded-xl py-8 text-center text-sm text-muted-foreground">正在加载全城配电箱位置…</p>;
  return (
    <section aria-label="全城配电箱分布" className="space-y-2.5 text-xs tabular-nums">
      <div className="sl-card space-y-2.5 rounded-xl p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="inline-flex flex-wrap gap-1 rounded-xl border border-border/60 bg-muted/60 p-1">
            {filters.map((f) => (
              <button key={f} type="button" aria-pressed={f === filter} onClick={() => { setFilter(f); setSelected(""); }}
                className={cn("rounded-lg px-3 py-1 font-medium transition-all", f === filter ? "bg-primary font-semibold text-primary-foreground shadow-sm" : "text-muted-foreground hover:bg-card hover:text-foreground")}>
                {f}
              </button>
            ))}
          </div>
          <button type="button" onClick={onMissing} className="rounded-lg border border-primary/30 bg-primary/5 px-2.5 py-1 font-semibold text-primary transition-colors hover:bg-primary/10">
            缺坐标 {rows.length - mapped.length} 箱
          </button>
        </div>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 border-t border-border/50 pt-2 text-muted-foreground">
          {(["alarm", "offline", "downstream_warn", "healthy", "unmounted", "disabled"] as const).map((status) => (
            <span key={status} className="inline-flex items-center gap-1.5 font-medium">
              <span dangerouslySetInnerHTML={{ __html: cabinetIconSvg(resolveCabinetVisualKind(status), 16) }} />
              {cabinetLabels[status]} {mapped.filter((c) => cabinetGroup(c) === status).length}
            </span>
          ))}
        </div>
      </div>

      <div className="relative">
        <LeafletMapCanvas layer={layer} onSelectLayer={onLayer} isActive={isActive} expanded={expanded}
          onToggleExpand={() => setExpanded(!expanded)} showCables={false} loading={false}
          cabinets={empty} poles={empty} flyTarget={null} fitTriggerKey={filter + ":" + revision}
          selectedKind={box ? "cabinet" : null} selectedId={selected} cityPoints={points}
          onCitySelect={(c) => setSelected(c.rtu_code || c.cabinet_code)} />
        {box && (
          <aside data-testid="city-summary" className="absolute bottom-10 left-2.5 z-[1101] max-h-[calc(100%-3rem)] w-[min(22.5rem,calc(100%-3.5rem))] space-y-2 overflow-y-auto rounded-xl border border-border/80 bg-card/95 p-3 shadow-xl backdrop-blur-sm">
            <div className="flex items-start justify-between gap-2">
              <strong className="min-w-0 flex-1 break-words text-sm font-bold text-foreground">{box.cabinet_code} {box.name}</strong>
              <button aria-label="关闭配电箱摘要" type="button" className="rounded px-1.5 py-0.5 text-sm text-muted-foreground hover:bg-muted hover:text-foreground" onClick={() => setSelected("")}>×</button>
            </div>
            <p className={cn("inline-block rounded-md px-2 py-0.5 font-semibold", summaryBadgeTone[cabinetGroup(box)])}>
              {cabinetLabels[cabinetGroup(box)]}
            </p>
            <div className="space-y-0.5 rounded-lg border border-border/60 bg-muted/35 p-2 font-mono text-[11px]">
              {cabinetReadings(box).map((line) => (
                <p
                  key={line}
                  className={cn(isCabinetReadingWarning(line, box.imbalance_status) && "font-semibold text-orange-700 dark:text-orange-300")}
                >
                  {line}
                </p>
              ))}
            </div>
            <p className="font-medium">下游 {box.downstream_poles} 杆，异常 <strong className={cn(box.downstream_faults > 0 && "text-orange-700 dark:text-orange-300")}>{box.downstream_faults}</strong> 杆</p>
            <p className="font-mono text-[11px] text-muted-foreground">{replay ? replayTitle(label, today) + " " + label + "，采样 " : "巡测 "}{box.cop_date || "暂无"}</p>
            <div className="flex flex-wrap gap-1.5 border-t border-border/50 pt-2">
              <Button type="button" size="sm" className="h-7 px-2.5 text-xs font-semibold"
                onClick={() => onDrill(selected)}>查看供电范围与接线图</Button>
              <CopyCoordinatesButton point={box} road={box.registered_road} name={box.name || box.cabinet_code} />
            </div>
          </aside>
        )}
      </div>
    </section>
  );
}
