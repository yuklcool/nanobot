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
  createLabelGrid,
  type CablePolylineGroup,
  extractPoleOrder,
  extractPoleSuffixLabel,
  geoDistanceMeters,
  getPoleMarkerStyle,
  hasValidCoord,
  isPoleFaultStatus,
  interruptionNightPrefix,
  patrolHHMM,
  poleBelongsToCabinet,
  poleFillColor,
  poleReportLabel,
  poleStatusLabel,
  isUnmonitoredPole,
  supportsCanvas2D,
  type DistantCabinetAssociation,
  type GisBasemapLayer,
} from "./map-geometry";
import {
  cabinetIconSvg, drawPoleFarSymbol, poleFarIconSvg, poleNearIconSvg, resolveCabinetVisualKind, resolvePoleVisualKind,
  type CabinetVisualKind, type PoleVisualKind,
} from "./map-icons";
import { cabinetGroup, cabinetLabels, currentText, type CabinetHealth, type CanvasCabinetNode, type CanvasPoleNode } from "./types";

export type CityPoint = CabinetHealth & { lng: number; lat: number };

const cityPriority = { alarm: 4, offline: 4, downstream_warn: 3, healthy: 2, disabled: 1 };

const cabinetLegend: [CabinetVisualKind, string][] = [
  ["healthy", "正常供电"], ["downstream_warn", "下游灯杆异常"], ["alarm", "箱体告警"],
  ["offline", "箱体通信离线"], ["disabled", "停用"],
];
const poleLegend: [PoleVisualKind, string][] = [
  ["lit", "正常亮灯"], ["lit_alarm", "亮灯有告警"], ["unlit", "未亮或待核"], ["controller_offline", "单灯控制器离线"],
  ["night_interrupted", "亮灯后半夜失联"], ["patrol_pending", "监测数据上报中（开灯首轮）"],
  ["daytime_off", "白天正常关灯 / 白天通电"], ["unmonitored", "未接监测 / 昨夜无数据 / 仅旧记录"],
];
const MAX_NEAR_ICONS = 160;

// Leaflet 1.x does not publish its Canvas drawing hook in @types/leaflet.
type SymbolOptions = L.CircleMarkerOptions & { poleVisualKind?: PoleVisualKind; poleKey?: string };
type CanvasCircle = L.CircleMarker & { _point: L.Point; _empty(): boolean; options: SymbolOptions };
function poleCanvas(icons: Map<string, L.Marker>) {
  const renderer = L.canvas({ pane: "healthyPolePane", padding: 0.5, tolerance: 10 }) as L.Canvas & {
    _drawing: boolean;
    _ctx: CanvasRenderingContext2D;
    _updateCircle(layer: CanvasCircle): void;
  };
  const circle = renderer._updateCircle.bind(renderer);
  renderer._updateCircle = (layer) => {
    const { poleVisualKind, poleKey, color, opacity } = layer.options;
    if (!poleVisualKind) return circle(layer);
    if (!renderer._drawing || layer._empty() || (poleKey && icons.has(poleKey))) return;
    const ctx = renderer._ctx;
    ctx.globalAlpha = opacity ?? 1;
    drawPoleFarSymbol(ctx, layer._point.x, layer._point.y, layer.getRadius(), poleVisualKind, color ?? "#fff");
  };
  return renderer;
}

function updateNearIcon(marker: L.Marker, selected: boolean) {
  const el = marker.getElement();
  if (!el || el.dataset.selected === String(selected)) return;
  el.dataset.selected = String(selected);
  const svg = el.querySelector("svg");
  const size = selected ? "34" : "28";
  svg?.setAttribute("width", size);
  svg?.setAttribute("height", size);
  marker.setZIndexOffset(selected ? 10000 : 0);
}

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
  { id: "patrol", label: "深色底图" },
];

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function buildPoleTooltipHtml(pole: CanvasPoleNode, today?: string): string {
  const statusText = poleStatusLabel(pole);
  const offlinePoll = pole.sub_status === "controller_offline";
  const interruption = pole.patrol_interruption;
  const armsHtml =
    !offlinePoll && pole.sub_status !== "old_record" && pole.arms.length > 0
      ? pole.arms
          .map(
            (a) => a.has_power_reading === false
              ? `<div style="opacity:0.88">${escapeHtml(a.effect)}: 暂无功率记录</div>`
              : `<div style="opacity:0.88">${escapeHtml(a.effect)}: ${a.active_w.toFixed(1)}W / 额定${a.rated_w}W (${a.switch_on ? `${a.dimming}%` : "关"})</div>`,
          )
          .join("")
      : "";
  return [
    `<div style="font-weight:700">${escapeHtml(pole.pole_code)} <span style="opacity:0.8">[${escapeHtml(statusText)}]</span></div>`,
    `<div style="font-family:monospace;opacity:0.9">${escapeHtml(pole.road || "未标路段")} | 箱${escapeHtml((pole.cabinet_code || "未绑").slice(-4))}</div>`,
    offlinePoll || pole.sub_status === "old_record" ? "<div>暂无当晚有效读数，亮灭待确认</div>"
      : pole.has_coplog === false ? "<div>暂无巡测，亮灭待核实</div>"
      : pole.sub_status === "invalid_reading" ? "<div>暂无有效电压电流读数</div>"
      : `<div style="font-family:monospace">${pole.voltage.toFixed(1)}V | ${pole.current_a.toFixed(2)}A | ${pole.power_w.toFixed(1)}W</div>`,
    pole.last_report_at
      ? `<div>${poleReportLabel(pole)} ${escapeHtml(pole.last_report_at)}</div>` : "",
    interruption ? `<div>${interruptionNightPrefix(interruption.last_valid_at, today)} ${patrolHHMM(interruption.last_valid_at)} 正常亮灯，${patrolHHMM(interruption.last_missed_at) || "随后"} 查询无响应</div>` : "",
    armsHtml,
  ].join("");
}

