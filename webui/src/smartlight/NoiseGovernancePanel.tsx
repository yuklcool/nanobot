import { useEffect, useId, useRef, useState } from "react";
import { Check, Copy, Search } from "@/icons";
import { Button } from "@/components/ui/button";
import { useCopyFeedback } from "@/hooks/useCopyFeedback";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import { NoiseCardDetails, NoiseSummary } from "./NoiseCardDetails";
import type { PatrolTarget } from "./PolePatrolDrawer";
import type {
  CanvasAlarmCluster, CanvasAlarmsResponse, CanvasExportXlsxResponse, DimmingAnalysis, DimmingBand, DimmingCalibrationConfig,
  NoiseGroup, NoiseGroupKey, NoiseRuleCalibrationConfig, SmartLightCanvasFocusTarget,
} from "./types";
import { triggerBase64XlsxDownload } from "./xlsx-download";

const green = "text-emerald-800 dark:text-emerald-300";
const red = "text-red-800 dark:text-red-300";
const orange = "text-orange-800 dark:text-orange-300";
const wrap = "flex flex-wrap items-center gap-2";
const pageSize = 30;

const copy = {
  dimming: {
    short: "1. 半夜调光欠流", tag: "调整电流下限", title: "1. 半夜调光引起的欠流误报",
    why: "灯调暗后电流会变小，按满亮标准判断容易误报。",
    after: "按灯具瓦数和调光亮度核对欠流下限。",
    next: "原系统仍可能按满亮标准报警。下载清单，按实际调光档位核对并调整。",
  },
  ledger: {
    short: "2. 空回路与瓦数台账", tag: "改台账配置", title: "2. 空回路和灯具瓦数写错引起的误报",
    why: "备用回路没挂灯却开着报警，一控多灯也可能只记了一盏灯的瓦数。",
    before: "空回路、接线对应关系或额定值与巡测不符。",
    after: "只屏蔽确认空载的备用回路，核对接线并按稳定负载校正额定值。",
    next: "台账没改仍可能再报。修改前要核对实际接线、灯头数和线路容量。",
  },
  switch_window: {
    short: "3. 开关灯前后短暂误报", tag: "设缓冲时间", title: "3. 开关灯前后几分钟的瞬时误报",
    why: "箱里先拉闸，单灯晚几分钟才关，就可能报进缆无电或欠流。",
    before: "开关灯交接时的短暂失电或欠流也记为报警。",
    after: "关灯前后 25 分钟核对断电前亮灯记录，早晚开关灯时复核短时欠流。",
    next: "工作台会持续核验。原系统时钟未对齐仍可能再报，请按清单核对开关时间。",
  },
  lit_stale: {
    short: "4. 关闭已恢复旧告警", tag: "关闭已恢复旧告警（不改配置）", title: "4. 灯已经恢复亮灯，把旧报警单关掉",
    why: "最近一夜巡测确认这盏灯已正常亮起，旧报警单还挂着。",
    before: "灯已恢复，旧单仍未关闭。",
    after: "只在工作台关闭已确认恢复的旧告警，不改报警设置。",
    next: "以后再发生故障仍会报警。没有恢复亮灯证据的故障继续留给维修人员。",
  },
  early_shutoff: {
    short: "5. 配电箱提前拉闸", tag: "校时与计划同步", title: "5. 配电箱提前拉闸导致的连片进缆无电",
    why: "清晨同箱多盏灯在同一分钟报失电，可能是箱内时钟或关灯计划不一致。",
    before: "配电箱和单灯的关灯时间可能有偏差。",
    after: "核准箱内时钟，统一关灯时间。夜间连片失电仍要排查。",
    next: "只在工作台处理，原系统仍可能再报。请按清单核对各箱时钟和关灯计划。",
  },
  sunrise_daylit: {
    short: "6. 清晨异常亮灯", tag: "设置延时与关灯前后免报时段", title: "6. 清晨关灯后几分钟的异常亮灯误报",
    why: "关灯状态传回得慢，系统可能把这几分钟算作白天亮灯。",
    after: "按实际回传时差开启亮灯报警延时，或延长关灯前后免报时段。",
    next: "原系统未调整仍可能再报。超出关灯窗口的白天常亮故障继续保留。",
  },
  orphan_ledger: {
    short: "7. 未绑灯杆的单控", tag: "清理设备台账", title: "7. 未绑灯杆的单控告警",
    why: "单控找不到对应灯杆，可能是拆除后未注销，也可能仍在用但漏绑。",
    before: "台账未查到对应灯杆。",
    after: "核实后注销已拆除的单控，仍在用的补绑灯杆。漏电、过流等安全告警不消除。",
    next: "未在原系统注销或补绑前仍可能再报。工作台不会删除设备。",
  },
};

function beforeText(data: CanvasAlarmsResponse, key: NoiseGroupKey) {
  if (key === "sunrise_daylit") {
    const { grey_zone_min: grey, daylit_delay_min: delay, daylit_delay_enabled: enabled } = data.funnel;
    const minutes = (n?: number) => n == null ? "待核实" : ` ${n} 分钟`;
    const state = enabled == null ? "启用状态待核实" : enabled ? "已启用" : "未启用";
    return `关灯前后免报时段${minutes(grey)}，异常亮灯延时${minutes(delay)}（${state}）。`;
  }
  if (key !== "dimming") return copy[key].before;
  const note = data.plan_rules?.find(r => r.rule_key === "under05")?.threshold_note;
  const { unrated_boxes: boxes, unrated_disabled: disabled } = data.funnel;
  return (note?.replace(/^当前欠流告警阈值：/, "") || "单灯欠流档位待核实。")
    + (boxes == null ? "配电箱分时基准数量待核实。" :
      `${boxes} 座配电箱未配分时电流基准${disabled == null ? "" : "（含停用 " + disabled + " 座）"}。`);
}

function afterText(data: CanvasAlarmsResponse, key: NoiseGroupKey) {
  if (key !== "dimming") return copy[key].after;
  const { unrated_boxes: boxes, unrated_disabled: disabled } = data.funnel;
  const missing = boxes != null && disabled != null ? boxes - disabled : undefined;
  return copy.dimming.after + (missing && missing > 0
    ? `按夜间稳定负载，给在用的 ${missing} 座配电箱补齐分时电流基准。`
    : "按各时段实际负载核对配电箱电流基准。");
}

const amps = (v: number | null) => v == null ? "未配置" : (Number.isInteger(v * 100) ? v.toFixed(2) : String(v)) + "A";
const percent = (v: number | null) => v == null ? "-" : v + "%";
const primaryBand = (analysis: DimmingAnalysis) => analysis.bands.find(b => b.band_key === analysis.primary_band_key);
const option = "rounded-full border bg-card px-2.5 py-1 font-medium hover:border-primary/60 aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-primary";
const tiles = "grid gap-2 [grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr))]";

