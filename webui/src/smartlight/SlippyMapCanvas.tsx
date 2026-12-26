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

export interface AutoFitOptions {
  includeAllCabinets?: boolean;
}

export interface CablePolylineGroup {
  groupKey: string;
  cabinetCode: string;
  cabinet: CanvasCabinetNode | null;
  segments: CanvasPoleNode[][];
  leadInPole: CanvasPoleNode | null;
  nearestDistanceMeters: number | null;
  poleCount: number;
  faultPoleCount: number;
}

export interface DistantCabinetAssociation {
  cabinet: CanvasCabinetNode;
  shortCode: string;
  distanceMeters: number;
  distanceLabel: string;
  poleCount: number;
}

export const TILE_SIZE = 256;
export const MIN_MAP_ZOOM = 11;
export const MAX_MAP_ZOOM = 18;
export const MAX_POLE_SEGMENT_METERS = 160;
export const MAX_CABINET_LEAD_IN_METERS = 600;
export const MAX_CABINET_AUTOFIT_METERS = 800;
export const MIN_POLE_LABEL_SPACING_PX = 44;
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

export function geoDistanceMeters(lng1: number, lat1: number, lng2: number, lat2: number): number {
  const toRad = Math.PI / 180;
  const earthRadiusMeters = 6_371_000;
  const dLat = (lat2 - lat1) * toRad;
  const dLng = (lng2 - lng1) * toRad;
  const a =
    Math.sin(dLat / 2) * Math.sin(dLat / 2)
    + Math.cos(lat1 * toRad) * Math.cos(lat2 * toRad) * Math.sin(dLng / 2) * Math.sin(dLng / 2);
  return 2 * earthRadiusMeters * Math.asin(Math.min(1, Math.sqrt(a)));
}

export function formatDistanceLabel(meters: number): string {
  if (meters >= 1000) {
    return `${(meters / 1000).toFixed(1)}km`;
  }
  return `${Math.round(meters)}m`;
}

export function getPoleMarkerStyle(zoom: number): { r: number; strokeWidth: number } {
  const z = clampMapZoom(zoom);
  if (z <= 13) return { r: 3, strokeWidth: 0.7 };
  if (z === 14) return { r: 3.8, strokeWidth: 0.9 };
  if (z === 15) return { r: 4.6, strokeWidth: 1.1 };
  if (z === 16) return { r: 5.5, strokeWidth: 1.3 };
  return { r: 6.5, strokeWidth: 1.5 };
}

export function extractPoleSuffixLabel(poleCode: string): string {
  const clean = poleCode.trim();
  const tailMatch = /(\d+[A-Za-z]?)$/.exec(clean);
  if (tailMatch?.[1]) return tailMatch[1];
  return clean.slice(-4);
}

function extractPoleOrder(poleCode: string): number {
  const match = /(\d+)(?!.*\d)/.exec(poleCode);
  if (!match?.[1]) return Number.POSITIVE_INFINITY;
  const parsed = Number.parseInt(match[1], 10);
  return Number.isFinite(parsed) ? parsed : Number.POSITIVE_INFINITY;
}

export function poleBelongsToCabinet(pole: CanvasPoleNode, cabinet: CanvasCabinetNode): boolean {
  const pCode = pole.cabinet_code.trim().toLowerCase();
  if (!pCode) return false;
  const rtu = cabinet.rtu_code.trim().toLowerCase();
  const cab = cabinet.cabinet_code.trim().toLowerCase();
  const id = cabinet.cabinet_id.trim().toLowerCase();
  return (rtu !== "" && pCode === rtu) || (cab !== "" && pCode === cab) || (id !== "" && pCode === id);
}

