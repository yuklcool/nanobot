import { isUnmonitoredPole } from "./map-geometry";
import type { CanvasPoleNode } from "./types";

export type CabinetVisualKind = "healthy" | "downstream_warn" | "alarm" | "offline" | "disabled";
export type PoleVisualKind = "lit" | "lit_alarm" | "unlit" | "controller_offline" | "night_interrupted" | "patrol_pending" | "daytime_off" | "unmonitored";

export function resolveCabinetVisualKind(status: CabinetVisualKind | "online" | "unmounted"): CabinetVisualKind {
  return status === "online" || status === "unmounted" ? "healthy" : status;
}

export function resolvePoleVisualKind(pole: Pick<CanvasPoleNode, "status" | "sub_status" | "last_night_status" | "is_lit">): PoleVisualKind {
  if (pole.sub_status === "night_interrupted" || pole.sub_status === "controller_offline" || pole.sub_status === "patrol_pending") return pole.sub_status;
  if (pole.sub_status === "old_record" || isUnmonitoredPole(pole)) return "unmonitored";
  if (pole.status === "alarm") return pole.is_lit ? "lit_alarm" : "unlit";
  return pole.status;
}

const cabinets = {
  healthy: { bg: "#1d4ed8", stroke: "#ffffff", dash: "", inner: `<path d="M14 6.5L9.5 13.5H13L11.8 19.5L16.8 12.2H13.2L14 6.5Z" fill="#fde047"/>` },
  downstream_warn: { bg: "#ea580c", stroke: "#ffffff", dash: "", inner: `<path d="M13.5 7L9.5 13.2H12.8L11.7 18.8L16.2 12.2H13L13.5 7Z" fill="#ffffff"/><circle cx="19.5" cy="6.5" r="3.2" fill="#facc15" stroke="#7c2d12" stroke-width="1.2"/>` },
  alarm: { bg: "#dc2626", stroke: "#ffffff", dash: "", inner: `<path d="M13 7.5V13.8" stroke="#ffffff" stroke-width="2.4" stroke-linecap="round"/><circle cx="13" cy="17.6" r="1.4" fill="#ffffff"/><circle cx="19.5" cy="6.5" r="3.2" fill="#fef08a" stroke="#991b1b" stroke-width="1.2"/>` },
  offline: { bg: "#334155", stroke: "#f87171", dash: "", inner: `<path d="M9 12.5C11.2 10.6 14.8 10.6 17 12.5M10.8 15C12.1 13.9 13.9 13.9 15.2 15" stroke="#94a3b8" stroke-width="1.6" stroke-linecap="round" fill="none"/><line x1="8" y1="18" x2="18" y2="8" stroke="#f87171" stroke-width="2.1" stroke-linecap="round"/>` },
  disabled: { bg: "#64748b", stroke: "#e2e8f0", dash: 'stroke-dasharray="3 2"', inner: `<circle cx="13" cy="13" r="4.8" fill="none" stroke="#e2e8f0" stroke-width="1.7"/><line x1="9.6" y1="9.6" x2="16.4" y2="16.4" stroke="#e2e8f0" stroke-width="1.7" stroke-linecap="round"/>` },
} as const;

export function cabinetIconSvg(kind: CabinetVisualKind, size = 26): string {
  const cfg = cabinets[kind];
  return `<svg width="${size}" height="${size}" viewBox="0 0 26 26" aria-hidden="true">
    <rect x="3" y="3" width="20" height="18" rx="4" fill="${cfg.bg}" stroke="${cfg.stroke}" stroke-width="1.8" ${cfg.dash}/>
    <line x1="6" y1="23" x2="20" y2="23" stroke="${cfg.bg}" stroke-width="2.4" stroke-linecap="round"/>
    <line x1="6" y1="23" x2="20" y2="23" stroke="${cfg.stroke}" stroke-width="1" stroke-linecap="round" opacity=".6"/>
    ${cfg.inner}
  </svg>`;
}

