import { cabinetLabels, type CanvasCabinetNode, type CanvasPoleNode, type CanvasPoleStatus } from "./types";

export type GisBasemapLayer = "street" | "satellite" | "patrol";
/** Backward-compatible alias for legacy imports/tests. */
export type SlippyMapLayer = GisBasemapLayer | "vector";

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

export interface GeoBoundsBox {
  minLng: number;
  maxLng: number;
  minLat: number;
  maxLat: number;
  validCount: number;
}

export const TILE_SIZE = 256;
export const MIN_MAP_ZOOM = 11;
export const MAX_NATIVE_TILE_ZOOM = 18;
export const MAX_MAP_ZOOM = 20;
export const MAX_POLE_SEGMENT_METERS = 160;
export const MAX_CABINET_LEAD_IN_METERS = 600;
export const MAX_CABINET_AUTOFIT_METERS = 800;
export const MIN_POLE_LABEL_SPACING_PX = 44;

type LabelPoint = { x: number; y: number };

export function createLabelGrid(spacing: number) {
  const cells = new Map<string, LabelPoint[]>();
  const cell = (v: number) => Math.floor(v / spacing);
  return {
    add(point: LabelPoint) {
      const key = `${cell(point.x)}:${cell(point.y)}`;
      const bucket = cells.get(key);
      if (bucket) bucket.push(point);
      else cells.set(key, [point]);
    },
    overlaps(point: LabelPoint) {
      const x = cell(point.x);
      const y = cell(point.y);
      for (let i = x - 1; i <= x + 1; i++) {
        for (let j = y - 1; j <= y + 1; j++) {
          const bucket = cells.get(`${i}:${j}`);
          if (bucket?.some((p) => (point.x - p.x) ** 2 + (point.y - p.y) ** 2 < spacing ** 2)) return true;
        }
      }
      return false;
    },
  };
}
export const DEFAULT_HEZHOU_CENTER: GeoCenter = {
  lng: 111.5525,
  lat: 24.4135,
};

const MAX_MERCATOR_LAT = 85.05112878;

/**
 * Vital probe for Vitest happy-dom@16.3.0 where typeof canvas.getContext === "function"
 * (making L.Browser.canvas === true) while canvas.getContext("2d") returns null.
 */
export function supportsCanvas2D(): boolean {
  if (typeof document === "undefined") return false;
  try {
    const probe = document.createElement("canvas");
    if (typeof probe.getContext !== "function") return false;
    return Boolean(probe.getContext("2d"));
  } catch {
    return false;
  }
}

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

export function clampMapZoom(zoom: number): number {
  const snapped = Math.round(zoom * 4) / 4;
  return Math.max(MIN_MAP_ZOOM, Math.min(MAX_MAP_ZOOM, snapped));
}

export function getPoleMarkerStyle(zoom: number): { r: number; strokeWidth: number } {
  const z = clampMapZoom(zoom);
  if (z <= 13) return { r: 3, strokeWidth: 0.7 };
  if (z < 15) return { r: 3.8, strokeWidth: 0.9 };
  if (z < 16) return { r: 4.6, strokeWidth: 1.1 };
  if (z < 17) return { r: 5.5, strokeWidth: 1.3 };
  if (z <= 18.5) return { r: 6.5, strokeWidth: 1.5 };
  return { r: 7.5, strokeWidth: 1.7 };
}

export function extractPoleSuffixLabel(poleCode: string): string {
  const clean = poleCode.trim();
  const tailMatch = /(\d+[A-Za-z]?)$/.exec(clean);
  if (tailMatch?.[1]) return tailMatch[1];
  return clean.slice(-4);
}

