import { useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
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
    tag: "改阈值配置", title: "1. 半夜调光引起的欠流误报",
    why: "灯调暗后电流会变小，按满亮标准判断容易误报。",
    after: "按灯具瓦数和调光亮度核对欠流下限。",
    next: "原系统仍可能按满亮标准报警。下载清单，按实际调光档位核对并调整。",
  },
  ledger: {
    tag: "改台账配置", title: "2. 空回路和灯具瓦数写错引起的误报",
    why: "备用回路没挂灯却开着报警，一控多灯也可能只记了一盏灯的瓦数。",
    before: "空回路、接线对应关系或额定值与巡测不符。",
    after: "只屏蔽确认空载的备用回路，核对接线并按稳定负载校正额定值。",
    next: "台账没改仍可能再报。修改前要核对实际接线、灯头数和线路容量。",
  },
  switch_window: {
    tag: "设缓冲时间", title: "3. 开关灯前后几分钟的瞬时误报",
    why: "箱里先拉闸，单灯晚几分钟才关，就可能报进缆无电或欠流。",
    before: "开关灯交接时的短暂失电或欠流也记为报警。",
    after: "关灯前后 25 分钟核对断电前亮灯记录，早晚开关灯时复核短时欠流。",
    next: "工作台会持续核验。原系统时钟未对齐仍可能再报，请按清单核对开关时间。",
  },
  lit_stale: {
    tag: "核销旧单（不改配置）", title: "4. 灯已经恢复亮灯，把旧报警单关掉",
    why: "最近一夜巡测确认这盏灯已正常亮起，旧报警单还挂着。",
    before: "灯已恢复，旧单仍未关闭。",
    after: "只在工作台核销已确认恢复的旧单，不改报警阈值。",
    next: "以后再发生故障仍会报警。没有恢复亮灯证据的故障继续留给维修人员。",
  },
  early_shutoff: {
    tag: "校时与计划同步", title: "5. 配电箱提前拉闸导致的连片进缆无电",
    why: "清晨同箱多盏灯在同一分钟报失电，可能是箱内时钟或关灯计划不一致。",
    before: "配电箱和单灯的关灯时间可能有偏差。",
    after: "核准箱内时钟，统一关灯时间。夜间连片失电仍要排查。",
    next: "只在工作台处理，原系统仍可能再报。请按清单核对各箱时钟和关灯计划。",
  },
  sunrise_daylit: {
    tag: "开延时与灰色地带", title: "6. 清晨关灯后几分钟的异常亮灯误报",
    why: "关灯状态传回得慢，系统可能把这几分钟算作白天亮灯。",
    after: "按实际回传时差开启亮灯报警延时，或放宽关灯前后的灰色地带。",
    next: "原系统未调整仍可能再报。超出关灯窗口的白天常亮故障继续保留。",
  },
  orphan_ledger: {
    tag: "清理设备台账", title: "7. 无灯杆归属或已拆除单控的孤儿告警",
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
    return `灰色地带${minutes(grey)}，异常亮灯延时${minutes(delay)}（${state}）。`;
  }
  if (key !== "dimming") return copy[key].before;
  const note = data.plan_rules?.find(r => r.rule_key === "under05")?.threshold_note;
  const { unrated_boxes: boxes, unrated_disabled: disabled } = data.funnel;
  return (note?.replace(/^现行参数：/, "") || "单灯欠流档位待核实。")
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

function DimmingSummary({ analysis, pending }: { analysis: DimmingAnalysis; pending: number }) {
  const band = primaryBand(analysis);
  const { applied_1a: lamp, applied_1b: box } = analysis;
  return <>
    <p className="font-semibold">单灯公共参数（{analysis.single_lamp_count} 条） / 配电箱分时基准（{analysis.cabinet_rating_count} 条）</p>
    <p className="text-muted-foreground">原设置：{band
      ? `主因：${band.label}，现行下限${amps(band.threshold_a)}（占 ${band.share_pct}%）`
      : "暂无单灯欠流命中"}</p>
    {lamp || box?.applied ? <p className={cn(green, "font-medium")}>
      {lamp && `1A ${lamp.summary}，已处理 ${lamp.resolved_count} 条。`}
      {box?.applied && `1B 已处理 ${box.resolved_count} 条。`}
      剩余可处理 {pending} 条。
    </p> : <p className={cn(green, "font-medium")}>{band?.threshold_a != null
      ? "主因档共用 1 处公共参数，先试算再修改。" : "先核对灯种、功率和欠流下限。"}配电箱按时段核对基准。</p>}
  </>;
}

