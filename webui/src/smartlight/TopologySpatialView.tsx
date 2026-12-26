import { useEffect, useMemo, useState, type FormEvent } from "react";
import { MessageSquare, Minus, Plus, RotateCcw, Search, ShieldCheck, Zap } from "@/icons";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import type {
  CanvasCabinetNode,
  CanvasPoleNode,
  CanvasTopologyResponse,
  SmartLightCanvasFocusTarget,
  SmartLightCanvasTab,
} from "./types";

type SelectedEntity =
  | { kind: "cabinet"; item: CanvasCabinetNode }
  | { kind: "pole"; item: CanvasPoleNode };

interface ProjectedPoint {
  x: number;
  y: number;
}

const SVG_W = 540;
const SVG_H = 250;
const PAD_X = 38;
const PAD_Y = 32;

function hasValidCoord(lng: number, lat: number): boolean {
  return Number.isFinite(lng) && Number.isFinite(lat) && Math.abs(lng) > 1 && Math.abs(lat) > 1;
}

function projectNodes(
  cabinets: CanvasCabinetNode[],
  poles: CanvasPoleNode[],
  zoom: number,
): {
  cabCoords: Map<string, ProjectedPoint>;
  poleCoords: Map<string, ProjectedPoint>;
} {
  const validLngs: number[] = [];
  const validLats: number[] = [];
  for (const c of cabinets) {
    if (hasValidCoord(c.lng, c.lat)) {
      validLngs.push(c.lng);
      validLats.push(c.lat);
    }
  }
  for (const p of poles) {
    if (hasValidCoord(p.lng, p.lat)) {
      validLngs.push(p.lng);
      validLats.push(p.lat);
    }
  }

  const minLng = validLngs.length > 0 ? Math.min(...validLngs) : 111.5;
  const maxLng = validLngs.length > 0 ? Math.max(...validLngs) : 111.6;
  const minLat = validLats.length > 0 ? Math.min(...validLats) : 24.38;
  const maxLat = validLats.length > 0 ? Math.max(...validLats) : 24.45;
  const spanLng = Math.max(0.0004, maxLng - minLng);
  const spanLat = Math.max(0.0004, maxLat - minLat);

  const usableW = SVG_W - PAD_X * 2;
  const usableH = SVG_H - PAD_Y * 2;
  const cx = SVG_W / 2;
  const cy = SVG_H / 2;

  const scalePt = (rawX: number, rawY: number): ProjectedPoint => ({
    x: Math.max(18, Math.min(SVG_W - 18, cx + (rawX - cx) * zoom)),
    y: Math.max(18, Math.min(SVG_H - 18, cy + (rawY - cy) * zoom)),
  });

  const cabCoords = new Map<string, ProjectedPoint>();
  cabinets.forEach((cab, idx) => {
    if (hasValidCoord(cab.lng, cab.lat)) {
      const rx = PAD_X + ((cab.lng - minLng) / spanLng) * usableW;
      const ry = SVG_H - PAD_Y - ((cab.lat - minLat) / spanLat) * usableH;
      cabCoords.set(cab.cabinet_id || cab.rtu_code, scalePt(rx, ry));
    } else {
      const rx = PAD_X + ((idx + 1) / (cabinets.length + 1)) * usableW;
      const ry = 72 + (idx % 3) * 52;
      cabCoords.set(cab.cabinet_id || cab.rtu_code, scalePt(rx, ry));
    }
  });

  const poleCoords = new Map<string, ProjectedPoint>();
  poles.forEach((pole, idx) => {
    if (hasValidCoord(pole.lng, pole.lat)) {
      const rx = PAD_X + ((pole.lng - minLng) / spanLng) * usableW;
      const ry = SVG_H - PAD_Y - ((pole.lat - minLat) / spanLat) * usableH;
      poleCoords.set(pole.pole_id || pole.pole_code, scalePt(rx, ry));
    } else {
      const cols = Math.max(6, Math.ceil(Math.sqrt(poles.length * 2)));
      const col = idx % cols;
      const row = Math.floor(idx / cols);
      const rows = Math.max(1, Math.ceil(poles.length / cols));
      const rx = PAD_X + ((col + 0.5) / cols) * usableW;
      const ry = PAD_Y + 24 + ((row + 0.5) / rows) * (usableH - 32);
      poleCoords.set(pole.pole_id || pole.pole_code, scalePt(rx, ry));
    }
  });

  return { cabCoords, poleCoords };
}

