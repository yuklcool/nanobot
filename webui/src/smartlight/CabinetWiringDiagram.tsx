import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { balanceText, currentText, replayTitle, type CabinetWiring, type CanvasCabinetNode, type WiringCircuit, type WiringRelay } from "./types";

const PHASE_COLOR = { A: "#d59b12", B: "#059669", C: "#e05260" } as const;

function value(n: number | undefined, unit: string, digits = 2) {
  return n === undefined ? "暂无" : n.toFixed(digits) + unit;
}

function ratingWarning(c: WiringCircuit) {
  const current = c.current_a;
  const rated = c.rated_a;
  if (current == null || current <= 0 || rated == null || rated < 0) return "";
  if (!c.pole_count && !c.lamp_count && current <= 0.35) return "";
  if (rated === 0) return "有负载，额定电流为零";
  if (current > rated) return "实测超过额定电流";
  // A dimmed load may legitimately be well below the full-power reference.
  const reference = c.dimmed_a && c.dimmed_a > 0 ? Math.min(rated, c.dimmed_a) : rated;
  return current < reference * 0.65 ? "实测电流偏低，偏差超过 35%" : "";
}

function checkRelay(r: WiringRelay) {
  // Compare the complete physical branch before filtering the displayed cards.
  const mismatch = r.state === "分闸" && (r.current_a ?? 0) > 0;
  const measured = r.circuits.length > 0 && r.circuits.every(c => c.current_a !== undefined);
  const sum = r.circuits.reduce((total, c) => total + (c.current_a ?? 0), 0);
  const inconsistent = measured && r.current_a !== undefined && Math.abs(sum - r.current_a) > 0.005;
  const abnormal = r.circuits.filter(c => mismatch || inconsistent || c.alarm || c.alarm_labels?.length
    || (!c.pole_count && Math.max(c.current_a ?? 0, c.peak_a ?? 0) > 0.35) || ratingWarning(c));
  const branchOnly = !abnormal.length && (r.alarm || !!r.alarm_labels?.length || mismatch);
  return { relay: r, sum, mismatch, inconsistent, abnormal, branchOnly };
}

function Contactor({ relay }: { relay: WiringRelay }) {
  const phases = new Set(relay.circuits.map((c) => c.phase));
  return (
    <svg className="h-20 w-full" aria-hidden="true">
      {Object.entries(PHASE_COLOR).map(([phase, color], i) => (
        <line key={phase} x1="0" x2="100%" y1={6 + i * 9} y2={6 + i * 9} stroke={color} strokeWidth="1.75" />
      ))}
      <svg viewBox="24 0 120 80">
        {Object.entries(PHASE_COLOR).map(([phase, color], index) => {
          if (!phases.has(phase)) return null;
          const x = 74 + index * 10;
          const y = 6 + index * 9;
          return (
            <g key={phase} stroke={color} strokeWidth="1.75">
              <circle cx={x} cy={y} r="2" fill={color} />
              <path d={`M${x} ${y}V37`} />
            </g>
          );
        })}
        <g stroke="currentColor" strokeWidth="1.8" fill="none" strokeLinecap="round">
          <rect x="62" y="37" width="44" height="35" rx="6" strokeDasharray="2 4" opacity="0.45" />
          <path d="M84 37v6 M84 66v13" />
          <circle cx="84" cy="45" r="2" /><circle cx="84" cy="64" r="2" />
          {relay.state === "合闸" ? <path d="M84 47V62" /> : relay.state === "分闸"
            ? <path d="M84 62L71 48" /> : <path strokeDasharray="2 4" d="M84 49V61" />}
        </g>
      </svg>
    </svg>
  );
}