function ParameterTable({ bands }: { bands: DimmingBand[] }) {
  const idle = bands.filter(b => !b.hit_count);
  return <div className="overflow-x-auto rounded-lg border">
    <table data-testid="dimming-param-table" className="w-full min-w-[44rem] text-left">
      <thead className="bg-muted text-muted-foreground">
        <tr>{["全城公共参数档位", "现行固定阈值", "预留百分比值", "本档命中条数", "主要灯具瓦数分布"]
          .map(label => <th key={label} className="whitespace-nowrap px-3 py-2 font-medium">{label}</th>)}</tr>
      </thead>
      <tbody>
        {bands.filter(b => b.hit_count > 0).map(b => <tr key={b.band_key} className={cn("border-t", b.is_primary && "bg-primary/5")}>
          <th scope="row" className="whitespace-nowrap px-3 py-2 font-semibold">
            <span>{b.label}</span>{b.is_primary && <span className="ml-2 rounded bg-primary px-1.5 py-0.5 text-[11px] text-primary-foreground">主因</span>}
          </th>
          <td className="whitespace-nowrap px-3 font-mono">{amps(b.threshold_a)}</td>
          <td className="px-3">{percent(b.reserve_pct)}</td>
          <td className="whitespace-nowrap px-3"><strong>{b.hit_count} 条</strong> <span className="text-muted-foreground">({b.share_pct}%)</span></td>
          <td className="min-w-44 px-3 py-2"><div className="flex flex-wrap gap-x-3 gap-y-1">
            {b.wattage_buckets.map(bucket => <span key={bucket.label} className="whitespace-nowrap">
              {bucket.label} <span className="text-muted-foreground">({bucket.count})</span>
            </span>)}
          </div></td>
        </tr>)}
        {!!idle.length && <tr className="border-t text-muted-foreground">
          <td colSpan={5} className="px-3 py-2">
            <details><summary className="cursor-pointer font-medium">其余 {idle.length} 档未命中，查看固定阈值和预留比例</summary>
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
const modes = ["方式 A：改 1 个全局阈值", "方式 B：启用百分比模式", "方式 C：提高小瓦数最低调光"];

function Strategies({ analysis, mode, setMode, choice, select }: {
  analysis: DimmingAnalysis; mode: number; setMode: (index: number) => void;
  choice?: Candidate; select: (value: number) => void;
}) {
  const id = useId();
  const band = primaryBand(analysis);
  const { threshold_simulation: simulation, pct_mode: pct, dim_floor_mode: floor } = analysis;
  return <div className="space-y-3">
    <div role="tablist" aria-label="治理方式" className="flex flex-wrap gap-1 rounded-lg bg-muted p-1">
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
            其中实测低流 {choice.direct_cleared} 条
          </div>
          <div className="rounded-lg border bg-background p-3">
            <span>主因档仍留核查</span><strong className="my-1 block text-lg">{choice.estimated_remain} 条</strong>
            其中实测低流 {choice.direct_remain} 条
          </div>
          <div className="rounded-lg border bg-background p-3">
            <span>防漏报评估</span><strong className={cn("my-1 block text-sm", choice.safety_level === "risk" ? red : orange)}>{choice.safety_label}</strong>
            {choice.safety_note}
          </div>
        </div>
        <p className="text-muted-foreground">只试算主因档 {band.hit_count} 条。{analysis.single_lamp_count > band.hit_count &&
          `其他档位 ${analysis.single_lamp_count - band.hit_count} 条不受影响。`}{simulation.basis_note}</p>
        <p className="rounded-md bg-primary/5 px-3 py-2 font-medium text-primary">
          原系统：单灯告警参数 / 欠流阈值 / {band.label}，{choice.safety_level === "current" ? "维持 " + amps(band.threshold_a)
            : "由 " + amps(band.threshold_a) + " 改为 " + amps(choice.threshold_a)}。试算不修改现场参数。
        </p>
      </> : <p>主因档缺少可核实的固定阈值，暂不试算。</p>)}
      {mode === 1 && (pct.configured ? <>
        <p>{band?.label} 预留比例为 <strong>{percent(pct.reserve_pct)}</strong>。按额定瓦数和 220V 折算下限，启用前请确认原系统支持百分比模式。</p>
        <div className={tiles}>{pct.examples.map(row => <div key={row.watts} className="space-y-1 rounded-lg border bg-background p-3">
          <strong>{row.watts}W（{row.count} 条）</strong>
          <p className="text-sm font-semibold text-primary">下限 {amps(row.pct_limit_a)}</p>
          <p className={row.safe_at_dim50 ? green : orange}>调光 50% 约 {amps(row.dim50_a)}，{row.safe_at_dim50 ? "高于下限" : "仍需核查"}</p>
        </div>)}</div>
      </> : <p>当前城市未配置百分比参数，需先在原系统补齐。</p>)}
      {mode === 2 && (floor.items.length ? <>
        <p>保持主因档下限 {amps(band?.threshold_a ?? null)}，按 220V 折算调光 50% 时可能触发欠流的灯具，共 {floor.covered_count} 条。</p>
        <div className={tiles}>{floor.items.map(row => <div key={row.watts} className="space-y-1 rounded-lg border bg-background p-3">
          <strong>{row.watts}W（{row.count} 条）</strong>
          <p className="text-sm font-semibold text-primary">最低调光 {row.min_dimming_pct}%</p>
          <p className={row.above_threshold ? green : orange}>预计 {amps(row.current_a)}，{row.above_threshold
            ? "高于下限" : row.min_dimming_pct === 100 ? "满亮仍需核查" : "仍触及下限，请再提高一档"}</p>
        </div>)}</div>
      </> : <p>{band?.threshold_a == null ? "缺少固定阈值，暂不能推算最低调光。" : "主因档未发现需要提高最低调光的已知瓦数。"}</p>)}
    </div>
  </div>;
}

