import L from "leaflet";
import "leaflet/dist/leaflet.css";
import "./leaflet-overrides.css";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Maximize2, Minimize2, Minus, Plus, RefreshCw, RotateCcw, TriangleAlert } from "@/icons";
import { cn } from "@/lib/utils";
import {
  DEFAULT_HEZHOU_CENTER,
  MAX_MAP_ZOOM,
  MAX_NATIVE_TILE_ZOOM,
  MIN_MAP_ZOOM,
  MIN_POLE_LABEL_SPACING_PX,
  buildSequentialCableRoutes,
  cabinetFillColor,
  cabinetStatusTooltip,
  clampMapZoom,
  computeAutoFitView,
  computeCorridorBounds,
  computeScaleBar,
  extractPoleOrder,
  extractPoleSuffixLabel,
  geoDistanceMeters,
  getPoleMarkerStyle,
  hasValidCoord,
  isPoleFaultStatus,
  poleBelongsToCabinet,
  poleFillColor,
  poleStatusLabel,
  isUnmonitoredPole,
  supportsCanvas2D,
  type DistantCabinetAssociation,
  type GisBasemapLayer,
} from "./map-geometry";
import { cabinetGroup, cabinetLabels, currentText, type CabinetHealth, type CanvasCabinetNode, type CanvasPoleNode } from "./types";

export type CityPoint = CabinetHealth & { lng: number; lat: number };

const cityPriority = { alarm: 4, offline: 4, downstream_warn: 3, healthy: 2, disabled: 1 };


export const AUTONAVI_STREET_URL =
  "https://wprd0{s}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&style=7&x={x}&y={y}&z={z}";
export const AUTONAVI_SAT_BASE_URL =
  "https://webst0{s}.is.autonavi.com/appmaptile?style=6&x={x}&y={y}&z={z}";
export const AUTONAVI_SAT_LABEL_URL =
  "https://webst0{s}.is.autonavi.com/appmaptile?style=8&x={x}&y={y}&z={z}";

export interface AutoNaviTileOptions extends L.TileLayerOptions {
  tileRole: "base" | "overlay";
  onTileSuccess?: (src: string) => void;
  onTileFailure?: (src: string) => void;
}

export class AutoNaviTileLayer extends L.TileLayer {
  private readonly role: "base" | "overlay";
  private readonly onTileSuccess?: (src: string) => void;
  private readonly onTileFailure?: (src: string) => void;

  constructor(urlTemplate: string, options: AutoNaviTileOptions) {
    super(urlTemplate, options);
    this.role = options.tileRole;
    this.onTileSuccess = options.onTileSuccess;
    this.onTileFailure = options.onTileFailure;
  }

  override createTile(coords: L.Coords, done: L.DoneCallback): HTMLElement {
    const img = super.createTile(coords, done) as HTMLImageElement;
    img.referrerPolicy = "no-referrer";
    img.setAttribute("referrerpolicy", "no-referrer");
    img.decoding = "async";
    img.setAttribute("decoding", "async");
    img.dataset.tileRole = this.role;
    if (this.role === "base") {
      img.addEventListener("load", () => this.onTileSuccess?.(img.src), { once: true });
      img.addEventListener("error", () => this.onTileFailure?.(img.src), { once: true });
    }
    return img;
  }
}

export interface MapFlyTarget {
  lng: number;
  lat: number;
  zoom?: number;
  seq: number;
}

const BASEMAP_OPTIONS: ReadonlyArray<{ id: GisBasemapLayer; label: string }> = [
  { id: "street", label: "街道图" },
  { id: "satellite", label: "卫星图" },
  { id: "patrol", label: "暗夜巡检" },
];

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function buildPoleTooltipHtml(pole: CanvasPoleNode): string {
  const statusText = poleStatusLabel(pole);
  const armsHtml =
    pole.arms.length > 0
      ? pole.arms
          .map(
            (a) => a.has_power_reading === false
              ? `<div style="opacity:0.88">${escapeHtml(a.effect)}: 暂无功率记录</div>`
              : `<div style="opacity:0.88">${escapeHtml(a.effect)}: ${a.active_w.toFixed(1)}W / 额${a.rated_w}W (${a.switch_on ? `${a.dimming}%` : "关"})</div>`,
          )
          .join("")
      : "";
  return [
    `<div style="font-weight:700">${escapeHtml(pole.pole_code)} <span style="opacity:0.8">[${escapeHtml(statusText)}]</span></div>`,
    `<div style="font-family:monospace;opacity:0.9">${escapeHtml(pole.road || "未标路段")} | 箱${escapeHtml((pole.cabinet_code || "未绑").slice(-4))}</div>`,
    pole.has_coplog === false ? "<div>暂无巡测，亮灭待核实</div>"
      : pole.sub_status === "invalid_reading" ? "<div>暂无有效电参</div>"
      : `<div style="font-family:monospace">${pole.voltage.toFixed(1)}V | ${pole.current_a.toFixed(2)}A | ${pole.power_w.toFixed(1)}W</div>`,
    pole.last_report_at
      ? `<div>${pole.historical_reading ? "历史读数" : "末次回传"} ${escapeHtml(pole.last_report_at)}</div>` : "",
    armsHtml,
  ].join("");
}

function buildCabinetTooltipHtml(cab: CanvasCabinetNode): string {
  const statusText = cabinetStatusTooltip(cab);
  const totalPoles = cab.total_poles ?? cab.downstream_poles;
  const totalFaults = cab.total_fault_poles ?? cab.downstream_faults ?? 0;
  const breakdownLine =
    cab.street_breakdown && cab.street_breakdown.length > 1
      ? `<div style="opacity:0.9">跨街供电: ${cab.street_breakdown
          .map((b) => `${escapeHtml(b.road)}${b.poles}杆${b.fault_poles > 0 ? `(异${b.fault_poles})` : ""}`)
          .join(" / ")}</div>`
      : totalPoles !== undefined
        ? `<div style="opacity:0.9">下辖单灯杆: 共${totalPoles}杆 (异常${totalFaults}杆)</div>`
        : "";
  return [
    `<div style="font-weight:700">⚡ ${escapeHtml(cab.cabinet_code || cab.rtu_code)} ${escapeHtml(cab.name)}</div>`,
    `<div style="opacity:0.9">RTU ${escapeHtml(cab.rtu_code)} | ${escapeHtml(statusText)}</div>`,
    cab.status === "disabled" ? "" : `<div>${cab.status === "offline" ? "历史 " : ""}${currentText(cab.total_current_a, cab.wiring?.outgoing_a)}</div>`,
    cab.status === "disabled" ? "" : `<div>${cab.status === "offline" ? "历史三相" : "A/B/C 相"} ${[cab.u_a, cab.u_b, cab.u_c].map((v) => v?.toFixed(1) ?? "暂无").join(" / ")} V</div>`,
    breakdownLine,
  ].join("");
}