export function buildSequentialCableRoutes(
  cabinets: readonly CanvasCabinetNode[],
  poles: readonly CanvasPoleNode[],
): {
  groups: CablePolylineGroup[];
  distantCabinets: DistantCabinetAssociation[];
} {
  const cabByCode = new Map<string, CanvasCabinetNode>();
  for (const cab of cabinets) {
    for (const rawKey of [cab.rtu_code, cab.cabinet_code, cab.cabinet_id]) {
      const normalized = rawKey.trim().toLowerCase();
      if (normalized && !cabByCode.has(normalized)) {
        cabByCode.set(normalized, cab);
      }
    }
  }

  const buckets = new Map<
    string,
    { cabinet: CanvasCabinetNode | null; cabinetCode: string; poles: CanvasPoleNode[] }
  >();

  for (const pole of poles) {
    if (!hasValidCoord(pole.lng, pole.lat)) continue;
    const rawCab = pole.cabinet_code.trim();
    const matchedCab = rawCab ? (cabByCode.get(rawCab.toLowerCase()) ?? null) : null;
    const groupKey = matchedCab
      ? `cab:${matchedCab.cabinet_id || matchedCab.rtu_code || matchedCab.cabinet_code}`
      : rawCab
        ? `code:${rawCab.toLowerCase()}`
        : `road:${pole.road.trim() || "default"}`;
    let bucket = buckets.get(groupKey);
    if (!bucket) {
      bucket = {
        cabinet: matchedCab,
        cabinetCode: matchedCab?.rtu_code || matchedCab?.cabinet_code || rawCab,
        poles: [],
      };
      buckets.set(groupKey, bucket);
    }
    bucket.poles.push(pole);
  }

  const groups: CablePolylineGroup[] = [];
  const distantCabinets: DistantCabinetAssociation[] = [];

  for (const [groupKey, bucket] of buckets.entries()) {
    const sorted = [...bucket.poles].sort((a, b) => {
      const diff = extractPoleOrder(a.pole_code) - extractPoleOrder(b.pole_code);
      return diff !== 0 ? diff : a.pole_code.localeCompare(b.pole_code, "zh-CN");
    });
    if (sorted.length === 0) continue;

    const cab = bucket.cabinet;
    const cabHasCoord = cab !== null && hasValidCoord(cab.lng, cab.lat);

    let nearestIdx = 0;
    let nearestDist: number | null = null;
    if (cab && cabHasCoord) {
      let bestDist = Infinity;
      for (let i = 0; i < sorted.length; i += 1) {
        const p = sorted[i]!;
        const d = geoDistanceMeters(cab.lng, cab.lat, p.lng, p.lat);
        if (d < bestDist) {
          bestDist = d;
          nearestIdx = i;
        }
      }
      nearestDist = bestDist;
    }

    const startIdx =
      nearestDist !== null && nearestDist <= MAX_CABINET_LEAD_IN_METERS ? nearestIdx : 0;

    const visited = new Set<number>([startIdx]);
    const segments: CanvasPoleNode[][] = [];
    let currentIdx = startIdx;
    let currentSegment: CanvasPoleNode[] = [sorted[currentIdx]!];

    while (visited.size < sorted.length) {
      const cur = sorted[currentIdx]!;
      let bestNextIdx = -1;
      let bestNextDist = Infinity;
      for (let i = 0; i < sorted.length; i += 1) {
        if (visited.has(i)) continue;
        const cand = sorted[i]!;
        const dist = geoDistanceMeters(cur.lng, cur.lat, cand.lng, cand.lat);
        if (dist < bestNextDist) {
          bestNextDist = dist;
          bestNextIdx = i;
        }
      }

      if (bestNextIdx >= 0 && bestNextDist <= MAX_POLE_SEGMENT_METERS) {
        visited.add(bestNextIdx);
        currentIdx = bestNextIdx;
        currentSegment.push(sorted[currentIdx]!);
      } else {
        if (currentSegment.length >= 2) {
          segments.push(currentSegment);
        }
        let restartIdx = -1;
        for (let i = 0; i < sorted.length; i += 1) {
          if (!visited.has(i)) {
            restartIdx = i;
            break;
          }
        }
        if (restartIdx < 0) break;
        visited.add(restartIdx);
        currentIdx = restartIdx;
        currentSegment = [sorted[currentIdx]!];
      }
    }
    if (currentSegment.length >= 2) {
      segments.push(currentSegment);
    }

    const leadInPole =
      cab && cabHasCoord && nearestDist !== null && nearestDist <= MAX_CABINET_LEAD_IN_METERS
        ? sorted[nearestIdx]!
        : null;

    if (cab && cabHasCoord && nearestDist !== null && nearestDist > MAX_CABINET_LEAD_IN_METERS) {
      const shortCode = cab.cabinet_code || cab.rtu_code;
      distantCabinets.push({
        cabinet: cab,
        shortCode,
        distanceMeters: nearestDist,
        distanceLabel: formatDistanceLabel(nearestDist),
        poleCount: sorted.length,
      });
    }

    const faultPoleCount = sorted.filter((p) => p.status === "unlit" || p.status === "alarm").length;
    groups.push({
      groupKey,
      cabinetCode: bucket.cabinetCode,
      cabinet: cab,
      segments,
      leadInPole,
      nearestDistanceMeters: nearestDist,
      poleCount: sorted.length,
      faultPoleCount,
    });
  }

  distantCabinets.sort((a, b) => b.poleCount - a.poleCount || b.distanceMeters - a.distanceMeters);
  return { groups, distantCabinets };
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
  options?: AutoFitOptions,
): SlippyMapViewState {
  let poleMinLng = Infinity;
  let poleMaxLng = -Infinity;
  let poleMinLat = Infinity;
  let poleMaxLat = -Infinity;
  let validPoleCount = 0;

  for (const pole of poles) {
    if (hasValidCoord(pole.lng, pole.lat)) {
      poleMinLng = Math.min(poleMinLng, pole.lng);
      poleMaxLng = Math.max(poleMaxLng, pole.lng);
      poleMinLat = Math.min(poleMinLat, pole.lat);
      poleMaxLat = Math.max(poleMaxLat, pole.lat);
      validPoleCount += 1;
    }
  }

  let minLng = validPoleCount > 0 ? poleMinLng : Infinity;
  let maxLng = validPoleCount > 0 ? poleMaxLng : -Infinity;
  let minLat = validPoleCount > 0 ? poleMinLat : Infinity;
  let maxLat = validPoleCount > 0 ? poleMaxLat : -Infinity;
  let validCount = validPoleCount;

  const includeAllCabs = Boolean(options?.includeAllCabinets) || validPoleCount === 0;

  for (const cab of cabinets) {
    if (!hasValidCoord(cab.lng, cab.lat)) continue;
    if (!includeAllCabs) {
      const clampedLng = Math.max(poleMinLng, Math.min(poleMaxLng, cab.lng));
      const clampedLat = Math.max(poleMinLat, Math.min(poleMaxLat, cab.lat));
      const distToPolesBbox = geoDistanceMeters(cab.lng, cab.lat, clampedLng, clampedLat);
      if (distToPolesBbox > MAX_CABINET_AUTOFIT_METERS) {
        continue;
      }
    }
    minLng = Math.min(minLng, cab.lng);
    maxLng = Math.max(maxLng, cab.lng);
    minLat = Math.min(minLat, cab.lat);
    maxLat = Math.max(maxLat, cab.lat);
    validCount += 1;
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

  const usableW = Math.max(180, viewportW - 72);
  const usableH = Math.max(140, viewportH - 76);
  let chosenZoom = 12;

  for (let z = 17; z >= 12; z -= 1) {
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
  showCables = true,
  cabinets,
  poles,
  selectedKind,
  selectedId,
  onViewChange,
  onSelectPole,
  onSelectCabinet,
  onJumpToCabinet,
  onReturnToRoadPoles,
  onBatchTileErrorFallback,
}: {
  layer: SlippyMapLayer;
  view: SlippyMapViewState;
  expanded: boolean;
  loading: boolean;
  showCables?: boolean;
  cabinets: readonly CanvasCabinetNode[];
  poles: readonly CanvasPoleNode[];
  selectedKind: "cabinet" | "pole" | null;
  selectedId: string;
  onViewChange: (next: SlippyMapViewState, isManual?: boolean) => void;
  onSelectPole: (pole: CanvasPoleNode) => void;
  onSelectCabinet: (cabinet: CanvasCabinetNode) => void;
  onJumpToCabinet?: (cabinet: CanvasCabinetNode) => void;
  onReturnToRoadPoles?: () => void;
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

  // Project ONLY honest valid GCJ-02 coordinates into Web Mercator viewport pixels (skipping (0,0) unmapped rows).
  const { cabCoords, poleCoords } = useMemo(() => {
    const cabPxMap = new Map<string, ProjectedPoint>();
    for (const cab of cabinets) {
      if (!hasValidCoord(cab.lng, cab.lat)) continue;
      const key = cab.cabinet_id || cab.rtu_code;
      const pt: ProjectedPoint = {
        x: lngToWorldPx(cab.lng, zoom) - originX,
        y: latToWorldPx(cab.lat, zoom) - originY,
      };
      cabPxMap.set(key, pt);
    }

    const polePxMap = new Map<string, ProjectedPoint>();
    for (const pole of poles) {
      if (!hasValidCoord(pole.lng, pole.lat)) continue;
      const key = pole.pole_id || pole.pole_code;
      polePxMap.set(key, {
        x: lngToWorldPx(pole.lng, zoom) - originX,
        y: latToWorldPx(pole.lat, zoom) - originY,
      });
    }

    return {
      cabCoords: cabPxMap,
      poleCoords: polePxMap,
    };
  }, [cabinets, originX, originY, poles, zoom]);

  // Build along-street sequential cable polylines (<=160m step) + single nearest-pole cabinet lead-in (<=600m).
  const { groups: cableGroups, distantCabinets } = useMemo(
    () => buildSequentialCableRoutes(cabinets, poles),
    [cabinets, poles],
  );

  const focusedCabinet = useMemo<CanvasCabinetNode | null>(() => {
    if (selectedKind !== "cabinet" || !selectedId) return null;
    return (
      cabinets.find(
        (c) =>
          (c.cabinet_id || c.rtu_code) === selectedId
          || c.rtu_code === selectedId
          || c.cabinet_code === selectedId,
      ) ?? null
    );
  }, [cabinets, selectedId, selectedKind]);

  const activeDistantCabinet = useMemo<DistantCabinetAssociation | null>(() => {
    if (distantCabinets.length === 0) return null;
    if (focusedCabinet) {
      const matched = distantCabinets.find(
        (item) =>
          (item.cabinet.cabinet_id || item.cabinet.rtu_code)
          === (focusedCabinet.cabinet_id || focusedCabinet.rtu_code),
      );
      if (matched) return matched;
    }
    return distantCabinets[0] ?? null;
  }, [distantCabinets, focusedCabinet]);

  const isCenteredNearDistantCabinet = useMemo(() => {
    if (!activeDistantCabinet) return false;
    const { lng, lat } = activeDistantCabinet.cabinet;
    return geoDistanceMeters(view.centerLng, view.centerLat, lng, lat) <= 250;
  }, [activeDistantCabinet, view.centerLat, view.centerLng]);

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

  const poleStyle = getPoleMarkerStyle(zoom);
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

  // Greedy >=44px pixel-collision-checked street-level pole suffix labels at Z17-Z18.
  const poleSuffixLabels = useMemo(() => {
    if (zoom < 17) return [];
    const placed: ProjectedPoint[] = [];

    // Reserve cabinet badge centers so pole suffix labels never collide with cabinet badges.
    for (const pt of cabCoords.values()) {
      if (
        pt.x >= -36
        && pt.x <= viewportSize.width + 36
        && pt.y >= -36
        && pt.y <= viewportSize.height + 36
      ) {
        placed.push(pt);
      }
    }

    const activeKey = activeCalloutPole ? (activeCalloutPole.pole_id || activeCalloutPole.pole_code) : "";
    if (activeKey) {
      const activePt = poleCoords.get(activeKey);
      if (activePt) placed.push(activePt);
    }

    const sortedCandidates = [...poles]
      .filter((p) => hasValidCoord(p.lng, p.lat))
      .sort((a, b) => {
        const diff = extractPoleOrder(a.pole_code) - extractPoleOrder(b.pole_code);
        return diff !== 0 ? diff : a.pole_code.localeCompare(b.pole_code, "zh-CN");
      });

    const labels: Array<{
      key: string;
      poleCode: string;
      text: string;
      x: number;
      y: number;
      opacity: number;
    }> = [];

    for (const pole of sortedCandidates) {
      const key = pole.pole_id || pole.pole_code;
      if (key === activeKey) continue;
      const pt = poleCoords.get(key);
      if (!pt) continue;
      if (
        pt.x < 14
        || pt.x > viewportSize.width - 14
        || pt.y < 14
        || pt.y > viewportSize.height - 22
      ) {
        continue;
      }

      let collides = false;
      for (const existing of placed) {
        if (Math.hypot(pt.x - existing.x, pt.y - existing.y) < MIN_POLE_LABEL_SPACING_PX) {
          collides = true;
          break;
        }
      }
      if (collides) continue;

      placed.push(pt);
      const dimmed = focusedCabinet !== null && !poleBelongsToCabinet(pole, focusedCabinet);
      labels.push({
        key,
        poleCode: pole.pole_code,
        text: extractPoleSuffixLabel(pole.pole_code),
        x: pt.x,
        y: pt.y + poleStyle.r + 10.5,
        opacity: dimmed ? 0.35 : 0.95,
      });
    }
    return labels;
  }, [
    activeCalloutPole,
    cabCoords,
    focusedCabinet,
    poleCoords,
    poleStyle.r,
    poles,
    viewportSize.height,
    viewportSize.width,
    zoom,
  ]);

  function handleDistantCabinetChipClick(ev: ReactMouseEvent<HTMLButtonElement>) {
    ev.stopPropagation();
    if (!activeDistantCabinet) return;
    if (isCenteredNearDistantCabinet && onReturnToRoadPoles) {
      onReturnToRoadPoles();
      return;
    }
    const cab = activeDistantCabinet.cabinet;
    if (onJumpToCabinet) {
      onJumpToCabinet(cab);
    } else {
      onViewChange({ centerLng: cab.lng, centerLat: cab.lat, zoom: 17 }, true);
      onSelectCabinet(cab);
    }
  }

  return (
    <div
      ref={viewportRef}
      data-testid="slippy-map-viewport"
      data-map-layer={layer}
      data-map-zoom={zoom}
      data-show-cables={showCables ? "true" : "false"}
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

      {/* Distant Cross-District Cabinet Overlay Banner (>600m away — zero cross-city radial lines!) */}
      {activeDistantCabinet ? (
        <div className="pointer-events-none absolute top-2 right-2 left-2 z-20 flex justify-start">
          <button
            type="button"
            data-testid="map-distant-cabinet-chip"
            onPointerDown={(ev) => ev.stopPropagation()}
            onClick={handleDistantCabinetChipClick}
            className="pointer-events-auto inline-flex max-w-full items-center gap-1 truncate rounded-md border border-amber-400/50 bg-slate-900/85 px-2.5 py-1 text-left text-[11px] font-medium text-amber-100 shadow-sm backdrop-blur-sm transition-colors hover:bg-slate-900 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-amber-400"
          >
            <span className="truncate">
              {isCenteredNearDistantCabinet && onReturnToRoadPoles
                ? `⚡ 已定位跨片区配电箱 ${activeDistantCabinet.shortCode}（距本路段 ${activeDistantCabinet.distanceLabel}，点此返回本路段灯杆）`
                : `⚡ 关联配电箱 ${activeDistantCabinet.shortCode} 距本路段 ${activeDistantCabinet.distanceLabel}（跨片区台账关联，点此跳转查看配电箱位置）`}
            </span>
          </button>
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

        {/* Along-Street Sequential Cable Polylines (<=160m step) + Single Nearest-Pole Cabinet Lead-In (<=600m) */}
        {showCables ? (
          <g data-testid="map-cable-layer" className="pointer-events-none">
            {cableGroups.map((group) => {
              const isOtherCabinetDimmed =
                focusedCabinet !== null
                && (group.cabinet
                  ? (group.cabinet.cabinet_id || group.cabinet.rtu_code)
                    !== (focusedCabinet.cabinet_id || focusedCabinet.rtu_code)
                  : group.cabinetCode.trim().toLowerCase() !== focusedCabinet.rtu_code.trim().toLowerCase()
                    && group.cabinetCode.trim().toLowerCase() !== focusedCabinet.cabinet_code.trim().toLowerCase());
              const isCabFault =
                group.cabinet?.status === "alarm"
                || group.cabinet?.status === "offline"
                || (group.poleCount > 0 && group.faultPoleCount > group.poleCount * 0.5);
              const strokeColor = isCabFault ? "#ef4444" : feederNormalColor;
              const cabKey = group.cabinet ? (group.cabinet.cabinet_id || group.cabinet.rtu_code) : "";
              const cabPt = cabKey ? cabCoords.get(cabKey) : undefined;
              const leadPolePt = group.leadInPole
                ? poleCoords.get(group.leadInPole.pole_id || group.leadInPole.pole_code)
                : undefined;

              return (
                <g key={`cable-group-${group.groupKey}`}>
                  {cabPt && leadPolePt ? (
                    <line
                      data-testid={`map-leadin-${group.cabinet?.rtu_code || group.cabinet?.cabinet_code || group.cabinetCode}`}
                      x1={cabPt.x}
                      y1={cabPt.y}
                      x2={leadPolePt.x}
                      y2={leadPolePt.y}
                      stroke={strokeColor}
                      strokeWidth={1.8}
                      strokeDasharray="5 4"
                      strokeLinecap="round"
                      strokeOpacity={isOtherCabinetDimmed ? 0.22 : 0.72}
                    />
                  ) : null}
                  {group.segments.map((segment, segIdx) => {
                    const pointsAttr = segment
                      .map((p) => {
                        const pt = poleCoords.get(p.pole_id || p.pole_code);
                        return pt ? `${pt.x.toFixed(1)},${pt.y.toFixed(1)}` : "";
                      })
                      .filter(Boolean)
                      .join(" ");
                    if (!pointsAttr) return null;
                    return (
                      <polyline
                        key={`poly-${group.groupKey}-${segIdx}`}
                        data-testid="map-cable-polyline"
                        data-cabinet-code={group.cabinetCode}
                        points={pointsAttr}
                        fill="none"
                        stroke={strokeColor}
                        strokeWidth={1.8}
                        strokeDasharray="none"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        strokeOpacity={isOtherCabinetDimmed ? 0.22 : 0.65}
                      />
                    );
                  })}
                </g>
              );
            })}
          </g>
        ) : null}

        {/* Up to 500 Crisp Zoom-Adaptive Pole Markers */}
        {poles.map((pole) => {
          const key = pole.pole_id || pole.pole_code;
          const pt = poleCoords.get(key);
          if (!pt) return null;
          const isSelected = selectedKind === "pole" && selectedId === key;
          const radius = isSelected ? poleStyle.r + 1.5 : poleStyle.r;
          const poleOpacity =
            focusedCabinet === null || poleBelongsToCabinet(pole, focusedCabinet) ? 1 : 0.35;

          return (
            <g
              key={`pole-${key}`}
              data-testid={`map-pole-${pole.pole_code}`}
              opacity={poleOpacity}
              onClick={(ev) => handlePoleMarkerClick(ev, pole)}
              onMouseEnter={() => setHoveredPoleKey(key)}
              onMouseLeave={() => setHoveredPoleKey((prev) => (prev === key ? null : prev))}
              className="cursor-pointer"
            >
              {isSelected ? (
                <circle
                  cx={pt.x}
                  cy={pt.y}
                  r={radius + 4}
                  fill="none"
                  stroke={layer === "satellite" ? "#fbbf24" : "#2563eb"}
                  strokeWidth={2}
                  strokeDasharray="3 2"
                />
              ) : null}
              <circle
                cx={pt.x}
                cy={pt.y}
                r={radius}
                fill={poleFillColor(pole.status)}
                stroke={poleHaloColor}
                strokeWidth={poleStyle.strokeWidth}
              />
              <title>{`${pole.pole_code} (${pole.road}) - ${pole.voltage}V / ${pole.power_w}W`}</title>
            </g>
          );
        })}

        {/* Non-Overlapping Street-Level Pole Suffix Labels (Z17-Z18, >=44px spacing) */}
        {poleSuffixLabels.length > 0 ? (
          <g data-testid="map-pole-labels-layer" className="pointer-events-none" aria-hidden="true">
            {poleSuffixLabels.map((lbl) => (
              <text
                key={`lbl-${lbl.key}`}
                data-testid={`map-pole-label-${lbl.poleCode}`}
                x={lbl.x}
                y={lbl.y}
                opacity={lbl.opacity}
                textAnchor="middle"
                fontSize="9.5"
                fontWeight="600"
                fill={layer === "satellite" ? "#f8fafc" : "#0f172a"}
                stroke={layer === "satellite" ? "#0f172a" : "#ffffff"}
                strokeWidth={2.5}
                strokeLinejoin="round"
                style={{ paintOrder: "stroke" }}
              >
                {lbl.text}
              </text>
            ))}
          </g>
        ) : null}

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

        {cabCoords.size === 0 && poleCoords.size === 0 ? (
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
