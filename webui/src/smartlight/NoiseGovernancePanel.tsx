import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import type { PatrolTarget } from "./PolePatrolDrawer";
import type { CanvasAlarmsResponse, CanvasExportXlsxResponse, NoiseGroup, NoiseGroupKey, SmartLightCanvasFocusTarget } from "./types";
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

type Detail = NoiseGroup["keep_items"][number] & { keep: boolean; status: string };
function Details({ items, onPatrol, locate }: {
  items: Detail[];
  onPatrol?: (target: PatrolTarget) => void;
  locate: (target: SmartLightCanvasFocusTarget) => void;
}) {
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
            {row.road && !row.title.includes(row.road) && <span>{row.road}</span>}
            {box && !row.title.includes(box) && <span>箱号 {box}</span>}
          </div>
          <p data-testid={"alarm-body-" + row.event_id} className="text-muted-foreground">核验依据：{row.evidence || "暂无完整巡测记录"}</p>
          <p className={cn("font-medium", row.keep ? red : green)}>{row.reason}</p>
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
  apply: (key: NoiseGroupKey | "all", restore: boolean) => Promise<boolean>;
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
      const done = calibrated.has(r.rule_key) || r.circuit_resolved;
      details.push({ ...r, keep: false, pole_code: r.has_pole ? r.device_code : "",
        status: (r.periodic ? "周期复发" : "当前未解除") + (done ? " / 已处理" : " / 可消除"),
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
        <p className="text-muted-foreground">只在工作台处理，不改现场参数。搜索只筛明细，处理和下载覆盖整项。</p>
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
              : `可消除 ${g.pending_count} 条${g.applied_count ? " / 已处理 " + g.applied_count + " 条" : ""}`}</span>
          </div>
          <div><h3 className="text-sm font-bold">{item.title}</h3><p className="text-muted-foreground">{item.why}</p></div>
          <div className="space-y-1 rounded-lg border bg-background p-2.5">
            <p className="text-muted-foreground">{key === "lit_stale" ? "原状态" : "原设置"}：{beforeText(data, key)}</p>
            <p className={cn(green, "font-semibold")}>↓ 改为：{afterText(data, key)}</p>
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
              onClick={() => void process(g)}>{g.applied ? "撤销此项" : "确认按此处理"}</Button>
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
      {query && <p>搜索匹配 {matches.length} 条</p>}
      <Details key={selected + String(keep) + query} items={matches} onPatrol={onPatrol} locate={locate} />
      {active && <footer className="flex flex-wrap items-center justify-between gap-3 border-t pt-3">
        <p className="min-w-0 flex-1 basis-56 text-muted-foreground"><b>明晚还会不会再报？</b>{copy[active.group_key].next}</p>
        <div className={wrap}>
          {active.group_key !== "lit_stale" && <Button size="sm" variant="outline" disabled={busy || exporting || !download}
            onClick={() => void exportSheet(active.group_key)}>下载原系统修改清单</Button>}
          <Button size="sm" className="h-auto whitespace-normal" disabled={disabled} variant={active.applied ? "outline" : "default"}
            onClick={() => void process(active)}>{active.applied ? "撤销此项处理" :
              `确认处理（消除 ${active.pending_count} 条，保留 ${active.keep_count} 条真故障）`}</Button>
        </div>
      </footer>}
    </section>}
  </section>;
}