function buildCabinetTooltipHtml(cab: CanvasCabinetNode): string {
  const statusText = cabinetStatusTooltip(cab);
  const totalPoles = cab.total_poles ?? cab.downstream_poles;
  const totalFaults = cab.total_fault_poles ?? cab.downstream_faults ?? 0;
  const breakdownLine =
    cab.street_breakdown && cab.street_breakdown.length > 1
      ? `<div style="opacity:0.9">涉及路段： ${cab.street_breakdown
          .map((b) => `${escapeHtml(b.road)}${b.poles}杆${b.fault_poles > 0 ? `(异常${b.fault_poles})` : ""}`)
          .join(" / ")}</div>`
      : totalPoles !== undefined
        ? `<div style="opacity:0.9">该箱共管灯杆：${totalPoles}杆 (异常${totalFaults}杆)</div>`
        : "";
  return [
    `<div style="font-weight:700">⚡ ${escapeHtml(cab.cabinet_code || cab.rtu_code)} ${escapeHtml(cab.name)}</div>`,
    `<div style="opacity:0.9">终端号 ${escapeHtml(cab.rtu_code)} | ${escapeHtml(statusText)}</div>`,
    cab.status === "disabled" ? "" : `<div>${cab.status === "offline" ? "历史 " : ""}${currentText(cab.total_current_a, cab.outgoing_a ?? cab.wiring?.outgoing_a)}</div>`,
    cab.status === "disabled" ? "" : `<div>${cab.status === "offline" ? "历史三相" : "A/B/C 相"} ${[cab.u_a, cab.u_b, cab.u_c].map((v) => v?.toFixed(1) ?? "暂无").join(" / ")} V</div>`,
    breakdownLine,
  ].join("");
}

interface PolePin {
  pole: CanvasPoleNode;
  marker: L.CircleMarker;
  ring?: L.CircleMarker;
}

interface CabinetPin {
  marker: L.Marker;
  html: string;
  size: number;
  zIndex: number;
  tooltip: () => string;
  select: () => void;
}

interface CableLine {
  group: CablePolylineGroup;
  line: L.Polyline;
  opacity: number;
}

function setCabinetSelected(pin: CabinetPin, selected: boolean) {
  const el = pin.marker.getElement();
  const button = el?.querySelector("button");
  if (!el || !button) return;
  button.dataset.selected = String(selected);
  button.setAttribute("aria-pressed", String(selected));
  if (pin.size) {
    const size = selected ? 22 : pin.size;
    el.style.width = el.style.height = size + "px";
    el.style.marginLeft = el.style.marginTop = -size / 2 + "px";
  }
  pin.marker.setZIndexOffset(selected ? 50000 : pin.zIndex);
}

function setPoleSize(pin: PolePin, base: number, selected: boolean, near: boolean) {
  const radius = base + (selected ? 2 : isPoleFaultStatus(pin.pole.status) ? 0.6 : 0);
  if (pin.marker.getRadius() !== radius) pin.marker.setRadius(radius);
  pin.marker.getElement()?.setAttribute("data-pole-r", String(radius));
  if (pin.ring) {
    const ringRadius = near ? 16 : radius + 2.5;
    if (pin.ring.getRadius() !== ringRadius) pin.ring.setRadius(ringRadius);
    const opacity = selected ? 0 : 0.72;
    if (pin.ring.options.opacity !== opacity) pin.ring.setStyle({ opacity });
  }
}