export function poleNearIconSvg(kind: PoleVisualKind, size = 32): string {
  const lampHead = (poleCol: string, headCol: string, beam: string, badge: string) => `
    <svg width="${size}" height="${size}" viewBox="0 0 32 32" aria-hidden="true">
      <circle cx="16" cy="16" r="14.5" fill="rgba(15,23,42,0.86)" stroke="${poleCol}" stroke-width="1.8" ${kind === "unmonitored" ? 'stroke-dasharray="3 2.5"' : ''}/>
      ${beam}

      <path d="M12.5 25V12.5C12.5 10.2 14.2 8.8 16.8 8.8H20.5" fill="none" stroke="${poleCol}" stroke-width="2.1" stroke-linecap="round"/>
      <line x1="9.5" y1="25" x2="15.5" y2="25" stroke="${poleCol}" stroke-width="2" stroke-linecap="round"/>

      <rect x="17.5" y="7.5" width="6.5" height="3.2" rx="1.5" fill="${headCol}"/>
      ${badge}
    </svg>`;
  switch (kind) {
    case "lit":
      return lampHead("#34d399", "#fef08a",
        `<path d="M18.2 11L15 21.5H26.5L23.2 11Z" fill="#fde047" opacity=".72"/>`,
        "");
    case "lit_alarm":
      return lampHead("#fb923c", "#fde047",
        `<path d="M18.2 11L15.5 20.5H25.5L23 11Z" fill="#fde047" opacity=".32"/>`,
        `<path d="M24 15.5L29 24.5H19L24 15.5Z" fill="#f97316" stroke="#fff" stroke-width="1.2" stroke-linejoin="round"/><line x1="24" y1="18.7" x2="24" y2="21.4" stroke="#fff" stroke-width="1.5" stroke-linecap="round"/><circle cx="24" cy="23.1" r=".8" fill="#fff"/>`);
    case "unlit":
      return lampHead("#f87171", "#991b1b", "",
        `<circle cx="23.2" cy="20.5" r="5.2" fill="#dc2626" stroke="#fff" stroke-width="1.2"/><path d="M21.2 18.5L25.2 22.5M25.2 18.5L21.2 22.5" stroke="#fff" stroke-width="1.7" stroke-linecap="round"/>`);
    case "controller_offline":
      return lampHead("#94a3b8", "#64748b", "",
        `<circle cx="23.2" cy="20.5" r="5.4" fill="#334155" stroke="#cbd5e1" stroke-width="1.2"/><path d="M20.4 19.6C22 18.2 24.4 18.2 26 19.6" fill="none" stroke="#94a3b8" stroke-width="1.3" stroke-linecap="round"/><line x1="20" y1="23.3" x2="26.4" y2="17.7" stroke="#f87171" stroke-width="1.6" stroke-linecap="round"/>`);
    case "night_interrupted":
      return lampHead("#38bdf8", "#bae6fd",
        `<path d="M18.2 11L15.8 19H21V11Z" fill="#38bdf8" opacity=".45"/>`,
        `<circle cx="23.2" cy="20.5" r="5.2" fill="#0284c7" stroke="#fff" stroke-width="1.2"/><path d="M21.7 18.4V22.6M24.7 18.4V22.6" stroke="#fff" stroke-width="1.6" stroke-linecap="round"/>`);
    case "patrol_pending":
      return lampHead("#22d3ee", "#a5f3fc", "",
        `<circle cx="23.2" cy="20.5" r="5.1" fill="#0891b2" stroke="#fff" stroke-width="1.2"/><path d="M23.2 17.9V20.6L25 21.8" fill="none" stroke="#fff" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>`);
    case "daytime_off":
      return lampHead("#60a5fa", "#93c5fd", "",
        `<circle cx="23.2" cy="20.5" r="5" fill="#1e3a8a" stroke="#93c5fd" stroke-width="1.1"/><circle cx="23.2" cy="20.5" r="2" fill="#fde047"/>`);
    case "unmonitored":
      return lampHead("#94a3b8", "#64748b", "",
        `<circle cx="23.2" cy="20.5" r="5.2" fill="#475569" stroke="#cbd5e1" stroke-width="1.1" stroke-dasharray="2 1.5"/><text x="23.2" y="23.1" text-anchor="middle" fill="#f8fafc" font-size="7.5" font-weight="800">?</text>`);
  }
}