type Detail = NoiseGroup["keep_items"][number] & Pick<CanvasAlarmCluster,
  "rule_key" | "rated_w" | "band_key" | "measured_a" | "threshold_a" | "dimming_pct"> & { keep: boolean; status: string };
type DetailProps = {
  items: Detail[];
  onPatrol?: (target: PatrolTarget) => void;
  locate: (target: SmartLightCanvasFocusTarget) => void;
};
type Comparison = { band: string | null; candidate: Candidate };

function SampleComparison({ row, test }: { row: Detail; test: Comparison }) {
  if (row.rule_key !== "under05") return null;
  const { measured_a: measured, threshold_a: limit, rated_w: watts } = row;
  const candidate = test.candidate.threshold_a;
  let result = "其他档位，本次试算不调整";
  let clears = false;
  if (row.band_key === test.band && limit != null) {
    if (measured != null && measured <= limit) {
      clears = measured > candidate;
      result = `实测 ${amps(measured)} ${clears ? ">" : "≤"} ${amps(candidate)} ${clears ? "可消" : "仍留核查"}`;
    } else if (measured != null && watts && watts > 0) {
      const estimate = Math.min(measured, watts * 0.5 / 220);
      clears = candidate < limit && estimate > candidate;
      result = `末次已回升，按 50% 调光估算约 ${amps(Number(estimate.toFixed(4)))}，${clears ? "预计可消" : "仍留核查"}`;
    } else {
      clears = candidate < limit;
      result = `数据不全，按现行下限估算，${clears ? "预计可消" : "仍留核查"}，请复核`;
    }
  }
  return <p className={cn("font-medium", clears ? green : orange)}>方式 A 试算：{result}</p>;
}

type ApplyCalibration = (
  key: NoiseGroupKey | "all" | "under05" | "rating", restore: boolean, config?: DimmingCalibrationConfig | NoiseRuleCalibrationConfig,
) => Promise<boolean>;

