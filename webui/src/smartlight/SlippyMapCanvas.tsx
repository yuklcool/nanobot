import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { cn } from "@/lib/utils";
import type { CanvasCabinetNode, CanvasPoleNode } from "./types";

export type SlippyMapLayer = "street" | "satellite" | "vector";

export interface GeoCenter {
  lng: number;
  lat: number;
}

export interface SlippyMapViewState {
  centerLng: number;
  centerLat: number;
  zoom: number;
}

export const TILE_SIZE = 256;
export const MIN_MAP_ZOOM = 11;
export const MAX_MAP_ZOOM = 18;
export const DEFAULT_HEZHOU_CENTER: GeoCenter = {
  lng: 111.5525,
  lat: 24.4135,
};
const MAX_MERCATOR_LAT = 85.05112878;
const DRAG_THRESHOLD_PX = 5;

export function hasValidCoord(lng: number, lat: number): boolean {
  return (
    Number.isFinite(lng)
    && Number.isFinite(lat)
    && Math.abs(lng) > 1
    && Math.abs(lng) <= 180
    && Math.abs(lat) > 1
    && Math.abs(lat) <= MAX_MERCATOR_LAT
  );
}

export function clampMapZoom(zoom: number): number {
  return Math.max(MIN_MAP_ZOOM, Math.min(MAX_MAP_ZOOM, Math.round(zoom)));
}

export function lngToWorldPx(lng: number, zoom: number): number {
  const worldSize = TILE_SIZE * Math.pow(2, zoom);
  return ((lng + 180) / 360) * worldSize;
}

export function latToWorldPx(lat: number, zoom: number): number {
  const clamped = Math.max(-MAX_MERCATOR_LAT, Math.min(MAX_MERCATOR_LAT, lat));
  const sinLat = Math.sin((clamped * Math.PI) / 180);
  const worldSize = TILE_SIZE * Math.pow(2, zoom);
  return (0.5 - Math.log((1 + sinLat) / (1 - sinLat)) / (4 * Math.PI)) * worldSize;
}

export function worldPxToLng(worldX: number, zoom: number): number {
  const worldSize = TILE_SIZE * Math.pow(2, zoom);
  const raw = (worldX / worldSize) * 360 - 180;
  return Math.max(-180, Math.min(180, raw));
}

