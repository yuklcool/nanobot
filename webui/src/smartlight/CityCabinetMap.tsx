import { useMemo, useState } from "react";
import type { NanobotClient } from "@/lib/nanobot-client";
import { cn } from "@/lib/utils";
import { LeafletMapCanvas, type CityPoint } from "./LeafletMapCanvas";
import { CopyCoordinatesButton } from "./CopyCoordinatesButton";
import { type GisBasemapLayer } from "./map-geometry";
import { cabinetGroup, cabinetLabels, cabinetReadings, hasHezhouCoord } from "./types";
import { useCabinetMatrix } from "./useCabinetMatrix";

const filters = ["显示全部", "只看箱体告警", "只看异常箱"] as const;
const empty = [] as const;

export function CityCabinetMap({ client, replay, revision, layer, onLayer, isActive, onMissing, onDrill }: {
  client: NanobotClient;
  revision: number;
  replay?: boolean;
  layer: GisBasemapLayer;
  onLayer: (layer: GisBasemapLayer) => void;
  isActive: boolean;
  onMissing: () => void;
  onDrill: (code: string) => void;
}) {
  const { data: rows, failed, retry, label } = useCabinetMatrix(client, revision, replay);
  const [filter, setFilter] = useState<typeof filters[number]>("显示全部");
  const [selected, setSelected] = useState("");
  const [expanded, setExpanded] = useState(false);
  const mapped = useMemo(() => (rows ?? []).filter((c): c is CityPoint => c.coord_valid && hasHezhouCoord(c)), [rows]);
  const points = useMemo(() => mapped.filter((c) => filter === "显示全部" || c.status === "alarm"
    || (filter === "只看异常箱" && (c.status === "offline" || c.status === "downstream_warn"))), [mapped, filter]);
  const box = points.find((c) => (c.rtu_code || c.cabinet_code) === selected);
  if (failed) return <button type="button" onClick={retry} className="p-3 text-sm text-primary">鸟瞰数据暂不可用，点击重试</button>;
  if (!rows) return <p role="status" className="py-6 text-center text-sm">正在加载全城配电箱位置…</p>;
  return (
    <section aria-label="全城配电箱分布" className="space-y-2 text-xs tabular-nums">
      <div className="flex flex-wrap items-center gap-1.5">
        {filters.map((f) => (
          <button key={f} type="button" aria-pressed={f === filter} onClick={() => { setFilter(f); setSelected(""); }}
            className={cn("rounded-full px-2.5 py-1.5", f === filter ? "bg-primary text-primary-foreground" : "bg-muted hover:bg-accent")}>
            {f}
          </button>
        ))}
        <button type="button" onClick={onMissing} className="ml-auto py-1 text-primary underline underline-offset-2">
          缺坐标 {rows.length - mapped.length} 箱
        </button>
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-muted-foreground">
        {(["alarm", "offline", "downstream_warn", "healthy", "unmounted", "disabled"] as const).map((status) => (
          <span key={status} className="inline-flex items-center gap-1">
            <span className={cn("size-2 rounded-full", status === "healthy" || status === "unmounted" ? "bg-blue-600"
              : status === "disabled" ? "bg-slate-500" : status === "downstream_warn" ? "bg-orange-500" : "bg-red-600")} />
            {cabinetLabels[status]} {mapped.filter((c) => cabinetGroup(c) === status).length}
          </span>
        ))}
      </div>
      <div className="relative">
        <LeafletMapCanvas layer={layer} onSelectLayer={onLayer} isActive={isActive} expanded={expanded}
          onToggleExpand={() => setExpanded(!expanded)} showCables={false} loading={false}
          cabinets={empty} poles={empty} flyTarget={null} fitTriggerKey={filter + ":" + revision}
          selectedKind={box ? "cabinet" : null} selectedId={selected} cityPoints={points}
          onCitySelect={(c) => setSelected(c.rtu_code || c.cabinet_code)} />
        {box && (
          <aside data-testid="city-summary" className="absolute bottom-10 left-2 z-[1101] max-h-[calc(100%-3rem)] w-[min(22rem,calc(100%-3.5rem))] space-y-1 overflow-y-auto rounded-xl border bg-card/95 p-2.5 shadow-lg">
            <div className="flex items-start gap-1.5">
              <strong className="min-w-0 flex-1 break-words">{box.cabinet_code} {box.name}</strong>
              <button aria-label="关闭配电箱摘要" type="button" className="px-1" onClick={() => setSelected("")}>×</button>
            </div>
            <p className="font-medium">{cabinetLabels[cabinetGroup(box)]}</p>
            {cabinetReadings(box).map((line) => <p key={line}>{line}</p>)}
            <p>下游 {box.downstream_poles} 杆，异常 {box.downstream_faults} 杆</p>
            <p className="text-muted-foreground">{replay ? "满亮复盘 " + label + "，采样 " : "巡测 "}{box.cop_date || "暂无"}</p>
            <div className="flex flex-wrap gap-1.5">
              <button type="button" className="rounded-md bg-primary px-2 py-1.5 text-primary-foreground"
                onClick={() => onDrill(selected)}>查看拓扑与接线图</button>
              <CopyCoordinatesButton point={box} road={box.registered_road} name={box.name || box.cabinet_code} />
            </div>
          </aside>
        )}
      </div>
    </section>
  );
}