function LampActions({ analysis, mode, choice, disabled, apply }: {
  analysis: DimmingAnalysis; mode: number; choice?: Candidate; disabled: boolean; apply: ApplyCalibration;
}) {
  const { applied_1a: saved, pct_mode: pct, dim_floor_mode: floor, primary_band_key: band } = analysis;
  let config: DimmingCalibrationConfig | undefined;
  let label = "暂无可用的 1A 方案";
  if (band && mode === 0 && choice) {
    const value = amps(choice.threshold_a);
    label = choice.safety_level === "current" ? "现行下限未变，请选择更低的阈值"
      : (saved ? "更新 1A 为 " + value : "按 " + value + " 应用 1A") + `（消除 ${choice.estimated_cleared} 条）`;
    if (choice.safety_level !== "current") config = { mode: "global", band_key: band, threshold_a: choice.threshold_a };
  } else if (band && mode === 1 && pct.configured) {
    label = `按百分比 ${percent(pct.reserve_pct)} 应用 1A（消除 ${pct.estimated_cleared} 条）`;
    config = { mode: "pct", band_key: band };
  } else if (band && mode === 2 && floor.clearable_count) {
    label = `按提高最低调光应用 1A（消除 ${floor.clearable_count} 条）`;
    config = { mode: "dim_floor", band_key: band };
  }
  const same = config && saved?.mode === config.mode && saved.band_key === config.band_key
    && (config.mode !== "global" || config.threshold_a === saved.threshold_a);
  return <div data-testid="dimming-1a-actions" className="space-y-2 border-t pt-3">
    <div className={wrap}>
      {band && <Button size="sm" className="h-auto max-w-full whitespace-normal py-2" disabled={disabled || !config || same}
        onClick={() => config && void apply("under05", false, config)}>{same ? "当前选择已生效，无需重复应用" : label}</Button>}
      {saved && <Button size="sm" variant="outline" disabled={disabled}
        onClick={() => void apply("under05", true)}>撤销 1A 设置</Button>}
    </div>
    <p className="text-muted-foreground">仅在工作台按所选方案生效，不改现场参数。未消除项继续保留在待治理列表中。</p>
  </div>;
}