function cabinetFill(status: CanvasCabinetNode["status"]): string {
  if (status === "offline" || status === "alarm") return "hsl(var(--destructive))";
  if (status === "disabled") return "hsl(var(--muted-foreground))";
  return "hsl(var(--primary))";
}

function poleFill(status: CanvasPoleNode["status"]): string {
  if (status === "unlit" || status === "alarm") return "hsl(var(--destructive))";
  if (status === "daytime_off") return "#0ea5e9";
  return "#10b981";
}

function verdictBadgeClass(level: string): string {
  if (level === "cabinet_root_cause") return "bg-destructive text-destructive-foreground";
  if (level === "isolated_lamp") return "bg-orange-500/20 text-orange-800 dark:text-orange-200";
  if (level === "daytime_cut") return "bg-sky-500/15 text-sky-700 dark:text-sky-300";
  return "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300";
}

export function TopologySpatialView({
  data,
  loading,
  focus,
  focusSeq,
  onQuery,
  onNavigateTab,
  onSendPrompt,
}: {
  data: CanvasTopologyResponse | null;
  loading: boolean;
  focus: SmartLightCanvasFocusTarget | null;
  focusSeq: number;
  onQuery: (params: { road?: string; cabinet_code?: string; search?: string }) => void;
  onNavigateTab: (tab: SmartLightCanvasTab, focus?: SmartLightCanvasFocusTarget) => void;
  onSendPrompt: (prompt: string) => void;
}) {
  const [roadInput, setRoadInput] = useState<string>("");
  const [searchInput, setSearchInput] = useState<string>("");
  const [zoom, setZoom] = useState<number>(1);
  const [selectedKey, setSelectedKey] = useState<string>("");

  useEffect(() => {
    if (!data) return;
    if (data.selected.road && !roadInput) {
      setRoadInput(data.selected.road);
    }
  }, [data, roadInput]);

  useEffect(() => {
    if (!focus) return;
    if (focus.road !== undefined) setRoadInput(focus.road);
    if (focus.pole_code) setSearchInput(focus.pole_code);
    else if (focus.cabinet_code || focus.rtu_code) setSearchInput(focus.cabinet_code ?? focus.rtu_code ?? "");
  }, [focus, focusSeq]);

  const filteredCabinets = useMemo(() => {
    if (!data) return [];
    const q = searchInput.trim().toLowerCase();
    if (!q) return data.cabinets;
    const matched = data.cabinets.filter(
      (c) =>
        c.name.toLowerCase().includes(q)
        || c.cabinet_code.toLowerCase().includes(q)
        || c.rtu_code.toLowerCase().includes(q)
        || c.road.toLowerCase().includes(q),
    );
    return matched.length > 0 ? matched : data.cabinets;
  }, [data, searchInput]);

  const filteredPoles = useMemo(() => {
    if (!data) return [];
    const q = searchInput.trim().toLowerCase();
    if (!q) return data.poles;
    const matched = data.poles.filter(
      (p) =>
        p.pole_code.toLowerCase().includes(q)
        || p.road.toLowerCase().includes(q)
        || p.cabinet_code.toLowerCase().includes(q),
    );
    return matched.length > 0 ? matched : data.poles;
  }, [data, searchInput]);

  const selectedEntity = useMemo<SelectedEntity | null>(() => {
    if (!data) return null;
    if (selectedKey.startsWith("cab:")) {
      const id = selectedKey.slice(4);
      const found = data.cabinets.find((c) => (c.cabinet_id || c.rtu_code) === id || c.rtu_code === id || c.cabinet_code === id);
      if (found) return { kind: "cabinet", item: found };
    }
    if (selectedKey.startsWith("pole:")) {
      const id = selectedKey.slice(5);
      const found = data.poles.find((p) => (p.pole_id || p.pole_code) === id || p.pole_code === id);
      if (found) return { kind: "pole", item: found };
    }
    if (focus?.pole_code) {
      const fp = data.poles.find((p) => p.pole_code.includes(focus.pole_code!));
      if (fp) return { kind: "pole", item: fp };
    }
    if (focus?.cabinet_code || focus?.rtu_code) {
      const code = focus.cabinet_code ?? focus.rtu_code ?? "";
      const fc = data.cabinets.find((c) => c.cabinet_code.includes(code) || c.rtu_code.includes(code));
      if (fc) return { kind: "cabinet", item: fc };
    }
    const anomalousCab = filteredCabinets.find((c) => c.status === "alarm" || c.status === "offline" || c.alarm_count > 0);
    if (anomalousCab) return { kind: "cabinet", item: anomalousCab };
    if (filteredCabinets[0]) return { kind: "cabinet", item: filteredCabinets[0] };
    if (filteredPoles[0]) return { kind: "pole", item: filteredPoles[0] };
    return null;
  }, [data, filteredCabinets, filteredPoles, focus, selectedKey]);

  const visiblePoles = useMemo(() => filteredPoles.slice(0, 220), [filteredPoles]);
  const visibleCabinets = useMemo(() => filteredCabinets.slice(0, 60), [filteredCabinets]);

  const { cabCoords, poleCoords } = useMemo(
    () => projectNodes(visibleCabinets, visiblePoles, zoom),
    [visibleCabinets, visiblePoles, zoom],
  );

  const cabLookupByCode = useMemo(() => {
    const map = new Map<string, ProjectedPoint>();
    for (const cab of visibleCabinets) {
      const pt = cabCoords.get(cab.cabinet_id || cab.rtu_code);
      if (!pt) continue;
      if (cab.cabinet_code) map.set(cab.cabinet_code, pt);
      if (cab.rtu_code) map.set(cab.rtu_code, pt);
    }
    return map;
  }, [cabCoords, visibleCabinets]);

  function handleSearchSubmit(ev: FormEvent) {
    ev.preventDefault();
    const q = searchInput.trim();
    if (data && q) {
      const exactPole = data.poles.find((p) => p.pole_code.toLowerCase().includes(q.toLowerCase()));
      if (exactPole) {
        setSelectedKey(`pole:${exactPole.pole_id || exactPole.pole_code}`);
      } else {
        const exactCab = data.cabinets.find(
          (c) => c.rtu_code.toLowerCase().includes(q.toLowerCase()) || c.cabinet_code.toLowerCase().includes(q.toLowerCase()),
        );
        if (exactCab) {
          setSelectedKey(`cab:${exactCab.cabinet_id || exactCab.rtu_code}`);
        }
      }
    }
    onQuery({
      road: roadInput || undefined,
      search: q || undefined,
    });
  }

  function handleRoadChange(nextRoad: string) {
    setRoadInput(nextRoad);
    setSelectedKey("");
    onQuery({
      road: nextRoad || undefined,
      search: searchInput.trim() || undefined,
    });
  }

  return (
    <div className="space-y-4 p-3.5 sm:p-4" data-testid="smartlight-view-topology">
      {/* Header + Road Selector + Instant Search */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-foreground">供电拓扑因果图谱 &amp; 空间点位联动台</h2>
          <p className="text-xs text-muted-foreground">
            打通设施台账 / 箱变监控 / 单灯电参 / GCJ-02 空间矢量分布，秒级追溯 9 层供电因果链
          </p>
        </div>

        <form onSubmit={handleSearchSubmit} className="flex flex-wrap items-center gap-1.5">
          <select
            aria-label="选择道路"
            value={roadInput}
            onChange={(ev) => handleRoadChange(ev.target.value)}
            className="h-8 rounded-lg border border-border/80 bg-background px-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          >
            <option value="">重点路段总览</option>
            {(data?.streets ?? []).map((st) => (
              <option key={st.street_id || st.street_name} value={st.street_name}>
                {st.street_name} ({st.pole_count}杆 / 亮灯{st.open_rate_pct.toFixed(1)}%)
              </option>
            ))}
          </select>

          <div className="flex items-center gap-1">
            <input
              type="text"
              aria-label="搜索道路或设备编码"
              value={searchInput}
              onChange={(ev) => setSearchInput(ev.target.value)}
              placeholder="搜道路/RTU/灯杆号..."
              className="h-8 w-36 rounded-lg border border-border/80 bg-background px-2.5 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring sm:w-44"
            />
            <Button type="submit" size="sm" variant="outline" disabled={loading} className="h-8 px-2.5 text-xs">
              <Search className="h-3.5 w-3.5" aria-hidden />
              <span className="ml-1">查询</span>
            </Button>
          </div>
        </form>
      </div>

      {/* Interactive Spatial Vector Map + Live Electrical Inspector */}
      <div className="grid grid-cols-1 gap-3 xl:grid-cols-12">
        <div className="space-y-2 rounded-xl border border-border/70 bg-muted/30 p-3 xl:col-span-7">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-medium text-foreground">
              🗺️ 贺州实测 GCJ-02 空间矢量台（{visibleCabinets.length} 箱 / {filteredPoles.length} 杆）
            </span>
            <div className="flex items-center gap-1">
              <button
                type="button"
                aria-label="放大地图"
                onClick={() => setZoom((z) => Math.min(2.6, Number((z + 0.3).toFixed(2))))}
                className="inline-flex h-6 w-6 items-center justify-center rounded border border-border/70 bg-background text-foreground hover:bg-accent"
              >
                <Plus className="h-3 w-3" aria-hidden />
              </button>
              <button
                type="button"
                aria-label="缩小地图"
                onClick={() => setZoom((z) => Math.max(0.8, Number((z - 0.3).toFixed(2))))}
                className="inline-flex h-6 w-6 items-center justify-center rounded border border-border/70 bg-background text-foreground hover:bg-accent"
              >
                <Minus className="h-3 w-3" aria-hidden />
              </button>
              <button
                type="button"
                aria-label="重置地图缩放"
                onClick={() => setZoom(1)}
                className="inline-flex h-6 items-center gap-1 rounded border border-border/70 bg-background px-1.5 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground"
              >
                <RotateCcw className="h-3 w-3" aria-hidden />
                <span>{Math.round(zoom * 100)}%</span>
              </button>
            </div>
          </div>

          <div className="w-full overflow-hidden rounded-lg border border-border/70 bg-card">
            <svg
              viewBox={`0 0 ${SVG_W} ${SVG_H}`}
              className="h-auto w-full select-none"
              aria-label="贺州智慧照明空间分布矢量图"
              data-testid="topology-spatial-svg"
            >
              {/* Background grid lines */}
              {[50, 100, 150, 200].map((gy) => (
                <line
                  key={`gy-${gy}`}
                  x1={12}
                  y1={gy}
                  x2={SVG_W - 12}
                  y2={gy}
                  stroke="hsl(var(--border))"
                  strokeOpacity={0.45}
                  strokeDasharray="3 3"
                  strokeWidth={1}
                />
              ))}

              {/* Feeder lines from cabinet -> downstream poles */}
              {visiblePoles.map((pole) => {
                const pPt = poleCoords.get(pole.pole_id || pole.pole_code);
                const cPt = cabLookupByCode.get(pole.cabinet_code);
                if (!pPt || !cPt) return null;
                const isFault = pole.status === "unlit" || pole.status === "alarm";
                return (
                  <line
                    key={`edge-${pole.pole_id || pole.pole_code}`}
                    x1={cPt.x}
                    y1={cPt.y}
                    x2={pPt.x}
                    y2={pPt.y}
                    stroke={isFault ? "hsl(var(--destructive))" : "hsl(var(--border))"}
                    strokeOpacity={isFault ? 0.35 : 0.4}
                    strokeWidth={isFault ? 1.3 : 0.9}
                  />
                );
              })}

              {/* Pole circles */}
              {visiblePoles.map((pole) => {
                const key = pole.pole_id || pole.pole_code;
                const pt = poleCoords.get(key);
                if (!pt) return null;
                const isSelected =
                  selectedEntity?.kind === "pole"
                  && (selectedEntity.item.pole_id || selectedEntity.item.pole_code) === key;
                const isAnomaly = pole.status === "unlit" || pole.status === "alarm";
                return (
                  <g
                    key={`pole-${key}`}
                    data-testid={`map-pole-${pole.pole_code}`}
                    onClick={() => setSelectedKey(`pole:${key}`)}
                    className="cursor-pointer"
                  >
                    {isSelected ? (
                      <circle
                        cx={pt.x}
                        cy={pt.y}
                        r={10}
                        fill="none"
                        stroke="hsl(var(--primary))"
                        strokeWidth={2}
                        strokeDasharray="3 2"
                      />
                    ) : null}
                    <circle
                      cx={pt.x}
                      cy={pt.y}
                      r={isSelected ? 6.5 : isAnomaly ? 5.5 : 4.5}
                      fill={poleFill(pole.status)}
                      stroke="hsl(var(--card))"
                      strokeWidth={1.2}
                    />
                    <title>{`${pole.pole_code} (${pole.road}) - ${pole.voltage}V / ${pole.power_w}W`}</title>
                  </g>
                );
              })}

              {/* Cabinet squares */}
              {visibleCabinets.map((cab) => {
                const key = cab.cabinet_id || cab.rtu_code;
                const pt = cabCoords.get(key);
                if (!pt) return null;
                const isSelected =
                  selectedEntity?.kind === "cabinet"
                  && (selectedEntity.item.cabinet_id || selectedEntity.item.rtu_code) === key;
                const shortLabel = (cab.cabinet_code || cab.rtu_code).slice(-4);
                return (
                  <g
                    key={`cab-${key}`}
                    data-testid={`map-cabinet-${cab.rtu_code || cab.cabinet_code}`}
                    onClick={() => {
                      setSelectedKey(`cab:${key}`);
                      onQuery({
                        road: roadInput || cab.road || undefined,
                        cabinet_code: cab.rtu_code || cab.cabinet_code,
                      });
                    }}
                    className="cursor-pointer"
                  >
                    {isSelected ? (
                      <rect
                        x={pt.x - 19}
                        y={pt.y - 16}
                        width={38}
                        height={32}
                        rx={8}
                        fill="none"
                        stroke="hsl(var(--foreground))"
                        strokeWidth={1.8}
                        strokeDasharray="3 2"
                      />
                    ) : null}
                    <rect
                      x={pt.x - 15}
                      y={pt.y - 12}
                      width={30}
                      height={24}
                      rx={5}
                      fill={cabinetFill(cab.status)}
                      stroke="hsl(var(--card))"
                      strokeWidth={1.5}
                    />
                    <text
                      x={pt.x}
                      y={pt.y + 3.5}
                      textAnchor="middle"
                      fill="#ffffff"
                      fontSize="9.5"
                      fontWeight="bold"
                    >
                      {shortLabel}
                    </text>
                    <title>{`配电箱 ${cab.name} (RTU ${cab.rtu_code})`}</title>
                  </g>
                );
              })}

              {visibleCabinets.length === 0 && visiblePoles.length === 0 ? (
                <text
                  x={SVG_W / 2}
                  y={SVG_H / 2}
                  textAnchor="middle"
                  fill="hsl(var(--muted-foreground))"
                  fontSize="12"
                >
                  {loading ? "正在加载贺州空间拓扑点位..." : "当前筛选条件下暂无空间点位"}
                </text>
              ) : null}
            </svg>
          </div>

          <div className="flex flex-wrap items-center gap-3 pt-0.5 text-xs text-muted-foreground">
            <span className="flex items-center gap-1">
              <span className="inline-block h-2.5 w-3 rounded-sm bg-primary" />
              <span>配电箱正常</span>
            </span>
            <span className="flex items-center gap-1">
              <span className="inline-block h-2.5 w-2.5 rounded-full bg-emerald-500" />
              <span>亮灯正常</span>
            </span>
            <span className="flex items-center gap-1">
              <span className="inline-block h-2.5 w-2.5 rounded-full bg-destructive" />
              <span>不亮/故障告警</span>
            </span>
            <span className="flex items-center gap-1">
              <span className="inline-block h-2.5 w-2.5 rounded-full bg-sky-500" />
              <span>白天断电静默</span>
            </span>
          </div>
        </div>

        {/* Selected Asset Live Electrical & Dual-Arm Detail Card */}
        <div
          data-testid="topology-inspector-card"
          className="flex flex-col justify-between space-y-3 rounded-xl border border-border/70 bg-muted/30 p-3 xl:col-span-5"
        >
          {selectedEntity?.kind === "cabinet" ? (
            <CabinetInspector
              cabinet={selectedEntity.item}
              onSendToControl={() =>
                onNavigateTab("control", {
                  target_type: "street",
                  target: selectedEntity.item.road || data?.selected.road || "",
                  road: selectedEntity.item.road,
                })
              }
              onAskAi={() =>
                onSendPrompt(
                  `帮我深度诊断配电箱 ${selectedEntity.item.name}（RTU ${selectedEntity.item.rtu_code}，所属${selectedEntity.item.road || "当前路段"}）的三相电压电流与下游不亮灯杆根因，并给出检修建议`,
                )
              }
            />
          ) : selectedEntity?.kind === "pole" ? (
            <PoleInspector
              pole={selectedEntity.item}
              onSendToControl={() =>
                onNavigateTab("control", {
                  target_type: "pole",
                  target: selectedEntity.item.pole_code,
                  road: selectedEntity.item.road,
                  pole_code: selectedEntity.item.pole_code,
                })
              }
              onAskAi={() =>
                onSendPrompt(
                  `帮我诊断灯杆 ${selectedEntity.item.pole_code}（所属${selectedEntity.item.road || "当前路段"}，关联配电箱 ${selectedEntity.item.cabinet_code || "未知"}）昨晚的电压电流、双臂功率及异常原因`,
                )
              }
            />
          ) : (
            <div className="py-8 text-center text-xs text-muted-foreground">
              点击左侧矢量图中的配电箱（方块）或路灯杆（圆点）查看实时三相电参与双臂功率明细。
            </div>
          )}
        </div>
      </div>

      {/* 9-Layer Supply Causal Topology Chain */}
      <div className="space-y-2.5 rounded-xl border border-border/70 bg-muted/30 p-3" data-testid="topology-causal-chain">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 text-xs font-semibold text-foreground">
            <Zap className="h-3.5 w-3.5 text-primary" aria-hidden />
            <span>AI 9层供电拓扑根因推理链（道路 → 箱变 → RTU → 继电器 → 支路 → 回路 → 灯杆 → 控制器 → 灯头）</span>
          </div>
          {data?.causal_chain.verdict_title ? (
            <span className={cn("rounded px-2 py-0.5 text-xs font-semibold", verdictBadgeClass(data.causal_chain.verdict_level))}>
              {data.causal_chain.verdict_title}
            </span>
          ) : null}
        </div>

        {data?.causal_chain.verdict_detail ? (
          <p className="text-xs text-muted-foreground">{data.causal_chain.verdict_detail}</p>
        ) : null}

        <div className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-3 xl:grid-cols-5">
          {(data?.causal_chain.nodes ?? []).map((node, index) => {
            const isFault = node.status === "fault";
            const isWarn = node.status === "warn";
            return (
              <div
                key={`${node.layer}-${index}`}
                className={cn(
                  "rounded-lg bg-card p-2.5",
                  isFault
                    ? "border-2 border-destructive"
                    : isWarn
                      ? "border border-orange-500/60"
                      : "border border-border/70",
                )}
              >
                <div className={cn("text-[11px] font-medium", isFault ? "font-semibold text-destructive" : "text-muted-foreground")}>
                  {/^\d+\./.test(node.layer) ? node.layer : `${index + 1}. ${node.layer}`}
                </div>
                <div className="mt-0.5 truncate font-semibold text-foreground" title={node.title}>
                  {node.title}
                </div>
                <div
                  className={cn(
                    "mt-1 text-[11px]",
                    isFault
                      ? "text-destructive"
                      : isWarn
                        ? "text-orange-700 dark:text-orange-300"
                        : "text-emerald-600 dark:text-emerald-400",
                  )}
                >
                  {isFault ? "▲ " : isWarn ? "● " : "● "}
                  {node.subtitle}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

function CabinetInspector({
  cabinet,
  onSendToControl,
  onAskAi,
}: {
  cabinet: CanvasCabinetNode;
  onSendToControl: () => void;
  onAskAi: () => void;
}) {
  const statusBadge =
    cabinet.status === "offline"
      ? { text: "通信离线", cls: "bg-destructive text-destructive-foreground" }
      : cabinet.status === "alarm" || cabinet.alarm_count > 0
        ? { text: `告警 ${cabinet.alarm_count} 项`, cls: "bg-destructive text-destructive-foreground" }
        : cabinet.status === "disabled"
          ? { text: "停用归档", cls: "bg-muted text-muted-foreground" }
          : { text: "在线正常", cls: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300" };

  return (
    <>
      <div className="space-y-2">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs text-muted-foreground">配电控制箱 / RTU</span>
          <span className={cn("rounded px-2 py-0.5 text-xs font-medium", statusBadge.cls)}>
            {statusBadge.text}
          </span>
        </div>
        <div className="text-sm font-bold text-foreground">{cabinet.name}</div>
        <div className="font-mono text-xs text-muted-foreground">
          箱号 {cabinet.cabinet_code} | RTU {cabinet.rtu_code} | {cabinet.road || "城区主干道"}
        </div>

        <div className="space-y-1.5 border-t border-border/60 pt-2 text-xs">
          <div>
            <span className="text-muted-foreground">三相电压：</span>
            <span className="font-mono font-medium text-foreground">
              A:{cabinet.u_a.toFixed(1)}V / B:{cabinet.u_b.toFixed(1)}V / C:{cabinet.u_c.toFixed(1)}V
            </span>
          </div>
          <div>
            <span className="text-muted-foreground">三相电流：</span>
            <span className="font-mono font-medium text-foreground">
              A:{cabinet.i_a.toFixed(1)}A / B:{cabinet.i_b.toFixed(1)}A / C:{cabinet.i_c.toFixed(1)}A
            </span>
          </div>
          {hasValidCoord(cabinet.lng, cabinet.lat) ? (
            <div>
              <span className="text-muted-foreground">空间坐标：</span>
              <span className="font-mono text-foreground">
                {cabinet.lng.toFixed(5)}°E, {cabinet.lat.toFixed(5)}°N
              </span>
            </div>
          ) : null}
          {cabinet.cop_date ? (
            <div>
              <span className="text-muted-foreground">最近巡测：</span>
              <span className="font-mono text-foreground">{cabinet.cop_date}</span>
            </div>
          ) : null}
        </div>
      </div>

      <div className="flex flex-wrap gap-2 border-t border-border/60 pt-2">
        <Button type="button" size="sm" onClick={onSendToControl} className="h-7 flex-1 gap-1 text-xs">
          <ShieldCheck className="h-3.5 w-3.5" aria-hidden />
          <span>送入控灯沙盘</span>
        </Button>
        <Button type="button" size="sm" variant="outline" onClick={onAskAi} className="h-7 gap-1 text-xs">
          <MessageSquare className="h-3.5 w-3.5" aria-hidden />
          <span>让小羲深度诊断</span>
        </Button>
      </div>
    </>
  );
}

function PoleInspector({
  pole,
  onSendToControl,
  onAskAi,
}: {
  pole: CanvasPoleNode;
  onSendToControl: () => void;
  onAskAi: () => void;
}) {
  const statusInfo =
    pole.status === "unlit" || pole.status === "alarm"
      ? { label: "异常未亮/故障", cls: "bg-destructive text-destructive-foreground" }
      : pole.status === "daytime_off"
        ? { label: "白天断电静默", cls: "bg-sky-500/15 text-sky-700 dark:text-sky-300" }
        : { label: "昨晚亮灯正常", cls: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300" };

  return (
    <>
      <div className="space-y-2">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs text-muted-foreground">单灯控制器 / 路灯杆</span>
          <span className={cn("rounded px-2 py-0.5 text-xs font-medium", statusInfo.cls)}>
            {statusInfo.label}
          </span>
        </div>
        <div className="text-sm font-bold text-foreground">{pole.pole_code}</div>
        <div className="font-mono text-xs text-muted-foreground">
          道路：{pole.road || "未标注"} | 归属箱：{pole.cabinet_code || "未绑定"}
        </div>

        <div className="space-y-1.5 border-t border-border/60 pt-2 text-xs">
          <div>
            <span className="text-muted-foreground">整杆电参：</span>
            <span className="font-mono font-medium text-foreground">
              {pole.voltage.toFixed(1)}V / {pole.current_a.toFixed(2)}A / {pole.power_w.toFixed(1)}W
            </span>
          </div>
          {pole.arms.length > 0 ? (
            <div className="space-y-1 pt-0.5">
              <div className="font-medium text-muted-foreground">双臂/多灯头实测明细：</div>
              {pole.arms.map((arm, idx) => (
                <div
                  key={`${arm.effect}-${idx}`}
                  className="flex items-center justify-between rounded border border-border/60 bg-card px-2 py-1"
                >
                  <span className="font-medium text-foreground">
                    {arm.effect}（额定 {arm.rated_w}W）
                  </span>
                  <span className="font-mono text-muted-foreground">
                    实测 {arm.active_w.toFixed(1)}W | {arm.switch_on ? `${arm.dimming}%` : "关"}
                  </span>
                </div>
              ))}
            </div>
          ) : null}
          {hasValidCoord(pole.lng, pole.lat) ? (
            <div>
              <span className="text-muted-foreground">GCJ-02 坐标：</span>
              <span className="font-mono text-foreground">
                {pole.lng.toFixed(5)}°E, {pole.lat.toFixed(5)}°N
              </span>
            </div>
          ) : null}
        </div>
      </div>

      <div className="flex flex-wrap gap-2 border-t border-border/60 pt-2">
        <Button type="button" size="sm" onClick={onSendToControl} className="h-7 flex-1 gap-1 text-xs">
          <ShieldCheck className="h-3.5 w-3.5" aria-hidden />
          <span>送入控灯沙盘</span>
        </Button>
        <Button type="button" size="sm" variant="outline" onClick={onAskAi} className="h-7 gap-1 text-xs">
          <MessageSquare className="h-3.5 w-3.5" aria-hidden />
          <span>让小羲深度诊断</span>
        </Button>
      </div>
    </>
  );
}
