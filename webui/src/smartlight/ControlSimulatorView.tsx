import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { MessageSquare, RotateCcw, ShieldAlert, ShieldCheck } from "@/icons";
import { Button } from "@/components/ui/button";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import type {
  CanvasControlActResponse,
  CanvasControlProposal,
  CanvasControlResult,
  CanvasControlSimResponse,
  SmartLightCanvasFocusTarget,
} from "./types";

type ControlStage =
  | { kind: "draft" }
  | { kind: "prepared"; proposal: CanvasControlProposal }
  | { kind: "applied"; result: CanvasControlResult; rehearsal: boolean };

function encodeTargetKey(targetType: "street" | "pole", value: string): string {
  return `${targetType}:${value}`;
}

function decodeTargetKey(encoded: string): { targetType: "street" | "pole"; value: string } {
  if (encoded.startsWith("pole:")) {
    return { targetType: "pole", value: encoded.slice(5) };
  }
  if (encoded.startsWith("street:")) {
    return { targetType: "street", value: encoded.slice(7) };
  }
  return { targetType: "street", value: encoded };
}

export function ControlSimulatorView({
  data,
  loading,
  focus,
  focusSeq,
  onSimulate,
  onControlAct,
  onSendPrompt,
}: {
  data: CanvasControlSimResponse | null;
  loading: boolean;
  focus: SmartLightCanvasFocusTarget | null;
  focusSeq: number;
  onSimulate: (params: {
    target_type: "street" | "pole";
    target: string;
    main_enabled: boolean;
    main_dimming: number;
    aux_enabled: boolean;
    aux_dimming: number;
  }) => void;
  onControlAct: (params: {
    step: "prepare" | "confirm" | "revert";
    operation_id?: string;
    target_type: "street" | "pole";
    target: string;
    main_enabled: boolean;
    main_dimming: number;
    aux_enabled: boolean;
    aux_dimming: number;
  }) => Promise<CanvasControlActResponse>;
  onSendPrompt: (prompt: string) => void;
}) {
  const beginAttempt = useToastAttempt("smartlight-control-act");
  const [targetType, setTargetType] = useState<"street" | "pole">("street");
  const [targetValue, setTargetValue] = useState<string>("");
  const [mainEnabled, setMainEnabled] = useState<boolean>(true);
  const [mainDimming, setMainDimming] = useState<number>(100);
  const [auxEnabled, setAuxEnabled] = useState<boolean>(true);
  const [auxDimming, setAuxDimming] = useState<number>(50);
  const [stage, setStage] = useState<ControlStage>({ kind: "draft" });
  const [busyStep, setBusyStep] = useState<"prepare" | "confirm" | "revert" | null>(null);
  const debounceTimer = useRef<number | null>(null);
  const pendingAct = useRef(false);

  useEffect(() => {
    if (!data) return;
    if (!targetValue && data.selected_target.target) {
      setTargetType(data.selected_target.target_type);
      setTargetValue(data.selected_target.target);
    }
  }, [data, targetValue]);

  useEffect(() => {
    if (!focus) return;
    const nextType = focus.target_type ?? (focus.pole_code ? "pole" : "street");
    const nextTarget = focus.target ?? focus.pole_code ?? focus.road ?? "";
    const nextMainEn = focus.main_enabled ?? mainEnabled;
    const nextMainDim = focus.main_dimming ?? mainDimming;
    const nextAuxEn = focus.aux_enabled ?? auxEnabled;
    const nextAuxDim = focus.aux_dimming ?? auxDimming;
    if (nextTarget) {
      setTargetType(nextType);
      setTargetValue(nextTarget);
      setMainEnabled(nextMainEn);
      setMainDimming(nextMainDim);
      setAuxEnabled(nextAuxEn);
      setAuxDimming(nextAuxDim);
      setStage({ kind: "draft" });
      onSimulate({
        target_type: nextType,
        target: nextTarget,
        main_enabled: nextMainEn,
        main_dimming: nextMainDim,
        aux_enabled: nextAuxEn,
        aux_dimming: nextAuxDim,
      });
    }
  }, [focusSeq]);

  useEffect(
    () => () => {
      if (debounceTimer.current !== null) {
        window.clearTimeout(debounceTimer.current);
      }
    },
    [],
  );

  function scheduleSimulate(next: {
    target_type: "street" | "pole";
    target: string;
    main_enabled: boolean;
    main_dimming: number;
    aux_enabled: boolean;
    aux_dimming: number;
  }, immediate = false) {
    if (!next.target) return;
    if (debounceTimer.current !== null) {
      window.clearTimeout(debounceTimer.current);
      debounceTimer.current = null;
    }
    if (immediate) {
      onSimulate(next);
      return;
    }
    debounceTimer.current = window.setTimeout(() => {
      debounceTimer.current = null;
      onSimulate(next);
    }, 150);
  }

  const targetOptions = useMemo(() => {
    const base = [...(data?.targets ?? [])];
    const activeVal = targetValue || data?.selected_target.target || "";
    const activeType = targetValue ? targetType : (data?.selected_target.target_type ?? "street");
    if (activeVal && !base.some((opt) => opt.target_type === activeType && opt.value === activeVal)) {
      base.unshift({
        target_type: activeType,
        value: activeVal,
        label: `${activeType === "pole" ? "单杆" : "道路"}：${activeVal}`,
        poles: data?.selected_target.poles ?? 1,
        lamps: (data?.selected_target.main_lamps ?? 0) + (data?.selected_target.aux_lamps ?? 0),
      });
    }
    return base;
  }, [data, targetType, targetValue]);

  const effectiveTarget = targetValue || data?.selected_target.target || "";
  const sel = data?.selected_target;
  const affectedLamps = (mainEnabled ? (sel?.main_lamps ?? 0) : 0) + (auxEnabled ? (sel?.aux_lamps ?? 0) : 0);

  async function runStep(step: "prepare" | "confirm" | "revert", operationId?: string) {
    if (pendingAct.current || !effectiveTarget) return;
    pendingAct.current = true;
    setBusyStep(step);
    const attempt = beginAttempt();
    try {
      const response = await onControlAct({
        step,
        ...(operationId ? { operation_id: operationId } : {}),
        target_type: targetType,
        target: effectiveTarget,
        main_enabled: mainEnabled,
        main_dimming: mainDimming,
        aux_enabled: auxEnabled,
        aux_dimming: auxDimming,
      });
      if (!attempt.current()) return;
      if (response.stage === "prepared") {
        setStage({ kind: "prepared", proposal: response.proposal });
      } else if (response.stage === "applied") {
        setStage({ kind: "applied", result: response.result, rehearsal: response.rehearsal });
        attempt.show?.({
          tone: "success",
          message: response.rehearsal
            ? `已生成安全预演回执 ${response.result.receipt_code ?? ""}（实控开关未开启，未动现场电闸）`
            : `控灯指令已正式下发，回执 ${response.result.receipt_code ?? ""}`,
        });
      } else if (response.stage === "reverted") {
        setStage({ kind: "draft" });
        attempt.show?.({
          tone: "info",
          message: response.message || `已解除 ${effectiveTarget} 的临时控制，恢复原方案运行`,
        });
      }
    } catch (err) {
      if (!attempt.current()) return;
      attempt.show?.({
        tone: "error",
        message: err instanceof Error ? err.message : "控灯操作请求失败，请稍后重试",
      });
    } finally {
      pendingAct.current = false;
      setBusyStep(null);
    }
  }

  function handleConfirmClick(ev: MouseEvent<HTMLButtonElement>, operationId: string) {
    if (ev.detail > 1) return;
    void runStep("confirm", operationId);
  }

  const sim = data?.simulation;
  const curvePoints = useMemo(() => {
    const rawCurve = sim?.curve ?? [];
    if (rawCurve.length >= 2) return rawCurve;
    return [
      { time: sim?.sunset || "17:53", main_pct: 100, aux_pct: 100 },
      { time: "22:30", main_pct: mainEnabled ? mainDimming : 100, aux_pct: auxEnabled ? auxDimming : 100 },
      { time: sim?.sunrise || "07:15", main_pct: 0, aux_pct: 0 },
    ];
  }, [auxDimming, auxEnabled, mainDimming, mainEnabled, sim]);

  const { mainPolyline, auxPolyline } = useMemo(() => {
    const xStart = 46;
    const xEnd = 382;
    const yZero = 106;
    const yFull = 32;
    const count = Math.max(2, curvePoints.length);
    const mainPts: string[] = [];
    const auxPts: string[] = [];
    curvePoints.forEach((pt, idx) => {
      const x = Math.round(xStart + (idx / (count - 1)) * (xEnd - xStart));
      const my = Math.round(yZero - (Math.min(100, Math.max(0, pt.main_pct)) / 100) * (yZero - yFull));
      const ay = Math.round(yZero - (Math.min(100, Math.max(0, pt.aux_pct)) / 100) * (yZero - yFull));
      mainPts.push(`${x},${my}`);
      auxPts.push(`${x},${ay}`);
    });
    return { mainPolyline: mainPts.join(" "), auxPolyline: auxPts.join(" ") };
  }, [curvePoints]);

  return (
    <div className="space-y-4 p-3.5 sm:p-4" data-testid="smartlight-view-control">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-foreground">人机共驾安全控灯 &amp; 夜间分时调光仿真沙盘</h2>
          <p className="text-xs text-muted-foreground">
            双臂独立锁定防误关 / 24h外接电支路防误拉闸 / 网关两步 CAS 确认与可追溯回执
          </p>
        </div>
        <span className="rounded-lg border border-border/70 bg-muted/40 px-2.5 py-1 text-xs text-muted-foreground">
          {data?.live_control ? "实控授权已开启（确认后下发现场）" : "安全预演模式（仅写本地审计回执，不动现场电闸）"}
        </span>
      </div>

      <div className="grid grid-cols-1 gap-3 xl:grid-cols-12">
        {/* Left Column: Target Selector + Dual-Arm Sliders + Relay Lock */}
        <div className="space-y-3 rounded-xl border border-border/70 bg-muted/30 p-3 xl:col-span-6">
          <div className="space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <label htmlFor="smartlight-ctrl-target" className="text-xs font-semibold text-foreground">
                控制目标范围
              </label>
              {sel ? (
                <span className="font-mono text-[11px] text-muted-foreground">
                  {sel.poles}杆 | 主{sel.main_lamps}盏({sel.main_kw.toFixed(1)}kW) | 辅{sel.aux_lamps}盏({sel.aux_kw.toFixed(1)}kW)
                </span>
              ) : null}
            </div>
            <select
              id="smartlight-ctrl-target"
              aria-label="控制目标范围"
              value={encodeTargetKey(targetType, effectiveTarget)}
              onChange={(ev) => {
                const decoded = decodeTargetKey(ev.target.value);
                setTargetType(decoded.targetType);
                setTargetValue(decoded.value);
                setStage({ kind: "draft" });
                scheduleSimulate(
                  {
                    target_type: decoded.targetType,
                    target: decoded.value,
                    main_enabled: mainEnabled,
                    main_dimming: mainDimming,
                    aux_enabled: auxEnabled,
                    aux_dimming: auxDimming,
                  },
                  true,
                );
              }}
              className="h-8 w-full rounded-lg border border-border/80 bg-card px-2.5 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
            >
              {targetOptions.map((opt) => (
                <option
                  key={encodeTargetKey(opt.target_type, opt.value)}
                  value={encodeTargetKey(opt.target_type, opt.value)}
                >
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          {/* Dual-Arm Independent Controls */}
          <div className="space-y-2.5 rounded-lg border border-border/70 bg-card p-2.5">
            <div className="flex items-center justify-between text-xs font-medium">
              <span className="text-foreground">💡 双臂灯头独立调光</span>
              <span className="text-emerald-600 dark:text-emerald-400">✓ 未勾选灯臂保持原状防误关</span>
            </div>

            {/* Main Road Arm */}
            <div className="space-y-1">
              <div className="flex items-center justify-between text-xs">
                <label className="flex cursor-pointer items-center gap-1.5 font-medium text-foreground">
                  <input
                    type="checkbox"
                    aria-label="勾选控制主道灯"
                    checked={mainEnabled}
                    onChange={(ev) => {
                      const checked = ev.target.checked;
                      setMainEnabled(checked);
                      setStage({ kind: "draft" });
                      scheduleSimulate({
                        target_type: targetType,
                        target: effectiveTarget,
                        main_enabled: checked,
                        main_dimming: mainDimming,
                        aux_enabled: auxEnabled,
                        aux_dimming: auxDimming,
                      }, true);
                    }}
                    className="accent-primary"
                  />
                  <span>主道灯（快车道臂）</span>
                </label>
                <span className="font-mono font-semibold tabular-nums text-foreground">
                  {mainEnabled
                    ? `${mainDimming}%（${mainDimming === 0 ? "关闭" : mainDimming === 100 ? "全亮" : "调光"}）`
                    : "🔒 未勾选保持原状防误关"}
                </span>
              </div>
              <input
                type="range"
                aria-label="主道灯调光百分比"
                min={0}
                max={100}
                step={10}
                disabled={!mainEnabled}
                value={mainDimming}
                onChange={(ev) => {
                  const val = Number(ev.target.value);
                  setMainDimming(val);
                  setStage({ kind: "draft" });
                  scheduleSimulate({
                    target_type: targetType,
                    target: effectiveTarget,
                    main_enabled: mainEnabled,
                    main_dimming: val,
                    aux_enabled: auxEnabled,
                    aux_dimming: auxDimming,
                  });
                }}
                className="w-full accent-primary disabled:opacity-40"
              />
            </div>

            {/* Aux Road Arm */}
            <div className="space-y-1 border-t border-border/60 pt-2">
              <div className="flex items-center justify-between text-xs">
                <label className="flex cursor-pointer items-center gap-1.5 font-medium text-foreground">
                  <input
                    type="checkbox"
                    aria-label="勾选控制辅道灯"
                    checked={auxEnabled}
                    onChange={(ev) => {
                      const checked = ev.target.checked;
                      setAuxEnabled(checked);
                      setStage({ kind: "draft" });
                      scheduleSimulate({
                        target_type: targetType,
                        target: effectiveTarget,
                        main_enabled: mainEnabled,
                        main_dimming: mainDimming,
                        aux_enabled: checked,
                        aux_dimming: auxDimming,
                      }, true);
                    }}
                    className="accent-primary"
                  />
                  <span>辅道灯（慢车道/人行臂）</span>
                </label>
                <span className="font-mono font-semibold tabular-nums text-foreground">
                  {auxEnabled
                    ? `${auxDimming}%（${auxDimming === 0 ? "关闭" : auxDimming === 100 ? "全亮" : "下半夜节能"}）`
                    : "🔒 未勾选保持原状防误关"}
                </span>
              </div>
              <input
                type="range"
                aria-label="辅道灯调光百分比"
                min={0}
                max={100}
                step={10}
                disabled={!auxEnabled}
                value={auxDimming}
                onChange={(ev) => {
                  const val = Number(ev.target.value);
                  setAuxDimming(val);
                  setStage({ kind: "draft" });
                  scheduleSimulate({
                    target_type: targetType,
                    target: effectiveTarget,
                    main_enabled: mainEnabled,
                    main_dimming: mainDimming,
                    aux_enabled: auxEnabled,
                    aux_dimming: val,
                  });
                }}
                className="w-full accent-primary disabled:opacity-40"
              />
            </div>
          </div>

          {/* RTU Relay 24h External Power Protection */}
          <div className="space-y-2 rounded-lg border border-border/70 bg-card p-2.5">
            <div className="flex items-center justify-between text-xs font-medium">
              <span className="text-foreground">🔌 关联配电箱支路安全锁</span>
              <span className="font-mono text-[11px] text-muted-foreground">excludeExtPower=1</span>
            </div>
            {(data?.relays ?? []).length === 0 ? (
              <div className="text-xs text-muted-foreground">
                {loading ? "正在读取关联支路保护状态..." : "当前目标仅调节单灯控制器，不触碰配电箱总支路开关"}
              </div>
            ) : (
              <div className="grid grid-cols-2 gap-1.5 text-xs sm:grid-cols-3">
                {(data?.relays ?? []).slice(0, 6).map((relay) => (
                  <div
                    key={`${relay.rtu_code}-${relay.relay_no}`}
                    className={cn(
                      "rounded border px-2 py-1.5",
                      relay.protected_24h
                        ? "border-primary/40 bg-secondary/70 font-medium text-foreground"
                        : "border-border/70 bg-muted/30 text-foreground",
                    )}
                  >
                    {relay.protected_24h ? (
                      <span>🔒 支路{relay.relay_no} 24h外接电保护</span>
                    ) : (
                      <span>
                        支路{relay.relay_no} {relay.name}{" "}
                        <span className="text-emerald-600 dark:text-emerald-400">●{relay.state}</span>
                      </span>
                    )}
                  </div>
                ))}
              </div>
            )}

            {(data?.existing_plans ?? []).length > 0 ? (
              <div className="border-t border-border/50 pt-1.5 text-[11px] text-muted-foreground">
                既有自主方案：
                {(data?.existing_plans ?? []).map((p) => `《${p.plan_name}》${p.steps_summary ? `(${p.steps_summary})` : ""}`).join("；")}
              </div>
            ) : null}
          </div>
        </div>

        {/* Right Column: 24h SVG Night Curve + Savings + Two-Step Safety Gate */}
        <div className="flex flex-col justify-between space-y-3 rounded-xl border border-border/70 bg-muted/30 p-3 xl:col-span-6">
          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-1 text-xs">
              <span className="font-semibold text-foreground">
                📈 夜间功率曲线仿真（{sim?.sunset || "17:53"} 日落 → {sim?.sunrise || "07:15"} 日出）
              </span>
              <span
                data-testid="control-savings-readout"
                className="rounded bg-secondary px-2 py-0.5 font-mono font-semibold text-primary"
              >
                每晚省 {sim ? sim.nightly_saved_kwh.toFixed(1) : "0.0"} kWh | 月省{" "}
                {sim ? Math.round(sim.monthly_saved_kwh).toLocaleString() : "0"} kWh (¥
                {sim ? Math.round(sim.monthly_saved_cny).toLocaleString() : "0"})
              </span>
            </div>

            <svg
              viewBox="0 0 420 138"
              className="h-auto w-full rounded-lg border border-border/70 bg-card"
              aria-label="夜间分时调光亮度曲线"
            >
              <line x1="40" y1="106" x2="395" y2="106" stroke="hsl(var(--border))" strokeWidth="1" />
              <line x1="40" y1="69" x2="395" y2="69" stroke="hsl(var(--border))" strokeDasharray="2 3" strokeWidth="0.8" />
              <line x1="40" y1="32" x2="395" y2="32" stroke="hsl(var(--border))" strokeDasharray="3 3" strokeWidth="1" />
              <text x="8" y="36" fill="hsl(var(--muted-foreground))" fontSize="10.5">100%</text>
              <text x="12" y="73" fill="hsl(var(--muted-foreground))" fontSize="10.5">50%</text>
              <text x="16" y="109" fill="hsl(var(--muted-foreground))" fontSize="10.5">0%</text>

              {curvePoints.map((pt, idx) => {
                const count = Math.max(2, curvePoints.length);
                const x = Math.round(46 + (idx / (count - 1)) * (382 - 46));
                return (
                  <text
                    key={`${pt.time}-${idx}`}
                    x={x}
                    y="126"
                    textAnchor={idx === 0 ? "start" : idx === count - 1 ? "end" : "middle"}
                    fill="hsl(var(--muted-foreground))"
                    fontSize="10.5"
                  >
                    {pt.time}
                  </text>
                );
              })}

              <polyline
                fill="none"
                stroke="hsl(var(--primary))"
                strokeWidth="2.8"
                points={mainPolyline}
              />
              <polyline
                fill="none"
                stroke="#f97316"
                strokeWidth="2.4"
                strokeDasharray="5 3"
                points={auxPolyline}
              />

              <text x="46" y="20" fill="hsl(var(--primary))" fontSize="11" fontWeight="bold">
                主道灯 {mainEnabled ? `${mainDimming}%` : "保持原状"}
              </text>
              <text x="210" y="20" fill="#f97316" fontSize="11" fontWeight="bold">
                辅道灯 {auxEnabled ? `${auxDimming}%` : "保持原状"}
              </text>
            </svg>
          </div>

          {/* Two-Step Gateway Confirmation Box */}
          <div
            data-testid="control-confirm-gate"
            className="space-y-2.5 rounded-xl border border-primary/50 bg-card p-3"
          >
            {!mainEnabled && !auxEnabled ? (
              <p className="text-xs text-muted-foreground">
                请至少勾选一侧要控制的灯臂（未勾选灯臂将严格锁定保持原状，不会下发任何指令）。
              </p>
            ) : stage.kind === "draft" ? (
              <>
                <div className="flex items-center justify-between text-xs">
                  <span className="flex items-center gap-1.5 font-semibold text-foreground">
                    <ShieldCheck className="h-3.5 w-3.5 text-primary" aria-hidden />
                    <span>第 1 步：生成网关影响范围预览</span>
                  </span>
                  <span className="font-mono text-muted-foreground">
                    预计命中 {sel?.poles ?? 0} 杆 / {affectedLamps} 盏灯
                  </span>
                </div>
                <p className="text-xs text-muted-foreground">
                  系统将核查目标路段在线状态、豁免 24h 外接电保护支路，预览阶段绝不向现场发送任何指令。
                </p>
                <div className="flex flex-wrap gap-2">
                  <Button
                    type="button"
                    size="sm"
                    disabled={busyStep !== null || !effectiveTarget}
                    onClick={() => { void runStep("prepare"); }}
                    className="h-8 flex-1 text-xs font-semibold"
                  >
                    {busyStep === "prepare" ? "正在生成影响预览..." : "① 预览影响范围"}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() =>
                      onSendPrompt(
                        `请帮我评估将 ${effectiveTarget} 设置为“${mainEnabled ? `主道灯${mainDimming}%` : "主道灯保持原状"}、${auxEnabled ? `辅道灯${auxDimming}%` : "辅道灯保持原状"}”的夜间道路照度合规性与节电收益`,
                      )
                    }
                    className="h-8 gap-1 px-2.5 text-xs"
                  >
                    <MessageSquare className="h-3.5 w-3.5" aria-hidden />
                    <span>问小羲</span>
                  </Button>
                </div>
              </>
            ) : stage.kind === "prepared" ? (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="flex items-center gap-1.5 font-semibold text-foreground">
                    <ShieldAlert className="h-3.5 w-3.5 text-destructive" aria-hidden />
                    <span>待人工确认：{stage.proposal.title}</span>
                  </span>
                  <span
                    className={cn(
                      "rounded px-2 py-0.5 font-semibold",
                      stage.proposal.risk === "high"
                        ? "bg-destructive text-destructive-foreground"
                        : "bg-orange-500/20 text-orange-800 dark:text-orange-200",
                    )}
                  >
                    {stage.proposal.risk === "high" ? "高风险" : stage.proposal.risk === "low" ? "低风险" : "中风险"}
                  </span>
                </div>
                {stage.proposal.summary ? (
                  <p className="text-xs text-muted-foreground">{stage.proposal.summary}</p>
                ) : null}
                <ul className="list-disc space-y-1 pl-4 text-xs text-muted-foreground">
                  <li>
                    命中范围：<strong className="text-foreground">{stage.proposal.target_count} 项受控目标</strong>
                    （{mainEnabled ? `主道→${mainDimming}%` : "主道锁定不动"}；
                    {auxEnabled ? `辅道→${auxDimming}%` : "辅道锁定不动"}）
                  </li>
                  {sim?.is_daytime_cut ? (
                    <li>白天断电提醒：当前处于 {sim.sunrise}~{sim.sunset} 静默期，指令将排入今晚合闸队列</li>
                  ) : null}
                  {stage.proposal.warnings.map((w, idx) => (
                    <li key={idx}>{w}</li>
                  ))}
                </ul>
                <div className="flex gap-2 pt-1">
                  <Button
                    type="button"
                    size="sm"
                    variant={data?.live_control ? "destructive" : "default"}
                    disabled={busyStep !== null}
                    onClick={(ev) => handleConfirmClick(ev, stage.proposal.operation_id)}
                    className="h-8 flex-1 text-xs font-semibold"
                  >
                    {busyStep === "confirm" ? "正在提交执行..." : "② 确认执行"}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={busyStep !== null}
                    onClick={() => setStage({ kind: "draft" })}
                    className="h-8 px-3 text-xs"
                  >
                    取消
                  </Button>
                </div>
              </>
            ) : (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="font-semibold text-emerald-600 dark:text-emerald-400">
                    ✓ {stage.rehearsal ? "预演回执（实控开关未开启，未动现场电闸）" : "实控回执（已下发至现场网关）"}
                  </span>
                  {stage.result.receipt_code ? (
                    <span className="font-mono text-foreground">{stage.result.receipt_code}</span>
                  ) : null}
                </div>
                <p className="text-xs text-muted-foreground">
                  {stage.result.message}（涉及 {stage.result.affected} 项受控对象）
                </p>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busyStep !== null}
                  onClick={() => { void runStep("revert"); }}
                  className="h-8 w-full gap-1.5 text-xs font-medium"
                >
                  <RotateCcw className="h-3.5 w-3.5" aria-hidden />
                  <span>{busyStep === "revert" ? "正在解除临时控制..." : "↺ 解除临时控制（恢复既有自主方案）"}</span>
                </Button>
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