export function LeafletMapCanvas({
  layer,
  expanded,
  loading,
  isActive = true,
  showCables,
  includeAllCabinetsInFit = false,
  wiringFocused = false,
  faultOnly = false,
  onFaultOnlyChange,
  roadScope = false,
  fitTriggerKey,
  flyTarget,
  cabinets,
  poles,
  selectedKind,
  selectedId,
  onSelectLayer,
  onToggleCables,
  onToggleExpand,
  onSelectPole,
  onSelectCabinet,
  onPatrolCabinet,
  cityPoints,
  onCitySelect,
}: {
  layer: GisBasemapLayer;
  expanded: boolean;
  loading: boolean;
  isActive?: boolean;
  showCables: boolean;
  includeAllCabinetsInFit?: boolean;
  wiringFocused?: boolean;
  faultOnly?: boolean;
  onFaultOnlyChange?: (next: boolean) => void;
  roadScope?: boolean;
  fitTriggerKey: string;
  flyTarget: MapFlyTarget | null;
  cabinets: readonly CanvasCabinetNode[];
  poles: readonly CanvasPoleNode[];
  selectedKind: "cabinet" | "pole" | null;
  selectedId: string;
  onSelectLayer: (next: GisBasemapLayer) => void;
  onToggleCables?: () => void;
  onToggleExpand: () => void;
  onSelectPole?: (pole: CanvasPoleNode) => void;
  onSelectCabinet?: (cabinet: CanvasCabinetNode) => void;
  onPatrolCabinet?: (cabinet: CanvasCabinetNode) => void;
  cityPoints?: CityPoint[];
  onCitySelect?: (cabinet: CityPoint) => void;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<L.Map | null>(null);
  const hasCanvas2DRef = useRef<boolean>(false);
  const expandedRef = useRef<boolean>(expanded);
  expandedRef.current = expanded;

  const panesReadyRef = useRef<{
    cableGroup: L.LayerGroup;
    healthyPoleGroup: L.LayerGroup;
    faultPoleGroup: L.LayerGroup;
    poleLabelGroup: L.LayerGroup;
    cabinetGroup: L.LayerGroup;
    cableRenderer: L.Renderer;
    healthyPoleRenderer: L.Renderer;
    faultPoleRenderer: L.Renderer;
  } | null>(null);

  const tileLayersRef = useRef<{ base: AutoNaviTileLayer | null; overlay: AutoNaviTileLayer | null }>({
    base: null,
    overlay: null,
  });

  const [zoom, setZoom] = useState<number>(14);
  const [center, setCenter] = useState<{ lng: number; lat: number }>(DEFAULT_HEZHOU_CENTER);
  const [cursorCoord, setCursorCoord] = useState<{ lng: number; lat: number } | null>(null);
  const [offlineFallback, setOfflineFallback] = useState<boolean>(false);
  const [tileRetryNonce, setTileRetryNonce] = useState<number>(0);
  const [legendOpen, setLegendOpen] = useState<boolean>(false);
  const lastAppliedFitKeyRef = useRef<string>("");
  const lastAppliedFlySeqRef = useRef<number>(0);

  const callbacksRef = useRef({ onSelectPole, onSelectCabinet, onCitySelect });
  callbacksRef.current = { onSelectPole, onSelectCabinet, onCitySelect };

  const mappedPoles = useMemo(
    () => poles.filter((p) => hasValidCoord(p.lng, p.lat)),
    [poles],
  );
  const unmappedPolesCount = poles.length - mappedPoles.length;
  const mappedCabinets = useMemo(
    () => cabinets.filter((c) => hasValidCoord(c.lng, c.lat)),
    [cabinets],
  );
  const mappedFaultPoles = useMemo(
    () => mappedPoles.filter((p) => isPoleFaultStatus(p.status)),
    [mappedPoles],
  );
  const missingFaults = poles.filter((p) => isPoleFaultStatus(p.status)).length - mappedFaultPoles.length;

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

  const { groups: cableGroups, distantCabinets } = useMemo(
    () => buildSequentialCableRoutes(cabinets, poles),
    [cabinets, poles],
  );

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
    return geoDistanceMeters(center.lng, center.lat, lng, lat) <= 250;
  }, [activeDistantCabinet, center.lat, center.lng]);

  const latestLabelInputsRef = useRef({
    mappedPoles,
    mappedCabinets,
    focusedCabinet,
    selectedKind,
    selectedId,
  });
  latestLabelInputsRef.current = {
    mappedPoles,
    mappedCabinets,
    focusedCabinet,
    selectedKind,
    selectedId,
  };

  // Non-overlapping pole suffix labels at zoom >= 17, updated ONLY on moveend / zoomend / data change (zero drag jank!)
  const refreshPoleLabels = useCallback(() => {
    const map = mapRef.current;
    const groups = panesReadyRef.current;
    if (!map || !groups) return;
    groups.poleLabelGroup.clearLayers();

    const curZoom = map.getZoom();
    if (curZoom < 17) return;

    const size = map.getSize();
    const {
      mappedPoles: curPoles,
      mappedCabinets: curCabinets,
      focusedCabinet: curFocusedCab,
    } = latestLabelInputsRef.current;

    const placed: Array<{ x: number; y: number }> = [];
    for (const cab of curCabinets) {
      const pt = map.latLngToContainerPoint([cab.lat, cab.lng]);
      if (pt.x >= -40 && pt.x <= size.x + 40 && pt.y >= -30 && pt.y <= size.y + 30) {
        placed.push({ x: pt.x, y: pt.y });
      }
    }

    // Prioritize fault poles first so abnormal pole suffixes are never hidden by neighboring healthy poles
    const sortedCandidates = [...curPoles].sort((a, b) => {
      const aFault = isPoleFaultStatus(a.status) ? 0 : 1;
      const bFault = isPoleFaultStatus(b.status) ? 0 : 1;
      if (aFault !== bFault) return aFault - bFault;
      const orderDiff = extractPoleOrder(a.pole_code) - extractPoleOrder(b.pole_code);
      return orderDiff !== 0 ? orderDiff : a.pole_code.localeCompare(b.pole_code, "zh-CN");
    });

    for (const pole of sortedCandidates) {
      const pt = map.latLngToContainerPoint([pole.lat, pole.lng]);
      if (pt.x < 14 || pt.x > size.x - 14 || pt.y < 14 || pt.y > size.y - 22) {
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

      placed.push({ x: pt.x, y: pt.y });
      const dimmed = curFocusedCab !== null && !poleBelongsToCabinet(pole, curFocusedCab);
      const suffix = extractPoleSuffixLabel(pole.pole_code);
      const icon = L.divIcon({
        className: "smartlight-pole-label-icon",
        html: `<span data-testid="map-pole-label-${escapeHtml(pole.pole_code)}" data-label-x="${pt.x.toFixed(1)}" data-label-y="${pt.y.toFixed(1)}" class="smartlight-pole-label" style="opacity:${dimmed ? "0.38" : "0.96"}">${escapeHtml(suffix)}</span>`,
        iconSize: [0, 0],
        iconAnchor: [0, -8],
      });
      L.marker([pole.lat, pole.lng], {
        pane: "poleLabelPane",
        interactive: false,
        keyboard: false,
        icon,
      }).addTo(groups.poleLabelGroup);
    }
  }, []);

  const fitCorridorOnMap = useCallback(
    (animate: boolean) => {
      const map = mapRef.current;
      if (!map) return;
      if (cityPoints?.length) {
        map.fitBounds(cityPoints.map((c) => [c.lat, c.lng]), {
          animate: false, paddingTopLeft: [26, 72], paddingBottomRight: [40, 48], maxZoom: 17,
        });
        return;
      }
      const size = map.getSize();
      const bbox = computeCorridorBounds(cabinets, poles, {
        includeAllCabinets: includeAllCabinetsInFit,
      });
      if (!bbox) {
        map.setView([DEFAULT_HEZHOU_CENTER.lat, DEFAULT_HEZHOU_CENTER.lng], 14, { animate: false });
        return;
      }
      const fit = computeAutoFitView(cabinets, poles, size.x, size.y, {
        includeAllCabinets: includeAllCabinetsInFit,
      });
      if (animate && hasCanvas2DRef.current) {
        map.flyTo([fit.centerLat, fit.centerLng], fit.zoom, { duration: 0.35 });
      } else {
        map.setView([fit.centerLat, fit.centerLng], fit.zoom, { animate: false });
      }
    },
    [cabinets, cityPoints, includeAllCabinetsInFit, poles],
  );

  // Mount L.Map once
  useEffect(() => {
    const container = containerRef.current;
    if (!container || mapRef.current) return;

    const hasCanvas2D = supportsCanvas2D();
    hasCanvas2DRef.current = hasCanvas2D;

    const map = L.map(container, {
      attributionControl: false,
      zoomControl: false,
      zoomSnap: 0.25,
      zoomDelta: 0.5,
      wheelPxPerZoomLevel: 80,
      inertia: true,
      inertiaDeceleration: 3000,
      minZoom: MIN_MAP_ZOOM,
      maxZoom: MAX_MAP_ZOOM,
      preferCanvas: hasCanvas2D,
      zoomAnimation: hasCanvas2D,
      fadeAnimation: hasCanvas2D,
      markerZoomAnimation: hasCanvas2D,
      center: [DEFAULT_HEZHOU_CENTER.lat, DEFAULT_HEZHOU_CENTER.lng],
      zoom: 14,
    });

    // Honor fractional zoomSnap (0.25) even in headless DOMs (Vitest happy-dom) where L.Browser.any3d is false
    const mapWithInternal = map as L.Map & { _limitZoom?: (z: number) => number };
    mapWithInternal._limitZoom = (rawZoom: number) => {
      const min = map.getMinZoom();
      const max = map.getMaxZoom();
      const snap = map.options.zoomSnap ?? 0.25;
      const snapped = snap > 0 ? Math.round(rawZoom / snap) * snap : rawZoom;
      return Math.max(min, Math.min(max, snapped));
    };

    // Zero-size container fallback (680x480 / 920x620) for Vitest happy-dom where clientWidth === 0
    const origGetSize = map.getSize.bind(map);
    map.getSize = () => {
      const w = container.clientWidth;
      const h = container.clientHeight;
      if (w > 40 && h > 40) {
        return origGetSize();
      }
      return L.point(expandedRef.current ? 920 : 680, expandedRef.current ? 620 : 480);
    };

    const createPaneWithZ = (name: string, zIndex: number, pointerNone = false) => {
      const pane = map.createPane(name);
      pane.dataset.pane = name;
      pane.style.zIndex = String(zIndex);
      if (pointerNone) {
        pane.style.pointerEvents = "none";
      }
      return pane;
    };

    createPaneWithZ("cablePane", 410, true);
    createPaneWithZ("healthyPolePane", 430);
    createPaneWithZ("faultPolePane", 460);
    createPaneWithZ("poleLabelPane", 470, true);
    createPaneWithZ("cabinetPane", 620);

    const cableRenderer = hasCanvas2D
      ? L.canvas({ pane: "cablePane", padding: 0.5 })
      : L.svg({ pane: "cablePane", padding: 0.5 });
    const healthyPoleRenderer = hasCanvas2D
      ? L.canvas({ pane: "healthyPolePane", padding: 0.5, tolerance: 10 })
      : L.svg({ pane: "healthyPolePane", padding: 0.5 });
    const faultPoleRenderer = hasCanvas2D
      ? L.canvas({ pane: "faultPolePane", padding: 0.5, tolerance: 12 })
      : L.svg({ pane: "faultPolePane", padding: 0.5 });

    cableRenderer.addTo(map);
    healthyPoleRenderer.addTo(map);
    faultPoleRenderer.addTo(map);

    const cableGroup = L.layerGroup().addTo(map);
    const healthyPoleGroup = L.layerGroup().addTo(map);
    const faultPoleGroup = L.layerGroup().addTo(map);
    const poleLabelGroup = L.layerGroup().addTo(map);
    const cabinetGroup = L.layerGroup().addTo(map);

    panesReadyRef.current = {
      cableGroup,
      healthyPoleGroup,
      faultPoleGroup,
      poleLabelGroup,
      cabinetGroup,
      cableRenderer,
      healthyPoleRenderer,
      faultPoleRenderer,
    };
    mapRef.current = map;

    const syncViewportReadout = () => {
      const c = map.getCenter();
      setZoom(clampMapZoom(map.getZoom()));
      setCenter({ lng: c.lng, lat: c.lat });
      refreshPoleLabels();
    };

    map.on("moveend zoomend", syncViewportReadout);
    map.on("mousemove", (ev: L.LeafletMouseEvent) => {
      setCursorCoord({ lng: ev.latlng.lng, lat: ev.latlng.lat });
    });
    map.getContainer().addEventListener("mouseleave", () => {
      setCursorCoord(null);
    });

    syncViewportReadout();

    const observer =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => {
            if (container.clientWidth > 40 && container.clientHeight > 40) {
              map.invalidateSize({ pan: false });
              refreshPoleLabels();
            }
          })
        : null;
    observer?.observe(container);

    return () => {
      observer?.disconnect();
      map.off("moveend zoomend", syncViewportReadout);
      tileLayersRef.current = { base: null, overlay: null };
      panesReadyRef.current = null;
      mapRef.current = null;
      map.remove();
    };
  }, [refreshPoleLabels]);

  // Re-measure Leaflet size when Tab 2 becomes visible again or expands/restores
  useEffect(() => {
    const map = mapRef.current;
    const container = containerRef.current;
    if (!map || !isActive) return;
    if (container && container.clientWidth > 40 && container.clientHeight > 40) {
      map.invalidateSize({ pan: false });
    }
    refreshPoleLabels();
  }, [expanded, isActive, refreshPoleLabels]);

  // Manage AutoNavi Street / Satellite+RoadLabel / Dark Patrol Tile Layers & Offline Fallback
  useEffect(() => {
    const map = mapRef.current;
    const container = containerRef.current;
    if (!map || !container) return;

    if (tileLayersRef.current.base) {
      map.removeLayer(tileLayersRef.current.base);
      tileLayersRef.current.base = null;
    }
    if (tileLayersRef.current.overlay) {
      map.removeLayer(tileLayersRef.current.overlay);
      tileLayersRef.current.overlay = null;
    }

    if (offlineFallback) {
      return;
    }

    const loadedUrls = new Set<string>();
    const failedUrls = new Set<string>();

    const checkBatchOffline = () => {
      const baseImgs = Array.from(
        container.querySelectorAll<HTMLImageElement>('img[data-tile-role="base"]'),
      );
      if (
        baseImgs.length > 0
        && baseImgs.every((img) => Boolean(img.src) && failedUrls.has(img.src) && !loadedUrls.has(img.src))
      ) {
        setOfflineFallback(true);
      }
    };

    const baseUrl = layer === "satellite" ? AUTONAVI_SAT_BASE_URL : AUTONAVI_STREET_URL;
    const baseLayer = new AutoNaviTileLayer(baseUrl, {
      subdomains: ["1", "2", "3", "4"],
      minZoom: MIN_MAP_ZOOM,
      maxNativeZoom: MAX_NATIVE_TILE_ZOOM,
      maxZoom: MAX_MAP_ZOOM,
      keepBuffer: 3,
      updateWhenZooming: false,
      zIndex: 1,
      tileRole: "base",
      onTileSuccess: (src) => {
        loadedUrls.add(src);
        failedUrls.delete(src);
      },
      onTileFailure: (src) => {
        failedUrls.add(src);
        checkBatchOffline();
      },
    });
    baseLayer.addTo(map);
    tileLayersRef.current.base = baseLayer;

    if (layer === "satellite") {
      const labelOverlay = new AutoNaviTileLayer(AUTONAVI_SAT_LABEL_URL, {
        subdomains: ["1", "2", "3", "4"],
        minZoom: MIN_MAP_ZOOM,
        maxNativeZoom: MAX_NATIVE_TILE_ZOOM,
        maxZoom: MAX_MAP_ZOOM,
        keepBuffer: 3,
        updateWhenZooming: false,
        zIndex: 2,
        tileRole: "overlay",
      });
      labelOverlay.addTo(map);
      tileLayersRef.current.overlay = labelOverlay;
    }
  }, [layer, offlineFallback, tileRetryNonce]);

  // Fit corridor bounds ONLY when fitTriggerKey changes (never on local pole/cabinet click!)
  useEffect(() => {
    if (!mapRef.current) return;
    if (!fitTriggerKey || lastAppliedFitKeyRef.current === fitTriggerKey) return;
    const isInitial = lastAppliedFitKeyRef.current === "";
    lastAppliedFitKeyRef.current = fitTriggerKey;
    fitCorridorOnMap(!isInitial);
  }, [fitCorridorOnMap, fitTriggerKey]);

  // Imperative flyTo when user clicks an asset row in SpatialAssetDrawer, searches, or locates faults
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !flyTarget) return;
    if (flyTarget.seq === lastAppliedFlySeqRef.current) return;
    lastAppliedFlySeqRef.current = flyTarget.seq;
    if (!hasValidCoord(flyTarget.lng, flyTarget.lat)) return;
    const targetZoom = clampMapZoom(flyTarget.zoom ?? Math.max(map.getZoom(), 18));
    if (hasCanvas2DRef.current) {
      map.flyTo([flyTarget.lat, flyTarget.lng], targetZoom, { duration: 0.35 });
    } else {
      map.setView([flyTarget.lat, flyTarget.lng], targetZoom, { animate: false });
    }
  }, [flyTarget]);

  // Render Sequential Cable Polylines + Single <=600m Dashed Cabinet Lead-In in cablePane (410)
  useEffect(() => {
    const groups = panesReadyRef.current;
    if (!groups) return;
    groups.cableGroup.clearLayers();
    if (!showCables) return;

    const isDarkSurface = layer === "satellite" || layer === "patrol" || offlineFallback;
    const feederNormalColor = isDarkSurface ? "#38bdf8" : "#0284c7";

    for (const group of cableGroups) {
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

      if (group.cabinet && group.leadInPole && hasValidCoord(group.cabinet.lng, group.cabinet.lat)) {
        const leadInCode = group.cabinet.rtu_code || group.cabinet.cabinet_code || group.cabinetCode;
        const leadLine = L.polyline(
          [
            [group.cabinet.lat, group.cabinet.lng],
            [group.leadInPole.lat, group.leadInPole.lng],
          ],
          {
            pane: "cablePane",
            renderer: groups.cableRenderer,
            interactive: false,
            color: strokeColor,
            weight: 1.8,
            opacity: isOtherCabinetDimmed ? 0.22 : 0.74,
            dashArray: "5 4",
            lineCap: "round",
          },
        ).addTo(groups.cableGroup);
        const el = leadLine.getElement();
        if (el) {
          el.setAttribute("data-testid", `map-leadin-${leadInCode}`);
          el.setAttribute("stroke-dasharray", "5 4");
          el.setAttribute("stroke-width", "1.8");
        }
      }

      for (const segment of group.segments) {
        if (segment.length < 2) continue;
        const latlngs: L.LatLngTuple[] = segment.map((p) => [p.lat, p.lng]);
        const poly = L.polyline(latlngs, {
          pane: "cablePane",
          renderer: groups.cableRenderer,
          interactive: false,
          color: strokeColor,
          weight: 1.8,
          opacity: isOtherCabinetDimmed ? 0.22 : 0.65,
          lineCap: "round",
          lineJoin: "round",
        }).addTo(groups.cableGroup);
        const el = poly.getElement();
        if (el) {
          el.setAttribute("data-testid", "map-cable-polyline");
          el.setAttribute("data-cabinet-code", group.cabinetCode);
          el.setAttribute("stroke-width", "1.8");
          el.setAttribute("stroke-opacity", isOtherCabinetDimmed ? "0.22" : "0.65");
        }
      }
    }
  }, [cableGroups, focusedCabinet, layer, offlineFallback, showCables]);

  // Render 5-State Poles split across healthyPolePane (430) & faultPolePane (460)
  useEffect(() => {
    const groups = panesReadyRef.current;
    if (!groups) return;
    groups.healthyPoleGroup.clearLayers();
    groups.faultPoleGroup.clearLayers();

    const style = getPoleMarkerStyle(zoom);
    const isDarkSurface = layer === "satellite" || layer === "patrol" || offlineFallback;
    const haloColor = isDarkSurface ? "#0f172a" : "#ffffff";

    for (const pole of mappedPoles) {
      const key = pole.pole_id || pole.pole_code;
      const isSelected = selectedKind === "pole" && selectedId === key;
      const isFault = isPoleFaultStatus(pole.status);
      const paneName = isFault ? "faultPolePane" : "healthyPolePane";
      const renderer = isFault ? groups.faultPoleRenderer : groups.healthyPoleRenderer;
      const targetGroup = isFault ? groups.faultPoleGroup : groups.healthyPoleGroup;

      const dimmed = focusedCabinet !== null && !poleBelongsToCabinet(pole, focusedCabinet);
      const opacity = dimmed ? 0.35 : 1;
      const displayStatus = isUnmonitoredPole(pole) ? "unmonitored" : pole.status;
      const fillColor = poleFillColor(displayStatus, pole.sub_status);
      const radius = isSelected ? style.r + 2 : isFault ? style.r + 0.6 : style.r;

      if (isSelected || wiringFocused) {
        L.circleMarker([pole.lat, pole.lng], {
          pane: paneName,
          renderer,
          interactive: false,
          radius: radius + (isSelected ? 4.5 : 2.5),
          color: isDarkSurface ? "#fbbf24" : "#2563eb",
          weight: isSelected ? 2.2 : 1.5,
          opacity: isSelected ? 0.95 : 0.72,
          fill: false,
        }).addTo(targetGroup);
      }

      const marker = L.circleMarker([pole.lat, pole.lng], {
        pane: paneName,
        renderer,
        interactive: true,
        bubblingMouseEvents: false,
        radius,
        fillColor,
        fillOpacity: opacity,
        color: haloColor,
        weight: style.strokeWidth,
        opacity,
      }).addTo(targetGroup);

      marker.bindTooltip(buildPoleTooltipHtml(pole), {
        direction: "top",
        offset: [0, -8],
        opacity: 0.96,
        className: "smartlight-gis-tooltip",
      });
      marker.on("click", () => {
        callbacksRef.current.onSelectPole?.(pole);
      });

      const el = marker.getElement();
      if (el) {
        el.setAttribute("data-testid", `map-pole-${pole.pole_code}`);
        el.setAttribute("data-pole-status", displayStatus);
        if (wiringFocused) el.setAttribute("data-wiring-focus", "true");
        el.setAttribute("data-pole-pane", paneName);
        el.setAttribute("data-pole-fill", fillColor);
        el.setAttribute("data-pole-r", String(radius));
        el.setAttribute("opacity", String(opacity));
      }
    }

    refreshPoleLabels();
  }, [
    focusedCabinet,
    layer,
    mappedPoles,
    offlineFallback,
    refreshPoleLabels,
    selectedId,
    selectedKind,
    wiringFocused,
    zoom,
  ]);

  // Render Compact Crisp Pill Badges in cabinetPane (620)
  useEffect(() => {
    const groups = panesReadyRef.current;
    if (!groups) return;
    groups.cabinetGroup.clearLayers();

    for (const c of cityPoints ?? []) {
      const code = c.rtu_code || c.cabinet_code;
      const selected = selectedId === code;
      const fill = cabinetFillColor(c.status === "healthy" ? "online" : c.status);
      const label = escapeHtml([c.cabinet_code, c.name, cabinetLabels[cabinetGroup(c)]].join(" "));
      const size = selected ? 22 : cityPriority[c.status] === 4 ? 17 : 13;
      const marker = L.marker([c.lat, c.lng], {
        pane: "cabinetPane", keyboard: false,
        zIndexOffset: (selected ? 5 : cityPriority[c.status]) * 10000,
        icon: L.divIcon({
          className: "smartlight-city-icon", iconSize: [size, size],
          html: `<button type="button" class="sl-city-dot" data-testid="city-box-${escapeHtml(code)}" aria-label="${label}" aria-pressed="${selected}" style="background:${fill}"></button>`,
        }),
      }).addTo(groups.cabinetGroup);
      marker.bindTooltip(label, { direction: "top", offset: [0, -8] });
      marker.on("click", () => {
        callbacksRef.current.onCitySelect?.(c);
        mapRef.current?.panTo([c.lat, c.lng], { animate: hasCanvas2DRef.current, duration: 0.25 });
      });
    }
    for (const cab of mappedCabinets) {
      const key = cab.cabinet_id || cab.rtu_code;
      const isSelected = selectedKind === "cabinet" && selectedId === key;
      const shortCode = (cab.cabinet_code || cab.rtu_code).slice(-4) || cab.cabinet_code || cab.rtu_code;
      const fill = cabinetFillColor(cab.status);
      const totalFaults = cab.total_fault_poles ?? cab.downstream_faults ?? 0;
      const roadFaults = roadScope && cab.is_cross_street ? cab.road_fault_poles : undefined;
      const faultSuffix =
        cab.status === "disabled" ? " | 停用" : cab.status === "offline"
          ? " | 离线"
          : cab.alarm_count > 0
            ? ` | 警${cab.alarm_count}`
            : totalFaults > 0
              ? ` | 异${totalFaults}`
              : "";
      const suffix = roadFaults !== undefined && roadFaults !== totalFaults
        ? (cab.alarm_count || cab.status === "offline" || cab.status === "disabled" ? faultSuffix : "") + " | 本路异" + roadFaults + " / 全箱异" + totalFaults
        : faultSuffix;
      const testCode = cab.rtu_code || cab.cabinet_code;

      const icon = L.divIcon({
        className: "smartlight-cabinet-icon",
        iconSize: [0, 0],
        iconAnchor: [0, 0],
        html: `<button type="button" data-testid="map-cabinet-${escapeHtml(testCode)}" data-cabinet-status="${escapeHtml(cab.status)}" data-cabinet-fill="${fill}" data-selected="${isSelected ? "true" : "false"}" class="smartlight-cabinet-pill" style="background:${fill}"><span>⚡${escapeHtml(shortCode)}${escapeHtml(suffix)}</span></button>`,
      });

      const marker = L.marker([cab.lat, cab.lng], {
        pane: "cabinetPane",
        icon,
        keyboard: true,
        riseOnHover: true,
      }).addTo(groups.cabinetGroup);

      marker.bindTooltip(buildCabinetTooltipHtml(cab), {
        direction: "top",
        offset: [0, -14],
        opacity: 0.96,
        className: "smartlight-gis-tooltip",
      });
      marker.on("click", () => {
        callbacksRef.current.onSelectCabinet?.(cab);
      });
    }

    refreshPoleLabels();
  }, [cityPoints, mappedCabinets, refreshPoleLabels, roadScope, selectedId, selectedKind]);

  const handleZoomDelta = (delta: number) => {
    const map = mapRef.current;
    if (!map) return;
    if (delta > 0) {
      map.zoomIn(delta, { animate: hasCanvas2DRef.current });
    } else if (delta < 0) {
      map.zoomOut(-delta, { animate: hasCanvas2DRef.current });
    }
  };

  // The parent updates the diagnostic scope without replacing the road during patrol.
  const patrol = [
    ...mappedCabinets.filter((c) => c.status === "alarm" || c.status === "offline")
      .map((c) => ({ kind: "cabinet", id: c.cabinet_id || c.rtu_code, point: c, rank: 0,
        weight: c.alarm_count, select: () => (onPatrolCabinet ?? onSelectCabinet)?.(c) })),
    ...mappedFaultPoles.map((p) => ({ kind: "pole", id: p.pole_id || p.pole_code, point: p,
      rank: p.status === "unlit" ? 1 : 2, weight: 0, select: () => onSelectPole?.(p) })),
    ...(cityPoints ?? []).filter((c) => cityPriority[c.status] >= 3)
      .map((c) => ({ kind: "cabinet", id: c.rtu_code || c.cabinet_code, point: c,
        rank: c.status === "downstream_warn" ? 1 : 0, weight: c.alarm_count || c.downstream_faults,
        select: () => onCitySelect?.(c) })),
  ].sort((a, b) => a.rank - b.rank || b.weight - a.weight);
  const patrolBoxes = patrol.filter((target) => target.kind === "cabinet").length;
  const current = patrol.findIndex((target) => target.kind === selectedKind && target.id === selectedId);
  function patrolStep(direction: number) {
    const map = mapRef.current;
    if (!map || !patrol.length) return;
    const from = current < 0 && direction < 0 ? 0 : current;
    const target = patrol[(from + direction + patrol.length) % patrol.length]!;
    target.select();
    const coords: L.LatLngTuple = [target.point.lat, target.point.lng];
    const level = target.kind === "pole" ? 18 : 17;
    if (hasCanvas2DRef.current) map.flyTo(coords, level, { duration: 0.35 });
    else map.setView(coords, level, { animate: false });
  }

  const handleDistantCabinetClick = () => {
    const map = mapRef.current;
    if (!map || !activeDistantCabinet) return;
    if (isCenteredNearDistantCabinet) {
      fitCorridorOnMap(true);
      return;
    }
    const cab = activeDistantCabinet.cabinet;
    callbacksRef.current.onSelectCabinet?.(cab);
    if (hasCanvas2DRef.current) {
      map.flyTo([cab.lat, cab.lng], 17, { duration: 0.4 });
    } else {
      map.setView([cab.lat, cab.lng], 17, { animate: false });
    }
  };

  const handleRetryTiles = () => {
    setOfflineFallback(false);
    setTileRetryNonce((n) => n + 1);
  };

  const scaleBar = useMemo(() => computeScaleBar(center.lat, zoom), [center.lat, zoom]);
  const displayCoord = cursorCoord ?? center;
  return (
    <>
    <div className="mb-2 flex flex-wrap items-center justify-between gap-1.5 text-xs tabular-nums">
      <div className="flex flex-wrap items-center gap-1.5 rounded-lg border bg-card p-1">
        <TriangleAlert className="ml-1 h-3.5 w-3.5 text-destructive" aria-hidden />
        <span>异常巡航</span>
        <button type="button" disabled={!patrol.length} onClick={() => patrolStep(-1)}
          className="rounded bg-muted px-2 py-1.5 hover:bg-accent disabled:opacity-50">上一个</button>
        <span aria-live="polite" data-testid="patrol-position">{current + 1}/{patrol.length}</span>
        <button type="button" data-testid="map-locate-fault" disabled={!patrol.length} onClick={() => patrolStep(1)}
          className="rounded bg-muted px-2 py-1.5 hover:bg-accent disabled:opacity-50">下一个</button>
        <span className="px-1 text-muted-foreground" data-testid="patrol-composition">
          含 {patrolBoxes} 箱{!cityPoints && " + " + (patrol.length - patrolBoxes) + " 杆"}
        </span>
      </div>
      {!cityPoints && <button type="button" aria-pressed={faultOnly} onClick={() => onFaultOnlyChange?.(!faultOnly)}
        className={cn("rounded-full border px-3 py-1.5", faultOnly && "bg-primary text-primary-foreground")}>
        仅看异常杆 / 显示 {mappedPoles.length} 杆
      </button>}
    </div>
    <div
      data-testid="leaflet-map-shell"
      data-basemap={offlineFallback ? "offline" : layer}
      className={cn(
        "smartlight-leaflet-shell relative w-full select-none overflow-hidden rounded-xl border border-border/70",
        expanded ? "sl-map-pane-expanded" : "sl-map-pane-height",
        layer === "satellite" || layer === "patrol" || offlineFallback
          ? "bg-slate-950"
          : "bg-slate-100 dark:bg-slate-900",
      )}
    >
      {/* Tactical Coordinate Grid Background when Offline or in Dark Patrol Mode */}
      {offlineFallback || layer === "patrol" ? (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 z-[1] opacity-30"
          style={{
            backgroundImage:
              "linear-gradient(to right, rgba(148,163,184,0.24) 1px, transparent 1px), linear-gradient(to bottom, rgba(148,163,184,0.24) 1px, transparent 1px)",
            backgroundSize: "48px 48px",
          }}
        />
      ) : null}

      {/* Real Leaflet GIS Viewport */}
      <div
        ref={containerRef}
        data-testid="slippy-map-viewport"
        data-map-layer={offlineFallback ? "offline" : layer}
        data-map-zoom={zoom.toFixed(2)}
        data-show-cables={showCables ? "true" : "false"}
        className="relative z-[2] h-full w-full"
      />

      {/* Top-Left Floating Status & Cross-District / Offline Banners */}
      <div
        onPointerDown={(ev) => ev.stopPropagation()}
        onDoubleClick={(ev) => ev.stopPropagation()}
        className="sl-map-status pointer-events-none absolute top-2.5 left-2.5 z-[1100] flex max-w-[64%] flex-col items-start gap-1.5"
      >
        <div className="pointer-events-auto inline-flex flex-wrap items-center gap-1.5 rounded-lg border border-slate-700/60 bg-slate-900/85 px-2.5 py-1 text-[11px] font-medium text-slate-100 shadow-sm backdrop-blur-sm">
          <span>
            {cityPoints ? "已落图 " + cityPoints.length + " 箱" : mappedCabinets.length + " 箱 / " + mappedPoles.length + " 杆"}
          </span>
          {mappedFaultPoles.length + missingFaults > 0 ? (
            <span className="rounded bg-red-500/25 px-1.5 py-0.2 font-mono font-semibold text-red-200">
              异常 {mappedFaultPoles.length}{missingFaults > 0 && "（另 " + missingFaults + " 异常无坐标）"}
            </span>
          ) : null}
          {unmappedPolesCount > 0 ? (
            <span data-testid="map-unmapped-poles-note" className="text-slate-300">
              （另 {unmappedPolesCount} 杆未录入坐标）
            </span>
          ) : null}
        </div>

        {activeDistantCabinet ? (
          <button
            type="button"
            data-testid="map-distant-cabinet-chip"
            onClick={handleDistantCabinetClick}
            className="pointer-events-auto inline-flex max-w-full items-center gap-1 truncate rounded-lg border border-amber-400/50 bg-slate-900/90 px-2.5 py-1 text-left text-[11px] font-medium text-amber-100 shadow-sm backdrop-blur-sm transition-colors hover:bg-slate-900 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-amber-400"
          >
            <span className="truncate">
              {isCenteredNearDistantCabinet
                ? `⚡ 已定位跨片区配电箱 ${activeDistantCabinet.shortCode}（距本路段 ${activeDistantCabinet.distanceLabel}，点此返回本路段灯杆）`
                : `⚡ 关联配电箱 ${activeDistantCabinet.shortCode} 距本路段 ${activeDistantCabinet.distanceLabel}（跨片区台账关联，点此跳转查看配电箱位置）`}
            </span>
          </button>
        ) : null}

        {offlineFallback ? (
          <div
            data-testid="map-offline-fallback-notice"
            className="pointer-events-auto inline-flex flex-wrap items-center gap-1.5 rounded-lg border border-orange-400/50 bg-slate-900/90 px-2.5 py-1 text-[11px] text-orange-200 shadow-sm backdrop-blur-sm"
          >
            <span>底图暂不可用，仍可查看设备位置</span>
            <button
              type="button"
              data-testid="map-retry-tiles"
              onClick={handleRetryTiles}
              className="inline-flex items-center gap-1 rounded bg-orange-500/25 px-1.5 py-0.5 font-semibold text-orange-100 hover:bg-orange-500/40"
            >
              <RefreshCw className="h-3 w-3" aria-hidden />
              <span>重试加载底图</span>
            </button>
          </div>
        ) : null}
      </div>

      {/* Top-Right Floating Layer, Cable & Fullscreen Controls */}
      <div
        onPointerDown={(ev) => ev.stopPropagation()}
        onDoubleClick={(ev) => ev.stopPropagation()}
        className="sl-map-layers pointer-events-auto absolute top-2.5 right-2.5 z-[1100] flex flex-wrap items-center justify-end gap-1.5"
      >
        <div
          aria-label="地图底图切换"
          className="inline-flex items-center rounded-lg border border-slate-700/60 bg-slate-900/85 p-0.5 backdrop-blur-sm"
        >
          {BASEMAP_OPTIONS.map((opt) => {
            const active = !offlineFallback && layer === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                data-testid={`map-layer-${opt.id}`}
                aria-pressed={active}
                onClick={() => {
                  setOfflineFallback(false);
                  onSelectLayer(opt.id);
                }}
                className={cn(
                  "rounded-md px-2 py-0.5 text-[11px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                  active ? "bg-primary text-primary-foreground" : "text-slate-300 hover:bg-slate-800 hover:text-white",
                )}
              >
                {opt.label}
              </button>
            );
          })}
        </div>

        {!cityPoints && <button
          type="button"
          data-testid="map-cables-toggle"
          aria-pressed={showCables}
          title={showCables ? "按相邻灯杆推算的关联示意，非实际电缆路径。点击仅看点位" : "当前仅看点位，点击显示供电关联示意"}
          onClick={onToggleCables}
          className={cn(
            "inline-flex h-6 items-center gap-1 rounded-lg border px-2 text-[11px] font-medium shadow-sm backdrop-blur-sm transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
            showCables
              ? "border-sky-400/60 bg-slate-900/90 text-sky-200"
              : "border-slate-700/60 bg-slate-900/80 text-slate-300 hover:text-white",
          )}
        >
          <span>{showCables ? "关联示意" : "仅看点位"}</span>
        </button>}

        <button
          type="button"
          data-testid="map-expand-toggle"
          aria-pressed={expanded}
          onClick={onToggleExpand}
          className="inline-flex h-6 items-center gap-1 rounded-lg border border-slate-700/60 bg-slate-900/85 px-2 text-[11px] font-medium text-slate-100 shadow-sm backdrop-blur-sm hover:bg-slate-800 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
        >
          {expanded ? (
            <>
              <Minimize2 className="h-3 w-3" aria-hidden />
              <span>收起</span>
            </>
          ) : (
            <>
              <Maximize2 className="h-3 w-3" aria-hidden />
              <span>宽屏大图</span>
            </>
          )}
        </button>
      </div>

      {/* Bottom-Right Vertical GIS Navigation Stack (+ / - / 复位 / 定位异常) */}
      <div
        onPointerDown={(ev) => ev.stopPropagation()}
        onDoubleClick={(ev) => ev.stopPropagation()}
        className="pointer-events-auto absolute right-2.5 bottom-9 z-[1100] flex flex-col items-end gap-1"
      >
        <div className="flex flex-col overflow-hidden rounded-lg border border-slate-700/60 bg-slate-900/90 shadow-sm backdrop-blur-sm">
          <button
            type="button"
            aria-label="放大地图"
            data-testid="map-zoom-in"
            disabled={zoom >= MAX_MAP_ZOOM}
            onClick={() => handleZoomDelta(0.5)}
            className="inline-flex h-7 w-7 items-center justify-center text-slate-100 hover:bg-slate-800 disabled:opacity-40"
          >
            <Plus className="h-3.5 w-3.5" aria-hidden />
          </button>
          <button
            type="button"
            aria-label="缩小地图"
            data-testid="map-zoom-out"
            disabled={zoom <= MIN_MAP_ZOOM}
            onClick={() => handleZoomDelta(-0.5)}
            className="inline-flex h-7 w-7 items-center justify-center border-t border-slate-700/60 text-slate-100 hover:bg-slate-800 disabled:opacity-40"
          >
            <Minus className="h-3.5 w-3.5" aria-hidden />
          </button>
          <button
            type="button"
            aria-label="重置地图视野"
            data-testid="map-zoom-reset"
            title="恢复完整视野"
            onClick={() => fitCorridorOnMap(true)}
            className="inline-flex h-7 w-7 items-center justify-center border-t border-slate-700/60 text-slate-200 hover:bg-slate-800"
          >
            <RotateCcw className="h-3 w-3" aria-hidden />
          </button>
        </div>
      </div>

      {/* Bottom-Left Metric Scale Bar + Fractional Zoom + Live GCJ-02 Coords + Compact Legend */}
      <div
        onPointerDown={(ev) => ev.stopPropagation()}
        onDoubleClick={(ev) => ev.stopPropagation()}
        className="pointer-events-none absolute right-2.5 bottom-2 left-2.5 z-[1100] flex flex-wrap items-end justify-between gap-1.5"
      >
        <div className="pointer-events-auto flex flex-wrap items-center gap-1.5">
          <span
            data-testid="map-zoom-indicator"
            className="rounded-md bg-slate-900/85 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-white backdrop-blur-sm"
          >
            Z{zoom.toFixed(1)}
          </span>
          <div
            data-testid="map-scale-bar"
            className="flex items-center gap-1.5 rounded-md bg-slate-900/85 px-2 py-0.5 font-mono text-[10px] text-white backdrop-blur-sm"
          >
            <span
              style={{ width: `${scaleBar.widthPx}px` }}
              className="inline-block h-1.5 border-x border-b border-white/90"
            />
            <span>{scaleBar.label}</span>
          </div>
          <button
            type="button"
            data-testid="map-legend-toggle"
            aria-expanded={legendOpen}
            onClick={() => setLegendOpen((v) => !v)}
            className="rounded-md border border-slate-700/60 bg-slate-900/85 px-2 py-0.5 text-[10px] font-medium text-slate-100 backdrop-blur-sm hover:bg-slate-800"
          >
            {legendOpen ? "收起图例" : "图例"}
          </button>
        </div>

        <span
          data-testid="map-coord-readout"
          className="sl-map-coord hidden rounded-md bg-slate-900/80 px-2 py-0.5 font-mono text-[10px] text-slate-200 backdrop-blur-sm sm:inline-block"
        >
          GCJ-02 | {displayCoord.lng.toFixed(5)}°E, {displayCoord.lat.toFixed(5)}°N
        </span>
      </div>

      {/* Compact Always-Accessible Legend Strip */}
      {legendOpen ? (
        <div
          data-testid="map-legend-popover"
          onPointerDown={(ev) => ev.stopPropagation()}
          className="pointer-events-auto absolute bottom-9 left-2.5 z-[1100] flex max-w-[min(20rem,calc(100%-1.25rem))] flex-wrap items-center gap-x-2.5 gap-y-1 rounded-lg border border-slate-700/70 bg-slate-900/95 p-2 text-[10.5px] text-slate-100 shadow-lg backdrop-blur-sm"
        >
          <span className="flex items-center gap-1">
            <span className="inline-block h-2 w-2.5 rounded-sm bg-blue-600" />
            <span>{cabinetLabels.healthy} / {cabinetLabels.unmounted}</span>
          </span>
          <span className="flex items-center gap-1">
            <span className="inline-block h-2 w-2.5 rounded-sm bg-amber-600" />
            <span>{cabinetLabels.downstream_warn}</span>
          </span>
          <span className="flex items-center gap-1">
            <span className="inline-block h-2 w-2.5 rounded-sm bg-red-600" />
            <span>配电箱自身告警/离线</span>
          </span>
          <span className="flex items-center gap-1"><span className="h-2 w-2 rounded-full bg-slate-500" />停用配电箱</span>
          {!cityPoints && <>
          <span className="flex items-center gap-1">
            <span className="inline-block h-2 w-2 rounded-full bg-emerald-500" />
            <span>正常点亮</span>
          </span>
          <span className="flex items-center gap-1">
            <span className="inline-block h-2 w-2 rounded-full bg-amber-500" />
            <span>带告警亮灯</span>
          </span>
          <span className="flex items-center gap-1">
            <span className="inline-block h-2 w-2 rounded-full bg-red-500" />
            <span>未亮或待核</span>
          </span>
          <span className="flex items-center gap-1">
            <span className="inline-block h-2 w-2 rounded-full bg-slate-500" />
            <span>无远传/待回传（不计异常）</span>
          </span>
          <span className="flex items-center gap-1">
            <span className="inline-block h-2 w-2 rounded-full bg-sky-500" />
            <span>白天静默（昨晚亮灯记录）</span>
          </span>
          </>}
        </div>
      ) : null}

      {/* Empty / Loading Overlay */}
      {!cityPoints?.length && mappedCabinets.length === 0 && mappedPoles.length === 0 ? (
        <div className="pointer-events-none absolute inset-0 z-[1050] flex items-center justify-center p-4 text-center">
          <span className="rounded-lg bg-slate-900/80 px-3 py-1.5 text-xs text-slate-200 backdrop-blur-sm">
            {loading ? "正在加载贺州空间拓扑点位..." : "当前筛选范围内暂无已录入坐标的空间点位（可在右侧列表查看无坐标台账）"}
          </span>
        </div>
      ) : null}
    </div>
    </>
  );
}