function eveningCleared(cycle: DimmingAnalysis["cycle_context"]) {
  return cycle?.phase === "evening_full" && cycle.evening_cleared_arms > 0 ? cycle.evening_cleared_arms : 0;
}

function DimmingNotice({ cycle }: { cycle: DimmingAnalysis["cycle_context"] }) {
  if (!cycle?.notice) return null;
  if (cycle.active_plans === 0) {
    return <p className="rounded-md bg-orange-500/10 px-2.5 py-1.5 text-orange-900 dark:text-orange-200">{cycle.notice}</p>;
  }
  return <p className={eveningCleared(cycle)
    ? "rounded-md bg-blue-500/10 px-2.5 py-1.5 text-blue-900 dark:text-blue-100"
    : "rounded-md bg-muted/60 px-2.5 py-1 text-muted-foreground"}>{cycle.notice}</p>;
}

function DimmingSummary({ analysis, pending, showNotice }: {
  analysis: DimmingAnalysis; pending: number; showNotice: boolean;
}) {
  const band = primaryBand(analysis);
  const { applied_1a: lamp, applied_1b: box } = analysis;
  return <>
    <p className="font-semibold">单灯调光欠流（{analysis.single_lamp_count} 条） / 配电箱回路欠流（{analysis.cabinet_rating_count} 条）</p>
    {showNotice && <DimmingNotice cycle={analysis.cycle_context} />}
    <p className="text-muted-foreground">原设置：{band
      ? `误报最多的档位：${band.label}，现行下限${amps(band.threshold_a)}（占 ${band.share_pct}%）`
      : "暂无单灯欠流误报"}</p>
    {lamp || box?.applied ? <p className={cn(green, "font-medium")}>
      {lamp && `单灯调光欠流：${lamp.summary}，已处理 ${lamp.resolved_count} 条。`}
      {box?.applied && `配电箱回路欠流已处理 ${box.resolved_count} 条。`}
      剩余可处理 {pending} 条。
    </p> : <p className={cn(green, "font-medium")}>{band?.threshold_a != null
      ? "同一档灯具共用一个电流下限，可按档位试算后再决定。" : "先核对灯种、功率和欠流下限。"}配电箱按时段核对基准。</p>}
  </>;
}

function ParameterTable({ analysis, selectedKey, onSelect }: {
  analysis: DimmingAnalysis; selectedKey?: string; onSelect?: (key: string) => void;
}) {
  const { bands, band_simulations } = analysis;
  const idle = bands.filter(b => !b.hit_count);
  return <div className="overflow-x-auto rounded-lg border">
    <table data-testid="dimming-param-table" className="w-full min-w-[44rem] text-left">
      <thead className="bg-muted text-muted-foreground">
        <tr>{["全城灯具档位", "当前电流下限", "预留百分比", "本档误报数", "主要灯具瓦数分布"]
          .map(label => <th key={label} className="whitespace-nowrap px-3 py-2 font-medium">{label}</th>)}</tr>
      </thead>
      <tbody>
        {bands.filter(b => b.hit_count > 0).map(b => <tr key={b.band_key} className={cn("border-t", b.band_key === selectedKey && "bg-primary/5")}>
          <th scope="row" className="whitespace-nowrap px-3 py-2 font-semibold">
            <span>{b.label}</span>{b.is_primary && <span className="ml-2 rounded bg-primary px-1.5 py-0.5 text-[11px] text-primary-foreground">误报最多</span>}
          </th>
          <td className="whitespace-nowrap px-3 font-mono">{amps(b.threshold_a)}</td>
          <td className="px-3">{percent(b.reserve_pct)}</td>
          <td className="whitespace-nowrap px-3"><strong>{b.hit_count} 条</strong> <span className="text-muted-foreground">({b.share_pct}%)</span></td>
          <td className="min-w-44 px-3 py-2"><div className="flex flex-wrap gap-x-3 gap-y-1">
            {b.wattage_buckets.map(bucket => <span key={bucket.label} className="whitespace-nowrap">
              {bucket.label} <span className="text-muted-foreground">({bucket.count})</span>
            </span>)}
            {onSelect && (b.is_primary || band_simulations?.[b.band_key]) &&
              <button type="button" className={cn(option, "ml-auto")} aria-pressed={b.band_key === selectedKey}
                onClick={() => onSelect(b.band_key)}>{b.band_key === selectedKey ? "正在试算" : "切到此档试算"}</button>}
          </div></td>
        </tr>)}
        {!!idle.length && <tr className="border-t text-muted-foreground">
          <td colSpan={5} className="px-3 py-2">
            <details><summary className="cursor-pointer font-medium">其余 {idle.length} 档没有误报，查看电流下限和预留比例</summary>
              <div className="mt-1 grid grid-cols-2 gap-x-5 gap-y-1">
                {idle.map(b => <div key={b.band_key} className="flex justify-between gap-2">
                  <span>{b.label}</span><span>{amps(b.threshold_a)} / {percent(b.reserve_pct)}</span>
                </div>)}
              </div>
            </details>
          </td>
        </tr>}
      </tbody>
    </table>
  </div>;
}

type Candidate = NonNullable<DimmingAnalysis["threshold_simulation"]>["candidates"][number];
const modes = ["方案一：调低该档电流下限", "方案二：改按额定电流百分比报警", "方案三：提高小瓦数灯最低亮度"];

type BandSimulation = NonNullable<DimmingAnalysis["band_simulations"]>[string];