function RatingPeriods({ wiring }: { wiring: CabinetWiring }) {
  const periods = wiring.rating_periods ?? [];
  const selected = periods.filter((p) => p.matched);
  return (
    <details className="rounded-lg border border-border/60 bg-muted/20 px-2.5 py-2">
      <summary className="cursor-pointer font-medium text-primary">
        <span>分时段额定电流标准</span>
        <span className="ml-2 inline-block text-foreground">
          {selected.length === 1 ? "本次巡测 " + selected[0]!.label : "巡测时段待核"}
        </span>
      </summary>
      <p className="my-2 text-muted-foreground">回路号与额定电流，仅列非零值</p>
      <div className="grid gap-2 [grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr))]">
        {periods.map(({ label, ratings, matched }, index) => {
          const values = Object.entries(ratings).filter(([, amps]) => amps > 0);
          return (
            <div key={index} className={cn("rounded-md border p-2", matched && selected.length === 1 && "border-primary bg-primary/5")}>
              <strong>{label}</strong>
              <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 tabular-nums">
                {values.length ? values.map(([number, amps]) => (
                  <span className="whitespace-nowrap" key={number}>
                    <span className="text-muted-foreground">{number}号 </span>{amps.toFixed(2)}A
                  </span>
                )) : Object.keys(ratings).length ? "全部 0A" : "基准待核"}
              </div>
            </div>
          );
        })}
      </div>
    </details>
  );
}

export type WiringSelection = { cabinet: string; relay: string; circuit?: string; phase?: string };

export interface WiringRoadScope {
  roadName: string;
  roadPoleCodes: ReadonlySet<string>;
  cabinetRoadPoleCount: number;
}