export function extractPoleOrder(poleCode: string): number {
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

export function isPoleFaultStatus(status: CanvasPoleStatus): boolean {
  return status === "unlit" || status === "lit_alarm" || status === "alarm";
}

export function isUndercurrentOnlyPole(pole: CanvasPoleNode): boolean {
  const names = pole.alarm_names;
  return pole.status === "lit_alarm" && pole.sub_status !== "partial_arm_dark"
    && !!names?.length && names.every((name) => name === "欠流报警");
}

export function offlineAlarmLabel(pole: Pick<CanvasPoleNode, "alarm_names" | "non_current_alarm_names">): string {
  if (pole.alarm_names?.some((name) => name.includes("不在线"))) return "不在线告警";
  if (pole.non_current_alarm_names?.some((name) => name.includes("不在线"))) return "历史未消除的离线告警";
  return "";
}

export function isOfflinePole(pole: Pick<CanvasPoleNode, "sub_status" | "alarm_names" | "non_current_alarm_names">): boolean {
  if (pole.sub_status === "night_interrupted" || pole.sub_status === "old_record") return false;
  return pole.sub_status === "controller_offline" || Boolean(offlineAlarmLabel(pole));
}

export function patrolHHMM(stamp?: string): string {
  return stamp?.match(/\d{2}:\d{2}/)?.[0] ?? "";
}

export function interruptionNightPrefix(validAt?: string, today?: string): string {
  const day = validAt?.slice(0, 10) ?? "";
  const hhmm = patrolHHMM(validAt);
  const refToday = today || new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(new Date());
  if (day && day === refToday) {
    return hhmm && hhmm < "12:00" ? "今日凌晨" : "今晚";
  }
  return "昨晚";
}

export function interruptionMissedPhase(missedAt?: string): string {
  const hhmm = patrolHHMM(missedAt);
  return hhmm && hhmm < "12:00" ? "后半夜" : "随后";
}

export function hasOfflineHistory(pole: CanvasPoleNode): boolean {
  return pole.sub_status === "controller_offline" && pole.historical_reading === true
    && pole.arms.some(arm => arm.historical_at || arm.has_power_reading === true);
}

export function poleReportLabel(pole: CanvasPoleNode): string {
  if (hasOfflineHistory(pole)) return "离线前最后记录";
  if (pole.sub_status === "night_interrupted") return "末次有效";
  if (pole.sub_status === "controller_offline") return "最近一次查询（离线）";
  return pole.historical_reading ? "历史读数" : "最近一次上报";
}

export function uncertainPoleReading(subStatus?: string): boolean {
  return subStatus === "box_offline" || subStatus === "upstream_deenergized"
    || subStatus === "invalid_reading" || subStatus === "off_with_power";
}

export function poleFillColor(status: CanvasPoleStatus, subStatus?: string): string {
  if (subStatus === "night_interrupted") return "#0284c7";
  if (subStatus === "controller_offline" || subStatus === "old_record") return "#64748b";
  if (status === "unlit" && uncertainPoleReading(subStatus)) return "#d97706";
  if (status === "unlit" || status === "alarm") return "#ef4444";
  if (status === "lit_alarm") return "#f59e0b";
  if (status === "unmonitored") {
    return subStatus === "patrol_pending" ? "#06b6d4" : "#64748b";
  }
  if (status === "daytime_off") return "#0ea5e9";
  return "#10b981";
}

export function isUnmonitoredPole(pole: Pick<CanvasPoleNode, "status" | "last_night_status" | "sub_status">): boolean {
  if (pole.sub_status === "daytime_energized" || pole.sub_status === "daytime_off") return false;
  return pole.status === "unmonitored" || (pole.status === "daytime_off"
    && (pole.last_night_status === "unmonitored" || pole.sub_status === "daytime_unmonitored"));
}

export function poleStatusLabel(pole: Pick<CanvasPoleNode,
  "status" | "sub_status" | "last_night_status" | "is_lit" | "has_coplog" | "recent_controllers" | "alarm_count" | "historical_reading"
>): string {
  if (pole.sub_status === "night_interrupted") return "亮灯后半夜失联";
  if (pole.sub_status === "controller_offline") return "单灯控制器离线";
  if (pole.sub_status === "old_record") return "仅有旧记录，亮灭待确认";
  if (pole.status === "lit_alarm") {
    if (pole.sub_status === "partial_arm_dark") return "部分灯臂关灯";
    return pole.historical_reading ? "上次亮灯有告警" : "亮灯有告警";
  }
  if (pole.status === "unlit") {
    if (pole.sub_status === "no_coplog_alarm") return "只有告警，亮灭待确认";
    if (pole.sub_status === "box_offline") return "配电箱离线，供电待确认";
    if (pole.sub_status === "upstream_deenergized") return "上级供电待确认";
    if (pole.has_coplog === false) return pole.alarm_count ? "只有告警，亮灭待确认" : "供电待核";
    if (pole.sub_status === "invalid_reading") return "数据无效待确认";
    if (pole.sub_status === "off_with_power") return "显示关灯但仍有功率";
    if (pole.sub_status === "no_voltage") return "未测到电压";
    if (pole.sub_status === "night_off") return "昨晚回报关灯";
    if (pole.sub_status === "dark_alarm") return "灭灯告警待核";
    if (pole.sub_status === "hw_alarm") return "有告警，亮灭待确认";
    if (pole.historical_reading || pole.recent_controllers === 0) return "只有历史记录，需确认";
    if (pole.sub_status === "coplog_off") return "实测关灯";
    return "未亮或待核";
  }
  if (pole.status === "alarm") {
    return pole.is_lit ? "亮灯有告警" : "灯未亮或设备故障";
  }
  if (isUnmonitoredPole(pole)) {
    if (pole.sub_status === "patrol_pending") return "监测数据上报中";
    return pole.has_coplog === true ? "昨夜无数据" : "未装单控或暂未上报";
  }
  if (pole.sub_status === "daytime_energized") return "白天通电";
  if (pole.sub_status === "daytime_off") return "白天正常关灯";
  if (pole.status === "daytime_off") return pole.sub_status === "daytime_lit" ? "白天正常关灯（昨晚亮灯记录）" : "白天正常关灯";
  return pole.historical_reading ? "上次亮灯" : "正常亮灯";
}

export function cabinetFillColor(status: CanvasCabinetNode["status"]): string {
  if (status === "offline" || status === "alarm") return "#dc2626";
  if (status === "downstream_warn") return "#d97706";
  if (status === "disabled") return "#64748b";
  return "#2563eb";
}

export function cabinetStatusTooltip(cab: CanvasCabinetNode): string {
  if (cab.status === "offline") return "离线";
  if (cab.status === "disabled") return "停用";
  if (cab.status === "alarm" || cab.alarm_count > 0) {
    return `箱体告警 ${cab.alarm_count} 项`;
  }
  const totalFaults = cab.total_fault_poles ?? cab.downstream_faults ?? 0;
  if (cab.status === "downstream_warn" || totalFaults > 0) {
    return `${cabinetLabels.downstream_warn} ${totalFaults} 杆`;
  }
  const totalPoles = cab.total_poles ?? cab.downstream_poles;
  return totalPoles === 0 ? cabinetLabels.unmounted : cabinetLabels.healthy;
}

export function buildSequentialCableRoutes(
  cabinets: readonly CanvasCabinetNode[],
  poles: readonly CanvasPoleNode[],
  corridorPoles: readonly CanvasPoleNode[] = poles,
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
  const validPoles: CanvasPoleNode[] = [];
  const validCorridorPoles: CanvasPoleNode[] = [];
  for (const cp of corridorPoles) {
    if (hasValidCoord(cp.lng, cp.lat)) validCorridorPoles.push(cp);
  }

  for (const pole of poles) {
    if (!hasValidCoord(pole.lng, pole.lat)) continue;
    validPoles.push(pole);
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
      const roadCmp = a.road.localeCompare(b.road, "zh-CN");
      if (roadCmp !== 0) return roadCmp;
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
      let minCorridorDist = nearestDist;
      const refPoles = validCorridorPoles.length > 0 ? validCorridorPoles : validPoles;
      for (const p of refPoles) {
        const d = geoDistanceMeters(cab.lng, cab.lat, p.lng, p.lat);
        if (d < minCorridorDist) {
          minCorridorDist = d;
          if (minCorridorDist <= MAX_CABINET_LEAD_IN_METERS) break;
        }
      }
      if (minCorridorDist > MAX_CABINET_AUTOFIT_METERS) {
        const shortCode = (cab.cabinet_code || cab.rtu_code).slice(-4) || cab.cabinet_code || cab.rtu_code;
        distantCabinets.push({
          cabinet: cab,
          shortCode,
          distanceMeters: minCorridorDist,
          distanceLabel: formatDistanceLabel(minCorridorDist),
          poleCount: sorted.length,
        });
      }
    }

    const faultPoleCount = sorted.filter((p) => isPoleFaultStatus(p.status)).length;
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

export function computeCorridorBounds(
  cabinets: readonly CanvasCabinetNode[],
  poles: readonly CanvasPoleNode[],
  options?: AutoFitOptions,
): GeoBoundsBox | null {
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

  if (validCount === 0) return null;
  return { minLng, maxLng, minLat, maxLat, validCount };
}

export function computeAutoFitView(
  cabinets: readonly CanvasCabinetNode[],
  poles: readonly CanvasPoleNode[],
  viewportW: number,
  viewportH: number,
  options?: AutoFitOptions,
): SlippyMapViewState {
  const bbox = computeCorridorBounds(cabinets, poles, options);
  if (!bbox) {
    return {
      centerLng: DEFAULT_HEZHOU_CENTER.lng,
      centerLat: DEFAULT_HEZHOU_CENTER.lat,
      zoom: 14,
    };
  }

  const { minLng, maxLng, minLat, maxLat, validCount } = bbox;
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

  for (let z = 17.5; z >= 12; z -= 0.25) {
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
  const candidates = [5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000];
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