function Strategies({ analysis, band, total, mode, setMode, choice, select }: {
  analysis: BandSimulation; band: DimmingBand; total: number; mode: number; setMode: (index: number) => void;
  choice?: Candidate; select: (value: number) => void;
}) {
  const id = useId();
  const { threshold_simulation: simulation, pct_mode: pct, dim_floor_mode: floor } = analysis;
  return <div className="space-y-3">
    <div role="tablist" aria-label="处理方案" className="flex flex-wrap gap-1 rounded-lg bg-muted p-1">
      {modes.map((title, i) => <button key={title} type="button" role="tab" id={id + i} aria-selected={mode === i}
        aria-controls={id} tabIndex={mode === i ? 0 : -1} onClick={() => setMode(i)}
        onKeyDown={event => {
          if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
          event.preventDefault();
          const next = (i + (event.key === "ArrowRight" ? 1 : -1) + modes.length) % modes.length;
          setMode(next);
          document.getElementById(id + next)?.focus();
        }}
        className="flex-1 basis-48 rounded-md px-2 py-1.5 font-semibold text-muted-foreground hover:text-foreground aria-selected:bg-card aria-selected:text-primary aria-selected:shadow-sm">
        {title}
      </button>)}
    </div>
    <div role="tabpanel" id={id} aria-labelledby={id + mode} className="space-y-2">
      {mode === 0 && (simulation && choice && band ? <>
        <div className={wrap}>
          <strong>{band.label} 欠流下限</strong>
          {simulation.candidates.map(c => <button type="button" key={c.threshold_a} aria-pressed={c === choice}
            className={option} onClick={() => select(c.threshold_a)}>
            {amps(c.threshold_a)}{c.safety_level === "current" ? "（现行）" : c.safety_level === "recommended" ? "（推荐）"
              : c.safety_level === "risk" ? "（偏低）" : ""}
          </button>)}
        </div>
        <div className={tiles} data-testid="dimming-estimate">
          <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-3">
            <span>预计可消除</span><strong className={cn("my-1 block text-lg", green)}>{choice.estimated_cleared} 条</strong>
            其中实测电流偏低 {choice.direct_cleared} 条
          </div>
          <div className="rounded-lg border bg-background p-3">
            <span>该档仍需核查</span><strong className="my-1 block text-lg">{choice.estimated_remain} 条</strong>
            其中实测电流偏低 {choice.direct_remain} 条
          </div>
          <div className="rounded-lg border bg-background p-3">
            <span>防漏报评估</span><strong className={cn("my-1 block text-sm", choice.safety_level === "risk" ? red : orange)}>{choice.safety_label}</strong>
            {choice.safety_note}
          </div>
        </div>
        <p className="text-muted-foreground">本次只试算「{band.label}」，共 {band.hit_count} 条。{total > band.hit_count &&
          `其他档位 ${total - band.hit_count} 条不受影响。`}{simulation.basis_note}</p>
        <p className="rounded-md bg-primary/5 px-3 py-2 font-medium text-primary">
          原系统：单灯告警参数 / 欠流阈值 / {band.label}，{choice.safety_level === "current" ? "维持 " + amps(band.threshold_a)
            : "由 " + amps(band.threshold_a) + " 改为 " + amps(choice.threshold_a)}。试算不修改现场参数。
        </p>
      </> : <p>该档缺少可核实的电流下限，暂不试算。</p>)}
      {mode === 1 && (pct.configured ? <>
        <p>{band?.label} 预留比例为 <strong>{percent(pct.reserve_pct)}</strong>。按额定瓦数和 220V 折算下限，启用前请确认原系统支持百分比模式。</p>
        <div className={tiles}>{pct.examples.map(row => <div key={row.watts} className="space-y-1 rounded-lg border bg-background p-3">
          <strong>{row.watts}W（{row.count} 条）</strong>
          <p className="text-sm font-semibold text-primary">下限 {amps(row.pct_limit_a)}</p>
          <p className={row.safe_at_dim50 ? green : orange}>调光 50% 约 {amps(row.dim50_a)}，{row.safe_at_dim50 ? "高于下限" : "仍需核查"}</p>
        </div>)}</div>
      </> : <p>当前档位未配置百分比参数，需先在原系统补齐。</p>)}
      {mode === 2 && (floor.items.length ? <>
        <p>保持该档下限 {amps(band?.threshold_a ?? null)}，按 220V 折算调光 50% 时可能触发欠流的灯具，共 {floor.covered_count} 条。</p>
        <div className={tiles}>{floor.items.map(row => <div key={row.watts} className="space-y-1 rounded-lg border bg-background p-3">
          <strong>{row.watts}W（{row.count} 条）</strong>
          <p className="text-sm font-semibold text-primary">最低调光 {row.min_dimming_pct}%</p>
          <p className={row.above_threshold ? green : orange}>预计 {amps(row.current_a)}，{row.above_threshold
            ? "高于下限" : row.min_dimming_pct === 100 ? "满亮仍需核查" : "仍触及下限，请再提高一档"}</p>
        </div>)}</div>
      </> : <p>{band?.threshold_a == null ? "缺少电流下限，暂不能推算最低调光。" : "该档未发现需要提高最低调光的已知瓦数。"}</p>)}
    </div>
  </div>;
}

export function AlarmEvidence({ detail, priority }: {
  detail: NonNullable<CanvasAlarmCluster["evidence_detail"]>;
  priority: boolean;
}) {
  const fields = [["timeline", "告警时间"], ["telemetry", "现场读数"], ["verdict", "分析结论"], ["advice", "处理建议"]] as const;
  return <dl aria-label="分析依据" className="space-y-1.5 rounded-lg bg-muted/40 p-2.5 text-xs leading-relaxed">
    {fields.map(([key, label]) => detail[key] && (
      <div key={key} className="grid grid-cols-[auto_minmax(0,1fr)] items-start gap-2">
        <dt className={cn("rounded px-1.5 py-0.5 text-[11px] font-medium",
          key === "verdict" && priority ? "bg-destructive/10 text-destructive"
            : key === "advice" ? "bg-primary/10 text-primary" : "bg-card text-muted-foreground")}>{label}</dt>
        <dd className={cn("min-w-0 tabular-nums [overflow-wrap:anywhere]",
          key === "timeline" && "text-muted-foreground", key === "verdict" && "font-semibold",
          key === "verdict" && priority && "text-destructive")}>{detail[key]}</dd>
      </div>
    ))}
  </dl>;
}

type Detail = NoiseGroup["keep_items"][number] & Pick<CanvasAlarmCluster,
  "rule_key" | "rated_w" | "band_key" | "measured_a" | "threshold_a" | "dimming_pct"> & { keep: boolean; status: string };
type DetailProps = {
  items: Detail[];
  onPatrol?: (target: PatrolTarget) => void;
  locate: (target: SmartLightCanvasFocusTarget) => void;
};
type Comparison = { band: string | null; bands: DimmingAnalysis["bands"]; candidate: Candidate };

function SampleComparison({ row, test }: { row: Detail; test: Comparison }) {
  const { measured_a: measured, threshold_a: limit, rated_w: watts } = row;
  const candidate = test.candidate.threshold_a;
  let clears = false;
  let result: string;
  if (row.band_key !== test.band) {
    const rowBand = test.bands.find(b => b.band_key === row.band_key);
    const testBand = test.bands.find(b => b.band_key === test.band);
    result = rowBand?.label && testBand?.label
      ? `本灯属「${rowBand.label}，当前下限 ${amps(limit ?? null)}」，上方方案一仅试算「${testBand.label}」，本次不调整`
      : "属于其他功率档位，上方方案一本次不调整";
  } else if (limit == null) {
    result = "缺少当前下限，暂时无法试算";
  } else if (measured != null && measured <= limit) {
    clears = measured > candidate;
    result = `实测 ${amps(measured)} ${clears ? ">" : "≤"} ${amps(candidate)} ${clears ? "可消" : "仍需核查"}`;
  } else if (measured != null && watts && watts > 0) {
    const estimate = Math.min(measured, watts * 0.5 / 220);
    clears = candidate < limit && estimate > candidate;
    result = `末次已回升，按 50% 调光估算约 ${amps(Number(estimate.toFixed(4)))}，${clears ? "预计可消" : "仍需核查"}`;
  } else {
    clears = candidate < limit;
    result = `数据不全，按现行下限估算，${clears ? "预计可消" : "仍需核查"}，请复核`;
  }
  return <p className={cn("font-medium", clears ? green : orange)}>
    <strong className="mr-2">处置结论</strong><span>调低下限试算：{result}</span>
  </p>;
}