function DimmingReview({ analysis, items, query, locate, onPatrol, disabled, apply }: DetailProps & {
  analysis: DimmingAnalysis; query: string; disabled: boolean; apply: ApplyCalibration;
}) {
  const { applied_1a: saved, applied_1b: boxState } = analysis;
  const [mode, setMode] = useState(saved?.mode === "pct" ? 1 : saved?.mode === "dim_floor" ? 2 : 0);
  const [selected, select] = useState<number | undefined>(
    saved?.band_key === analysis.primary_band_key ? saved?.threshold_a ?? undefined : undefined,
  );
  const [filter, setFilter] = useState("all");
  const main = primaryBand(analysis);
  const simulation = analysis.threshold_simulation;
  const choice = simulation?.candidates.find(c => c.threshold_a === selected)
    ?? simulation?.candidates.find(c => c.threshold_a === simulation.default_candidate_a);
  const filters = analysis.wattage_filters;
  const visible = items.filter(row => {
    if (filter === "all") return true;
    if (filter === "cabinet") return row.rule_key === "rating";
    if (row.rule_key !== "under05") return false;
    const watt = filters.find(f => f.key !== "other" && Number(f.key) === row.rated_w);
    return (watt?.key ?? "other") === filter;
  });
  const chips = [
    { key: "all", label: "全部", count: analysis.single_lamp_count + analysis.cabinet_rating_count },
    ...(analysis.cabinet_rating_count ? [{ key: "cabinet", label: "1B 配电箱回路", count: analysis.cabinet_rating_count }] : []),
    ...filters,
  ];
  return <>
    <section className="min-w-0 space-y-3 rounded-xl border border-primary/25 p-3">
      <header className="space-y-1">
        <div className={wrap}>
          <span className="rounded bg-primary/10 px-2 py-0.5 font-semibold text-primary">全城公共参数</span>
          <span className="text-muted-foreground">单灯告警参数 / 欠流阈值</span>
        </div>
        <h4 className="text-sm font-bold">1A 单灯半夜调光欠流（{analysis.single_lamp_count} 条）</h4>
        {saved && <p className={cn(green, "w-fit rounded-md bg-emerald-500/10 px-2 py-1 font-semibold")}>
          已生效：{saved.summary}（已消 {saved.resolved_count} 条 / 仍留 {saved.remaining_count} 条）
        </p>}
        {saved?.band_key && saved.band_key !== main?.band_key &&
          <p className={orange}>当前主因档已变化。更新 1A 将替换原档位设置。</p>}
        {main && <p>主因档为 <strong className="text-primary">{main.label}</strong>，占单灯命中的 {main.share_pct}%
          {!!analysis.primary_top2_wattages.length && `，其中 ${analysis.primary_top2_wattages.join("/")} 占该档 ${analysis.primary_top2_share_pct}%`}。
          {main.threshold_a == null ? "请先核对档位和下限。" : "同档共用一个阈值，无需逐灯修改。"}</p>}
      </header>
      <p className="text-[11px] text-muted-foreground sm:hidden">左右滑动表格查看各档命中条数和瓦数分布</p>
      <ParameterTable bands={analysis.bands} />
      {!!main && <Strategies analysis={analysis} mode={mode} setMode={setMode} choice={choice} select={select} />}
      {(main || saved) && <LampActions analysis={analysis} mode={mode} choice={choice} disabled={disabled} apply={apply} />}
    </section>
    <section data-testid="dimming-cabinets" className="space-y-2 rounded-xl border p-3">
      <div className={wrap}>
        <span className="rounded bg-orange-500/10 px-2 py-0.5 font-semibold text-orange-800 dark:text-orange-300">逐箱核对</span>
        <span className="text-muted-foreground">配电箱回路 / 分时段额定电流</span>
      </div>
      <div className={cn(wrap, "justify-between")}>
        <h4 className="text-sm font-bold">1B 配电箱调光后回路欠流（{analysis.cabinet_rating_count} 条）</h4>
        <div className={wrap} data-testid="dimming-1b-actions">
          {boxState?.applied ? <>
            <span className={cn(green, "rounded bg-emerald-500/10 px-2 py-1 font-semibold")}>已处理 1B</span>
            <Button size="sm" variant="outline" disabled={disabled}
              onClick={() => void apply("rating", true)}>撤销 1B 处理</Button>
          </> : analysis.cabinet_rating_count > 0 && <Button size="sm" disabled={disabled}
            onClick={() => void apply("rating", false)}>单独处理 1B（{analysis.cabinet_rating_count} 条）</Button>}
        </div>
      </div>
      <p>全城在用配电箱中，{analysis.unrated_active_boxes == null ? "未配分时基准的数量待核实" :
        `有 ${analysis.unrated_active_boxes} 座未配分时基准`}。请按调光时段分别核对回路负载。</p>
      {analysis.cabinet_items.map(box => <article key={box.event_id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-background p-2.5">
        <div className="min-w-0 flex-1 basis-72 space-y-1">
          <div className={wrap}><strong>{box.title}</strong>
            {box.road && !box.title.includes(box.road) && <span>{box.road}</span>}
            {box.rtu_code && !box.title.includes(box.rtu_code) && <span>箱号 {box.rtu_code}</span>}
            <span className="text-muted-foreground">{box.periodic ? "周期复发" : "当前未解除"}</span>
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
      {query && <p className="text-muted-foreground">搜索和筛选只影响抽检列表，参数表与试算仍按全城命中统计。</p>}
    </div>
    <Details key={filter + query} items={visible} onPatrol={onPatrol} locate={locate}
      comparison={mode === 0 && choice ? { band: analysis.primary_band_key, candidate: choice } : undefined} />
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
          {comparison && <SampleComparison row={row} test={comparison} />}
          <p data-testid={"alarm-body-" + row.event_id} className="text-muted-foreground">核验依据：{row.evidence || "暂无完整巡测记录"}</p>
          {(!comparison || row.rule_key !== "under05") &&
            <p className={cn("font-medium", row.keep ? red : green)}>{row.reason}</p>}
        </div>
        <div className={wrap}>
          {row.pole_code && onPatrol && <Button size="sm" variant="outline"
            onClick={() => onPatrol({ pole_code: row.pole_code, event: row.event_id })}>核验巡测</Button>}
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

export function NoiseGovernancePanel({ data, keyword, busy, canApply, apply, download, locate, onPatrol }: {
  data: CanvasAlarmsResponse;
  keyword: string;
  busy: boolean;
  canApply: boolean;
  apply: ApplyCalibration;
  download?: (key: NoiseGroupKey) => Promise<CanvasExportXlsxResponse>;
  locate: (target: SmartLightCanvasFocusTarget) => void;
  onPatrol?: (target: PatrolTarget) => void;
}) {
  const groups = data.noise_groups ?? [];
  const [selected, setSelected] = useState<NoiseGroupKey>();
  const [keep, setKeep] = useState(false);
  const [receipt, setReceipt] = useState("");
  const [exporting, setExporting] = useState(false);
  const begin = useToastAttempt("noise-fix");
  const detailRef = useRef<HTMLElement>(null);
  const receiptRef = useRef<HTMLParagraphElement>(null);
  const active = groups.find(g => g.group_key === selected);
  const dimming = active?.dimming_analysis;
  const card = active?.card_analysis;
  const partial = !active?.applied && (dimming
    ? dimming.applied_1a || dimming.applied_1b?.applied
    : card && (active?.applied_count || active?.rule_keys.some(key =>
      data.plan_rules?.some(rule => rule.rule_key === key && rule.calibrated))));
  const count = (field: "can_count" | "keep_count" | "applied_count" | "pending_count") => groups.reduce((total, g) => total + g[field], 0);
  const calibrated = new Set(data.plan_rules?.filter(r => r.calibrated).map(r => r.rule_key));
  const disabled = busy || !canApply;
  const query = keyword.trim().toLowerCase();
  const showReceipt = (message: string) => {
    setReceipt(message);
    requestAnimationFrame(() => receiptRef.current?.scrollIntoView?.({ block: "nearest" }));
  };

  async function process(group?: NoiseGroup, restore = !!group?.applied) {
    const key = group?.group_key ?? "all";
    if (!await apply(key, restore)) return;
    const label = group ? copy[group.group_key].title.slice(3) : `全部 ${groups.length} 项`;
    const pending = group?.pending_count ?? count("pending_count");
    const retained = group?.keep_count ?? count("keep_count");
    showReceipt(restore
      ? `已撤销「${label}」的处理，单独整定的回路和通信维保专账不受影响。`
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
      showReceipt(`已下载《${file.filename}》，共 ${file.row_count} 行，请在原系统核对后修改。`);
    } catch {
      attempt.show?.({ tone: "error", message: "清单未能导出，请刷新告警后重试。" });
    } finally { setExporting(false); }
  }

  const details: Detail[] = [];
  if (active ? !keep : query) {
    for (const r of data.clusters) {
      if (r.kind !== "plan_false" || !r.rule_key || (active && !active.rule_keys.includes(r.rule_key))) continue;
      const done = r.resolved ?? (calibrated.has(r.rule_key) || r.circuit_resolved);
      details.push({ ...r, keep: false, pole_code: r.has_pole ? r.device_code : "",
        status: (r.periodic ? "周期复发" : "当前未解除") + (active?.dimming_analysis
          ? (done ? " / 已处理" : dimming?.applied_1a && r.rule_key === "under05" ? " / 仍留核查" : " / 可消除") : (done ? " / 已处理" : " / 可消除")),
        reason: r.recommendation || "核验通过，按推荐在工作台消除。" });
    }
  }
  if (active ? keep : query) {
    for (const g of active ? [active] : groups) {
      for (const r of g.keep_items) details.push({ ...r, keep: true, status: "真故障待处置" });
    }
  }
  const matches = query ? details.filter(r => query.split(/\s+/).every(word =>
    [r.title, r.road, r.pole_code, r.device_code, r.rtu_code, r.evidence, r.reason, r.status]
      .some(text => text?.toLowerCase().includes(word)))) : details;

  return <section aria-label="配置与阈值降噪" className="space-y-3 text-xs leading-5 tabular-nums [overflow-wrap:anywhere]">
    <header className="sl-card flex flex-wrap items-center justify-between gap-3 rounded-xl p-4">
      <div><h2 className="text-base font-bold">哪些报警能消掉，哪些还要修？</h2>
        <p className="text-muted-foreground">只在工作台处理，不改现场参数。搜索只筛明细，{dimming ? "下载覆盖整项。" : "整项操作与下载覆盖全部明细。"}</p>
      </div>
      <div className={wrap}>
        {!groups.every(g => g.applied) && <Button size="sm" disabled={disabled} onClick={() => void process()}>一键按推荐全部处理</Button>}
        {!!calibrated.size && <Button size="sm" variant="outline" disabled={disabled} onClick={() => void process(undefined, true)}>全部恢复原状</Button>}
      </div>
    </header>
    <div className="sl-card flex flex-wrap gap-x-6 gap-y-1 rounded-xl px-4 py-3">
      <span>可安全消除的误报：<b className={green}>{count("can_count")} 条</b>（已处理 {count("applied_count")} 条）</span>
      <span>验算后仍异常、必须保留维修：<b className={red}>{count("keep_count")} 条</b>（不会被误消）</span>
    </div>
    <div className="grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(min(100%,max(46%,21rem)),1fr))]">
      {groups.map(g => {
        const key = g.group_key;
        const item = copy[key];
        const open = key === selected;
        return <article key={key} data-testid={"noise-group-" + key}
          className={cn("flex min-w-0 flex-col gap-3 rounded-xl border bg-card p-4",
            open && "border-primary ring-1 ring-primary", g.applied && "border-emerald-500/50 bg-emerald-500/5")}>
          <div className="flex flex-wrap items-center justify-between gap-2 font-semibold">
            <span className={cn("rounded px-2 py-0.5", key === "lit_stale" ? [green,"bg-emerald-500/15"]
              : key === "switch_window" || key === "early_shutoff" || key === "sunrise_daylit" ? "bg-primary/10 text-primary" : [orange,"bg-orange-500/15"])}>{item.tag}</span>
            <span className={g.applied ? green : orange}>{g.applied ? `已生效（消掉 ${g.applied_count} 条）`
              : g.card_analysis && g.applied_count ? `已处理 ${g.applied_count} 条 / 剩余 ${g.pending_count} 条`
              : `可消除 ${g.pending_count} 条${g.applied_count ? " / 已处理 " + g.applied_count + " 条" : ""}`}</span>
          </div>
          <div><h3 className="text-sm font-bold">{item.title}</h3><p className="text-muted-foreground">{item.why}</p></div>
          <div className="space-y-1 rounded-lg border bg-background p-2.5">
            {g.dimming_analysis ? <DimmingSummary analysis={g.dimming_analysis} pending={g.pending_count} /> : g.card_analysis ? <NoiseSummary data={g.card_analysis} /> : <>
              <p className="text-muted-foreground">{key === "lit_stale" ? "原状态" : "原设置"}：{beforeText(data, key)}</p>
              <p className={cn(green, "font-semibold")}>↓ 改为：{afterText(data, key)}</p>
            </>}
          </div>
          <div className={cn(wrap,"mt-auto font-medium")}>
            <span className={cn(green,"rounded-md bg-emerald-500/10 px-2 py-1")}>能消除 {g.can_count} 条</span>
            <span className={cn(red,"rounded-md bg-red-500/10 px-2 py-1")}>消不掉 {g.keep_count} 条（留真故障）</span>
          </div>
          <div className={cn(wrap,"justify-between border-t pt-2")}>
            <Button size="sm" variant="outline" aria-expanded={open} onClick={() => {
              setSelected(key); setKeep(false);
              requestAnimationFrame(() => detailRef.current?.scrollIntoView?.({ block: "start", behavior: "smooth" }));
            }}>{open ? "正在查看明细" : "查看能消哪些"}</Button>
            <Button size="sm" variant={g.applied ? "outline" : "default"} disabled={disabled}
              onClick={() => void process(g)}>{g.applied ? "撤销此项" : g.dimming_analysis ? "处理整项" : "确认按此处理"}</Button>
          </div>
        </article>;
      })}
    </div>
    {receipt && <p ref={receiptRef} className={cn(green, "rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3")} aria-live="polite">{receipt}</p>}
    {(active || query) && <section ref={detailRef} className="space-y-3 rounded-xl border-2 border-primary bg-card p-3">
      <div className={cn(wrap, "justify-between")}>
        <h3 className="text-sm font-bold">{active ? copy[active.group_key].title : `全部 ${groups.length} 项搜索结果`}</h3>
        {active && <Button size="sm" variant="outline" onClick={() => setSelected(undefined)}>收起明细</Button>}
      </div>
      {active && <>
        <div className={wrap}>
          <button type="button" aria-pressed={!keep} onClick={() => setKeep(false)}
            className="rounded-full border px-3 py-1 aria-pressed:border-emerald-600 aria-pressed:bg-emerald-500/10">
            改完能消除的明细（共 {active.can_count} 条）</button>
          <button type="button" aria-pressed={keep} onClick={() => setKeep(true)}
            className="rounded-full border px-3 py-1 aria-pressed:border-red-500 aria-pressed:bg-red-500/10">
            消不掉，留在真故障的明细（共 {active.keep_count} 条）</button>
        </div>
        <p className="text-muted-foreground">{keep ? "以下报警仍留在⑤真故障待处置，不会随本项消除。"
          : `当前未解除 ${active.active_count} 条 / 周期复发 ${active.periodic_count} 条，含已处理明细。`}</p>
      </>}
      {query && (!card || keep) && <p>搜索匹配 {matches.length} 条</p>}
      {!keep && card && active ? <NoiseCardDetails key={card.kind} data={card} query={query}
        rows={data.clusters.filter(r => r.kind === "plan_false" && r.rule_key && active.rule_keys.includes(r.rule_key))}
        disabled={disabled} locate={locate} onPatrol={onPatrol}
        change={(restore, config) => {
          setReceipt("");
          return config ? apply(active.group_key, restore, config) : apply(active.group_key, restore);
        }} />
        : !keep && dimming ? <DimmingReview key={dimming.primary_band_key + ":" + dimming.applied_1a?.summary}
            analysis={dimming} items={matches} query={query} disabled={disabled}
            apply={(key, restore, config) => {
              setReceipt("");
              return config ? apply(key, restore, config) : apply(key, restore);
            }} onPatrol={onPatrol} locate={locate} />
        : <Details key={selected + String(keep) + query} items={matches} onPatrol={onPatrol} locate={locate} />}
      {active && <footer className="flex flex-wrap items-center justify-between gap-3 border-t pt-3">
        <p className="min-w-0 flex-1 basis-56 text-muted-foreground"><b>明晚还会不会再报？</b>{copy[active.group_key].next}</p>
        <div className={wrap}>
          {active.group_key !== "lit_stale" && <Button size="sm" variant="outline" disabled={busy || exporting || !download}
            onClick={() => void exportSheet(active.group_key)}>下载原系统修改清单</Button>}
          {(card?.kind === "switch_window" || card?.kind === "early_shutoff") &&
            <Button size="sm" variant="outline" disabled={busy || exporting || !download}
              onClick={() => void exportSheet(active.group_key)}>下载配电箱校时清单</Button>}
          {partial && dimming?.applied_1a && dimming.applied_1a.mode !== "all" &&
            <span className="text-muted-foreground">处理剩余项将替换 1A 的单独设置。</span>}
          {card && !active.applied && (card.kind === "switch_window" || card.kind === "sunrise_daylit") &&
            <span className="text-muted-foreground">整项处理覆盖所有档位，含试算超窗项。</span>}
          {partial && <Button size="sm" variant="outline" disabled={disabled}
            onClick={() => void process(active, true)}>撤销整项</Button>}
          <Button size="sm" className={cn("h-auto whitespace-normal", card && "py-2")} disabled={disabled} variant={active.applied ? "outline" : "default"}
            onClick={() => void process(active)}>{dimming || card
              ? active.applied ? "撤销整项处理" : partial ? `一键处理剩余项（${active.pending_count} 条）`
                : card?.kind === "lit_stale" ? "一键核销剩余" : card?.kind === "early_shutoff" ? "确认全部箱体" : "确认整项处理"
              : active.applied ? "撤销此项处理" :
              `确认处理（消除 ${active.pending_count} 条，保留 ${active.keep_count} 条真故障）`}</Button>
        </div>
      </footer>}
    </section>}
  </section>;
}