export function poleFarIconSvg(kind: PoleVisualKind, size = 20): string {
  switch (kind) {
    case "lit":
      return `<svg width="${size}" height="${size}" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="8.5" fill="#10b981" opacity=".25"/><circle cx="10" cy="10" r="5.2" fill="#10b981" stroke="#fff" stroke-width="1.6"/></svg>`;
    case "lit_alarm":
      return `<svg width="${size}" height="${size}" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="6.8" fill="#f97316" stroke="#fff" stroke-width="1.6"/><circle cx="10" cy="10" r="2.6" fill="#fef08a"/></svg>`;
    case "unlit":
      return `<svg width="${size}" height="${size}" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="6.8" fill="#dc2626" stroke="#fff" stroke-width="1.6"/><path d="M7.5 7.5L12.5 12.5M12.5 7.5L7.5 12.5" stroke="#fff" stroke-width="1.7" stroke-linecap="round"/></svg>`;
    case "controller_offline":
      return `<svg width="${size}" height="${size}" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="6.4" fill="#475569" stroke="#fff" stroke-width="1.6"/><line x1="6.4" y1="13.6" x2="13.6" y2="6.4" stroke="#fca5a5" stroke-width="1.8" stroke-linecap="round"/></svg>`;
    case "night_interrupted":
      return `<svg width="${size}" height="${size}" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="6.2" fill="#0f172a" stroke="#38bdf8" stroke-width="1.8" stroke-dasharray="9 3"/><path d="M10 3.8A6.2 6.2 0 0 0 10 16.2Z" fill="#0284c7"/></svg>`;
    case "patrol_pending":
      return `<svg width="${size}" height="${size}" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="7.8" fill="#06b6d4" opacity=".22"/><circle cx="10" cy="10" r="5.4" fill="#cffafe" stroke="#0891b2" stroke-width="1.8"/><circle cx="10" cy="10" r="2.1" fill="#0891b2"/></svg>`;
    case "daytime_off":
      return `<svg width="${size}" height="${size}" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="5.5" fill="#e0f2fe" stroke="#0284c7" stroke-width="1.8"/><circle cx="10" cy="10" r="2.1" fill="#0284c7"/></svg>`;
    case "unmonitored":
      return `<svg width="${size}" height="${size}" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="5.5" fill="rgba(148,163,184,0.28)" stroke="#64748b" stroke-width="1.6" stroke-dasharray="2.5 2"/></svg>`;
  }
}

// Same 20-unit geometry as the far legend. Leaflet supplies the marker radius in CSS pixels.
export function drawPoleFarSymbol(
  ctx: CanvasRenderingContext2D, x: number, y: number, r: number, kind: PoleVisualKind, strokeColor: string,
) {
  ctx.save();
  ctx.translate(x, y);
  ctx.scale(r / 5.2, r / 5.2);
  ctx.lineCap = "round";
  ctx.lineWidth = 1.6;
  ctx.strokeStyle = strokeColor;
  const disc = (radius: number, fill: string, outline = true) => {
    ctx.beginPath();
    ctx.arc(0, 0, radius, 0, 2 * Math.PI);
    ctx.fillStyle = fill;
    ctx.fill();
    if (outline) ctx.stroke();
  };
  switch (kind) {
    case "lit":
      disc(8.5, "rgba(16,185,129,.25)", false);
      disc(5.2, "#10b981");
      break;
    case "lit_alarm":
      disc(6.8, "#f97316");
      disc(2.6, "#fef08a", false);
      break;
    case "unlit":
    case "controller_offline": {
      const dark = kind === "unlit";
      disc(dark ? 6.8 : 6.4, dark ? "#dc2626" : "#475569");
      ctx.beginPath();
      ctx.strokeStyle = dark ? "#fff" : "#fca5a5";
      ctx.lineWidth = dark ? 1.7 : 1.8;
      const d = dark ? 2.5 : 3.6;
      ctx.moveTo(-d, d);
      ctx.lineTo(d, -d);
      if (dark) {
        ctx.moveTo(-d, -d);
        ctx.lineTo(d, d);
      }
      ctx.stroke();
      break;
    }
    case "night_interrupted":
      ctx.lineWidth = 1.8;
      ctx.lineCap = "butt";
      ctx.strokeStyle = "#38bdf8";
      ctx.setLineDash([9, 3]);
      disc(6.2, "#0f172a");
      ctx.fillStyle = "#0284c7";
      ctx.beginPath();
      ctx.arc(0, 0, 6.2, Math.PI / 2, 1.5 * Math.PI);
      ctx.fill();
      break;
    case "patrol_pending":
      disc(7.8, "rgba(6,182,212,.22)", false);
      ctx.lineWidth = 1.8;
      ctx.strokeStyle = "#0891b2";
      disc(5.4, "#cffafe");
      disc(2.1, "#0891b2", false);
      break;
    case "daytime_off":
      ctx.lineWidth = 1.8;
      ctx.strokeStyle = "#0284c7";
      disc(5.5, "#e0f2fe");
      disc(2.1, "#0284c7", false);
      break;
    case "unmonitored":
      ctx.lineCap = "butt";
      ctx.strokeStyle = "#64748b";
      ctx.setLineDash([2.5, 2]);
      disc(5.5, "rgba(148,163,184,.28)");
      break;
  }
  ctx.restore();
}
