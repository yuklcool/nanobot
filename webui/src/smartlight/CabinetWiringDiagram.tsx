import { useState } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { balanceText, currentText, type CabinetWiring, type CanvasCabinetNode, type WiringRelay } from "./types";

const PHASE_COLOR = { A: "#d59b12", B: "#059669", C: "#e05260" } as const;

function value(n: number | undefined, unit: string, digits = 2) {
  return n === undefined ? "暂无" : n.toFixed(digits) + unit;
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
        <span>分时段额定</span>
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

export function CabinetWiringDiagram({ replayLabel, cabinet, selectedPole, selection, onSelect, loading, configure }: {
  replayLabel?: string;
  configure?: () => void;
  cabinet: CanvasCabinetNode;
  selectedPole?: string;
  selection: WiringSelection | null;
  onSelect: (selection: WiringSelection | null) => void;
  loading: boolean;
}) {
  const [expanded, setExpanded] = useState("");
  const wiring = cabinet.wiring;
  if (!wiring) return null;
  const code = cabinet.cabinet_code || cabinet.rtu_code;
  const name = cabinet.name.startsWith(code) ? cabinet.name : code + " " + cabinet.name;
  const count = wiring.relays.reduce((n, r) => n + r.circuits.length, 0);
  const folded = new Set(wiring.relays.flatMap(r => r.circuits.filter(c =>
    !c.pole_count && !c.lamp_count && !c.alarm && !c.alarm_labels?.length
    && c.current_a != null && c.current_a >= 0 && c.current_a <= 0.35 && (c.peak_a ?? 0) <= 0.35
    && !(selection?.relay === r.relay_no && (!selection.circuit ||
      (selection.circuit === c.circuit_no && selection.phase === c.phase))))));
  const showAll = expanded === cabinet.rtu_code;
  const warning = wiring.status === "偏高" || wiring.status.includes("缺相") || wiring.status.includes("待核") || wiring.status.includes("进线为零");
  const historical = cabinet.status === "offline" || cabinet.status === "disabled";
  const patrolLabel = replayLabel
    ? "满亮复盘 " + replayLabel + (cabinet.cop_date ? "，采样 " + cabinet.cop_date : "，窗口内缺测")
    : (cabinet.status === "disabled" ? "停用，以下为历史巡测 " : historical ? "离线，以下为历史巡测 " : "巡测 ")
      + (cabinet.cop_date || "时间未知");
  return (
    <section aria-label="配电箱模拟接线图" className="min-w-0 space-y-3 rounded-xl border border-border/70 bg-card p-3 text-xs tabular-nums">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h3 className="break-words text-sm font-semibold">{name} / 单箱接线图<span className="inline-block">（{wiring.relays.length} 支路，{count} 回路）</span></h3>
          <p className="mt-1 text-muted-foreground">
            {patrolLabel}
          </p>
          <p className="mt-1 font-medium">{currentText(cabinet.total_current_a, wiring.outgoing_a)}</p>
        </div>
        {!historical && <span
          title={wiring.imbalance_pct === undefined ? undefined : "各相电流与均值的最大偏差除以均值，超过 15% 提示偏高"}
          className={cn("rounded-md px-2 py-1 font-medium", warning ? "bg-orange-500/10 text-orange-800 dark:text-orange-200" : "bg-muted")}
        >
          {balanceText(wiring.status, wiring.imbalance_pct)}
        </span>}
      </header>
      <div className="flex flex-wrap gap-2">
        {configure && <Button size="sm" data-testid="circuit-open" onClick={configure} disabled={loading}>回路与未绑灯具一键配置</Button>}
        {folded.size > 0 && <Button size="sm" variant="outline" aria-expanded={showAll}
          onClick={() => setExpanded(showAll ? "" : cabinet.rtu_code)}>
          {showAll ? "收起" : "展开其余"} {folded.size} 条 0 杆空载回路
        </Button>}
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
      <div className="grid gap-y-3 [grid-template-columns:repeat(auto-fit,minmax(min(100%,206px),1fr))]">
        {wiring.relays.map((r) => {
          const isSelected = selection?.relay === r.relay_no;
          const containsPole = (codes: string[]) => !!selectedPole && codes.includes(selectedPole);
          const hasPoles = r.circuits.some((c) => c.pole_count > 0);
          const connected = r.circuits.some((c) => containsPole(c.pole_codes));
          const mismatch = r.state === "分闸" && (r.current_a ?? 0) > 0;
          const measured = r.circuits.every((c) => c.current_a !== undefined) && r.circuits.length > 0;
          const sum = r.circuits.reduce((total, c) => total + (c.current_a ?? 0), 0);
          const inconsistent = measured && r.current_a !== undefined && Math.abs(sum - r.current_a) > 0.005;
          const key = { cabinet: cabinet.rtu_code, relay: r.relay_no };
          const visible = showAll ? r.circuits : r.circuits.filter(c => !folded.has(c));
          return (
            <div key={r.relay_no} className="min-w-0">
              <div className={cn("text-muted-foreground", (isSelected || connected) && "text-primary")}>
                <Contactor relay={r} />
              </div>
              <div className="px-1">
                <button
                  type="button" disabled={loading || !hasPoles}
                  aria-pressed={isSelected && !selection?.circuit}
                  onClick={() => onSelect(isSelected && !selection?.circuit ? null : key)}
                  className={cn("w-full rounded-lg border bg-background p-2 text-left enabled:hover:border-primary disabled:cursor-not-allowed disabled:bg-muted/50 disabled:text-muted-foreground",
                    (isSelected || connected) && "border-primary bg-primary/5 ring-1 ring-inset ring-primary/30")}
                >
                  <span className="flex flex-wrap items-center justify-between gap-1 font-semibold">
                    <span>支路 {r.relay_no}{r.name && r.name !== r.relay_no ? " " + r.name.replace(/^支路\s*\d+/, "") : ""}</span>
                    <span className={r.state === "合闸" ? "text-emerald-700 dark:text-emerald-400" : "text-muted-foreground"}>
                      {r.state === "未知" ? "状态待回传" : "反馈" + r.state}
                    </span>
                  </span>
                  <span className="mt-1 flex flex-wrap gap-x-2 text-[11px]">
                    <span>负载 {value(r.current_a, " A")}</span>
                    <span>漏电 {value(r.leak_ma, " mA")}</span>
                  </span>
                  {r.protected_24h && <span className="mt-1 flex items-center gap-1 text-primary">
                    <svg viewBox="0 0 16 16" className="size-3.5" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
                      <rect x="3" y="7" width="10" height="8" rx="2" /><path d="M5 7V4a3 3 0 0 1 6 0v3M8 10v2" />
                    </svg>24h 外接电保护
                  </span>}
                  {!r.enabled && <span className="block">已停用</span>}
                  {r.alarm_labels?.map((label) => (
                    <span key={label} className="mt-1 block break-words font-medium text-destructive">{label}</span>
                  ))}
                  {mismatch && <span className="block text-orange-700 dark:text-orange-300">有电流，核对开关反馈</span>}
                  {inconsistent && <span className="block text-orange-700 dark:text-orange-300">回路合计 {sum.toFixed(2)}A，读数不符</span>}
                </button>
                {visible.map((c, index) => {
                  const pressed = isSelected && selection?.circuit === c.circuit_no && selection.phase === c.phase;
                  const linked = containsPole(c.pole_codes);
                  return (
                    <div key={c.phase + ":" + c.circuit_no} className="relative pl-4 pt-2">
                      <svg className="absolute inset-y-0 left-0 h-full w-4 text-muted-foreground" viewBox="0 0 16 60" preserveAspectRatio="none" aria-hidden="true">
                        <path d={index === visible.length - 1 ? "M7 0V34H16" : "M7 0V60M7 34H16"} fill="none" stroke="currentColor" />
                      </svg>
                      <button type="button" disabled={loading || !c.pole_count} aria-pressed={pressed}
                        aria-current={linked ? "true" : undefined}
                        className={cn("w-full rounded-md border border-border/70 p-2 text-left enabled:hover:border-primary",
                          !c.alarm && "disabled:opacity-70",
                          (pressed || linked) && "border-primary bg-primary/10")}
                        onClick={() => onSelect(pressed ? null : { ...key, circuit: c.circuit_no, phase: c.phase })}
                      >
                        <span className="flex flex-wrap items-center justify-between gap-1 font-medium">
                          <span>{c.phase && c.phase + " 相 "}回路 {c.circuit_no}</span>
                          <span className={linked ? "font-bold text-primary" : "text-muted-foreground"}>{c.pole_count} 杆</span>
                        </span>
                        {c.name && c.name !== c.circuit_no && <span className="block break-words">{c.name}</span>}
                        {!c.pole_count && (c.current_a ?? 0) > 0.35 && <span className="block text-orange-700 dark:text-orange-300">有负载，未挂杆</span>}
                        {!c.pole_count && (c.current_a ?? 0) <= 0.35 && (c.peak_a ?? 0) > 0.35 &&
                          <span className="block text-orange-700 dark:text-orange-300">未挂杆，48 小时峰值 {value(c.peak_a, "A")}</span>}
                        {c.mode && <span className="block text-emerald-700 dark:text-emerald-400" title={c.basis}>
                          {c.mode === "mute_empty" ? "空载已屏蔽" : "已整定"}（原额定 {value(c.original_a, "A")}）
                          {c.dimmed_a !== undefined && " 调光参考 " + value(c.dimmed_a, "A")}
                        </span>}
                        <span className="mt-1 flex flex-wrap gap-x-2 text-[11px] text-muted-foreground">
                          <span className="whitespace-nowrap">{historical ? "上次" : "实测"} {value(c.current_a, "A")}</span>
                          <span className="whitespace-nowrap">额定 {value(c.rated_a, "A")}</span>
                          {!!c.lamp_count && <span>{c.lamp_count} 盏</span>}
                        </span>
                        {c.alarm && (c.alarm_labels?.length ? c.alarm_labels : ["回路告警"]).map((label) => (
                          <span key={label} className="mt-1 block break-words text-[11px] font-medium leading-5 text-destructive">
                            {label.split(/(?<= \/ )/).map((part) => (
                              <span key={part} className="inline-block max-w-full whitespace-pre-wrap">{part}</span>
                            ))}
                          </span>
                        ))}
                        {linked && <span className="block font-medium text-primary">当前灯杆</span>}
                      </button>
                    </div>
                  );
                })}
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}