export function LeafletMapCanvas({
  picking,
  today,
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
  corridorPoles,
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
  today?: string;
  expanded: boolean;
  picking?: { code: string; busy: boolean; message: string; cancel: () => void; save: (lng: number, lat: number) => void };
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
  corridorPoles?: readonly CanvasPoleNode[];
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
  const todayRef = useRef<string | undefined>(today);
  todayRef.current = today;

  const panesReadyRef = useRef<{
    cableGroup: L.LayerGroup;
    healthyPoleGroup: L.LayerGroup;
    faultPoleGroup: L.LayerGroup;
    poleIconGroup: L.LayerGroup;
    poleIcons: Map<string, L.Marker>;
    poleLabelGroup: L.LayerGroup;
    cabinetGroup: L.LayerGroup;
    selectionHaloGroup: L.LayerGroup;
    polePins: Map<string, PolePin>;
    cabinetPins: Map<string, CabinetPin>;
    cables: Map<string, CableLine>;
    cableRenderer: L.Renderer;
    healthyPoleRenderer: L.Renderer;
    faultPoleRenderer: L.Renderer;
  } | null>(null);

  const tileLayersRef = useRef<{ base: AutoNaviTileLayer | null; overlay: AutoNaviTileLayer | null }>({
    base: null,
    overlay: null,
  });

  const [zoom, setZoom] = useState<number>(14);
  const coordReadoutRef = useRef<HTMLSpanElement>(null);
  const [scaleBar, setScaleBar] = useState(() => computeScaleBar(DEFAULT_HEZHOU_CENTER.lat, 14));
  const [isCenteredNearDistantCabinet, setNearCabinet] = useState(false);
  const [offlineFallback, setOfflineFallback] = useState<boolean>(false);
  const [tileRetryNonce, setTileRetryNonce] = useState<number>(0);
  const [legendOpen, setLegendOpen] = useState<boolean>(false);
  const [near, setNear] = useState(false);
  const lastAppliedFitKeyRef = useRef<string>("");
  const lastAppliedFlySeqRef = useRef<number>(0);

  const callbacksRef = useRef({ onSelectPole, onSelectCabinet, onPatrolCabinet, onCitySelect });
  callbacksRef.current = { onSelectPole, onSelectCabinet, onPatrolCabinet, onCitySelect };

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
  const missingFaults = useMemo(
    () => poles.filter((p) => isPoleFaultStatus(p.status) && !hasValidCoord(p.lng, p.lat)).length,
    [poles],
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

  const { groups: cableGroups, distantCabinets } = useMemo(
    () => buildSequentialCableRoutes(cabinets, poles, corridorPoles ?? poles),
    [cabinets, corridorPoles, poles],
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

  const distantRef = useRef(activeDistantCabinet);
  distantRef.current = activeDistantCabinet;
  const syncDistance = useCallback(() => {
    const map = mapRef.current;
    const cab = distantRef.current?.cabinet;
    const center = map?.getCenter();
    setNearCabinet(!!cab && !!center && geoDistanceMeters(center.lng, center.lat, cab.lng, cab.lat) <= 250);
  }, []);
  useEffect(syncDistance, [activeDistantCabinet, syncDistance]);

  // Sort once per dataset, independent of the viewport or current selection.
  const candidates = useMemo(() => [...mappedPoles].sort((a, b) => {
    const priority = Number(isPoleFaultStatus(b.status)) - Number(isPoleFaultStatus(a.status));
    return priority || extractPoleOrder(a.pole_code) - extractPoleOrder(b.pole_code)
      || a.pole_code.localeCompare(b.pole_code, "zh-CN");
  }), [mappedPoles]);
  const selectedPoleKey = selectedKind === "pole" ? selectedId : "";
  const latestLabelInputsRef = useRef({ candidates, mappedCabinets, focusedCabinet, selectedPoleKey });
  latestLabelInputsRef.current = { candidates, mappedCabinets, focusedCabinet, selectedPoleKey };
  const labelFrame = useRef<number | null>(null);
  const refreshPoleLabels = useCallback(() => {
    const map = mapRef.current;
    const groups = panesReadyRef.current;
    if (!map || !groups) return;
    groups.poleLabelGroup.clearLayers();

    const curZoom = map.getZoom();
    const {
      candidates: sortedCandidates,
      mappedCabinets: curCabinets,
      focusedCabinet: curFocusedCab,
      selectedPoleKey: selected,
    } = latestLabelInputsRef.current;

    // Keep Canvas as the sole hit surface. A dense viewport falls back as a whole.
    const visible = new Map<string, CanvasPoleNode>();
    if (curZoom >= 16) {
      const bounds = map.getBounds().pad(0.15);
      for (const pole of sortedCandidates) {
        if (!bounds.contains([pole.lat, pole.lng])) continue;
        visible.set(pole.pole_id || pole.pole_code, pole);
        if (visible.size > MAX_NEAR_ICONS) {
          visible.clear();
          break;
        }
      }
    }
    setNear(visible.size > 0);
    for (const [key, marker] of groups.poleIcons) {
      if (visible.has(key)) continue;
      groups.poleIconGroup.removeLayer(marker);
      groups.poleIcons.delete(key);
      groups.polePins.get(key)?.marker.redraw();
    }
    for (const [key, pole] of visible) {
      const kind = resolvePoleVisualKind(pole);
      let marker = groups.poleIcons.get(key);
      if (!marker) {
        marker = L.marker([pole.lat, pole.lng], {
          pane: "poleIconPane", interactive: false, keyboard: false,
          icon: L.divIcon({ className: "sl-pole-icon", iconSize: [0, 0] }),
        }).addTo(groups.poleIconGroup);
        groups.poleIcons.set(key, marker);
        groups.polePins.get(key)?.marker.redraw();
      }
      const el = marker.getElement()!;
      if (el.dataset.poleVisual !== kind) {
        el.dataset.poleVisual = kind;
        el.innerHTML = poleNearIconSvg(kind, selected === key ? 34 : 28);
      }
      const id = "map-pole-icon-" + pole.pole_code;
      if (el.dataset.testid !== id) el.dataset.testid = id;
      const old = marker.getLatLng();
      if (old.lat !== pole.lat || old.lng !== pole.lng) marker.setLatLng([pole.lat, pole.lng]);
      const opacity = curFocusedCab && !poleBelongsToCabinet(pole, curFocusedCab) ? 0.35 : 1;
      if (marker.options.opacity !== opacity) marker.setOpacity(opacity);
      updateNearIcon(marker, key === selected);
    }
    if (curZoom < 17 || !visible.size) return;
    const size = map.getSize();
    const occupied = createLabelGrid(MIN_POLE_LABEL_SPACING_PX);
    for (const cab of curCabinets) {
      const pt = map.latLngToContainerPoint([cab.lat, cab.lng]);
      if (pt.x >= -40 && pt.x <= size.x + 40 && pt.y >= -30 && pt.y <= size.y + 30) {
        occupied.add(pt);
      }
    }

    for (const pole of visible.values()) {
      const pt = map.latLngToContainerPoint([pole.lat, pole.lng]);
      if (pt.x < 14 || pt.x > size.x - 14 || pt.y < 14 || pt.y > size.y - 22) {
        continue;
      }
      if (occupied.overlaps(pt)) continue;
      occupied.add(pt);
      const dimmed = curFocusedCab !== null && !poleBelongsToCabinet(pole, curFocusedCab);
      const suffix = extractPoleSuffixLabel(pole.pole_code);
      const icon = L.divIcon({
        className: "smartlight-pole-label-icon",
        html: `<span data-testid="map-pole-label-${escapeHtml(pole.pole_code)}" data-label-x="${pt.x.toFixed(1)}" data-label-y="${pt.y.toFixed(1)}" class="smartlight-pole-label" style="opacity:${dimmed ? "0.38" : "0.96"}">${escapeHtml(suffix)}</span>`,
        iconSize: [0, 0],
        iconAnchor: [0, -17],
      });
      L.marker([pole.lat, pole.lng], {
        pane: "poleLabelPane",
        interactive: false,
        keyboard: false,
        icon,
      }).addTo(groups.poleLabelGroup);
    }
  }, []);

  const scheduleLabels = useCallback(() => {
    if (!hasCanvas2DRef.current) return refreshPoleLabels();
    if (labelFrame.current !== null) return;
    labelFrame.current = requestAnimationFrame(() => {
      labelFrame.current = null;
      refreshPoleLabels();
    });
  }, [refreshPoleLabels]);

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

    // Leaflet 1.9 Keyboard._onMouseDown and Control._refocusOnMap call container.focus()
    // without preventScroll and only restore window scroll, yanking inner overflow-y:auto
    // containers so the map jumps to the middle of the viewport on pole/cabinet clicks.
    const origFocus = container.focus.bind(container);
    container.focus = (options?: FocusOptions) => {
      origFocus({ preventScroll: true, ...options });
    };
    const preventButtonFocusScroll = (ev: MouseEvent) => {
      const target = ev.target instanceof Element
        ? ev.target.closest<HTMLButtonElement>(".smartlight-cabinet-pill, .sl-city-cabinet")
        : null;
      if (!target) return;
      ev.preventDefault();
      target.focus({ preventScroll: true });
    };
    container.addEventListener("mousedown", preventButtonFocusScroll);

    const map = L.map(container, {
      attributionControl: false,
      zoomControl: false,
      zoomSnap: 0.25,
      zoomDelta: 0.5,
      wheelPxPerZoomLevel: 80,
      wheelDebounceTime: 32,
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
      const size = origGetSize();
      if (size.x > 40 && size.y > 40) return size;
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
    createPaneWithZ("poleIconPane", 465, true);
    createPaneWithZ("poleLabelPane", 470, true);
    createPaneWithZ("cabinetPane", 620);

    const cableRenderer = hasCanvas2D
      ? L.canvas({ pane: "cablePane", padding: 0.5 })
      : L.svg({ pane: "cablePane", padding: 0.5 });
    const poleIcons = new Map<string, L.Marker>();
    const healthyPoleRenderer = hasCanvas2D
      ? poleCanvas(poleIcons)
      : L.svg({ pane: "healthyPolePane", padding: 0.5 });
    // A transparent canvas still intercepts clicks across its entire rectangle.
    // Share one hit surface for both kinds of pole. SVG paths hit-test individually.
    const faultPoleRenderer = hasCanvas2D
      ? healthyPoleRenderer
      : L.svg({ pane: "faultPolePane", padding: 0.5 });

    cableRenderer.addTo(map);
    healthyPoleRenderer.addTo(map);
    if (faultPoleRenderer !== healthyPoleRenderer) faultPoleRenderer.addTo(map);

    const cableGroup = L.layerGroup().addTo(map);
    const healthyPoleGroup = L.layerGroup().addTo(map);
    const faultPoleGroup = L.layerGroup().addTo(map);
    const poleLabelGroup = L.layerGroup().addTo(map);
    const cabinetGroup = L.layerGroup().addTo(map);
    const selectionHaloGroup = L.layerGroup().addTo(map);

    panesReadyRef.current = {
      cableGroup,
      healthyPoleGroup,
      faultPoleGroup,
      poleIcons,
      poleIconGroup: L.layerGroup().addTo(map),
      poleLabelGroup,
      cabinetGroup,
      selectionHaloGroup,
      polePins: new Map(),
      cabinetPins: new Map(),
      cables: new Map(),
      cableRenderer,
      healthyPoleRenderer,
      faultPoleRenderer,
    };
    mapRef.current = map;

    let coordFrame: number | null = null;
    let resizeFrame: number | null = null;
    let cursor: L.LatLng | null = null;
    const writeCoord = () => {
      coordFrame = null;
      const point = cursor ?? map.getCenter();
      const node = coordReadoutRef.current;
      if (node) node.textContent = `GCJ-02 | ${point.lng.toFixed(5)}°E, ${point.lat.toFixed(5)}°N`;
    };
    const updateCoord = (ev?: L.LeafletMouseEvent) => {
      cursor = ev?.latlng ?? null;
      if (coordFrame === null) coordFrame = requestAnimationFrame(writeCoord);
    };
    const resetCoord = () => updateCoord();
    const syncViewportReadout = () => {
      const level = clampMapZoom(map.getZoom());
      const scale = computeScaleBar(map.getCenter().lat, level);
      setZoom(level);
      setScaleBar((prev) => prev.label === scale.label && prev.widthPx === scale.widthPx ? prev : scale);
      syncDistance();
      resetCoord();
      scheduleLabels();
    };

    // Leaflet also fires moveend at the end of a zoom.
    map.on("moveend", syncViewportReadout);
    map.on("mousemove", updateCoord);
    container.addEventListener("mouseleave", resetCoord);
    syncViewportReadout();

    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(() => {
      if (resizeFrame !== null) return;
      resizeFrame = requestAnimationFrame(() => {
        resizeFrame = null;
        if (container.clientWidth > 40 && container.clientHeight > 40) {
          map.invalidateSize({ pan: false });
          scheduleLabels();
        }
      });
    });
    observer?.observe(container);

    return () => {
      observer?.disconnect();
      if (resizeFrame !== null) cancelAnimationFrame(resizeFrame);
      if (coordFrame !== null) cancelAnimationFrame(coordFrame);
      if (labelFrame.current !== null) cancelAnimationFrame(labelFrame.current);
      labelFrame.current = null;
      container.removeEventListener("mouseleave", resetCoord);
      map.off("mousemove", updateCoord);
      map.off("moveend", syncViewportReadout);
      tileLayersRef.current = { base: null, overlay: null };
      panesReadyRef.current = null;
      mapRef.current = null;
      container.removeEventListener("mousedown", preventButtonFocusScroll);
      delete (container as { focus?: unknown }).focus;
      map.remove();
    };
  }, [scheduleLabels, syncDistance]);

  // Re-measure Leaflet size when Tab 2 becomes visible again or expands/restores
  useEffect(() => {
    const map = mapRef.current;
    const container = containerRef.current;
    if (!map || !isActive) return;
    if (container && container.clientWidth > 40 && container.clientHeight > 40) {
      map.invalidateSize({ pan: false });
    }
    scheduleLabels();
  }, [expanded, isActive, scheduleLabels]);

  useEffect(scheduleLabels, [candidates, focusedCabinet, mappedCabinets, scheduleLabels]);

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
      keepBuffer: 2,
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
        keepBuffer: 2,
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

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !picking || picking.busy) return;
    const save = (e: L.LeafletMouseEvent) => picking.save(e.latlng.lng, e.latlng.lat);
    map.on("click", save);
    return () => { map.off("click", save); };
  }, [picking]);

  // Keep the same paths when a diagnostic response brings back the same road.
  const darkSurface = layer === "satellite" || layer === "patrol" || offlineFallback;
  useEffect(() => {
    const groups = panesReadyRef.current;
    if (!groups) return;
    const remaining = new Set(groups.cables.keys());
    for (const group of showCables ? cableGroups : []) {
      const fault = group.cabinet?.status === "alarm" || group.cabinet?.status === "offline"
        || group.faultPoleCount > group.poleCount * 0.5;
      const color = fault ? "#ef4444" : darkSurface ? "#38bdf8" : "#0284c7";
      const draw = (index: number, points: L.LatLngTuple[]) => {
        const key = group.groupKey + ":" + index;
        remaining.delete(key);
        const cached = groups.cables.get(key);
        if (cached) {
          cached.group = group;
          const old = cached.line.getLatLngs() as L.LatLng[];
          if (old.length !== points.length || old.some((p, i) => p.lat !== points[i]![0] || p.lng !== points[i]![1])) {
            cached.line.setLatLngs(points);
          }
          if (cached.line.options.color !== color) cached.line.setStyle({ color });
          return;
        }
        const lead = index === -1;
        const opacity = lead ? 0.74 : 0.65;
        const line = L.polyline(points, {
          pane: "cablePane", renderer: groups.cableRenderer, interactive: false,
          color, weight: 1.8, opacity, lineCap: "round", lineJoin: "round", dashArray: lead ? "5 4" : undefined,
        }).addTo(groups.cableGroup);
        const el = line.getElement();
        const code = group.cabinet?.rtu_code || group.cabinet?.cabinet_code || group.cabinetCode;
        el?.setAttribute("data-testid", lead ? "map-leadin-" + code : "map-cable-polyline");
        el?.setAttribute("data-cabinet-code", group.cabinetCode);
        groups.cables.set(key, { group, line, opacity });
      };
      if (group.cabinet && group.leadInPole && hasValidCoord(group.cabinet.lng, group.cabinet.lat)) {
        draw(-1, [[group.cabinet.lat, group.cabinet.lng], [group.leadInPole.lat, group.leadInPole.lng]]);
      }
      group.segments.forEach((segment, index) => {
        if (segment.length >= 2) draw(index, segment.map((p) => [p.lat, p.lng]));
      });
    }
    for (const key of remaining) {
      groups.cableGroup.removeLayer(groups.cables.get(key)!.line);
      groups.cables.delete(key);
    }
  }, [cableGroups, darkSurface, showCables]);

  useEffect(() => {
    panesReadyRef.current?.cables.forEach(({ group, line, opacity }) => {
      const other = focusedCabinet && (group.cabinet
        ? (group.cabinet.cabinet_id || group.cabinet.rtu_code) !== (focusedCabinet.cabinet_id || focusedCabinet.rtu_code)
        : ![focusedCabinet.rtu_code, focusedCabinet.cabinet_code].some(
          (code) => code.trim().toLowerCase() === group.cabinetCode.trim().toLowerCase(),
        ));
      const next = other ? 0.22 : opacity;
      if (line.options.opacity !== next) line.setStyle({ opacity: next });
    });
  }, [cableGroups, focusedCabinet, showCables]);

  // Reconcile by asset identity, including when a single-box query returns new objects.
  useEffect(() => {
    const groups = panesReadyRef.current;
    if (!groups) return;
    const remaining = new Set(groups.polePins.keys());
    const remove = (key: string) => {
      const pin = groups.polePins.get(key)!;
      const group = isPoleFaultStatus(pin.pole.status) ? groups.faultPoleGroup : groups.healthyPoleGroup;
      group.removeLayer(pin.marker);
      if (pin.ring) group.removeLayer(pin.ring);
      groups.polePins.delete(key);
    };
    for (const pole of mappedPoles) {
      const key = pole.pole_id || pole.pole_code;
      remaining.delete(key);
      const fault = isPoleFaultStatus(pole.status);
      const pane = fault ? "faultPolePane" : "healthyPolePane";
      const renderer = fault ? groups.faultPoleRenderer : groups.healthyPoleRenderer;
      const group = fault ? groups.faultPoleGroup : groups.healthyPoleGroup;
      const status = isUnmonitoredPole(pole) ? "unmonitored" : pole.status;
      const fillColor = poleFillColor(status, pole.sub_status);
      const poleVisualKind = resolvePoleVisualKind(pole);
      const cached = groups.polePins.get(key);
      if (cached && cached.marker.options.pane !== pane) remove(key);
      let pin = groups.polePins.get(key);
      if (!pin) {
        const options: SymbolOptions = {
          pane, renderer, interactive: true, bubblingMouseEvents: false, fillColor,
          poleVisualKind, poleKey: key,
          color: darkSurface ? "#0f172a" : "#ffffff", fillOpacity: 1,
        };
        const marker = L.circleMarker([pole.lat, pole.lng], options).addTo(group);
        const entry: PolePin = { marker, pole };
        if (!fault && hasCanvas2DRef.current) marker.bringToBack();
        marker.bindTooltip(() => buildPoleTooltipHtml(entry.pole, todayRef.current), {
          direction: "top", offset: [0, -8], opacity: 0.96, className: "smartlight-gis-tooltip",
        });
        marker.on("click", () => callbacksRef.current.onSelectPole?.(entry.pole));
        groups.polePins.set(key, entry);
        pin = entry;
      }
      const { marker } = pin;
      pin.pole = pole;
      const old = marker.getLatLng();
      if (old.lat !== pole.lat || old.lng !== pole.lng) {
        marker.setLatLng([pole.lat, pole.lng]);
        pin.ring?.setLatLng(marker.getLatLng());
      }
      const color = darkSurface ? "#0f172a" : "#ffffff";
      if (marker.options.fillColor !== fillColor || marker.options.color !== color
        || (marker.options as SymbolOptions).poleVisualKind !== poleVisualKind) {
        const style: SymbolOptions = { color, fillColor, poleVisualKind };
        marker.setStyle(style);
      }
      const ringColor = darkSurface ? "#fbbf24" : "#2563eb";
      if (wiringFocused && !pin.ring) {
        pin.ring = L.circleMarker(marker.getLatLng(), {
          pane, renderer, interactive: false, color: ringColor, weight: 1.5, opacity: 0.72, fill: false,
        }).addTo(group);
      } else if (!wiringFocused && pin.ring) {
        group.removeLayer(pin.ring);
        delete pin.ring;
      } else if (pin.ring && pin.ring.options.color !== ringColor) {
        pin.ring.setStyle({ color: ringColor });
      }
      const el = marker.getElement();
      if (el) {
        el.setAttribute("data-testid", "map-pole-" + pole.pole_code);
        el.setAttribute("data-pole-status", status);
        el.setAttribute("data-pole-pane", pane);
        el.setAttribute("data-pole-fill", fillColor);
        if (wiringFocused) el.setAttribute("data-wiring-focus", "true");
        else el.removeAttribute("data-wiring-focus");
      }
    }
    remaining.forEach(remove);
  }, [mappedPoles, darkSurface, wiringFocused]);

  const { r, strokeWidth } = getPoleMarkerStyle(zoom);
  const lastPole = useRef("");
  useEffect(() => {
    panesReadyRef.current?.polePins.forEach((pin, key) => {
      const { marker, pole } = pin;
      const opacity = focusedCabinet && !poleBelongsToCabinet(pole, focusedCabinet) ? 0.35 : 1;
      if (marker.options.weight !== strokeWidth || marker.options.opacity !== opacity) {
        marker.setStyle({ weight: strokeWidth, opacity, fillOpacity: opacity });
      }
      marker.getElement()?.setAttribute("opacity", String(opacity));
      setPoleSize(pin, r, key === lastPole.current, near);
    });
  }, [mappedPoles, r, strokeWidth, focusedCabinet, wiringFocused, near]);

  useEffect(() => {
    const groups = panesReadyRef.current;
    if (!groups) return;
    const previous = groups.polePins.get(lastPole.current);
    if (previous && lastPole.current !== selectedPoleKey) {
      setPoleSize(previous, r, false, near);
      const old = groups.poleIcons.get(lastPole.current);
      if (old) updateNearIcon(old, false);
    }
    lastPole.current = selectedPoleKey;
    const pin = groups.polePins.get(selectedPoleKey);
    const halo = groups.selectionHaloGroup.getLayers()[0] as L.CircleMarker | undefined;
    if (!pin) {
      if (halo) groups.selectionHaloGroup.removeLayer(halo);
      return;
    }
    setPoleSize(pin, r, true, near);
    const icon = groups.poleIcons.get(selectedPoleKey);
    if (icon) updateNearIcon(icon, true);
    const haloRadius = near ? 19 : r + 6.5;
    const color = darkSurface ? "#fbbf24" : "#2563eb";
    const point = pin.marker.getLatLng();
    if (halo) {
      halo.setLatLng(point).setRadius(haloRadius);
      if (halo.options.color !== color) halo.setStyle({ color });
    } else {
      L.circleMarker(point, {
        pane: "faultPolePane", renderer: groups.faultPoleRenderer, interactive: false,
        radius: haloRadius, color, weight: 2.2, opacity: 0.95, fill: false,
      }).addTo(groups.selectionHaloGroup);
    }
  }, [mappedPoles, r, selectedPoleKey, darkSurface, near]);

  useEffect(() => {
    const groups = panesReadyRef.current;
    if (!groups) return;
    const remaining = new Set(groups.cabinetPins.keys());
    const upsert = function(key: string, point: L.LatLngTuple, html: string, tooltip: () => string, select: () => void,
      size = 0, zIndex = 0) {
      remaining.delete(key);
      const cached = groups.cabinetPins.get(key);
      const icon = () => L.divIcon({
        className: size ? "smartlight-city-icon" : "smartlight-cabinet-icon",
        iconSize: [size, size], iconAnchor: [size / 2, size / 2], html,
      });
      if (cached) {
        cached.tooltip = tooltip;
        cached.select = select;
        const old = cached.marker.getLatLng();
        if (point[0] !== old.lat || point[1] !== old.lng) cached.marker.setLatLng(point);
        if (cached.html !== html || cached.size !== size || cached.zIndex !== zIndex) {
          Object.assign(cached, { html, size, zIndex });
          cached.marker.setIcon(icon()).setZIndexOffset(zIndex);
        }
        return;
      }
      const marker = L.marker(point, {
        pane: "cabinetPane", keyboard: !size, riseOnHover: !size, zIndexOffset: zIndex, icon: icon(),
      }).addTo(groups.cabinetGroup);
      const pin = { marker, html, tooltip, select, size, zIndex };
      groups.cabinetPins.set(key, pin);
      marker.bindTooltip(() => pin.tooltip(), {
        direction: "top", offset: [0, size ? -8 : -14], opacity: 0.96, className: "smartlight-gis-tooltip",
      });
      marker.on("click", () => pin.select());
    };

    for (const c of cityPoints ?? []) {
      const code = c.rtu_code || c.cabinet_code;
      const kind = resolveCabinetVisualKind(c.status);
      const size = kind === "offline" || kind === "alarm" ? 28 : 24;
      const label = escapeHtml([c.cabinet_code, c.name, cabinetLabels[cabinetGroup(c)]].join(" "));
      const html = `<button type="button" class="sl-city-cabinet${kind === "alarm" ? " sl-cab-pulse" : ""}"
        data-testid="city-box-${escapeHtml(code)}" aria-label="${label}" aria-pressed="false" data-selected="false">
        ${cabinetIconSvg(kind, size)}</button>`;
      upsert(code, [c.lat, c.lng], html, () => label, () => {
        callbacksRef.current.onCitySelect?.(c);
        mapRef.current?.panTo([c.lat, c.lng], { animate: hasCanvas2DRef.current, duration: 0.25 });
      }, size, cityPriority[c.status] * 10000);
    }
    function estimatePillWidth(text: string): number {
      let width = 44;
      for (const ch of text) width += ch.charCodeAt(0) > 255 ? 11.5 : 6.8;
      return Math.ceil(width);
    }

    const cabRenderList = mappedCabinets.map((cab) => {
      const key = cab.cabinet_id || cab.rtu_code;
      const shortCode = (cab.cabinet_code || cab.rtu_code).slice(-4) || cab.cabinet_code || cab.rtu_code;
      const fill = cabinetFillColor(cab.status);
      const kind = resolveCabinetVisualKind(cab.status);
      const totalFaults = cab.total_fault_poles ?? cab.downstream_faults ?? 0;
      const roadFaults = roadScope && cab.is_cross_street ? cab.road_fault_poles : undefined;
      const state = kind === "disabled" ? "停用" : kind === "offline" ? "离线"
        : cab.alarm_count > 0 ? `告警${cab.alarm_count}` : "";
      const suffix = roadFaults !== undefined && roadFaults !== totalFaults
        ? [state, `本路异常${roadFaults} 全箱异常${totalFaults}`].filter(Boolean).join(" | ")
        : state || (totalFaults > 0 ? `异常${totalFaults}` : "");
      const pt = L.CRS.EPSG3857.latLngToPoint(L.latLng(cab.lat, cab.lng), zoom);
      const width = estimatePillWidth(shortCode + (suffix ? " " + suffix : ""));
      return { cab, key, shortCode, fill, kind, suffix, wx: pt.x, wy: pt.y, width };
    });

    // Greedy 6-lane screen-space bounding-box placement so closely spaced corridor cabinet pills never occlude.
    type StaggerLane = "up" | "down" | "up2" | "down2" | "up3";
    const staggerByKey = new Map<string, StaggerLane>();
    if (cabRenderList.length > 1) {
      const lanes: ReadonlyArray<readonly [undefined | StaggerLane, number]> = [
        [undefined, 0],
        ["up", -30],
        ["down", 30],
        ["up2", -60],
        ["down2", 60],
        ["up3", -90],
      ];
      const placed: Array<{ x0: number; x1: number; y0: number; y1: number }> = [];
      const ordered = [...cabRenderList].sort((a, b) => a.wx - b.wx || a.wy - b.wy);
      for (const item of ordered) {
        const halfW = item.width / 2 + 5;
        const halfH = 15;
        let bestTag: undefined | StaggerLane = undefined;
        let bestDy = 0;
        let bestOverlap = Number.POSITIVE_INFINITY;
        for (const [tag, dy] of lanes) {
          const x0 = item.wx - halfW;
          const x1 = item.wx + halfW;
          const y0 = item.wy + dy - halfH;
          const y1 = item.wy + dy + halfH;
          let overlap = 0;
          for (const box of placed) {
            const ox = Math.max(0, Math.min(x1, box.x1) - Math.max(x0, box.x0));
            const oy = Math.max(0, Math.min(y1, box.y1) - Math.max(y0, box.y0));
            overlap += ox * oy;
          }
          if (overlap < bestOverlap) {
            bestOverlap = overlap;
            bestTag = tag;
            bestDy = dy;
            if (overlap === 0) break;
          }
        }
        placed.push({
          x0: item.wx - halfW,
          x1: item.wx + halfW,
          y0: item.wy + bestDy - halfH,
          y1: item.wy + bestDy + halfH,
        });
        if (bestTag) staggerByKey.set(item.key, bestTag);
      }
    }

    for (const { cab, key, shortCode, fill, kind, suffix } of cabRenderList) {
      const stagger = staggerByKey.get(key);
      const staggerAttr = stagger ? ` data-stagger="${stagger}"` : "";
      const testCode = cab.rtu_code || cab.cabinet_code;
      const badge = suffix ? `<span class="sl-cab-badge"><span class="sr-only"> | </span>${escapeHtml(suffix)}</span>` : "";
      const html = `<button type="button" data-testid="map-cabinet-${escapeHtml(testCode)}"${staggerAttr}
        data-cabinet-status="${escapeHtml(cab.status)}" data-cabinet-fill="${fill}" data-selected="false" aria-pressed="false"
        class="smartlight-cabinet-pill${kind === "alarm" ? " sl-cab-pulse" : ""}">
        ${cabinetIconSvg(kind, 20)}<span><span class="sr-only">⚡</span>${escapeHtml(shortCode)}</span>${badge}</button>`;
      upsert(key, [cab.lat, cab.lng], html, () => buildCabinetTooltipHtml(cab),
        () => callbacksRef.current.onSelectCabinet?.(cab));
    }
    for (const key of remaining) {
      groups.cabinetGroup.removeLayer(groups.cabinetPins.get(key)!.marker);
      groups.cabinetPins.delete(key);
    }
  }, [cityPoints, mappedCabinets, roadScope, zoom]);

  const lastCabinet = useRef("");
  const selectedBoxKey = selectedKind === "cabinet" ? selectedId : "";
  useEffect(() => {
    const pins = panesReadyRef.current?.cabinetPins;
    const previous = pins?.get(lastCabinet.current);
    if (previous && lastCabinet.current !== selectedBoxKey) setCabinetSelected(previous, false);
    const next = pins?.get(selectedBoxKey);
    if (next) setCabinetSelected(next, true);
    lastCabinet.current = selectedBoxKey;
  }, [cityPoints, mappedCabinets, roadScope, selectedBoxKey, zoom]);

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
  const patrol = useMemo(() => [
    ...mappedCabinets.filter((c) => c.status === "alarm" || c.status === "offline")
      .map((c) => ({ kind: "cabinet", id: c.cabinet_id || c.rtu_code, point: c, rank: 0,
        weight: c.alarm_count, select: () => (callbacksRef.current.onPatrolCabinet ?? callbacksRef.current.onSelectCabinet)?.(c) })),
    ...mappedFaultPoles.map((p) => ({ kind: "pole", id: p.pole_id || p.pole_code, point: p,
      rank: p.status === "unlit" ? 1 : 2, weight: 0, select: () => callbacksRef.current.onSelectPole?.(p) })),
    ...(cityPoints ?? []).filter((c) => cityPriority[c.status] >= 3)
      .map((c) => ({ kind: "cabinet", id: c.rtu_code || c.cabinet_code, point: c,
        rank: c.status === "downstream_warn" ? 1 : 0, weight: c.alarm_count || c.downstream_faults,
        select: () => callbacksRef.current.onCitySelect?.(c) })),
  ].sort((a, b) => a.rank - b.rank || b.weight - a.weight), [mappedCabinets, mappedFaultPoles, cityPoints]);
  const patrolBoxes = useMemo(() => patrol.filter((target) => target.kind === "cabinet").length, [patrol]);
  const current = patrol.findIndex((target) => target.kind === selectedKind && target.id === selectedId);
  const patrolStep = useCallback((direction: number) => {
    const map = mapRef.current;
    if (!map || !patrol.length) return;
    const from = current < 0 && direction < 0 ? 0 : current;
    const target = patrol[(from + direction + patrol.length) % patrol.length]!;
    target.select();
    const coords: L.LatLngTuple = [target.point.lat, target.point.lng];
    const level = target.kind === "pole" ? 18 : 17;
    if (hasCanvas2DRef.current) map.flyTo(coords, level, { duration: 0.35 });
    else map.setView(coords, level, { animate: false });
  }, [current, patrol]);

  useEffect(() => {
    if (!isActive || picking || !patrol.length) return;
    function navigate(event: KeyboardEvent) {
      if ((event.key !== "[" && event.key !== "]") || event.defaultPrevented || event.isComposing
        || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
      const target = event.target instanceof Element ? event.target : document.activeElement;
      if (target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])')) return;
      const container = mapRef.current?.getContainer();
      if (!container || Array.from(document.querySelectorAll('[role="dialog"][data-state="open"]'))
        .some(dialog => !dialog.contains(container))) return;
      event.preventDefault();
      patrolStep(event.key === "[" ? -1 : 1);
    }
    window.addEventListener("keydown", navigate);
    return () => window.removeEventListener("keydown", navigate);
  }, [isActive, picking, patrol.length, patrolStep]);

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

  return (
    <>
    {picking ? <section data-testid="map-picking" className="mb-2 flex items-center gap-2 rounded-lg bg-primary px-3 py-2 text-xs text-primary-foreground">
      <p className="min-w-0 flex-1 break-words" role="status"><strong>正在为 {picking.code} 点选坐标</strong>
        {picking.busy ? "，正在保存…" : "。点击地图即可保存，可切换卫星图对准灯杆。按 Esc 退出。"}
        {picking.message}</p>
      <button type="button" disabled={picking.busy} onClick={picking.cancel} className="rounded border px-3 py-1.5">取消</button>
    </section> : <div className="mb-2 flex flex-wrap items-center justify-between gap-1.5 text-xs tabular-nums">
      <div title="快捷键 [ / ]" className="flex flex-wrap items-center gap-1.5 rounded-lg border bg-card p-1">
        <TriangleAlert className="ml-1 h-3.5 w-3.5 text-destructive" aria-hidden />
        <span>异常逐个定位</span>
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
    </div>}
    <div
      data-testid="leaflet-map-shell"
      data-active={isActive}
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
        className={cn("relative z-[2] h-full w-full", picking && "!cursor-crosshair [&_.leaflet-interactive]:!pointer-events-none")}
      />

      {/* Top-Left Floating Status & Cross-District / Offline Banners */}
      <div
        onPointerDown={(ev) => ev.stopPropagation()}
        onDoubleClick={(ev) => ev.stopPropagation()}
        className="sl-map-status pointer-events-none absolute top-2.5 left-2.5 z-[1100] flex max-w-[64%] flex-col items-start gap-1.5"
      >
        <div className="pointer-events-auto inline-flex flex-wrap items-center gap-1.5 rounded-lg border border-slate-700/60 bg-slate-900/95 px-2.5 py-1 text-[11px] font-medium text-slate-100 shadow-sm">
          <span>
            {cityPoints ? "地图已显示 " + cityPoints.length + " 箱" : mappedCabinets.length + " 箱 / " + mappedPoles.length + " 杆"}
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
            className="pointer-events-auto inline-flex max-w-full items-center gap-1 truncate rounded-lg border border-orange-400/50 bg-slate-900/95 px-2.5 py-1 text-left text-[11px] font-medium text-orange-100 shadow-sm transition-colors hover:bg-slate-900 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-orange-400"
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
            className="pointer-events-auto inline-flex flex-wrap items-center gap-1.5 rounded-lg border border-orange-400/50 bg-slate-900/95 px-2.5 py-1 text-[11px] text-orange-200 shadow-sm"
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
          className="inline-flex items-center rounded-lg border border-slate-700/60 bg-slate-900/95 p-0.5"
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
          title={showCables ? "连线按相邻灯杆位置估算，不代表实际电缆路径。点击隐藏连线" : "点击显示配电箱与灯杆的连线"}
          onClick={onToggleCables}
          className={cn(
            "inline-flex h-6 items-center gap-1 rounded-lg border px-2 text-[11px] font-medium shadow-sm transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
            showCables
              ? "border-sky-400/60 bg-slate-900/95 text-sky-200"
              : "border-slate-700/60 bg-slate-900/95 text-slate-300 hover:text-white",
          )}
        >
          <span>{showCables ? "隐藏连线" : "显示连线"}</span>
        </button>}

        <button
          type="button"
          data-testid="map-expand-toggle"
          aria-pressed={expanded}
          onClick={onToggleExpand}
          className="inline-flex h-6 items-center gap-1 rounded-lg border border-slate-700/60 bg-slate-900/95 px-2 text-[11px] font-medium text-slate-100 shadow-sm hover:bg-slate-800 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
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
        <div className="flex flex-col overflow-hidden rounded-lg border border-slate-700/60 bg-slate-900/95 shadow-sm">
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
            className="rounded-md bg-slate-900/95 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-white"
          >
            Z{zoom.toFixed(1)}
          </span>
          <div
            data-testid="map-scale-bar"
            className="flex items-center gap-1.5 rounded-md bg-slate-900/95 px-2 py-0.5 font-mono text-[10px] text-white"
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
            className="rounded-md border border-slate-700/60 bg-slate-900/95 px-2 py-0.5 text-[10px] font-medium text-slate-100 hover:bg-slate-800"
          >
            {legendOpen ? "收起图例" : "图例"}
          </button>
        </div>

        <span
          ref={coordReadoutRef}
          data-testid="map-coord-readout"
          className="sl-map-coord hidden rounded-md bg-slate-900/95 px-2 py-0.5 font-mono text-[10px] text-slate-200 sm:inline-block"
        />
      </div>

      {legendOpen && (
        <div
          data-testid="map-legend-popover"
          onPointerDown={(ev) => ev.stopPropagation()}
          className={cn("pointer-events-auto absolute bottom-10 left-2.5 z-[1100] grid max-h-[calc(100%-6rem)] max-w-[calc(100%-3.5rem)] gap-3 overflow-y-auto rounded-xl border border-slate-600 bg-slate-900/95 p-2.5 text-[11px] leading-4 text-slate-100 shadow-lg",
            !cityPoints && "grid-cols-2")}
        >
          <div className="grid content-start gap-1">
            <strong className="mb-0.5 text-xs text-white">配电箱</strong>
            {cabinetLegend.map(([kind, label]) => (
              <span key={kind} className="flex items-center gap-1.5">
                <span dangerouslySetInnerHTML={{ __html: cabinetIconSvg(kind, 20) }} />
                {label}
              </span>
            ))}
          </div>
          {!cityPoints && <div className="grid content-start gap-1">
            <strong className="mb-0.5 text-xs text-white">单灯杆</strong>
            {poleLegend.map(([kind, label]) => (
              <span key={kind} className="flex items-center gap-1.5">
                <span dangerouslySetInnerHTML={{ __html: near ? poleNearIconSvg(kind, 22) : poleFarIconSvg(kind, 22) }} />
                {label}
              </span>
            ))}
          </div>}
        </div>
      )}

      {/* Empty / Loading Overlay */}
      {!picking && !cityPoints?.length && mappedCabinets.length === 0 && mappedPoles.length === 0 ? (
        <div className="pointer-events-none absolute inset-0 z-[1050] flex items-center justify-center p-4 text-center">
          <span className="rounded-lg bg-slate-900/95 px-3 py-1.5 text-xs text-slate-200">
            {loading ? "正在加载地图设备位置..." : "当前范围内没有可显示位置的设备，请在右侧列表查看未标注位置的设备。"}
          </span>
        </div>
      ) : null}
    </div>
    </>
  );
}