export function CabinetWiringDiagram({
  replayLabel,
  today,
  cabinet,
  selectedPole,
  selection,
  onSelect,
  loading,
  configure,
  roadScope,
  onSwitchToCabinetScope,
}: {
  replayLabel?: string;
  today?: string;
  configure?: () => void;
  cabinet: CanvasCabinetNode;
  selectedPole?: string;
  selection: WiringSelection | null;
  onSelect: (selection: WiringSelection | null) => void;
  loading: boolean;
  roadScope?: WiringRoadScope;
  onSwitchToCabinetScope?: (selection?: WiringSelection | null) => void;
}) {
  const [expanded, setExpanded] = useState("");
  const [filter, setFilter] = useState<"all" | "alarm" | "abnormal">("all");
  const wiring = cabinet.wiring;
  const checks = wiring?.relays.map(checkRelay) ?? [];
  const alarmRelays = checks.filter(({ relay }) => relay.alarm || relay.circuits.some(c => c.alarm));
  const abnormalRelays = checks.filter(row => row.abnormal.length || row.branchOnly);
  const abnormalCount = abnormalRelays.reduce((n, row) => n + (row.abnormal.length || 1), 0);
  const hasAlarms = alarmRelays.length > 0;
  const alarmOnly = filter === "alarm" && hasAlarms;
  const abnormalOnly = filter === "abnormal" && abnormalCount > 0;
  const unavailable = filter !== "all" && !alarmOnly && !abnormalOnly;
  useEffect(() => { setFilter("all"); }, [cabinet.rtu_code, unavailable]);
  if (!wiring) return null;
  const relays = abnormalOnly ? abnormalRelays : alarmOnly ? alarmRelays : checks;
  const protectedRelayCount = wiring.relays.filter(r => r.protected_24h).length;
  const code = cabinet.cabinet_code || cabinet.rtu_code;
  const name = cabinet.name.startsWith(code) ? cabinet.name : code + " " + cabinet.name;
  const count = wiring.relays.reduce((n, r) => n + r.circuits.length, 0);
  const allWiredCodes = new Set<string>();
  const inRoadWiredCodes = new Set<string>();
  for (const r of wiring.relays) {
    for (const c of r.circuits) {
      for (const pcode of c.pole_codes) {
        allWiredCodes.add(pcode);
        if (roadScope?.roadPoleCodes.has(pcode)) {
          inRoadWiredCodes.add(pcode);
        }
      }
    }
  }
  const otherWiredCount = roadScope ? allWiredCodes.size - inRoadWiredCodes.size : 0;
  const isCrossStreetRoadView = Boolean(roadScope && otherWiredCount > 0);
  const unboundRoadPoles = roadScope
    ? Math.max(0, roadScope.cabinetRoadPoleCount - inRoadWiredCodes.size)
    : 0;
  const otherStreets = isCrossStreetRoadView && roadScope
    ? (cabinet.street_breakdown ?? []).filter((b) => b.road && b.road !== roadScope.roadName && b.poles > 0)
    : [];
  const otherSummary = otherStreets.length > 0
    ? otherStreets.map((b) => `${b.road} ${b.poles} 杆`).join("、")
    : `其他路段 ${otherWiredCount} 杆`;
  const fullBoxPoles = Math.max(cabinet.total_poles ?? 0, allWiredCodes.size);

  const folded = new Set(relays.flatMap(({ relay: r }) => abnormalOnly || (alarmOnly && !r.alarm) ? [] : r.circuits.filter(c =>
    !c.pole_count && !c.lamp_count && !c.alarm && !c.alarm_labels?.length
    && c.current_a != null && c.current_a >= 0 && c.current_a <= 0.35 && (c.peak_a ?? 0) <= 0.35
    && !(selection?.relay === r.relay_no && (!selection.circuit ||
      (selection.circuit === c.circuit_no && selection.phase === c.phase))))));
  const showAll = expanded === cabinet.rtu_code;
  const warning = wiring.status === "偏高" || wiring.status.includes("缺相") || wiring.status.includes("待核") || wiring.status.includes("进线为零");
  const historical = cabinet.status === "offline" || cabinet.status === "disabled";
  const patrolLabel = replayLabel
    ? replayTitle(replayLabel, today) + " " + replayLabel + (cabinet.cop_date ? "，采样 " + cabinet.cop_date : "，该时段无数据")
    : (cabinet.status === "disabled" ? "停用，以下为历史巡测 " : historical ? "离线，以下为历史巡测 " : "巡测 ")
      + (cabinet.cop_date || "时间未知");
  const singleRelayHorizontal = relays.length === 1;
  return (
    <section aria-label="配电箱模拟接线图" className="sl-card min-w-0 space-y-3 rounded-xl p-3.5 text-xs tabular-nums sm:p-4">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h3 className="break-words text-sm font-semibold">{name} / 单箱接线图<span className="inline-block">（{wiring.relays.length} 支路，{count} 回路）</span></h3>
          <p className="mt-1 text-muted-foreground">
            {patrolLabel}
          </p>
          <p className="mt-1 font-medium">{currentText(cabinet.total_current_a, wiring.outgoing_a)}</p>
        </div>
        {!historical && <span
          title={wiring.imbalance_pct === undefined ? undefined : "三相电流相差超过 15% 时提示负载不均衡"}
          className={cn("rounded-md px-2 py-1 font-medium", warning ? "bg-orange-500/10 text-orange-800 dark:text-orange-200" : "bg-muted")}
        >
          {balanceText(wiring.status, wiring.imbalance_pct)}
        </span>}
      </header>
      {isCrossStreetRoadView && roadScope && (
        <p
          data-testid="wiring-cross-street-note"
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-primary/30 bg-primary/5 px-2.5 py-1.5 text-xs text-foreground"
        >
          <span>
            当前按「{roadScope.roadName}」查看：本箱回路在本路挂接{" "}
            <strong className="font-semibold text-primary">{inRoadWiredCodes.size} 杆</strong>
            （全箱物理回路共 {allWiredCodes.size} 杆，另含{otherSummary}）；回路实测与额定电流按物理全回路计量。
            {unboundRoadPoles > 0 ? `本路另有 ${unboundRoadPoles} 杆未绑回路。` : ""}
          </span>
          {onSwitchToCabinetScope && (
            <button
              type="button"
              data-testid="wiring-switch-full-cabinet"
              onClick={() => onSwitchToCabinetScope(null)}
              className="shrink-0 font-semibold text-primary underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
            >
              切换全箱 {fullBoxPoles} 杆视角 →
            </button>
          )}
        </p>
      )}
      {!isCrossStreetRoadView && roadScope && unboundRoadPoles > 0 && (
        <p className="rounded-lg border border-border/70 bg-muted/30 px-2.5 py-1.5 text-xs text-muted-foreground">
          台账提示：本箱在「{roadScope.roadName}」共 {roadScope.cabinetRoadPoleCount} 杆，其中已绑定供电回路{" "}
          {inRoadWiredCodes.size} 杆，另有 {unboundRoadPoles} 杆未绑定具体回路。
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        {configure && <Button size="sm" data-testid="circuit-open" onClick={configure} disabled={loading}>管理回路与未绑定灯杆</Button>}
        {hasAlarms && <Button type="button" size="sm" variant="outline" data-testid="wiring-alarm-only"
          aria-pressed={alarmOnly} onClick={() => setFilter(alarmOnly ? "all" : "alarm")}
          className="h-auto max-w-full whitespace-normal py-1.5 aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-blue-800 dark:aria-pressed:text-blue-200">
          仅看告警支路/回路 ({alarmRelays.length} 支路)
        </Button>}
        {abnormalCount > 0 && <Button type="button" size="sm" variant="outline" data-testid="wiring-abnormal-only"
          aria-pressed={abnormalOnly} onClick={() => setFilter(abnormalOnly ? "all" : "abnormal")}
          title="支路异常未定位到具体回路时，该支路计为一项"
          className="h-auto py-1.5 aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-primary">
          只看异常回路（{abnormalCount}）
        </Button>}
        {folded.size > 0 && <Button size="sm" variant="outline" aria-expanded={showAll}
          onClick={() => setExpanded(showAll ? "" : cabinet.rtu_code)}>
          {showAll ? "收起" : "展开其余"} {folded.size} 条 0 杆空载回路
        </Button>}
        {protectedRelayCount > 0 && <span className="ml-auto rounded-full bg-primary/10 px-2.5 py-1 font-medium text-blue-800 dark:text-blue-200">
          含 {protectedRelayCount} 路 24小时常通电保护
        </span>}
      </div>
      {wiring.time_based_rating && <RatingPeriods wiring={wiring} />}
      <div className="grid grid-cols-3 gap-1.5">
        {wiring.phases.map((p) => (
          <div key={p.name} className="min-w-0 rounded-lg border border-border/60 bg-muted/25 px-2 py-2">
            <div className="flex flex-wrap items-center gap-x-2 font-semibold">
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full" style={{ backgroundColor: PHASE_COLOR[p.name as keyof typeof PHASE_COLOR] }} />
                {p.name} 相
              </span>
              <span>{value(p.voltage_v, " V", 1)}</span>
            </div>
            <div className="mt-1 flex flex-wrap justify-between gap-x-1 text-[11px]">
              <span>{value(p.current_a, " A")}</span>
              <span className="text-muted-foreground">功率因数 {value(p.power_factor, "")}</span>
            </div>
          </div>
        ))}
      </div>
      {wiring.relays.length === 0 && <p className="text-muted-foreground">暂无支路接线记录</p>}
      <div className={cn(!singleRelayHorizontal && "grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr))]")}>
        {relays.map(({ relay: r, sum, mismatch, inconsistent, abnormal }) => {
          const isSelected = selection?.relay === r.relay_no;
          const containsPole = (codes: string[]) => !!selectedPole && codes.includes(selectedPole);
          const hasPoles = r.circuits.some((c) => c.pole_count > 0);
          const relayWiredCodes = new Set(r.circuits.flatMap((c) => c.pole_codes));
          const relayRoadPoles = roadScope
            ? [...relayWiredCodes].filter((pcode) => roadScope.roadPoleCodes.has(pcode)).length
            : relayWiredCodes.size;
          const relayOtherOnly = isCrossStreetRoadView && relayRoadPoles === 0 && relayWiredCodes.size > 0;
          const connected = r.circuits.some((c) => containsPole(c.pole_codes));
          const key = { cabinet: cabinet.rtu_code, relay: r.relay_no };
          const visible = abnormalOnly ? abnormal : alarmOnly && !r.alarm ? r.circuits.filter(c => c.alarm)
            : showAll ? r.circuits : r.circuits.filter(c => !folded.has(c));
          const relayButton = (
            <button
              type="button" disabled={loading || !hasPoles}
              aria-pressed={isSelected && !selection?.circuit}
              onClick={() => {
                if (relayOtherOnly && onSwitchToCabinetScope) {
                  onSwitchToCabinetScope(key);
                  return;
                }
                onSelect(isSelected && !selection?.circuit ? null : key);
              }}
              className={cn(
                "w-full rounded-xl border border-border border-l-4 bg-muted/35 p-3 text-left transition-colors enabled:hover:border-primary disabled:cursor-not-allowed disabled:bg-muted/50 disabled:text-muted-foreground",
                mismatch ? "border-l-orange-500" : "border-l-primary",
                relayOtherOnly && !r.alarm && !mismatch && "border-dashed border-l-muted-foreground bg-muted/25 text-muted-foreground",
                (isSelected || connected) && "border-primary bg-primary/10 ring-1 ring-inset ring-primary/30",
              )}
            >
              <span className="flex flex-wrap items-center justify-between gap-1 font-bold text-foreground">
                <span>支路 {r.relay_no}{r.name && r.name !== r.relay_no ? " " + r.name.replace(/^支路\s*\d+/, "") : ""}</span>
                <span className={cn(
                  "rounded px-1.5 py-0.5 text-[11px] font-semibold",
                  r.state === "合闸"
                    ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                    : mismatch
                      ? "bg-orange-500/15 text-orange-800 dark:text-orange-300"
                      : "bg-card text-muted-foreground",
                )}>
                  {r.state === "未知" ? "状态待回传" : "已" + r.state}
                </span>
              </span>
              <span className="mt-1.5 flex flex-wrap gap-x-3 text-[11px] text-muted-foreground">
                <span>负载 <strong className="text-foreground">{value(r.current_a, " A")}</strong></span>
                <span>漏电 <strong className="text-foreground">{value(r.leak_ma, " mA")}</strong></span>
              </span>
              {relayOtherOnly && (
                <span className="mt-1 block text-[11px] text-muted-foreground">
                  本路 0 杆（其他路段 {relayWiredCodes.size} 杆）
                </span>
              )}
              {r.protected_24h && <span className="mt-1.5 flex items-center gap-1 font-medium text-primary">
                <svg viewBox="0 0 16 16" className="size-3.5" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
                  <rect x="3" y="7" width="10" height="8" rx="2" /><path d="M5 7V4a3 3 0 0 1 6 0v3M8 10v2" />
                </svg>24小时常通电保护
              </span>}
              {!r.enabled && <span className="mt-1 block font-medium text-muted-foreground">已停用</span>}
              {r.alarm_labels?.map((label) => (
                <span key={label} className="mt-1 block break-words font-semibold text-destructive">{label}</span>
              ))}
              {mismatch && <span className="mt-1 block text-orange-700 dark:text-orange-300">有电流，核对开关反馈</span>}
              {inconsistent && <span className="mt-1 block text-orange-700 dark:text-orange-300">回路合计 {sum.toFixed(2)}A，读数不符</span>}
            </button>
          );

          const renderCircuitCard = (c: (typeof visible)[number], index: number) => {
            const pressed = isSelected && selection?.circuit === c.circuit_no && selection.phase === c.phase;
            const linked = containsPole(c.pole_codes);
            const deviation = ratingWarning(c);
            const roadPoles = isCrossStreetRoadView && roadScope
              ? c.pole_codes.filter((pcode) => roadScope.roadPoleCodes.has(pcode)).length
              : c.pole_count;
            const otherPoles = isCrossStreetRoadView ? c.pole_count - roadPoles : 0;
            const otherOnly = isCrossStreetRoadView && roadPoles === 0 && otherPoles > 0;
            const hasPoleLampsMap = Boolean(c.pole_lamps && Object.keys(c.pole_lamps).length > 0);
            const roadLamps = isCrossStreetRoadView && roadScope && hasPoleLampsMap
              ? c.pole_codes.reduce((acc, pcode) => (
                  roadScope.roadPoleCodes.has(pcode) ? acc + (c.pole_lamps?.[pcode] ?? 0) : acc
                ), 0)
              : undefined;
            const nextCircuitSelection = { ...key, circuit: c.circuit_no, phase: c.phase };
            const phaseColor = PHASE_COLOR[c.phase as keyof typeof PHASE_COLOR];
            const cardBtn = (
              <button type="button" disabled={loading || !c.pole_count} aria-pressed={pressed}
                aria-current={linked ? "true" : undefined}
                className={cn(
                  "flex h-full w-full flex-col justify-between rounded-xl border border-border bg-card p-2.5 text-left transition-all enabled:hover:border-primary enabled:hover:shadow-sm",
                  !c.alarm && "disabled:bg-muted/25 disabled:opacity-80",
                  otherOnly && !c.alarm && "border-dashed bg-muted/25 text-muted-foreground",
                  (pressed || linked) && "border-primary bg-primary/10 ring-1 ring-inset ring-primary/30",
                )}
                onClick={() => {
                  if (otherOnly && onSwitchToCabinetScope) {
                    onSwitchToCabinetScope(nextCircuitSelection);
                    return;
                  }
                  onSelect(pressed ? null : nextCircuitSelection);
                }}
              >
                <div className="w-full space-y-1">
                  <span className="flex flex-wrap items-center justify-between gap-1 font-semibold">
                    <span className="inline-flex items-center gap-1.5">
                      {phaseColor && <span className="h-2 w-2 shrink-0 rounded-full" style={{ backgroundColor: phaseColor }} aria-hidden />}
                      <span>{c.phase && c.phase + " 相 "}回路 {c.circuit_no}</span>
                    </span>
                    {!isCrossStreetRoadView || c.pole_count === 0 ? (
                      <span className={cn("rounded px-1.5 py-0.5 text-[11px]", linked ? "bg-primary/15 font-bold text-primary" : "bg-muted text-muted-foreground")}>{c.pole_count} 杆</span>
                    ) : roadPoles > 0 && otherPoles > 0 ? (
                      <span className="inline-flex flex-wrap items-center gap-1">
                        <span className={cn("rounded bg-primary/10 px-1.5 py-0.5 text-[11px] font-bold text-primary", linked && "ring-1 ring-primary")}>
                          本路 {roadPoles} 杆
                        </span>
                        <span className="font-normal text-muted-foreground">
                          （全回路 {c.pole_count} 杆）
                        </span>
                      </span>
                    ) : roadPoles > 0 ? (
                      <span className="rounded bg-primary/10 px-1.5 py-0.5 text-[11px] font-bold text-primary">
                        本路 {roadPoles} 杆
                      </span>
                    ) : (
                      <span className="font-normal text-muted-foreground">
                        本路 0 杆（其他路段 {otherPoles} 杆）
                      </span>
                    )}
                  </span>
                  {c.name && c.name !== c.circuit_no && <span className="block break-words text-muted-foreground">{c.name}</span>}
                  {!c.pole_count && (c.current_a ?? 0) > 0.35 && <span className="block text-orange-700 dark:text-orange-300">有负载，未绑定灯杆</span>}
                  {!c.pole_count && (c.current_a ?? 0) <= 0.35 && (c.peak_a ?? 0) > 0.35 &&
                    <span className="block text-orange-700 dark:text-orange-300">未绑定灯杆，48 小时峰值 {value(c.peak_a, "A")}</span>}
                  {deviation && <span className="block text-orange-700 dark:text-orange-300">{deviation}</span>}
                  {c.mode && <span className="block text-emerald-700 dark:text-emerald-400" title={c.basis}>
                    {c.mode === "mute_empty" ? "空回路已免告警" : "额定电流已校准"}（原额定 {value(c.original_a, "A")}）
                    {c.dimmed_a !== undefined && " 调光参考 " + value(c.dimmed_a, "A")}
                  </span>}
                </div>

                <div className="mt-2 w-full border-t border-border/60 pt-1.5">
                  <span className="flex flex-wrap justify-between gap-x-2 gap-y-0.5 text-[11px] text-muted-foreground">
                    <span className="whitespace-nowrap">{historical ? "上次" : "实测"} {value(c.current_a, "A")}</span>
                    <span className="whitespace-nowrap">额定 {value(c.rated_a, "A")}</span>
                    {!!c.lamp_count && (
                      <span>
                        {!isCrossStreetRoadView
                          ? `${c.lamp_count} 盏`
                          : roadPoles > 0 && otherPoles > 0
                            ? roadLamps !== undefined
                              ? `本路 ${roadLamps} 盏 / 全回路 ${c.lamp_count} 盏`
                              : `全回路 ${c.lamp_count} 盏`
                            : roadPoles > 0
                              ? `本路 ${roadLamps ?? c.lamp_count} 盏`
                              : `其他路段 ${c.lamp_count} 盏`}
                      </span>
                    )}
                  </span>
                  {otherOnly && onSwitchToCabinetScope && (
                    <span className="mt-1 block text-[11px] font-semibold text-primary">
                      灯杆在其他路段，点击查看全箱 →
                    </span>
                  )}
                  {(c.alarm || !!c.alarm_labels?.length) && (c.alarm_labels?.length ? c.alarm_labels : ["回路告警"]).map((label) => (
                    <span key={label} className="mt-1 block break-words text-[11px] font-semibold leading-5 text-destructive">
                      {label.split(/(?<= \/ )/).map((part) => (
                        <span key={part} className="inline-block max-w-full whitespace-pre-wrap">{part}</span>
                      ))}
                    </span>
                  ))}
                  {linked && <span className="mt-1 block font-semibold text-primary">当前灯杆</span>}
                </div>
              </button>
            );
            if (singleRelayHorizontal) {
              return <div key={c.phase + ":" + c.circuit_no} className="min-w-0">{cardBtn}</div>;
            }
            return (
              <div key={c.phase + ":" + c.circuit_no} className="relative pl-4 pt-2">
                <svg className="absolute inset-y-0 left-0 h-full w-4 text-muted-foreground/70" viewBox="0 0 16 60" preserveAspectRatio="none" aria-hidden="true">
                  <path d={index === visible.length - 1 ? "M7 0V34H16" : "M7 0V60M7 34H16"} fill="none" stroke="currentColor" />
                </svg>
                {cardBtn}
              </div>
            );
          };

          if (singleRelayHorizontal) {
            return (
              <div key={r.relay_no} className="min-w-0 space-y-1">
                <div className={cn("text-muted-foreground", (isSelected || connected) && "text-primary")}>
                  <Contactor relay={r} />
                </div>
                <div className="sl-single-relay-layout">
                  <div className="min-w-0">{relayButton}</div>
                  <div className="sl-single-relay-circuits">
                    {visible.map((c, index) => renderCircuitCard(c, index))}
                  </div>
                </div>
              </div>
            );
          }

          return (
            <div key={r.relay_no} className="min-w-0">
              <div className={cn("text-muted-foreground", (isSelected || connected) && "text-primary")}>
                <Contactor relay={r} />
              </div>
              <div className="px-0.5">
                {relayButton}
                {visible.map((c, index) => renderCircuitCard(c, index))}
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}