type ApplyCalibration = (
  key: NoiseGroupKey | "all" | "under05" | "rating", restore: boolean, config?: DimmingCalibrationConfig | NoiseRuleCalibrationConfig,
) => Promise<boolean>;

function LampActions({ analysis, band, saved, mode, choice, disabled, apply }: {
  analysis: BandSimulation; band?: string; saved: DimmingAnalysis["applied_1a"];
  mode: number; choice?: Candidate; disabled: boolean; apply: ApplyCalibration;
}) {
  const { pct_mode: pct, dim_floor_mode: floor } = analysis;
  let config: DimmingCalibrationConfig | undefined;
  let label = "暂无可用的单灯调光欠流方案";
  if (band && mode === 0 && choice) {
    const value = amps(choice.threshold_a);
    label = choice.safety_level === "current" ? "现行下限未变，请选择更低的电流下限"
      : (saved ? "更新单灯电流下限为 " + value : "将单灯电流下限调至 " + value) + `（消除 ${choice.estimated_cleared} 条）`;
    if (choice.safety_level !== "current") config = { mode: "global", band_key: band, threshold_a: choice.threshold_a };
  } else if (band && mode === 1 && pct.configured) {
    label = `按额定电流的 ${percent(pct.reserve_pct)} 报警（消除 ${pct.estimated_cleared} 条）`;
    config = { mode: "pct", band_key: band };
  } else if (band && mode === 2 && floor.clearable_count) {
    label = `提高小瓦数灯最低亮度（消除 ${floor.clearable_count} 条）`;
    config = { mode: "dim_floor", band_key: band };
  }
  const same = config && saved?.mode === config.mode && saved.band_key === config.band_key
    && (config.mode !== "global" || config.threshold_a === saved.threshold_a);
  return <div data-testid="dimming-1a-actions" className="space-y-2 border-t pt-3">
    <div className={wrap}>
      {band && <Button size="sm" className="h-auto max-w-full whitespace-normal py-2" disabled={disabled || !config || same}
        onClick={() => config && void apply("under05", false, config)}>{same ? "当前选择已生效，无需重复应用" : label}</Button>}
      {saved && <Button size="sm" variant="outline" disabled={disabled}
        onClick={() => void apply("under05", true)}>撤销单灯调光欠流设置</Button>}
    </div>
    <p className="text-muted-foreground">仅在工作台按所选方案生效，不改现场参数。未消除项继续保留在待处理列表中。</p>
  </div>;
}