export function worldPxToLat(worldY: number, zoom: number): number {
  const worldSize = TILE_SIZE * Math.pow(2, zoom);
  const n = Math.PI - (2 * Math.PI * worldY) / worldSize;
  const raw = (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
  return Math.max(-MAX_MERCATOR_LAT, Math.min(MAX_MERCATOR_LAT, raw));
}

export function tileShard(x: number, y: number): 1 | 2 | 3 | 4 {
  return ((((x + y) % 4) + 4) % 4 + 1) as 1 | 2 | 3 | 4;
}

export function buildStreetTileUrl(x: number, y: number, z: number): string {
  const s = tileShard(x, y);
  return `https://wprd0${s}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&style=7&x=${x}&y=${y}&z=${z}`;
}

export function buildSatelliteBaseTileUrl(x: number, y: number, z: number): string {
  const s = tileShard(x, y);
  return `https://webst0${s}.is.autonavi.com/appmaptile?style=6&x=${x}&y=${y}&z=${z}`;
}

export function buildSatelliteLabelTileUrl(x: number, y: number, z: number): string {
  const s = tileShard(x, y);
  return `https://webst0${s}.is.autonavi.com/appmaptile?style=8&x=${x}&y=${y}&z=${z}`;
}

export function computeAutoFitView(
  cabinets: readonly CanvasCabinetNode[],
  poles: readonly CanvasPoleNode[],
  viewportW: number,
  viewportH: number,
): SlippyMapViewState {
  let minLng = Infinity;
  let maxLng = -Infinity;
  let minLat = Infinity;
  let maxLat = -Infinity;
  let validCount = 0;

  for (const cab of cabinets) {
    if (hasValidCoord(cab.lng, cab.lat)) {
      minLng = Math.min(minLng, cab.lng);
      maxLng = Math.max(maxLng, cab.lng);
      minLat = Math.min(minLat, cab.lat);
      maxLat = Math.max(maxLat, cab.lat);
      validCount += 1;
    }
  }
  for (const pole of poles) {
    if (hasValidCoord(pole.lng, pole.lat)) {
      minLng = Math.min(minLng, pole.lng);
      maxLng = Math.max(maxLng, pole.lng);
      minLat = Math.min(minLat, pole.lat);
      maxLat = Math.max(maxLat, pole.lat);
      validCount += 1;
    }
  }

  if (validCount === 0) {
    return {
      centerLng: DEFAULT_HEZHOU_CENTER.lng,
      centerLat: DEFAULT_HEZHOU_CENTER.lat,
      zoom: 14,
    };
  }

  if (validCount === 1 || (maxLng - minLng < 0.00025 && maxLat - minLat < 0.00025)) {
    return {
      centerLng: (minLng + maxLng) / 2,
      centerLat: (minLat + maxLat) / 2,
      zoom: 17,
    };
  }

  const usableW = Math.max(180, viewportW - 88);
  const usableH = Math.max(140, viewportH - 80);
  let chosenZoom = 12;

  for (let z = MAX_MAP_ZOOM; z >= 12; z -= 1) {
    const spanX = Math.abs(lngToWorldPx(maxLng, z) - lngToWorldPx(minLng, z));
    const spanY = Math.abs(latToWorldPx(minLat, z) - latToWorldPx(maxLat, z));
    if (spanX <= usableW && spanY <= usableH) {
      chosenZoom = z;
      break;
    }
  }

  const midWorldX = (lngToWorldPx(minLng, chosenZoom) + lngToWorldPx(maxLng, chosenZoom)) / 2;
  const midWorldY = (latToWorldPx(minLat, chosenZoom) + latToWorldPx(maxLat, chosenZoom)) / 2;

  return {
    centerLng: worldPxToLng(midWorldX, chosenZoom),
    centerLat: worldPxToLat(midWorldY, chosenZoom),
    zoom: chosenZoom,
  };
}

export function computeScaleBar(centerLat: number, zoom: number): { label: string; widthPx: number } {
  const cosLat = Math.cos((Math.max(-75, Math.min(75, centerLat)) * Math.PI) / 180);
  const metersPerPx = (cosLat * 2 * Math.PI * 6378137) / (TILE_SIZE * Math.pow(2, zoom));
  const candidates = [10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000];
  let bestMeters = 200;
  for (const candidate of candidates) {
    const px = candidate / metersPerPx;
    bestMeters = candidate;
    if (px >= 46) break;
  }
  const widthPx = Math.max(36, Math.min(120, Math.round(bestMeters / metersPerPx)));
  const label = bestMeters >= 1000 ? `${bestMeters / 1000} km` : `${bestMeters} m`;
  return { label, widthPx };
}

export function cabinetFillColor(status: CanvasCabinetNode["status"]): string {
  if (status === "offline" || status === "alarm") return "#dc2626";
  if (status === "downstream_warn") return "#d97706";
  if (status === "disabled") return "#64748b";
  return "#2563eb";
}

function cabinetStatusTooltip(cab: CanvasCabinetNode): string {
  if (cab.status === "offline") return "通信离线";
  if (cab.status === "disabled") return "停用归档";
  if (cab.status === "alarm" || cab.alarm_count > 0) {
    return `配电箱自身告警 ${cab.alarm_count} 项`;
  }
  if (cab.status === "downstream_warn") {
    return `箱体正常 / 下游单灯异常 ${cab.downstream_faults ?? 0} 杆`;
  }
  return cab.downstream_poles === 0 ? "配电箱运行正常（未挂载单灯杆）" : "配电箱及下游正常";
}

function poleFillColor(status: CanvasPoleNode["status"]): string {
  if (status === "unlit" || status === "alarm") return "#ef4444";
  if (status === "daytime_off") return "#0ea5e9";
  return "#10b981";
}

interface TileDescriptor {
  key: string;
  left: number;
  top: number;
  baseUrl: string;
  labelUrl: string | null;
}

interface ProjectedPoint {
  x: number;
  y: number;
}

export function SlippyMapCanvas({
  layer,
  view,
  expanded,
  loading,
  cabinets,
  poles,
  selectedKind,
  selectedId,
  onViewChange,
  onSelectPole,
  onSelectCabinet,
  onBatchTileErrorFallback,
}: {
  layer: SlippyMapLayer;
  view: SlippyMapViewState;
  expanded: boolean;
  loading: boolean;
  cabinets: readonly CanvasCabinetNode[];
  poles: readonly CanvasPoleNode[];
  selectedKind: "cabinet" | "pole" | null;
  selectedId: string;
  onViewChange: (next: SlippyMapViewState, isManual?: boolean) => void;
  onSelectPole: (pole: CanvasPoleNode) => void;
  onSelectCabinet: (cabinet: CanvasCabinetNode) => void;
  onBatchTileErrorFallback: () => void;
}) {
  const viewportHeight = expanded ? 420 : 300;
  const viewportRef = useRef<HTMLDivElement | null>(null);
  const [viewportSize, setViewportSize] = useState<{ width: number; height: number }>({
    width: 640,
    height: viewportHeight,
  });
  const [isDragging, setIsDragging] = useState(false);
  const [hoveredPoleKey, setHoveredPoleKey] = useState<string | null>(null);

  const dragStateRef = useRef<{
    pointerId: number;
    startClientX: number;
    startClientY: number;
    startWorldX: number;
    startWorldY: number;
    zoom: number;
    moved: boolean;
  } | null>(null);
  const suppressMarkerClickRef = useRef(false);

  const loadedUrlsRef = useRef<Set<string>>(new Set());
  const failedUrlsRef = useRef<Set<string>>(new Set());
  const currentBaseUrlsRef = useRef<string[]>([]);
  const fallbackTriggeredBatchRef = useRef<string>("");

  // Keep height synced with expanded toggle and observe width accurately.
  useEffect(() => {
    setViewportSize((prev) => (prev.height === viewportHeight ? prev : { ...prev, height: viewportHeight }));
  }, [viewportHeight]);

  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return;
    const measure = () => {
      const w = el.clientWidth;
      const h = el.clientHeight;
      if (w > 40 && h > 40) {
        setViewportSize((prev) => (prev.width === w && prev.height === h ? prev : { width: w, height: h }));
      }
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => measure());
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // Reset per-layer tile error tracking whenever the user selects a tile layer.
  useEffect(() => {
    if (layer !== "vector") {
      failedUrlsRef.current.clear();
      fallbackTriggeredBatchRef.current = "";
    }
  }, [layer]);

  // Native non-passive wheel listener for crisp zoom-to-cursor without scrolling the side pane.
  const latestStateRef = useRef({ view, viewportSize, onViewChange });
  latestStateRef.current = { view, viewportSize, onViewChange };

  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return;
    const handleWheel = (ev: WheelEvent) => {
      if (ev.deltaY === 0) return;
      ev.preventDefault();
      const { view: curView, viewportSize: curSize, onViewChange: updateView } = latestStateRef.current;
      const step = ev.deltaY < 0 ? 1 : -1;
      const nextZoom = clampMapZoom(curView.zoom + step);
      if (nextZoom === curView.zoom) return;

      const rect = el.getBoundingClientRect();
      const hasRect = rect.width > 40 && rect.height > 40;
      const cursorX = hasRect ? ev.clientX - rect.left : curSize.width / 2;
      const cursorY = hasRect ? ev.clientY - rect.top : curSize.height / 2;

      const curCenterWorldX = lngToWorldPx(curView.centerLng, curView.zoom);
      const curCenterWorldY = latToWorldPx(curView.centerLat, curView.zoom);
      const originX = curCenterWorldX - curSize.width / 2;
      const originY = curCenterWorldY - curSize.height / 2;

      const anchorLng = worldPxToLng(originX + cursorX, curView.zoom);
      const anchorLat = worldPxToLat(originY + cursorY, curView.zoom);

      const nextOriginX = lngToWorldPx(anchorLng, nextZoom) - cursorX;
      const nextOriginY = latToWorldPx(anchorLat, nextZoom) - cursorY;

      updateView(
        {
          centerLng: worldPxToLng(nextOriginX + curSize.width / 2, nextZoom),
          centerLat: worldPxToLat(nextOriginY + curSize.height / 2, nextZoom),
          zoom: nextZoom,
        },
        true,
      );
    };
    el.addEventListener("wheel", handleWheel, { passive: false });
    return () => el.removeEventListener("wheel", handleWheel);
  }, []);

  const zoom = clampMapZoom(view.zoom);
  const centerWorldX = lngToWorldPx(view.centerLng, zoom);
  const centerWorldY = latToWorldPx(view.centerLat, zoom);
  const originX = Math.round(centerWorldX - viewportSize.width / 2);
  const originY = Math.round(centerWorldY - viewportSize.height / 2);

  // Compute visible 256x256 Web Mercator tiles.
  const tiles = useMemo<TileDescriptor[]>(() => {
    if (layer === "vector") return [];
    const maxTileIndex = Math.pow(2, zoom);
    const minTx = Math.floor(originX / TILE_SIZE);
    const maxTx = Math.floor((originX + viewportSize.width - 1) / TILE_SIZE);
    const minTy = Math.floor(originY / TILE_SIZE);
    const maxTy = Math.floor((originY + viewportSize.height - 1) / TILE_SIZE);

    const list: TileDescriptor[] = [];
    for (let ty = minTy; ty <= maxTy; ty += 1) {
      if (ty < 0 || ty >= maxTileIndex) continue;
      for (let tx = minTx; tx <= maxTx; tx += 1) {
        const wrappedX = ((tx % maxTileIndex) + maxTileIndex) % maxTileIndex;
        const left = tx * TILE_SIZE - originX;
        const top = ty * TILE_SIZE - originY;
        const baseUrl =
          layer === "street"
            ? buildStreetTileUrl(wrappedX, ty, zoom)
            : buildSatelliteBaseTileUrl(wrappedX, ty, zoom);
        const labelUrl = layer === "satellite" ? buildSatelliteLabelTileUrl(wrappedX, ty, zoom) : null;
        list.push({
          key: `${layer}-${zoom}-${tx}-${ty}`,
          left,
          top,
          baseUrl,
          labelUrl,
        });
      }
    }
    return list;
  }, [layer, originX, originY, viewportSize.height, viewportSize.width, zoom]);

  const batchSignature = useMemo(
    () => `${layer}:${zoom}:${tiles.map((t) => t.key).join(",")}`,
    [layer, tiles, zoom],
  );

  currentBaseUrlsRef.current = useMemo(() => tiles.map((t) => t.baseUrl), [tiles]);

  const handleBaseTileLoad = useCallback((url: string) => {
    loadedUrlsRef.current.add(url);
    failedUrlsRef.current.delete(url);
  }, []);

  const handleBaseTileError = useCallback(
    (url: string) => {
      failedUrlsRef.current.add(url);
      const batchUrls = currentBaseUrlsRef.current;
      if (
        batchUrls.length > 0
        && fallbackTriggeredBatchRef.current !== batchSignature
        && batchUrls.every((u) => failedUrlsRef.current.has(u) && !loadedUrlsRef.current.has(u))
      ) {
        fallbackTriggeredBatchRef.current = batchSignature;
        onBatchTileErrorFallback();
      }
    },
    [batchSignature, onBatchTileErrorFallback],
  );

  // Resolve effective GCJ-02 coordinates and project cabinets & poles into Web Mercator viewport pixels.
  const { cabCoords, poleCoords, cabLookupByCode } = useMemo(() => {
    const poleCentroidsByCab = new Map<string, { sumLng: number; sumLat: number; count: number }>();
    for (const pole of poles) {
      if (!pole.cabinet_code || !hasValidCoord(pole.lng, pole.lat)) continue;
      const cur = poleCentroidsByCab.get(pole.cabinet_code) ?? { sumLng: 0, sumLat: 0, count: 0 };
      cur.sumLng += pole.lng;
      cur.sumLat += pole.lat;
      cur.count += 1;
      poleCentroidsByCab.set(pole.cabinet_code, cur);
    }

    const cabGeoMap = new Map<string, GeoCenter>();
    const cabPxMap = new Map<string, ProjectedPoint>();
    const codeLookup = new Map<string, ProjectedPoint>();

    cabinets.forEach((cab, idx) => {
      const key = cab.cabinet_id || cab.rtu_code;
      let geo: GeoCenter;
      if (hasValidCoord(cab.lng, cab.lat)) {
        geo = { lng: cab.lng, lat: cab.lat };
      } else {
        const centroid =
          poleCentroidsByCab.get(cab.rtu_code) ?? poleCentroidsByCab.get(cab.cabinet_code);
        if (centroid && centroid.count > 0) {
          geo = { lng: centroid.sumLng / centroid.count, lat: centroid.sumLat / centroid.count };
        } else {
          const offset = (idx - (cabinets.length - 1) / 2) * 0.0006;
          geo = { lng: view.centerLng + offset, lat: view.centerLat };
        }
      }
      cabGeoMap.set(key, geo);
      if (cab.rtu_code) cabGeoMap.set(cab.rtu_code, geo);
      if (cab.cabinet_code) cabGeoMap.set(cab.cabinet_code, geo);

      const pt: ProjectedPoint = {
        x: lngToWorldPx(geo.lng, zoom) - originX,
        y: latToWorldPx(geo.lat, zoom) - originY,
      };
      cabPxMap.set(key, pt);
      if (cab.rtu_code) codeLookup.set(cab.rtu_code, pt);
      if (cab.cabinet_code) codeLookup.set(cab.cabinet_code, pt);
    });

    const polePxMap = new Map<string, ProjectedPoint>();
    poles.forEach((pole, idx) => {
      const key = pole.pole_id || pole.pole_code;
      let geo: GeoCenter;
      if (hasValidCoord(pole.lng, pole.lat)) {
        geo = { lng: pole.lng, lat: pole.lat };
      } else {
        const parentGeo = cabGeoMap.get(pole.cabinet_code);
        const angle = idx * 0.72;
        const radius = 0.0003 + (idx % 5) * 0.00008;
        const base = parentGeo ?? { lng: view.centerLng, lat: view.centerLat };
        geo = {
          lng: base.lng + Math.cos(angle) * radius,
          lat: base.lat + Math.sin(angle) * radius,
        };
      }
      polePxMap.set(key, {
        x: lngToWorldPx(geo.lng, zoom) - originX,
        y: latToWorldPx(geo.lat, zoom) - originY,
      });
    });

    return {
      cabCoords: cabPxMap,
      poleCoords: polePxMap,
      cabLookupByCode: codeLookup,
    };
  }, [cabinets, originX, originY, poles, view.centerLat, view.centerLng, zoom]);

  const scaleBar = useMemo(() => computeScaleBar(view.centerLat, zoom), [view.centerLat, zoom]);

  function handlePointerDown(ev: ReactPointerEvent<HTMLDivElement>) {
    if (ev.button !== 0) return;
    suppressMarkerClickRef.current = false;
    dragStateRef.current = {
      pointerId: ev.pointerId,
      startClientX: ev.clientX,
      startClientY: ev.clientY,
      startWorldX: lngToWorldPx(view.centerLng, zoom),
      startWorldY: latToWorldPx(view.centerLat, zoom),
      zoom,
      moved: false,
    };
  }

  function handlePointerMove(ev: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragStateRef.current;
    if (!drag || drag.pointerId !== ev.pointerId) return;
    const dx = ev.clientX - drag.startClientX;
    const dy = ev.clientY - drag.startClientY;

    if (!drag.moved) {
      if (Math.hypot(dx, dy) < DRAG_THRESHOLD_PX) return;
      drag.moved = true;
      suppressMarkerClickRef.current = true;
      setIsDragging(true);
      try {
        viewportRef.current?.setPointerCapture(ev.pointerId);
      } catch {
        // Ignore synthetic test events without active browser pointerId.
      }
    }

    const nextWorldX = drag.startWorldX - dx;
    const nextWorldY = drag.startWorldY - dy;
    onViewChange(
      {
        centerLng: worldPxToLng(nextWorldX, drag.zoom),
        centerLat: worldPxToLat(nextWorldY, drag.zoom),
        zoom: drag.zoom,
      },
      true,
    );
  }

  function finishPointerDrag(ev: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragStateRef.current;
    if (!drag || drag.pointerId !== ev.pointerId) return;
    if (drag.moved) {
      try {
        if (viewportRef.current?.hasPointerCapture(ev.pointerId)) {
          viewportRef.current.releasePointerCapture(ev.pointerId);
        }
      } catch {
        // Ignore synthetic pointer release errors.
      }
      window.setTimeout(() => {
        suppressMarkerClickRef.current = false;
      }, 0);
    }
    dragStateRef.current = null;
    setIsDragging(false);
  }

  function handlePoleMarkerClick(ev: ReactMouseEvent, pole: CanvasPoleNode) {
    if (suppressMarkerClickRef.current) {
      ev.stopPropagation();
      return;
    }
    onSelectPole(pole);
  }

  function handleCabinetMarkerClick(ev: ReactMouseEvent, cab: CanvasCabinetNode) {
    if (suppressMarkerClickRef.current) {
      ev.stopPropagation();
      return;
    }
    onSelectCabinet(cab);
  }

  const basePoleRadius = zoom >= 16 ? 5.2 : zoom >= 14 ? 4.4 : 3.6;
  const poleHaloColor = layer === "satellite" ? "#0f172a" : "#ffffff";
  const feederNormalColor = layer === "satellite" ? "#38bdf8" : "#0284c7";
  const layerLabel =
    layer === "street" ? "高德街道底图" : layer === "satellite" ? "高德卫星影像" : "离线矢量网格";

  const activeCalloutPole = useMemo(() => {
    if (hoveredPoleKey) {
      const hovered = poles.find((p) => (p.pole_id || p.pole_code) === hoveredPoleKey);
      if (hovered) return hovered;
    }
    if (selectedKind === "pole" && selectedId) {
      return poles.find((p) => (p.pole_id || p.pole_code) === selectedId) ?? null;
    }
    return null;
  }, [hoveredPoleKey, poles, selectedId, selectedKind]);

  return (
    <div
      ref={viewportRef}
      data-testid="slippy-map-viewport"
      data-map-layer={layer}
      data-map-zoom={zoom}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={finishPointerDrag}
      onPointerCancel={finishPointerDrag}
      style={{ height: `${viewportHeight}px` }}
      className={cn(
        "relative w-full select-none overflow-hidden rounded-lg border border-border/70 transition-[height] duration-200",
        layer === "satellite" ? "bg-slate-950" : layer === "street" ? "bg-slate-100 dark:bg-slate-900" : "bg-card",
        isDragging ? "cursor-grabbing" : "cursor-grab",
      )}
    >
      {/* Web Mercator 256x256 Slippy Map Tile Layer */}
      {layer !== "vector" ? (
        <div
          aria-hidden="true"
          className={cn(
            "pointer-events-none absolute inset-0",
            layer === "street" && "dark:brightness-[0.88] dark:contrast-[1.06]",
          )}
        >
          {tiles.map((tile) => (
            <img
              key={tile.key}
              src={tile.baseUrl}
              alt=""
              data-tile-role="base"
              referrerPolicy="no-referrer"
              draggable={false}
              decoding="async"
              width={TILE_SIZE}
              height={TILE_SIZE}
              onLoad={() => handleBaseTileLoad(tile.baseUrl)}
              onError={() => handleBaseTileError(tile.baseUrl)}
              style={{
                left: `${tile.left}px`,
                top: `${tile.top}px`,
                width: `${TILE_SIZE}px`,
                height: `${TILE_SIZE}px`,
              }}
              className="pointer-events-none absolute max-w-none select-none"
            />
          ))}
          {layer === "satellite"
            ? tiles.map((tile) =>
                tile.labelUrl ? (
                  <img
                    key={`${tile.key}-lbl`}
                    src={tile.labelUrl}
                    alt=""
                    data-tile-role="overlay"
                    referrerPolicy="no-referrer"
                    draggable={false}
                    decoding="async"
                    width={TILE_SIZE}
                    height={TILE_SIZE}
                    style={{
                      left: `${tile.left}px`,
                      top: `${tile.top}px`,
                      width: `${TILE_SIZE}px`,
                      height: `${TILE_SIZE}px`,
                    }}
                    className="pointer-events-none absolute max-w-none select-none"
                  />
                ) : null,
              )
            : null}
        </div>
      ) : null}

      {/* Overlaid Web Mercator SVG Topology Layer */}
      <svg
        width={viewportSize.width}
        height={viewportSize.height}
        viewBox={`0 0 ${viewportSize.width} ${viewportSize.height}`}
        className="relative z-10 h-full w-full select-none"
        aria-label="贺州智慧照明空间分布矢量图"
        data-testid="topology-spatial-svg"
      >
        {/* Tactical Coordinate Grid Lines in Vector Mode */}
        {layer === "vector" ? (
          <g aria-hidden="true">
            {[0.2, 0.4, 0.6, 0.8].map((ratio) => {
              const gy = Math.round(viewportSize.height * ratio);
              return (
                <line
                  key={`gy-${ratio}`}
                  x1={12}
                  y1={gy}
                  x2={viewportSize.width - 12}
                  y2={gy}
                  stroke="hsl(var(--border))"
                  strokeOpacity={0.5}
                  strokeDasharray="3 3"
                  strokeWidth={1}
                />
              );
            })}
            {[0.2, 0.4, 0.6, 0.8].map((ratio) => {
              const gx = Math.round(viewportSize.width * ratio);
              return (
                <line
                  key={`gx-${ratio}`}
                  x1={gx}
                  y1={12}
                  x2={gx}
                  y2={viewportSize.height - 12}
                  stroke="hsl(var(--border))"
                  strokeOpacity={0.35}
                  strokeDasharray="3 3"
                  strokeWidth={1}
                />
              );
            })}
          </g>
        ) : null}

        {/* Feeder lines from Cabinet -> Downstream Poles */}
        {poles.map((pole) => {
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
              stroke={isFault ? "#ef4444" : feederNormalColor}
              strokeOpacity={isFault ? 0.68 : layer === "vector" ? 0.36 : 0.48}
              strokeWidth={isFault ? 1.5 : 1.05}
              strokeDasharray={isFault ? "4 2" : undefined}
              className="pointer-events-none"
            />
          );
        })}

        {/* Up to 500 Pole Markers */}
        {poles.map((pole) => {
          const key = pole.pole_id || pole.pole_code;
          const pt = poleCoords.get(key);
          if (!pt) return null;
          const isSelected = selectedKind === "pole" && selectedId === key;
          const isAnomaly = pole.status === "unlit" || pole.status === "alarm";
          const radius = isSelected ? basePoleRadius + 2 : isAnomaly ? basePoleRadius + 1 : basePoleRadius;

          return (
            <g
              key={`pole-${key}`}
              data-testid={`map-pole-${pole.pole_code}`}
              onClick={(ev) => handlePoleMarkerClick(ev, pole)}
              onMouseEnter={() => setHoveredPoleKey(key)}
              onMouseLeave={() => setHoveredPoleKey((prev) => (prev === key ? null : prev))}
              className="cursor-pointer"
            >
              {isSelected ? (
                <circle
                  cx={pt.x}
                  cy={pt.y}
                  r={radius + 4.5}
                  fill="none"
                  stroke={layer === "satellite" ? "#fbbf24" : "#2563eb"}
                  strokeWidth={2.2}
                  strokeDasharray="3 2"
                />
              ) : null}
              <circle
                cx={pt.x}
                cy={pt.y}
                r={radius}
                fill={poleFillColor(pole.status)}
                stroke={poleHaloColor}
                strokeWidth={1.6}
              />
              <title>{`${pole.pole_code} (${pole.road}) - ${pole.voltage}V / ${pole.power_w}W`}</title>
            </g>
          );
        })}

        {/* Cabinet Badges */}
        {cabinets.map((cab) => {
          const key = cab.cabinet_id || cab.rtu_code;
          const pt = cabCoords.get(key);
          if (!pt) return null;
          const isSelected = selectedKind === "cabinet" && selectedId === key;
          const shortLabel = (cab.cabinet_code || cab.rtu_code).slice(-4);
          return (
            <g
              key={`cab-${key}`}
              data-testid={`map-cabinet-${cab.rtu_code || cab.cabinet_code}`}
              data-cabinet-status={cab.status}
              onClick={(ev) => handleCabinetMarkerClick(ev, cab)}
              className="cursor-pointer"
            >
              {isSelected ? (
                <rect
                  x={pt.x - 21}
                  y={pt.y - 17}
                  width={42}
                  height={34}
                  rx={8}
                  fill="none"
                  stroke={layer === "satellite" ? "#fbbf24" : "#0f172a"}
                  strokeWidth={2.2}
                  strokeDasharray="3 2"
                />
              ) : null}
              <rect
                x={pt.x - 17}
                y={pt.y - 13}
                width={34}
                height={26}
                rx={6}
                fill={cabinetFillColor(cab.status)}
                stroke="#ffffff"
                strokeWidth={2}
              />
              <text
                x={pt.x}
                y={pt.y + 3.5}
                textAnchor="middle"
                fill="#ffffff"
                fontSize="10"
                fontWeight="bold"
              >
                {shortLabel}
              </text>
              <title>{`配电箱 ${cab.name} (RTU ${cab.rtu_code}) - ${cabinetStatusTooltip(cab)}`}</title>
            </g>
          );
        })}

        {/* High-Contrast Callout Pill for Hovered or Selected Pole */}
        {activeCalloutPole ? (() => {
          const pKey = activeCalloutPole.pole_id || activeCalloutPole.pole_code;
          const pt = poleCoords.get(pKey);
          if (!pt) return null;
          const labelText = `${activeCalloutPole.pole_code} (${activeCalloutPole.power_w.toFixed(0)}W)`;
          const estWidth = Math.max(84, Math.min(200, labelText.length * 8.5 + 16));
          const boxX = Math.max(6, Math.min(viewportSize.width - estWidth - 6, pt.x - estWidth / 2));
          const boxY = pt.y > 38 ? pt.y - 31 : pt.y + 12;
          return (
            <g className="pointer-events-none" aria-hidden="true">
              <rect
                x={boxX}
                y={boxY}
                width={estWidth}
                height={20}
                rx={5}
                fill="#0f172a"
                fillOpacity={0.88}
                stroke="#ffffff"
                strokeOpacity={0.75}
                strokeWidth={1}
              />
              <text
                x={boxX + estWidth / 2}
                y={boxY + 13.5}
                textAnchor="middle"
                fill="#f8fafc"
                fontSize="10.5"
                fontWeight="600"
              >
                {labelText}
              </text>
            </g>
          );
        })() : null}

        {cabinets.length === 0 && poles.length === 0 ? (
          <text
            x={viewportSize.width / 2}
            y={viewportSize.height / 2}
            textAnchor="middle"
            fill={layer === "satellite" ? "#e2e8f0" : "hsl(var(--muted-foreground))"}
            fontSize="12"
          >
            {loading ? "正在加载贺州空间拓扑点位..." : "当前筛选条件下暂无空间点位"}
          </text>
        ) : null}
      </svg>

      {/* Bottom-Left Scale Bar + Zoom Badge + Coordinate Datum */}
      <div className="pointer-events-none absolute bottom-2 left-2 z-20 flex items-center gap-1.5">
        <span
          data-testid="map-zoom-indicator"
          className="rounded bg-slate-900/80 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-white backdrop-blur-sm"
        >
          Z{zoom}
        </span>
        <div
          data-testid="map-scale-bar"
          className="flex items-center gap-1.5 rounded bg-slate-900/80 px-2 py-0.5 font-mono text-[10px] text-white backdrop-blur-sm"
        >
          <span
            style={{ width: `${scaleBar.widthPx}px` }}
            className="inline-block h-1.5 border-x border-b border-white/90"
          />
          <span>{scaleBar.label}</span>
        </div>
      </div>

      {/* Bottom-Right GIS Attribution & Coordinates Pill */}
      <div className="pointer-events-none absolute right-2 bottom-2 z-20 hidden rounded bg-slate-900/75 px-2 py-0.5 font-mono text-[10px] text-slate-100 backdrop-blur-sm sm:block">
        GCJ-02 | {layerLabel} | {view.centerLng.toFixed(4)}°E, {view.centerLat.toFixed(4)}°N
      </div>
    </div>
  );
}
