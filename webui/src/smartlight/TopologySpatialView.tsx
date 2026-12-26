import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  Maximize2,
  MessageSquare,
  Minimize2,
  Minus,
  Plus,
  RotateCcw,
  Search,
  ShieldCheck,
  Zap,
} from "@/icons";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  MAX_MAP_ZOOM,
  MIN_MAP_ZOOM,
  SlippyMapCanvas,
  clampMapZoom,
  computeAutoFitView,
  hasValidCoord,
  type SlippyMapLayer,
  type SlippyMapViewState,
} from "./SlippyMapCanvas";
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

const LAYER_OPTIONS: ReadonlyArray<{ id: SlippyMapLayer; label: string }> = [
  { id: "street", label: "街道图" },
  { id: "satellite", label: "卫星图" },
  { id: "vector", label: "矢量图" },
];

function verdictBadgeClass(level: string): string {
  if (level === "cabinet_root_cause") return "bg-destructive text-destructive-foreground";
  if (level === "isolated_lamp") return "bg-orange-500/20 text-orange-800 dark:text-orange-200";
  if (level === "daytime_cut") return "bg-sky-500/15 text-sky-700 dark:text-sky-300";
  return "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300";
}

function resolveSpecificSearchView(
  query: string,
  cabinets: readonly CanvasCabinetNode[],
  poles: readonly CanvasPoleNode[],
): SlippyMapViewState | null {
  const q = query.trim().toLowerCase();
  if (!q) return null;

  // If the query matches an entire road name with multiple poles, let road auto-fit handle it.
  const matchedPoles = poles.filter((p) => p.pole_code.toLowerCase().includes(q));
  if (matchedPoles.length === 1 && hasValidCoord(matchedPoles[0]!.lng, matchedPoles[0]!.lat)) {
    return {
      centerLng: matchedPoles[0]!.lng,
      centerLat: matchedPoles[0]!.lat,
      zoom: 17,
    };
  }
  const exactPole = poles.find((p) => p.pole_code.toLowerCase() === q && hasValidCoord(p.lng, p.lat));
  if (exactPole) {
    return {
      centerLng: exactPole.lng,
      centerLat: exactPole.lat,
      zoom: 17,
    };
  }

  const matchedCabs = cabinets.filter(
    (c) =>
      c.rtu_code.toLowerCase().includes(q)
      || c.cabinet_code.toLowerCase().includes(q)
      || c.name.toLowerCase() === q,
  );
  if (matchedCabs.length === 1 && hasValidCoord(matchedCabs[0]!.lng, matchedCabs[0]!.lat)) {
    return {
      centerLng: matchedCabs[0]!.lng,
      centerLat: matchedCabs[0]!.lat,
      zoom: 17,
    };
  }
  return null;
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
  const [selectedKey, setSelectedKey] = useState<string>("");
  const [mapLayer, setMapLayer] = useState<SlippyMapLayer>("street");
  const [showCables, setShowCables] = useState<boolean>(true);
  const [expanded, setExpanded] = useState<boolean>(false);
  const [offlineFallback, setOfflineFallback] = useState<boolean>(false);
  const [userAdjustedView, setUserAdjustedView] = useState<boolean>(false);
  const preserveMapViewportRef = useRef<boolean>(false);

  useEffect(() => {
    if (!data) return;
    if (data.selected.road && !roadInput) {
      setRoadInput(data.selected.road);
    }
  }, [data, roadInput]);

  useEffect(() => {
    if (!focus) return;
    preserveMapViewportRef.current = false;
    setSelectedKey("");
    if (focus.road !== undefined) setRoadInput(focus.road);
    if (focus.pole_code) setSearchInput(focus.pole_code);
    else if ((focus.cabinet_code || focus.rtu_code) && !focus.road) {
      setSearchInput(focus.cabinet_code ?? focus.rtu_code ?? "");
    }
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

  // Render up to ALL 500 poles returned for a road (e.g. 潇贺大道西段 452 poles) and all 150 cabinets.
  const visiblePoles = useMemo(() => filteredPoles.slice(0, 500), [filteredPoles]);
  const visibleCabinets = useMemo(() => filteredCabinets.slice(0, 150), [filteredCabinets]);
  const mappedPolesCount = useMemo(
    () => visiblePoles.filter((p) => hasValidCoord(p.lng, p.lat)).length,
    [visiblePoles],
  );
  const unmappedPolesCount = visiblePoles.length - mappedPolesCount;
  const activeRoadName = roadInput || data?.selected.road || "";

  const [mapView, setMapView] = useState<SlippyMapViewState>(() =>
    computeAutoFitView(visibleCabinets, visiblePoles, 640, 300, {
      includeAllCabinets: !activeRoadName,
    }),
  );

  const datasetSignature = useMemo(() => {
    const firstPole = visiblePoles[0]?.pole_code ?? "";
    const lastPole = visiblePoles[visiblePoles.length - 1]?.pole_code ?? "";
    const firstCab = visibleCabinets[0]?.rtu_code ?? "";
    return `${data?.selected.road ?? ""}|${data?.selected.search ?? ""}|${visibleCabinets.length}:${firstCab}|${visiblePoles.length}:${firstPole}:${lastPole}`;
  }, [data?.selected.road, data?.selected.search, visibleCabinets, visiblePoles]);

  // Auto-fit integer Web Mercator zoom (z=12..18) whenever road/data changes, or zoom to z=17 on specific pole/cabinet search.
  // Never re-fit or jump the user's pan/zoom when clicking a cabinet pin or toggling single-cabinet vs road summary on the already-loaded road!
  useEffect(() => {
    if (!data) return;
    if (preserveMapViewportRef.current) {
      preserveMapViewportRef.current = false;
      return;
    }
    const searchQuery = data.selected.search || focus?.pole_code || "";
    const focusedTargetView = searchQuery
      ? resolveSpecificSearchView(searchQuery, data.cabinets, data.poles)
      : null;
    if (focusedTargetView) {
      setMapView(focusedTargetView);
      setUserAdjustedView(true);
      return;
    }
    const estW = expanded ? 920 : 640;
    const estH = expanded ? 420 : 300;
    setMapView(
      computeAutoFitView(visibleCabinets, visiblePoles, estW, estH, {
        includeAllCabinets: !activeRoadName,
      }),
    );
    setUserAdjustedView(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [datasetSignature]);

  const scopedCabinet = useMemo<CanvasCabinetNode | null>(() => {
    if (!data?.selected.cabinet_code) return null;
    const code = data.selected.cabinet_code.trim().toLowerCase();
    if (!code) return null;
    return (
      data.cabinets.find(
        (c) =>
          c.rtu_code.toLowerCase() === code
          || c.cabinet_code.toLowerCase() === code
          || c.cabinet_id.toLowerCase() === code,
      )
      ?? data.cabinets.find(
        (c) => c.rtu_code.toLowerCase().includes(code) || c.cabinet_code.toLowerCase().includes(code),
      )
      ?? null
    );
  }, [data]);

  const selectedEntity = useMemo<SelectedEntity | null>(() => {
    if (!data) return null;
    if (selectedKey.startsWith("cab:")) {
      const id = selectedKey.slice(4);
      const found = data.cabinets.find(
        (c) => (c.cabinet_id || c.rtu_code) === id || c.rtu_code === id || c.cabinet_code === id,
      );
      if (found) return { kind: "cabinet", item: found };
    }
    if (selectedKey.startsWith("pole:")) {
      const id = selectedKey.slice(5);
      const found = data.poles.find((p) => (p.pole_id || p.pole_code) === id || p.pole_code === id);
      if (found) return { kind: "pole", item: found };
    }
    if (focus?.pole_code && (!focus.road || !data.selected.road || focus.road === data.selected.road)) {
      const fp = data.poles.find((p) => p.pole_code.includes(focus.pole_code!));
      if (fp) return { kind: "pole", item: fp };
    }
    if (scopedCabinet) {
      return { kind: "cabinet", item: scopedCabinet };
    }
    if (
      data.causal_chain.scope !== "road"
      && (focus?.cabinet_code || focus?.rtu_code)
      && (!focus.road || !data.selected.road || focus.road === data.selected.road)
    ) {
      const code = focus.cabinet_code ?? focus.rtu_code ?? "";
      const fc = data.cabinets.find((c) => c.cabinet_code.includes(code) || c.rtu_code.includes(code));
      if (fc) return { kind: "cabinet", item: fc };
    }
    // When initial road loads with NO cabinet_code explicitly clicked, default selectedEntity to the cabinet driving the road's causal chain.
    if (data.causal_chain.focus_cabinet_code) {
      const primaryCode = data.causal_chain.focus_cabinet_code.toLowerCase();
      const drivingCab = filteredCabinets.find(
        (c) =>
          c.rtu_code.toLowerCase() === primaryCode
          || c.cabinet_code.toLowerCase() === primaryCode
          || c.cabinet_id.toLowerCase() === primaryCode,
      );
      if (drivingCab) return { kind: "cabinet", item: drivingCab };
    }
    const anomalousCab = filteredCabinets.find(
      (c) => c.status === "alarm" || c.status === "offline" || c.alarm_count > 0,
    );
    if (anomalousCab) return { kind: "cabinet", item: anomalousCab };
    const downstreamWarnCab = filteredCabinets.find((c) => c.status === "downstream_warn");
    if (downstreamWarnCab) return { kind: "cabinet", item: downstreamWarnCab };
    if (filteredCabinets[0]) return { kind: "cabinet", item: filteredCabinets[0] };
    if (filteredPoles[0]) return { kind: "pole", item: filteredPoles[0] };
    return null;
  }, [data, filteredCabinets, filteredPoles, focus, scopedCabinet, selectedKey]);

  const selectedKind = selectedEntity?.kind ?? null;
  const selectedId = selectedEntity
    ? selectedEntity.kind === "cabinet"
      ? selectedEntity.item.cabinet_id || selectedEntity.item.rtu_code
      : selectedEntity.item.pole_id || selectedEntity.item.pole_code
    : "";

  const handleViewChange = useCallback((nextView: SlippyMapViewState, isManual = false) => {
    setMapView(nextView);
    if (isManual) setUserAdjustedView(true);
  }, []);

  const handleBatchTileErrorFallback = useCallback(() => {
    setMapLayer("vector");
    setOfflineFallback(true);
  }, []);

  function handleSelectLayer(nextLayer: SlippyMapLayer) {
    setMapLayer(nextLayer);
    if (nextLayer !== "vector") {
      setOfflineFallback(false);
    }
  }

  function handleToggleExpand() {
    setExpanded((prev) => {
      const next = !prev;
      if (!userAdjustedView) {
        setMapView(
          computeAutoFitView(
            visibleCabinets,
            visiblePoles,
            next ? 920 : 640,
            next ? 420 : 300,
            { includeAllCabinets: !activeRoadName },
          ),
        );
      }
      return next;
    });
  }

  function handleZoomStep(delta: number) {
    setMapView((prev) => ({
      ...prev,
      zoom: clampMapZoom(prev.zoom + delta),
    }));
    setUserAdjustedView(true);
  }

  function handleResetView() {
    setMapView(
      computeAutoFitView(
        visibleCabinets,
        visiblePoles,
        expanded ? 920 : 640,
        expanded ? 420 : 300,
        { includeAllCabinets: !activeRoadName },
      ),
    );
    setUserAdjustedView(false);
  }

  function handleSearchSubmit(ev: FormEvent) {
    ev.preventDefault();
    const q = searchInput.trim();
    if (data && q) {
      const exactPole = data.poles.find((p) => p.pole_code.toLowerCase().includes(q.toLowerCase()));
      if (exactPole) {
        setSelectedKey(`pole:${exactPole.pole_id || exactPole.pole_code}`);
        if (hasValidCoord(exactPole.lng, exactPole.lat)) {
          setMapView({ centerLng: exactPole.lng, centerLat: exactPole.lat, zoom: 17 });
          setUserAdjustedView(true);
        }
      } else {
        const exactCab = data.cabinets.find(
          (c) =>
            c.rtu_code.toLowerCase().includes(q.toLowerCase())
            || c.cabinet_code.toLowerCase().includes(q.toLowerCase()),
        );
        if (exactCab) {
          setSelectedKey(`cab:${exactCab.cabinet_id || exactCab.rtu_code}`);
          if (hasValidCoord(exactCab.lng, exactCab.lat)) {
            setMapView({ centerLng: exactCab.lng, centerLat: exactCab.lat, zoom: 17 });
            setUserAdjustedView(true);
          }
        }
      }
    }
    onQuery({
      road: roadInput || undefined,
      search: q || undefined,
    });
  }

  function handleRoadChange(nextRoad: string) {
    preserveMapViewportRef.current = false;
    setRoadInput(nextRoad);
    setSelectedKey("");
    setUserAdjustedView(false);
    onQuery({
      road: nextRoad || undefined,
      search: searchInput.trim() || undefined,
    });
  }

  function handleShowFullRoadSummary() {
    preserveMapViewportRef.current = true;
    setSelectedKey("");
    onQuery({
      road: activeRoadName || undefined,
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
            打通设施台账 / 箱变监控 / 单灯电参 / GCJ-02 实景地图与卫星底图，秒级追溯 9 层供电因果链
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

      {/* Interactive GIS Slippy Map + Live Electrical Inspector */}
      <div className="grid grid-cols-1 gap-3 xl:grid-cols-12">
        <div
          data-testid="topology-map-card"
          className={cn(
            "space-y-2 rounded-xl border border-border/70 bg-muted/30 p-3",
            expanded ? "xl:col-span-12" : "xl:col-span-7",
          )}
        >
          {/* Map Toolbar: Title + Layer Pills (街道图 | 卫星图 | 矢量图) + 走线 Toggle + Expand Toggle + Zoom Controls */}
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="font-medium text-foreground">
                🗺️ 贺州实测 GCJ-02 空间地图（{visibleCabinets.length} 箱 / {mappedPolesCount} 杆）
                {unmappedPolesCount > 0 ? (
                  <span data-testid="map-unmapped-poles-note" className="font-normal text-muted-foreground">
                    （另 {unmappedPolesCount} 杆未录入坐标）
                  </span>
                ) : null}
              </span>
              {offlineFallback ? (
                <span
                  data-testid="map-offline-fallback-notice"
                  className="rounded border border-border/70 bg-background px-1.5 py-0.5 text-[11px] text-orange-700 dark:text-orange-300"
                >
                  外网瓦片不可达，已自动切换离线矢量网格
                </span>
              ) : null}
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
              {/* Layer Switcher Pills: 街道图 | 卫星图 | 矢量图 */}
              <div
                aria-label="地图底图切换"
                className="inline-flex items-center rounded-md border border-border/70 bg-background p-0.5"
              >
                {LAYER_OPTIONS.map((opt) => {
                  const active = mapLayer === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      data-testid={`map-layer-${opt.id}`}
                      aria-pressed={active}
                      onClick={() => handleSelectLayer(opt.id)}
                      className={cn(
                        "rounded px-2 py-0.5 text-[11px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                        active
                          ? "bg-primary text-primary-foreground"
                          : "text-muted-foreground hover:bg-accent hover:text-foreground",
                      )}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>

              {/* Cable Polyline Toggle Pill: [走线] (default ON) vs 仅看点位 */}
              <button
                type="button"
                data-testid="map-cables-toggle"
                aria-pressed={showCables}
                title={showCables ? "当前显示沿街供电走线，点击切换为仅看点位" : "当前仅看点位，点击显示沿街供电走线"}
                onClick={() => setShowCables((prev) => !prev)}
                className={cn(
                  "inline-flex h-6 items-center gap-1 rounded border px-2 text-[11px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                  showCables
                    ? "border-primary/50 bg-primary/10 text-primary"
                    : "border-border/70 bg-background text-muted-foreground hover:bg-accent hover:text-foreground",
                )}
              >
                <span>{showCables ? "走线" : "走线（仅看点位）"}</span>
              </button>

              {/* Expand / Collapse Large Map Toggle */}
              <button
                type="button"
                data-testid="map-expand-toggle"
                aria-pressed={expanded}
                onClick={handleToggleExpand}
                className="inline-flex h-6 items-center gap-1 rounded border border-border/70 bg-background px-2 text-[11px] font-medium text-foreground hover:bg-accent focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              >
                {expanded ? (
                  <>
                    <Minimize2 className="h-3 w-3" aria-hidden />
                    <span>收起</span>
                  </>
                ) : (
                  <>
                    <Maximize2 className="h-3 w-3" aria-hidden />
                    <span>展开大图</span>
                  </>
                )}
              </button>

              {/* Web Mercator Zoom Controls: + / - / ↺ 复位 */}
              <div className="inline-flex items-center gap-1">
                <button
                  type="button"
                  aria-label="放大地图"
                  data-testid="map-zoom-in"
                  disabled={mapView.zoom >= MAX_MAP_ZOOM}
                  onClick={() => handleZoomStep(1)}
                  className="inline-flex h-6 w-6 items-center justify-center rounded border border-border/70 bg-background text-foreground hover:bg-accent disabled:opacity-40"
                >
                  <Plus className="h-3 w-3" aria-hidden />
                </button>
                <button
                  type="button"
                  aria-label="缩小地图"
                  data-testid="map-zoom-out"
                  disabled={mapView.zoom <= MIN_MAP_ZOOM}
                  onClick={() => handleZoomStep(-1)}
                  className="inline-flex h-6 w-6 items-center justify-center rounded border border-border/70 bg-background text-foreground hover:bg-accent disabled:opacity-40"
                >
                  <Minus className="h-3 w-3" aria-hidden />
                </button>
                <button
                  type="button"
                  aria-label="重置地图缩放"
                  data-testid="map-zoom-reset"
                  onClick={handleResetView}
                  className="inline-flex h-6 items-center gap-1 rounded border border-border/70 bg-background px-1.5 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground"
                >
                  <RotateCcw className="h-3 w-3" aria-hidden />
                  <span>复位</span>
                </button>
              </div>
            </div>
          </div>

          {/* True Web Mercator (EPSG:3857) Interactive Slippy Map */}
          <SlippyMapCanvas
            layer={mapLayer}
            view={mapView}
            expanded={expanded}
            loading={loading}
            showCables={showCables}
            cabinets={visibleCabinets}
            poles={visiblePoles}
            selectedKind={selectedKind}
            selectedId={selectedId}
            onViewChange={handleViewChange}
            onSelectPole={(pole) => setSelectedKey(`pole:${pole.pole_id || pole.pole_code}`)}
            onSelectCabinet={(cab) => {
              const key = cab.cabinet_id || cab.rtu_code;
              preserveMapViewportRef.current = true;
              setSelectedKey(`cab:${key}`);
              onQuery({
                road: roadInput || data?.selected.road || cab.road || undefined,
                cabinet_code: cab.rtu_code || cab.cabinet_code,
              });
            }}
            onJumpToCabinet={(cab) => {
              const key = cab.cabinet_id || cab.rtu_code;
              preserveMapViewportRef.current = true;
              setSelectedKey(`cab:${key}`);
              if (hasValidCoord(cab.lng, cab.lat)) {
                setMapView({ centerLng: cab.lng, centerLat: cab.lat, zoom: 17 });
                setUserAdjustedView(true);
              }
              onQuery({
                road: roadInput || data?.selected.road || cab.road || undefined,
                cabinet_code: cab.rtu_code || cab.cabinet_code,
              });
            }}
            onReturnToRoadPoles={handleResetView}
            onBatchTileErrorFallback={handleBatchTileErrorFallback}
          />

          <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5 text-xs text-muted-foreground">
            <div className="flex flex-wrap items-center gap-3">
              <span className="flex items-center gap-1">
                <span className="inline-block h-2.5 w-3 rounded-sm bg-blue-600" />
                <span>配电箱及下游正常</span>
              </span>
              <span className="flex items-center gap-1">
                <span className="inline-block h-2.5 w-3 rounded-sm bg-amber-600" />
                <span>箱体正常·下游单灯异常</span>
              </span>
              <span className="flex items-center gap-1">
                <span className="inline-block h-2.5 w-3 rounded-sm bg-red-600" />
                <span>配电箱自身告警/离线</span>
              </span>
              <span className="flex items-center gap-1">
                <span className="inline-block h-2.5 w-2.5 rounded-full bg-emerald-500" />
                <span>亮灯正常</span>
              </span>
              <span className="flex items-center gap-1">
                <span className="inline-block h-2.5 w-2.5 rounded-full bg-destructive" />
                <span>灯杆不亮/告警</span>
              </span>
              <span className="flex items-center gap-1">
                <span className="inline-block h-2.5 w-2.5 rounded-full bg-sky-500" />
                <span>白天断电静默</span>
              </span>
            </div>
            <span className="hidden text-[11px] sm:inline">
              支持滚轮缩放 / 拖拽漫游 / 点击箱杆联动研判
            </span>
          </div>
        </div>

        {/* Selected Asset Live Electrical & Dual-Arm Detail Card */}
        <div
          data-testid="topology-inspector-card"
          className={cn(
            "flex flex-col justify-between space-y-3 rounded-xl border border-border/70 bg-muted/30 p-3",
            expanded ? "xl:col-span-12" : "xl:col-span-5",
          )}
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
              点击地图中的配电箱（方块）或路灯杆（圆点）查看实时三相电参与双臂功率明细。
            </div>
          )}
        </div>
      </div>

      {/* 9-Layer Supply Causal Topology Chain */}
      <div className="space-y-2.5 rounded-xl border border-border/70 bg-muted/30 p-3" data-testid="topology-causal-chain">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5 text-xs font-semibold text-foreground">
            <Zap className="h-3.5 w-3.5 text-primary" aria-hidden />
            <span>AI 9层供电拓扑根因推理链（道路 → 箱变 → RTU → 继电器 → 支路 → 回路 → 灯杆 → 控制器 → 灯头）</span>
            {data ? (
              <span
                data-testid="topology-causal-scope-pill"
                className="rounded-md border border-border/70 bg-background px-2 py-0.5 text-[11px] font-medium text-foreground"
              >
                {scopedCabinet
                  ? `当前诊断范围：${
                      scopedCabinet.name.startsWith(scopedCabinet.cabinet_code || scopedCabinet.rtu_code)
                        ? scopedCabinet.name
                        : `${scopedCabinet.cabinet_code || scopedCabinet.rtu_code} ${scopedCabinet.name}`
                    }（单箱）`
                  : `当前诊断范围：${activeRoadName || "当前路段"}（全段汇总 ${data.cabinets.length}箱）`}
              </span>
            ) : null}
            {scopedCabinet && activeRoadName ? (
              <button
                type="button"
                data-testid="topology-scope-reset-road"
                onClick={handleShowFullRoadSummary}
                className="rounded-md border border-primary/40 bg-primary/10 px-2 py-0.5 text-[11px] font-medium text-primary transition-colors hover:bg-primary/20 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              >
                查看{activeRoadName}全段汇总
              </button>
            ) : null}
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
        : cabinet.status === "downstream_warn"
          ? {
              text: `箱体正常 / 下游异常 ${cabinet.downstream_faults ?? 0} 杆`,
              cls: "bg-amber-500/20 text-amber-800 dark:text-amber-200",
            }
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
          {typeof cabinet.downstream_poles === "number" ? (
            <div>
              <span className="text-muted-foreground">下辖单灯杆：</span>
              <span className="font-mono text-foreground">
                {cabinet.downstream_poles === 0
                  ? "0 杆（台账未挂载单灯控制器灯杆）"
                  : `共 ${cabinet.downstream_poles} 杆（异常 ${cabinet.downstream_faults ?? 0} 杆）`}
              </span>
            </div>
          ) : null}
          {hasValidCoord(cabinet.lng, cabinet.lat) ? (
            <div>
              <span className="text-muted-foreground">GCJ-02 坐标：</span>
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