function DimmingReview({ analysis, items, query, locate, onPatrol, disabled, apply }: DetailProps & {
  analysis: DimmingAnalysis; query: string; disabled: boolean; apply: ApplyCalibration;
}) {
  const { applied_1a: saved, applied_1b: boxState } = analysis;
  const [mode, setMode] = useState(saved?.mode === "pct" ? 1 : saved?.mode === "dim_floor" ? 2 : 0);
  const [selectedBandKey, setSelectedBandKey] = useState(saved?.band_key || analysis.primary_band_key);
  const [selected, select] = useState<number | undefined>(saved?.threshold_a ?? undefined);
  const [filter, setFilter] = useState("all");
  const main = primaryBand(analysis);
  const hits = analysis.bands.filter(b => b.hit_count > 0);
  const showSwitcher = hits.length > 1 && !!analysis.band_simulations;
  const band = hits.find(b => b.band_key === selectedBandKey && analysis.band_simulations?.[b.band_key]) ?? main;
  const trial = (band && analysis.band_simulations?.[band.band_key]) ?? analysis;
  const simulation = trial.threshold_simulation;
  const switchBand = (key: string) => {
    if (key === band?.band_key) return;
    setSelectedBandKey(key);
    select(undefined);
    setFilter("all");
  };
  const choice = simulation?.candidates.find(c => band?.band_key === selectedBandKey && c.threshold_a === selected)
    ?? simulation?.candidates.find(c => c.threshold_a === simulation.default_candidate_a);
  const filters = analysis.wattage_filters;
  const visible = items.filter(row => {
    if (filter === "all") return true;
    if (filter === "cabinet") return row.rule_key === "rating";
    if (row.rule_key !== "under05") return false;
    const watt = filters.find(f => f.key !== "other" && Number(f.key) === row.rated_w);
    return (watt?.key ?? "other") === filter;
  });
  if (showSwitcher) {
    visible.sort((a, b) => Number(b.band_key === band?.band_key) - Number(a.band_key === band?.band_key));
  }
  const chips = [
    { key: "all", label: "全部", count: analysis.single_lamp_count + analysis.cabinet_rating_count },
    ...(analysis.cabinet_rating_count ? [{ key: "cabinet", label: "配电箱回路欠流", count: analysis.cabinet_rating_count }] : []),
    ...filters,
  ];
  return <>
    <section className="min-w-0 space-y-3 rounded-xl border border-primary/25 p-3">
      <header className="space-y-1">
        <div className={wrap}>
          <span className="rounded bg-primary/10 px-2 py-0.5 font-semibold text-primary">全城公共参数</span>
          <span className="text-muted-foreground">单灯告警参数 / 欠流阈值</span>
        </div>
        <h4 className="text-sm font-bold">单灯调光欠流（{analysis.single_lamp_count} 条）</h4>
        {saved && <p className={cn(green, "w-fit rounded-md bg-emerald-500/10 px-2 py-1 font-semibold")}>
          已生效：{saved.summary}（已处理 {saved.resolved_count} 条 / 剩余 {saved.remaining_count} 条）
        </p>}
        {main && <p>误报最多的档位为 <strong className="text-primary">{main.label}</strong>，占单灯欠流误报的 {main.share_pct}%
          {!!analysis.primary_top2_wattages.length && `，其中 ${analysis.primary_top2_wattages.join("/")} 占该档 ${analysis.primary_top2_share_pct}%`}。
          {main.threshold_a == null ? "请先核对档位和下限。" : "同档共用一个电流下限，无需逐灯修改。"}</p>}
      </header>
      <p className="text-[11px] text-muted-foreground sm:hidden">左右滑动表格查看各档误报条数和瓦数分布</p>
      <ParameterTable analysis={analysis} selectedKey={band?.band_key} onSelect={showSwitcher ? switchBand : undefined} />
      {showSwitcher && <div role="group" aria-label="试算档位" className={wrap}>
        <strong>试算档位</strong>
        {hits.map(b => {
          const unavailable = b !== main && !analysis.band_simulations?.[b.band_key];
          return <button key={b.band_key} type="button" className={cn(option, "disabled:opacity-60")}
            disabled={unavailable} aria-pressed={b === band} onClick={() => switchBand(b.band_key)}>
            {b.label}（{b.hit_count} 条）{unavailable && "暂不能试算"}
          </button>;
        })}
      </div>}
      {band && <Strategies analysis={trial} band={band} total={analysis.single_lamp_count}
        mode={mode} setMode={setMode} choice={choice} select={select} />}
      {saved?.band_key && band && saved.band_key !== band.band_key &&
        <p className={orange}>应用「{band.label}」会替换已生效的「{saved.band_label}」设置。</p>}
      {(band || saved) && <LampActions analysis={trial} band={band?.band_key} saved={saved}
        mode={mode} choice={choice} disabled={disabled} apply={apply} />}
    </section>
    <section data-testid="dimming-cabinets" className="space-y-2 rounded-xl border p-3">
      <div className={wrap}>
        <span className="rounded bg-orange-500/10 px-2 py-0.5 font-semibold text-orange-800 dark:text-orange-300">逐箱核对</span>
        <span className="text-muted-foreground">配电箱回路 / 分时段额定电流</span>
      </div>
      <div className={cn(wrap, "justify-between")}>
        <h4 className="text-sm font-bold">配电箱回路欠流（{analysis.cabinet_rating_count} 条）</h4>
        <div className={wrap} data-testid="dimming-1b-actions">
          {boxState?.applied ? <>
            <span className={cn(green, "rounded bg-emerald-500/10 px-2 py-1 font-semibold")}>配电箱回路欠流已处理</span>
            <Button size="sm" variant="outline" disabled={disabled}
              onClick={() => void apply("rating", true)}>撤销配电箱回路欠流处理</Button>
          </> : analysis.cabinet_rating_count > 0 && <Button size="sm" disabled={disabled}
            onClick={() => void apply("rating", false)}>单独处理配电箱回路欠流（{analysis.cabinet_rating_count} 条）</Button>}
        </div>
      </div>
      <p>全城在用配电箱中，{analysis.unrated_active_boxes == null ? "未配分时基准的数量待核实" :
        `有 ${analysis.unrated_active_boxes} 座未配分时基准`}。请按调光时段分别核对回路负载。</p>
      {analysis.cabinet_items.map(box => <article key={box.event_id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-background p-2.5">
        <div className="min-w-0 flex-1 basis-72 space-y-1">
          <div className={wrap}><strong>{box.title}</strong>
            {box.road && !box.title.includes(box.road) && <span>{box.road}</span>}
            {box.rtu_code && !box.title.includes(box.rtu_code) && <span>箱号 {box.rtu_code}</span>}
            <span className="text-muted-foreground">{box.periodic ? "夜间反复出现" : "当前仍在报警"}</span>
          </div>
          <p>{box.original_setting || box.evidence}</p>
          <p className={green}>{box.recommendation}</p>
        </div>
        <Button size="sm" variant="outline" disabled={!box.rtu_code}
          onClick={() => locate({ cabinet_code: box.rtu_code, scope_mode: "cabinet", ...(box.road ? { road: box.road } : {}) })}>定位</Button>
      </article>)}
    </section>
    <div className="space-y-2">
      <h4 className="font-semibold">抽检明细（{visible.length} 条）</h4>
      <p className="text-muted-foreground">试算结果随上方选择变化。处理状态以工作台已保存的设置为准。</p>
      <div data-testid="dimming-filters" className={wrap}>
        {chips.map(chip => <button type="button" className={option} key={chip.key}
          aria-pressed={filter === chip.key} onClick={() => setFilter(chip.key)}>{chip.label} ({chip.count})</button>)}
      </div>
      {query && <p className="text-muted-foreground">搜索和筛选只影响抽检列表，参数表与试算仍按全城误报统计。</p>}
    </div>
    <Details key={band?.band_key + ":" + filter + query} items={visible} onPatrol={onPatrol} locate={locate}
      comparison={mode === 0 && choice && band ? { band: band.band_key, bands: analysis.bands, candidate: choice } : undefined} />
  </>;
}

function Details({ items, onPatrol, locate, comparison }: DetailProps & { comparison?: Comparison }) {
  const [limit, setLimit] = useState(pageSize);
  if (!items.length) return <p className="py-3 text-muted-foreground">没有符合条件的明细。</p>;
  return <div className="space-y-2">
    {items.slice(0, limit).map(row => {
      const box = row.rtu_code;
      return <article key={row.event_id} data-testid={"alarm-cluster-" + row.event_id}
        className={cn("flex flex-wrap items-center justify-between gap-2 rounded-lg border p-3",
          row.keep ? "border-red-500/30 bg-red-500/5" : "border-emerald-500/30 bg-emerald-500/5")}>
        <div className="min-w-0 flex-1 basis-80 space-y-1">
          <div className={wrap}><strong className="text-sm">{row.title}</strong>
            <span className="rounded border bg-card px-1.5">{row.status}</span>
            {row.dimming_pct != null && <span>末次调光 {row.dimming_pct}%</span>}
            {row.road && !row.title.includes(row.road) && <span>{row.road}</span>}
            {box && !row.title.includes(box) && <span>箱号 {box}</span>}
          </div>
          <div data-testid={"alarm-body-" + row.event_id} className="space-y-1.5 text-xs leading-relaxed">
            {row.evidence_detail
              ? <AlarmEvidence detail={row.evidence_detail} priority={row.keep && /漏电|接地|过流/.test(row.title)} />
              : <p className="text-muted-foreground"><strong className="mr-2 text-foreground">核验依据</strong>
                {row.evidence || "暂无完整巡测记录"}</p>}
            {comparison && row.rule_key === "under05" ? <SampleComparison row={row} test={comparison} /> :
              <p className={cn("font-medium", row.keep ? red : green)}>
                <strong className="mr-2">{row.keep ? "保留原因" : "处置结论"}</strong><span>{row.reason}</span>
              </p>}
          </div>
        </div>
        <div className={wrap}>
          {row.pole_code && onPatrol && <Button size="sm" variant="outline"
            onClick={() => onPatrol({ pole_code: row.pole_code, event: row.event_id })}>查看监测记录</Button>}
          <Button size="sm" variant="outline" data-testid={"alarm-locate-" + row.event_id}
            disabled={!box && !row.pole_code} onClick={() => locate({
              ...(row.road ? { road: row.road } : {}),
              ...(row.pole_code ? { pole_code: row.pole_code } : { cabinet_code: box, scope_mode: "cabinet" }),
            })}>{box || row.pole_code ? "定位" : "无关联设备"}</Button>
        </div>
      </article>;
    })}
    {limit < items.length && <Button variant="outline" size="sm" onClick={() => setLimit(limit + pageSize)}>
      查看更多（剩余 {items.length-limit} 条）</Button>}
  </div>;
}

function NoiseRail({ groups, active, done, total, hits, select }: {
  groups: NoiseGroup[];
  active: NoiseGroupKey;
  done: number;
  total: number;
  hits: Map<NoiseGroupKey, number> | null;
  select: (key: NoiseGroupKey) => void;
}) {
  const rail = useRef<HTMLElement>(null);
  useEffect(() => {
    const nav = rail.current;
    const item = nav?.querySelector<HTMLElement>('[aria-pressed="true"]');
    if (!nav || !item || nav.scrollWidth <= nav.clientWidth) return;
    const offset = item.offsetLeft - nav.scrollLeft;
    if (offset < 0 || offset + item.offsetWidth > nav.clientWidth) {
      nav.scrollTo?.({ left: item.offsetLeft - (nav.clientWidth - item.offsetWidth) / 2 });
    }
  }, [active]);

  // One navigation for both the full viewport and a narrow split-screen canvas.
  return <aside className="min-w-0 [@container(min-width:1024px)]:overflow-hidden [@container(min-width:1024px)]:rounded-xl [@container(min-width:1024px)]:border [@container(min-width:1024px)]:bg-card">
    <header className="hidden items-center justify-between border-b bg-muted/50 px-3 py-2.5 [@container(min-width:1024px)]:flex">
      <h3 className="font-bold">{groups.length} 类疑似误报清单</h3>
      <span className="text-muted-foreground">已处理 {done} / {total}</span>
    </header>
    <nav className="relative flex gap-1.5 overflow-x-auto pb-1 motion-safe:scroll-smooth [@container(min-width:1024px)]:block [@container(min-width:1024px)]:divide-y [@container(min-width:1024px)]:pb-0"
      aria-label="误报类别导航" ref={rail}>
      {groups.map(g => {
        const key = g.group_key;
        const selected = key === active;
        const finished = g.can_count > 0 && !g.pending_count;
        const cycle = g.dimming_analysis?.cycle_context;
        const cleared = eveningCleared(cycle);
        const state = finished ? `已处理 ${g.applied_count}` : g.applied_count
          ? `已处理 ${g.applied_count}/${g.can_count}` : `${g.can_count} 条`;
        return <button type="button" key={key} data-testid={"noise-group-" + key} aria-pressed={selected}
          onClick={() => select(key)}
          className={cn("block shrink-0 px-3 py-2 text-left transition-colors focus-visible:outline-offset-[-3px]",
            "[@container(max-width:1023.99px)]:rounded-full [@container(max-width:1023.99px)]:border",
            "[@container(min-width:1024px)]:w-full [@container(min-width:1024px)]:border-l-[3px] [@container(min-width:1024px)]:py-2.5",
            selected ? "border-primary bg-primary/10 text-primary" : "bg-card hover:bg-muted [@container(min-width:1024px)]:border-l-transparent",
            !selected && !g.can_count && !cleared && !hits?.get(key) && "opacity-[0.65]")}>
          <span className="flex items-center justify-between gap-2 whitespace-nowrap font-semibold">
            <span>{copy[key].short}</span>
            <span className={cn("rounded px-1.5 text-[11px]", hits ? "bg-primary/10 text-primary" :
              finished ? [green, "bg-emerald-500/10"] : g.applied_count ? "bg-primary/10 text-primary"
                : g.can_count ? [orange, "bg-orange-500/10"] : "text-muted-foreground")}>
              {hits ? `匹配 ${hits.get(key)}` : state}
            </span>
          </span>
          <span className="mt-1 hidden justify-between gap-2 text-muted-foreground [@container(min-width:1024px)]:flex">
            <span>{copy[key].tag}</span><span>留真故障 {g.keep_count}</span>
          </span>
          {key === "dimming" && cycle?.active_plans === 0 &&
            <span className="mt-1 block w-fit rounded bg-orange-500/10 px-1.5 py-0.5 text-[11px] font-medium text-orange-900 dark:text-orange-200">
              无在运行调光方案
            </span>}
          {cleared > 0 && <span className="mt-1 block text-[11px] tabular-nums text-blue-800 dark:text-blue-200">
            开灯后自动消警 {cleared.toLocaleString("zh-CN")} 盏
          </span>}
          {!!g.applied_count && g.can_count > 0 &&
            <span className="mt-1.5 hidden h-1 overflow-hidden rounded-full bg-muted [@container(min-width:1024px)]:block">
              <span className="block h-full rounded-full bg-emerald-500" style={{ width: g.applied_count / g.can_count * 100 + "%" }} />
            </span>}
        </button>;
      })}
    </nav>
    <p className="hidden border-t bg-muted/40 px-3 py-2 text-muted-foreground [@container(min-width:1024px)]:block">只在工作台处理，不改现场参数。</p>
  </aside>;
}

export function NoiseGovernancePanel({ data, keyword, onKeywordChange, busy, canApply, apply, download, locate, onPatrol }: {
  data: CanvasAlarmsResponse;
  keyword: string;
  onKeywordChange: (value: string) => void;
  busy: boolean;
  canApply: boolean;
  apply: ApplyCalibration;
  download?: (key: NoiseGroupKey) => Promise<CanvasExportXlsxResponse>;
  locate: (target: SmartLightCanvasFocusTarget) => void;
  onPatrol?: (target: PatrolTarget) => void;
}) {
  const groups = data.noise_groups ?? [];
  const [selected, setSelected] = useState(() => (groups.find(g => g.pending_count > 0)
    ?? groups.find(g => g.can_count > 0) ?? groups[0])?.group_key);
  const [keep, setKeep] = useState(false);
  const [receipt, setReceipt] = useState("");
  const [exporting, setExporting] = useState(false);
  const begin = useToastAttempt("noise-fix");
  const detailRef = useRef<HTMLElement>(null);
  const active = groups.find(g => g.group_key === selected);
  const count = (field: "can_count" | "keep_count" | "applied_count" | "pending_count") => groups.reduce((total, g) => total + g[field], 0);
  const total = count("can_count");
  const done = count("applied_count");
  const keepTotal = count("keep_count");
  const cleared = eveningCleared(groups.find(g => g.group_key === "dimming")?.dimming_analysis?.cycle_context);
  const { copied, copy: copySummary } = useCopyFeedback([
    `【告警误报筛选汇总】可安全消除 ${total} 条（已处理 ${done} 条），保留真故障 ${keepTotal} 条：`,
    ...groups.filter(g => g.can_count || g.keep_count).map(g =>
      `${copy[g.group_key].short}：可消 ${g.can_count} 条 / 留真故障 ${g.keep_count} 条`),
    ...(cleared ? [`晚间满亮后自动消警 ${cleared} 盏，未计入上述条数。`] : []),
  ].join("\n"));
  if (!active) return null;
  const dimming = active.dimming_analysis;
  const card = active.card_analysis;
  const partial = !active.applied && (dimming
    ? dimming.applied_1a || dimming.applied_1b?.applied
    : card && (active.applied_count || active.rule_keys.some(key =>
      data.plan_rules?.some(rule => rule.rule_key === key && rule.calibrated))));
  const calibrated = new Set(data.plan_rules?.filter(r => r.calibrated).map(r => r.rule_key));
  const disabled = busy || !canApply;
  const query = keyword.trim().toLowerCase();

  function selectGroup(key: NoiseGroupKey) {
    setSelected(key);
    setKeep(false);
    setReceipt("");
  }

  async function process(group?: NoiseGroup, restore = !!group?.applied) {
    const key = group?.group_key ?? "all";
    if (!await apply(key, restore)) return;
    const label = group ? copy[group.group_key].title.slice(3) : `全部 ${groups.length} 项`;
    const pending = group?.pending_count ?? count("pending_count");
    const retained = group?.keep_count ?? count("keep_count");
    setReceipt(restore
      ? `已撤销「${label}」的处理，单独调整的回路额定电流和长期离线跟进记录不受影响。`
      : `已按推荐处理「${label}」。本次消除 ${pending} 条误报，保留 ${retained} 条真故障。现场参数未变。`);
  }

  async function exportSheet(key: NoiseGroupKey) {
    if (!download || exporting) return;
    setExporting(true);
    const attempt = begin();
    try {
      const file = await download(key);
      if (!attempt.current()) return;
      triggerBase64XlsxDownload(file);
      setReceipt(`已下载《${file.filename}》，共 ${file.row_count} 行，请在原系统核对后修改。`);
    } catch {
      attempt.show?.({ tone: "error", message: "清单未能导出，请刷新告警后重试。" });
    } finally { setExporting(false); }
  }

  const words = query.split(/\s+/);
  const matches = (r: Detail & Partial<CanvasAlarmCluster>) =>
    !query || words.every(word => [r.title, r.road, r.pole_code, r.device_code, r.rtu_code, r.evidence, r.reason,
      r.original_setting, r.recommendation, r.controller_code, r.alarm_name, r.status, !r.keep && !r.resolved ? "待处理" : ""]
      .some(value => value?.toLowerCase().includes(word)));
  const rows = data.clusters.filter(r => r.kind === "plan_false" && r.rule_key);
  function detail(r: CanvasAlarmCluster, g: NoiseGroup) {
    const done = r.resolved ?? ((!!r.rule_key && calibrated.has(r.rule_key)) || r.circuit_resolved);
    const state = done ? "已处理" : g.dimming_analysis?.applied_1a && r.rule_key === "under05" ? "仍需核查" : "可消除";
    return { ...r, resolved: done, keep: false, pole_code: r.has_pole ? r.device_code : "",
      status: (r.periodic ? "夜间反复出现" : "当前仍在报警") + " / " + state,
      reason: r.recommendation || "核验通过，按推荐在工作台消除。" };
  }
  const hits = query ? new Map<NoiseGroupKey, number>() : null;
  const current: CanvasAlarmCluster[] = [];
  const canItems: Detail[] = [];
  const keepItems: Detail[] = [];
  for (const group of hits ? groups : [active]) {
    let matched = 0;
    for (const row of rows) {
      if (!row.rule_key || !group.rule_keys.includes(row.rule_key)) continue;
      if (group === active) current.push(row);
      const candidate = detail(row, group);
      if (!matches(candidate)) continue;
      if (group === active) canItems.push(candidate);
      matched++;
    }
    for (const row of group.keep_items) {
      const retained = { ...row, keep: true, status: "真故障待处置" };
      if (!matches(retained)) continue;
      if (group === active) keepItems.push(retained);
      matched++;
    }
    hits?.set(group.group_key, matched);
  }
  const noPageMatches = !!query && !(keep ? keepItems : canItems).length;
  const oppositeCount = keep ? canItems.length : keepItems.length;
  const otherHits = hits && noPageMatches && !oppositeCount
    ? [...hits].filter(([key, n]) => key !== active.group_key && n > 0) : [];
  const otherTotal = otherHits.reduce((sum, [, n]) => sum + n, 0);
  const item = copy[active.group_key];
  const empty = !active.can_count;
  const exportLabel = active.group_key === "switch_window" || active.group_key === "early_shutoff"
    ? "下载配电箱校时清单" : "下载原系统修改清单";
  const applyLabel = active.applied ? "撤销整项处理" : partial ? `一键处理剩余项（${active.pending_count} 条）`
    : active.group_key === "lit_stale" ? "关闭剩余的已恢复旧告警" : active.group_key === "early_shutoff" ? "确认全部箱体" : "确认整项处理";
  const compact = "h-8 px-2.5 text-xs";
  return <section aria-label="疑似误报筛选" className="min-w-0 space-y-2.5 text-xs leading-5 tabular-nums [overflow-wrap:anywhere]">
    <header className="sl-card flex flex-wrap items-center justify-between gap-2 rounded-xl px-3.5 py-2.5">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
        <h2 className="text-sm font-bold text-foreground">疑似误报筛选</h2>
        <span>可安全消除：<b className={green}>{total} 条</b>（已处理 {done} 条）</span>
        <span className="text-muted-foreground">保留维修：<b className={red}>{keepTotal} 条</b></span>
      </div>
      <div className="flex min-w-0 flex-1 basis-96 flex-wrap items-center justify-end gap-1.5">
        <div className="relative min-w-0 flex-1 basis-36 sm:max-w-56">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <input type="search" aria-label="搜索告警" placeholder="搜道路、箱号、杆号或告警"
            className="h-8 w-full rounded-lg border border-border/80 bg-background pl-8 pr-2.5 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
            value={keyword} onChange={event => onKeywordChange(event.target.value)} />
        </div>
        <Button type="button" size="sm" variant="outline" className={cn(compact, "gap-1")} data-testid="noise-copy-summary"
          onClick={copySummary}>
          {copied ? <Check className="size-3.5 text-emerald-600" aria-hidden /> : <Copy className="size-3.5 text-primary" aria-hidden />}
          {copied ? "已复制" : "复制汇总"}
        </Button>
        {!!calibrated.size && <Button size="sm" className={compact} variant="outline" disabled={disabled}
          onClick={() => void process(undefined, true)}>全部恢复原状</Button>}
        {!groups.every(g => g.applied) && <Button size="sm" variant="outline"
          className={cn(compact, "border-primary/40 font-semibold text-primary hover:bg-primary/5")}
          disabled={disabled} onClick={() => void process()}>一键按推荐全部处理</Button>}
      </div>
    </header>
    <div className="grid min-w-0 grid-cols-1 items-start gap-2 [@container(min-width:1024px)]:grid-cols-[310px_minmax(0,1fr)] [@container(min-width:1024px)]:gap-3">
      <NoiseRail groups={groups} active={active.group_key} done={done} total={total} hits={hits} select={selectGroup} />
      <section ref={detailRef} data-testid="noise-workspace" aria-label="误报处理明细"
        className="sl-card min-w-0 space-y-3 rounded-xl p-3 sm:p-4">
        <header className="space-y-1.5 border-b pb-2.5">
          <div className={cn(wrap, "justify-between")}>
            <div className={cn(wrap, "gap-y-1")}>
              <span className="rounded-md bg-primary/10 px-2 py-0.5 font-semibold text-primary">{item.tag}</span>
              <h3 className="text-sm font-bold">{item.title}</h3>
            </div>
            <div className="flex flex-wrap items-center gap-1.5" data-testid="noise-actions">
              {!empty && active.group_key !== "lit_stale" &&
                <Button size="sm" variant="outline" className={compact} disabled={busy || exporting || !download}
                  onClick={() => void exportSheet(active.group_key)}>{exportLabel}</Button>}
              {partial && <Button size="sm" variant="outline" className={compact} disabled={disabled}
                onClick={() => void process(active, true)}>撤销整项</Button>}
              {(!empty || active.applied) &&
                <Button size="sm" variant={active.applied ? "outline" : "default"} className={compact}
                  disabled={disabled} onClick={() => void process(active)}>{applyLabel}</Button>}
            </div>
          </div>
          <div className="space-y-0.5">
            {dimming ? <DimmingSummary analysis={dimming} pending={active.pending_count} showNotice={!empty || keep} />
              : card ? <NoiseSummary data={card} /> : <>
              <p className="text-muted-foreground">{active.group_key === "lit_stale" ? "原状态" : "原设置"}：{beforeText(data, active.group_key)}</p>
              <p className={cn(green, "font-semibold")}>↓ 改为：{afterText(data, active.group_key)}</p>
            </>}
          </div>
          {partial && dimming?.applied_1a && dimming.applied_1a.mode !== "all" &&
            <p className={orange}>处理剩余项将替换单灯调光欠流的单独设置。</p>}
          {!empty && !active.applied && (card?.kind === "switch_window" || card?.kind === "sunrise_daylit") &&
            <p className={orange}>点「{applyLabel}」会处理本类全部记录，包括超出下方试算时间范围的告警。</p>}
        </header>
        {receipt && <p className={cn(green, "rounded-lg bg-emerald-500/10 px-3 py-2")} aria-live="polite">{receipt}</p>}
        <div className="space-y-1.5">
          <div className="inline-flex flex-wrap gap-1 rounded-xl border border-border/60 bg-muted/60 p-1" role="group" aria-label="明细类型">
            <button type="button" aria-pressed={!keep} onClick={() => setKeep(false)}
              className="rounded-lg px-3 py-1 font-semibold text-muted-foreground transition-all hover:text-foreground aria-pressed:bg-card aria-pressed:text-emerald-700 aria-pressed:shadow-sm dark:aria-pressed:text-emerald-300">
              可消除明细（已处理 {active.applied_count} / 共 {active.can_count} 条）</button>
            <button type="button" aria-pressed={keep} onClick={() => setKeep(true)}
              className="rounded-lg px-3 py-1 font-semibold text-muted-foreground transition-all hover:text-foreground aria-pressed:bg-card aria-pressed:text-red-700 aria-pressed:shadow-sm dark:aria-pressed:text-red-300">
              消不掉，留真故障（共 {active.keep_count} 条）</button>
          </div>
          {!empty && <p className="text-muted-foreground">{keep ? "以下报警仍留在⑤真故障待处置，不会随本项消除。"
            : `当前仍在报警 ${active.active_count} 条 / 夜间反复出现 ${active.periodic_count} 条，含已处理明细。`}</p>}
          {query && <p className="text-blue-800 dark:text-blue-200">可消除匹配 {canItems.length} 条，留真故障匹配 {keepItems.length} 条。搜索只筛明细，整项操作与下载覆盖本类全部记录。</p>}
          {noPageMatches && <div data-testid="noise-search-cross-hits"
            className="flex flex-wrap items-center gap-1.5 rounded-lg bg-blue-50 px-2.5 py-2 text-blue-900 dark:bg-blue-950 dark:text-blue-100">
            {oppositeCount > 0 ? (
              <button type="button" className="text-left font-semibold underline underline-offset-4" onClick={() => setKeep(!keep)}>
                匹配项在「{keep ? "可消除明细" : "消不掉，留真故障"}」（{oppositeCount} 条），立即查看
              </button>
            ) : <>
              <span>{otherTotal ? `当前类别无匹配，其它类别共匹配 ${otherTotal} 条：` : "全部类别均无匹配记录"}</span>
              {otherHits.map(([key, n]) => <button key={key} type="button" onClick={() => selectGroup(key)}
                className="rounded-full border border-blue-300 bg-white px-2.5 py-1 font-medium hover:bg-blue-100 dark:border-blue-700 dark:bg-blue-900 dark:hover:bg-blue-800">
                {copy[key].short} ({n})
              </button>)}
              <button type="button" className="ml-auto px-1 py-1 underline underline-offset-4"
                onClick={() => onKeywordChange("")}>清空搜索</button>
            </>}
          </div>}
        </div>
        {!keep && empty ? <div className="space-y-1 rounded-lg border border-dashed bg-muted/30 p-5 text-center">
          <p className={cn(green, "font-semibold")}>本类当前无待消除误报</p>
          <DimmingNotice cycle={dimming?.cycle_context} />
          <p className="text-muted-foreground">可切换至「消不掉，留真故障」查看保留维修的记录。</p>
        </div> : !keep && card ? <NoiseCardDetails key={card.kind} data={card} rows={current}
          matchingIds={query ? new Set(canItems.map(r => r.event_id)) : undefined}
          disabled={disabled} locate={locate} onPatrol={onPatrol}
          change={(restore, config) => {
            setReceipt("");
            return config ? apply(active.group_key, restore, config) : apply(active.group_key, restore);
          }} />
          : !keep && dimming ? <DimmingReview key={dimming.primary_band_key + ":" + dimming.applied_1a?.summary}
              analysis={dimming} items={canItems} query={query} disabled={disabled}
              apply={(key, restore, config) => {
                setReceipt("");
                return config ? apply(key, restore, config) : apply(key, restore);
              }} onPatrol={onPatrol} locate={locate} />
          : <Details key={selected + String(keep) + query} items={keep ? keepItems : canItems} onPatrol={onPatrol} locate={locate} />}
        <footer className={cn(wrap, "justify-between border-t pt-2.5")}>
          <p className="min-w-0 flex-1 basis-60 text-muted-foreground">{item.why}<b>明晚还会不会再报？</b>{item.next}</p>
          <Button size="sm" variant="outline" className={compact}
            onClick={() => detailRef.current?.scrollIntoView({ block: "start", behavior: "smooth" })}>返回本类操作</Button>
        </footer>
      </section>
    </div>
  </section>;
}
