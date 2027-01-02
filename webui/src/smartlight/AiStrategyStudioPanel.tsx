import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Check,
  Clock,
  Layers,
  ListChecks,
  Moon,
  PlugZap,
  Plus,
  RotateCcw,
  Search,
  Settings2,
  ShieldCheck,
  Sparkles,
  Sun,
  Trash2,
  Zap,
} from "@/icons";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";

export type StudioRpc = <T>(payload: Record<string, unknown>) => Promise<T>;
type Road = { road: string; poles: number; count: number; online: number; plans: string[]; effects: string[]; unmatched: boolean };
type SunInfo = { sunset: string; sunrise: string };
type Season = "today" | "winter" | "summer";
type Point = { minute: number; time: string; kw: number };
type Saved = { id: string; name: string; roads: string[]; active: boolean; start: string; end: string;
  holiday: boolean; curve: Point[]; close: string; open: string; branches: number; ratings: number };
export type StudioCatalog = { today: string; solar: Record<Season, SunInfo>; roads: Road[]; saved: Saved[] };
type Unit = { side: string; effect: string; branch: string; mode: string; pct: number; roads?: string[]; numbers?: string[] };
type Node = { kind: string; clock: string; offset: number; units: Unit[] };
type Spec = { roads: string[]; name: string; start: string; end: string; channel: "lamp" | "relay";
  holiday: boolean; protect: boolean; stagger: boolean; cycle: number; sync_relay: boolean; sync_rating: boolean;
  nodes: Node[]; pole?: string; cabinet?: string };
type Arm = { id: string; road: string; side: string; pole: string; effect: string; special: string;
  cabinet: string; online: boolean; live: boolean; watts: number; values: (number | null)[] };
type Preview = { targets: string[]; arms: Arm[]; curve: Point[]; conflicts: string[]; silent: string[]; errors: string[];
  close: string; open: string; branches: string[]; blocked: number; skipped: number;
  ratings: { line: string; rtu: string; addr: string; amps: number[] }[];
  minimum: number; rated: number; energy: number; saving: number; year: number; month: number };
type CheckItem = { pole: string; effect: string; side: string; controller: string | null; state: string;
  stamp: string | null; target: number | null; watts: number | null; pct: number | null; skipped?: boolean; sent?: string; received?: string };
export type Seed = { plan_id?: string; roads?: string[]; verify?: boolean; intent?: string; cabinet?: string; pole?: string; spec?: Spec };

const input = "h-8 min-w-0 max-w-full rounded-lg border border-border/80 bg-background px-2.5 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring";
const card = "sl-card min-w-0 space-y-3 rounded-xl p-3.5";
const title = "text-sm font-bold text-foreground";
const muted = "text-muted-foreground";
const warning = "text-orange-800 dark:text-orange-300";
const pill = "rounded-lg border border-border/80 bg-card px-2.5 py-1.5 text-xs font-medium transition-all hover:bg-accent aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:font-semibold aria-pressed:text-primary";

const scenarioPresets = [
  ["迎检保障（整夜全亮）", "重大活动迎检保障：日落全亮保持 100% 至日出关灯"],
  ["常规节能（两段调光）", "常规夜间节能：日落全亮，22:00 调至 70%，00:00 调至 50%，日出关灯"],
  ["深夜关辅灯（保主道）", "深夜省电：日落全亮，23:00 辅道灯关闭、主道灯调至 70%，日出关灯"],
] as const;

const fresh = (): Unit => ({ side: "", effect: "", branch: "", mode: "all", pct: 100 });
const unique = (values: string[]) => [...new Set(values.filter(Boolean))];
function formatCircuitAddr(addr: string): string {
  const m = /^(\d+)-([ABCabc])-(\d+)$/.exec(addr.trim());
  if (!m) return addr;
  return `第${m[1]}支路${m[2]!.toUpperCase()}相第${m[3]}回路（${m[1]}-${m[2]!.toUpperCase()}-${m[3]}）`;
}

export function StudioSavedPlans({ catalog, launch, restore }: {
  catalog: StudioCatalog; launch: (seed: Seed) => void; restore: (id: string) => void;
}) {
  if (!catalog.saved.length) return null;
  return (
    <section className={cn(card, "border-primary/25 text-xs")}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className={cn(title, "inline-flex items-center gap-1.5")}>
          <Sparkles className="size-4 text-primary" aria-hidden />
          <span>工作台方案预演 / {catalog.saved.length} 套</span>
        </h3>
        <span className="rounded-full bg-primary/10 px-2.5 py-0.5 text-[11px] font-medium text-primary">
          独立预演沙盘
        </span>
      </div>
      <p className={muted}>独立于现场运行统计。共路时临时方案优先，同级取最近保存的方案，到期或撤销后恢复。</p>
      <div className="grid gap-2.5 [grid-template-columns:repeat(auto-fit,minmax(min(100%,20rem),1fr))]">
        {catalog.saved.map(p => (
          <article key={p.id} className="space-y-2 rounded-xl border border-border/70 bg-muted/25 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <b className="text-sm text-foreground">{p.name}</b>
                <span
                  className={cn(
                    "rounded-full px-2 py-0.5 text-[11px] font-medium",
                    p.active ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300" : "bg-muted text-muted-foreground",
                  )}
                >
                  {p.active ? "生效期内" : "生效期外"}
                </span>
                {p.holiday && (
                  <span className="rounded-full bg-orange-500/15 px-2 py-0.5 text-[11px] font-medium text-orange-800 dark:text-orange-300">
                    临时优先
                  </span>
                )}
              </div>
              <span className="text-[11px] tabular-nums text-muted-foreground">{p.start} 至 {p.end}</span>
            </div>
            <p className="text-foreground">
              <span className="font-medium">{p.roads.join("、")}</span>
              <span className="mx-1.5 text-muted-foreground">/</span>
              <span className="font-mono text-[11px]">分时负荷 {p.curve.map(v => v.time + " " + v.kw + " kW").join(" → ")}</span>
            </p>
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/50 pt-2">
              <span className="text-[11px] text-muted-foreground">
                {p.branches > 0 && `支路 ${p.branches} 路，${p.close} 合闸至 ${p.open} 分闸 / `}分时电流基准 {p.ratings} 条
              </span>
              <div className="flex flex-wrap gap-1.5">
                <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => launch({ plan_id: p.id })}>
                  去 AI 方案页编辑与预览
                </Button>
                <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => restore(p.id)}>
                  撤销工作台方案
                </Button>
              </div>
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}

function recommendations(roads: Road[]) {
  const sorted = [...roads].sort((a, b) => b.online / b.count - a.online / a.count);
  const gap = sorted.find(r => r.online && !r.plans.length && r.effects.length > 1)
    ?? sorted.find(r => r.online && !r.plans.length);
  const festival = sorted.find(r => r.online && r.effects.some(e => /景观|人行/.test(e)));
  const fix = sorted.find(r => r.unmatched && r.online && r.effects.length === 1);
  const offline = roads.filter(r => !r.online).sort((a, b) => b.poles - a.poles)[0];
  return [
    { r: gap, label: "未配方案道路节能", text: "日落提前10分钟全亮，22:00调光70%，00:00双侧梅花隔一亮一调光60%，日出关灯" },
    { r: festival, label: "节假日迎检", text: "节假日临时优先，日落全亮，23:30调光80%，日出关灯" },
    { r: fix, label: "修正灯臂匹配", text: "日落全亮，23:00" + fix?.effects[0] + "调光70%，日出关灯" },
    { r: offline, label: "接触器半夜灯", text: "配电箱接触器日落合闸，00:00分闸" },
  ];
}

function PoleMatrix({ preview, index }: { preview: Preview; index: number }) {
  const [filter, setFilter] = useState("");
  const groups = new Map<string, Map<string, Arm[]>>();
  let lit = 0, off = 0, skipped = 0;
  for (const arm of preview.arms) {
    const value = arm.values[index];
    if (value == null) skipped++;
    else if (value === 0) off++;
    else if (value > 0) lit++;
    if (filter && ![arm.road, arm.pole, arm.effect, arm.special].some(v => v?.includes(filter))) continue;
    const key = arm.road + " / " + arm.side;
    const poles = groups.get(key) ?? new Map<string, Arm[]>();
    poles.set(arm.pole, [...(poles.get(arm.pole) ?? []), arm]);
    groups.set(key, poles);
  }
  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="relative min-w-0 flex-1 basis-44">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <input
            className={cn(input, "w-full pl-8")}
            placeholder="查杆号、用途或保护标记..."
            aria-label="查找灯杆"
            value={filter}
            onChange={e => setFilter(e.target.value)}
          />
        </div>
        <span
          data-testid="studio-pole-slot-summary"
          className="rounded-lg border border-border/70 bg-muted/40 px-2.5 py-1 font-medium tabular-nums text-foreground"
        >
          亮灯 {lit} 盏 / 关灯 {off} 盏 / 跳过 {skipped} 盏
        </span>
      </div>

      <div
        className="grid max-h-80 items-start gap-2.5 overflow-auto rounded-xl border border-slate-800 bg-slate-950 p-3 text-slate-100 shadow-inner"
        data-testid="studio-poles"
      >
        {[...groups].map(([key, poles]) => (
          <section key={key}>
            <h4 className="mb-2 flex items-center gap-2 text-[11px] font-semibold text-sky-300">
              <span>{key} / {poles.size} 杆</span>
              <span className="grow border-t border-dashed border-slate-700" />
            </h4>
            <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,132px),1fr))] gap-1.5">
              {[...poles].map(([pole, arms]) => (
                <article key={pole} className="rounded-lg border border-slate-800/90 bg-slate-900/90 px-2.5 py-1.5">
                  <b className="block truncate font-mono text-[11px] text-slate-100">{pole}</b>
                  {arms.map(a => {
                    const v = a.values[index];
                    return (
                      <div key={a.id} className="mt-1 flex items-center gap-1.5 text-[11px]">
                        <span
                          className="size-2 shrink-0 rounded-full"
                          style={{
                            background: v ? "#fde68a" : "#64748b",
                            boxShadow: v ? `0 0 ${v / 7}px #f59e0b` : undefined,
                            opacity: v ? 0.4 + 0.006 * v : 1,
                          }}
                        />
                        <span className="truncate text-slate-300">{a.effect}{a.special && " / " + a.special}</span>
                        <b className={cn("ml-auto shrink-0 font-mono", v ? "text-yellow-200" : "text-slate-400")}>
                          {v == null ? "跳过" : v + "%"}
                        </b>
                      </div>
                    );
                  })}
                </article>
              ))}
            </div>
          </section>
        ))}
        {!groups.size && <p className="py-6 text-center text-slate-400">没有匹配的灯杆</p>}
      </div>
    </div>
  );
}

function Savings({ data }: { data: Preview }) {
  const peak = Math.max(0.001, data.rated);
  const path = data.curve.map(p => `H${p.minute / 2}V${122 - (p.kw / peak) * 106}`).join(" ");
  return (
    <section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className={cn(title, "inline-flex items-center gap-1.5")}>
          <Zap className="size-4 text-primary" aria-hidden />
          <span>24 小时加权负荷与收益</span>
        </h3>
        {!data.errors.length && data.rated > 0 && (
          <div className="flex items-center gap-2 text-[11px] tabular-nums">
            <span className="rounded-full bg-primary/10 px-2.5 py-0.5 font-semibold text-primary">
              参与测算 {data.rated} kW
            </span>
            <span className="rounded-full bg-muted px-2.5 py-0.5 text-muted-foreground">
              最低负荷 {data.minimum}%
            </span>
          </div>
        )}
      </div>

      {data.errors.length || !data.rated ? (
        <p className={cn(warning, "rounded-lg bg-orange-500/10 px-3 py-2")}>
          暂不估算，请核对时段、灯具和供电范围。
        </p>
      ) : (
        <>
          <div className="space-y-1.5 rounded-xl border border-border/60 bg-muted/20 p-2.5">
            <svg viewBox="0 0 720 132" className="h-28 w-full text-primary" role="img" aria-label="正午到次日正午负荷阶梯图">
              <defs>
                <linearGradient id="sl-studio-load-grad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="currentColor" stopOpacity="0.24" />
                  <stop offset="100%" stopColor="currentColor" stopOpacity="0.02" />
                </linearGradient>
              </defs>
              {[16, 69, 122].map(y => (
                <path key={y} d={`M0 ${y}H720`} stroke="currentColor" opacity=".18" strokeDasharray="5 4" />
              ))}
              <path d={`M0 122${path}H720V122Z`} fill="url(#sl-studio-load-grad)" />
              <path d={`M0 122${path}H720`} stroke="currentColor" strokeWidth="2.8" fill="none" strokeLinejoin="round" />
            </svg>
            <div className="flex justify-between px-1 font-mono text-[10.5px] text-muted-foreground">
              {["12:00", "18:00", "00:00", "06:00", "12:00"].map((t, i) => <span key={i}>{t}</span>)}
            </div>
            <div className="flex flex-wrap gap-1.5 pt-1">
              {data.curve.map((p, i) => (
                <span key={i} className="rounded-md border border-border/60 bg-card px-2 py-0.5 font-mono text-[11px] shadow-sm">
                  <strong className="text-primary">{p.time}</strong> / {p.kw} kW
                </span>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {[
              ["单晚耗电", data.energy + " kWh", "text-foreground"],
              ["单晚节电", data.saving + " kWh", "text-primary"],
              ["月省电费", data.month + " 元", "text-emerald-700 dark:text-emerald-300"],
              ["年省电费", data.year + " 元", "text-emerald-700 dark:text-emerald-300"],
            ].map(([k, v, tone]) => (
              <div key={k} className="rounded-xl border border-border/60 bg-muted/25 p-2.5">
                <p className="text-[11px] text-muted-foreground">{k}</p>
                <b className={cn("mt-0.5 block font-mono text-base", tone)}>{v}</b>
              </div>
            ))}
          </div>

          <p className="text-[11px] leading-relaxed text-muted-foreground">
            按参与调光灯具的额定功率和亮度比例计算，以相同时长整夜全亮为对比。电价按 0.78 元/度，按每月 30 晚、每年 365 晚推算，未参与调光的灯具不计入。
          </p>
        </>
      )}
    </section>
  );
}

export function AiStrategyStudioPanel({ rpc, catalog, seed, onSaved, transfer }: {
  rpc: StudioRpc; catalog: StudioCatalog; seed: Seed; onSaved: () => void; transfer?: (seed: Seed) => void;
}) {
  const [spec, setSpec] = useState<Spec>();
  const [intent, setIntent] = useState(seed.intent ?? "");
  const [query, setQuery] = useState("");
  const [preview, setPreview] = useState<Preview>();
  const [pending, setPending] = useState(true);
  const [notes, setNotes] = useState<string[]>([]);
  const [season, setSeason] = useState<Season>("today");
  const [index, setIndex] = useState(0);
  const [busy, setBusy] = useState(false);
  const [checks, setChecks] = useState<CheckItem[]>();
  const [checkFilter, setCheckFilter] = useState("");
  const [diffOnly, setDiffOnly] = useState(false);
  const [recovery, setRecovery] = useState("next");
  const [notice, setNotice] = useState("");
  const [failed, setFailed] = useState(false);
  const begin = useToastAttempt("strategy-studio");
  const initial = useRef({ seed, catalog });
  const scenes = recommendations(catalog.roads);
  const fallback = scenes.find(x => x.r)?.r ?? catalog.roads[0];

  useEffect(() => {
    const { seed: source, catalog: city } = initial.current;
    if (source.spec) { setSpec(source.spec); return; }
    let current = true;
    const road = recommendations(city.roads).find(x => x.r)?.r ?? city.roads[0];
    const { verify, ...params } = source;
    setBusy(true);
    void rpc<{ spec: Spec; notes: string[] }>({ action: "draft", roads: road ? [road.road] : [], ...params })
      .then(async result => {
        if (!current) return;
        setSpec(result.spec);
        setNotes(result.notes);
        if (verify) {
          const info = await rpc<{ rows: CheckItem[] }>({ action: "verify", spec: result.spec });
          if (current) setChecks(info.rows);
        }
      }).catch(() => { if (current) setFailed(true); })
      .finally(() => { if (current) setBusy(false); });
    return () => { current = false; };
  }, [rpc]);

  useEffect(() => {
    if (!spec) return;
    let current = true;
    setPending(true);
    if (!spec.name.trim() || !spec.start || !spec.end || !spec.roads.length) return;
    const timer = window.setTimeout(() => {
      void rpc<Preview>({ action: "preview", spec, season }).then(v => {
        if (current) { setPreview(v); setPending(false); setFailed(false); }
      }).catch(() => { if (current) setFailed(true); });
    }, 180);
    return () => { current = false; window.clearTimeout(timer); };
  }, [rpc, season, spec]);

  async function perform(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    const attempt = begin();
    try { await fn(); } catch (error) {
      const reason = error instanceof Error && /^(生效期内的日出日落时间|日出日落时间不完整|结束日期已经过去|请选择台账中的道路|请补充开关灯时间|相对日出或日落的提前和推迟时间|调光比例请填|请检查钟点的分钟数|请按傍晚到次日清晨的顺序排列)/.test(error.message)
        ? error.message : "操作未完成，请核对道路、时段和灯具范围后重试。";
      attempt.show?.({ tone: "error", message: reason });
    } finally { setBusy(false); }
  }
  function generate(text: string, roads?: string[]) {
    void perform(async () => {
      const data = await rpc<{ spec: Spec; notes: string[] }>({ action: "draft", intent: text,
        roads: roads ?? spec?.roads ?? (fallback ? [fallback.road] : []) });
      setIntent(text); setNotes(data.notes); setIndex(0); setFailed(false); setSpec(data.spec); setNotice("");
    });
  }
  function verify() {
    void perform(async () => {
      setChecks((await rpc<{ rows: CheckItem[] }>({ action: "verify", spec })).rows);
      setCheckFilter(""); setDiffOnly(false); setNotice("");
    });
  }
  function commit() {
    if (!spec || !preview || pending || !window.confirm(`${transfer ? "确认模拟临时调光" : "确认保存到工作台"}《${spec.name}》？涉及 ${spec.roads.join("、")}。不会下发到现场设备。`)) return;
    void perform(async () => {
      const result = await rpc<{ receipt?: string; count?: number; until?: string }>({ action: transfer ? "simulate" : "save", spec, confirmed: true, recovery });
      if (transfer) setNotice(`临时调光模拟记录 ${result.receipt}，参与 ${result.count} 盏，预计 ${result.until} 恢复，未下发。`);
      else onSaved();
    });
  }
  function update(patch: Partial<Spec>) {
    if (!spec) return;
    setSpec({ ...spec, ...patch }); setNotice(""); setPending(true);
  }
  function patchNode(i: number, patch: Partial<Node>) {
    update({ nodes: spec?.nodes.map((n, j) => j === i ? { ...n, ...patch } : n) });
  }
  function channel(relay: boolean) {
    if (!spec) return;
    setIndex(0);
    update({ channel: relay ? "relay" : "lamp", nodes: relay ? [
      { kind: "sunset", clock: "18:00", offset: 0, units: [fresh()] },
      { kind: "fixed", clock: "00:00", offset: 0, units: [{ ...fresh(), mode: "off" }] },
    ] : spec.nodes.map(n => ({ ...n, units: n.units.map(u => ({ ...u, branch: "" })) })) });
  }
  const relay = spec?.channel === "relay";
  const selected = catalog.roads.filter(r => spec?.roads.includes(r.road));
  const effects = unique(selected.flatMap(r => r.effects));
  const arms = preview?.arms ?? [];
  const sides = unique(arms.map(a => a.side));
  const differences = checks?.filter(c => c.state === "有差异") ?? [];
  const sameCount = checks?.filter(c => c.state === "相符").length ?? 0;
  const resendCount = differences.filter(c => c.controller).length;
  const visibleChecks = (diffOnly ? differences : checks ?? []).filter(c =>
    [c.pole, c.controller, c.state, c.effect].some(v => v?.includes(checkFilter)));
  const sun = catalog.solar[season];

  const presets = (
    <section className={cn(card, "border-primary/30 bg-gradient-to-br from-primary/[0.08] via-primary/[0.02] to-transparent")}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2.5">
          <div className="flex size-9 shrink-0 items-center justify-center rounded-xl border border-primary/25 bg-primary/10 text-primary">
            <Sparkles className="size-4" aria-hidden />
          </div>
          <div>
            <h2 className={title}>AI 智能定制控灯方案</h2>
            <p className="text-[11px] text-muted-foreground">用自然语言描述道路、时段与亮度，一键生成可编辑的分时调光沙盘草案</p>
          </div>
        </div>
      </div>

      <div data-testid="ai-strategy-presets" role="group" aria-label="快捷填入控灯需求" className="flex flex-wrap items-center gap-1.5">
        <span className="text-[11px] font-medium text-muted-foreground">快捷填入</span>
        {scenarioPresets.map(([label, text]) => (
          <button
            key={label}
            type="button"
            disabled={busy}
            className="rounded-full border border-primary/25 bg-primary/10 px-2.5 py-1 text-xs font-medium text-primary transition-colors hover:bg-primary/15 disabled:opacity-50"
            onClick={() => setIntent((spec?.roads.join("、") || "该道路") + " " + text)}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="flex flex-wrap items-stretch gap-2">
        <textarea
          rows={2}
          className="min-h-[3.75rem] min-w-0 grow basis-80 resize-y rounded-xl border border-border/80 bg-card p-2.5 text-xs leading-relaxed text-foreground shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          aria-label="控灯需求描述"
          value={intent}
          onChange={e => setIntent(e.target.value)}
          placeholder={`例如：${fallback?.road ?? "所选道路"}日落提前10分钟全亮，22:00${fallback?.effects?.[0] ?? "主道灯"}70%，00:00双侧梅花隔一亮一50%，日出关灯`}
        />
        <Button
          disabled={!intent.trim() || busy}
          onClick={() => generate(intent)}
          className="h-auto min-h-[2.25rem] gap-1.5 px-4 text-xs font-semibold shadow-sm"
        >
          <Sparkles className="size-3.5" aria-hidden />
          生成控灯方案
        </Button>
      </div>

      {scenes.some(s => s.r) && (
        <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
          <span className="text-[11px] text-muted-foreground">实网推荐路段</span>
          {scenes.map(({ r, label, text }) => r && (
            <button
              type="button"
              className="inline-flex items-center gap-1 rounded-lg border border-border/70 bg-card/90 px-2.5 py-1 text-[11px] font-medium transition-colors hover:border-primary/40 hover:bg-accent disabled:opacity-50"
              key={label}
              disabled={busy}
              onClick={() => generate(r.road + text, [r.road])}
            >
              <span className="text-primary">{label}</span>
              <span className="text-muted-foreground">/</span>
              <span>{r.road}</span>
            </button>
          ))}
        </div>
      )}

      {notes.map((n, i) => (
        <p key={i} className="rounded-lg border border-orange-500/30 bg-orange-500/10 px-2.5 py-1.5 font-medium text-orange-800 dark:text-orange-300">
          {n}
        </p>
      ))}
    </section>
  );

  return (
    <div className="min-w-0 space-y-3.5 text-xs leading-relaxed tabular-nums" data-testid="strategy-studio">
      {!transfer && presets}
      {failed && (
        <div className="flex items-center gap-2 rounded-xl border border-orange-500/30 bg-orange-500/10 px-3.5 py-2.5 font-medium text-orange-800 dark:text-orange-300">
          <AlertTriangle className="size-4 shrink-0" aria-hidden />
          <span>暂未取得有效方案，请核对台账或重新生成草案。</span>
        </div>
      )}
      {busy && (
        <p className="rounded-xl border border-primary/25 bg-primary/10 px-3.5 py-2 font-medium text-primary">
          正在核对道路与巡测记录…
        </p>
      )}

      {spec && (
        <fieldset disabled={busy} className="sl-control-grid min-w-0">
          {/* Left Column: 01 Roads & Channel -> 02 Plan Attributes -> 03 Time-Slot Actions */}
          <div className="sl-control-col-6 min-w-0 space-y-3.5">
            {/* Step 01 */}
            <section className={card}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className={cn(title, "inline-flex items-center gap-1.5")}>
                  <Layers className="size-4 text-primary" aria-hidden />
                  <span>{transfer ? "临时精细控灯预演" : "01 / 道路与控制通道"}</span>
                </h3>
                <div className="inline-flex flex-wrap gap-1 rounded-lg border border-border/60 bg-muted/60 p-0.5">
                  <button
                    type="button"
                    aria-pressed={!relay}
                    onClick={() => channel(false)}
                    className={cn(
                      "rounded-md px-2.5 py-1 text-[11px] font-medium transition-all",
                      !relay ? "bg-primary font-semibold text-primary-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    单灯调光方案
                  </button>
                  <button
                    type="button"
                    aria-pressed={relay}
                    onClick={() => channel(true)}
                    className={cn(
                      "rounded-md px-2.5 py-1 text-[11px] font-medium transition-all",
                      relay ? "bg-primary font-semibold text-primary-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    配电箱接触器分路计划
                  </button>
                </div>
              </div>

              {spec.pole || spec.cabinet ? (
                <p className="rounded-lg border border-primary/25 bg-primary/10 px-3 py-2 font-medium text-foreground">
                  限定范围：{spec.pole || spec.cabinet} / {spec.roads.join("、")}
                </p>
              ) : !transfer ? (
                <div className="space-y-2">
                  <div className="relative">
                    <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
                    <input
                      className={cn(input, "w-full pl-8")}
                      aria-label="检索道路"
                      placeholder="输入道路名，支持组合勾选..."
                      value={query}
                      onChange={e => setQuery(e.target.value)}
                    />
                  </div>
                  <div className="flex max-h-36 flex-wrap gap-1.5 overflow-auto rounded-lg border border-border/60 bg-muted/20 p-2">
                    {catalog.roads.filter(r => r.road.includes(query)).map(r => {
                      const checked = spec.roads.includes(r.road);
                      return (
                        <button
                          key={r.road}
                          type="button"
                          className={pill}
                          aria-pressed={checked}
                          disabled={checked && spec.roads.length === 1}
                          onClick={() => {
                            const roads = checked ? spec.roads.filter(x => x !== r.road) : [...spec.roads, r.road];
                            const available = unique(catalog.roads.filter(x => roads.includes(x.road)).flatMap(x => x.effects));
                            const nodes = spec.nodes.map(n => ({ ...n, units: n.units.map(u =>
                              u.effect && !available.includes(u.effect) && available.length === 1 ? { ...u, effect: available[0] } : u) }));
                            if (JSON.stringify(nodes) !== JSON.stringify(spec.nodes)) setNotes(["原灯臂未匹配，已改为" + available[0] + "，请复核"]);
                            update({ roads, nodes });
                          }}
                        >
                          {checked ? "✓ " : ""}{r.road}{" "}
                          <small className="ml-0.5 text-[10.5px] text-muted-foreground">
                            {!r.online ? "无在线单灯控制器" : r.unmatched ? "未匹配灯具" : r.plans.length ? "在运行" : "未配方案"}
                          </small>
                        </button>
                      );
                    })}
                  </div>
                  <p className="font-medium text-primary">已选 {spec.roads.join("、")}</p>
                </div>
              ) : (
                <p className="font-medium text-foreground">{spec.roads.join("、")}</p>
              )}

              {preview && (
                <div className="space-y-1.5 rounded-xl border border-border/60 bg-muted/30 p-3">
                  <b className="block text-foreground">
                    设备情况 / {new Set(arms.map(a => a.pole)).size} 杆，{arms.length} 盏，{(arms.reduce((s, a) => s + a.watts, 0) / 1000).toFixed(2)} kW，关联 {unique(arms.map(a => a.cabinet)).length} 箱
                  </b>
                  <p>
                    近 48 小时应答 {arms.length ? (100 * arms.filter(a => a.online).length / arms.length).toFixed(1) + "%" : "暂无"} / 最近一小时在线 {arms.filter(a => a.live).length} 盏
                  </p>
                  <p>
                    路口及保护灯 {arms.filter(a => a.special === "保护").length} 盏 / 故障或指定关灯 {arms.filter(a => a.special && a.special !== "保护").length} 盏
                  </p>
                  {sides.length > 0 && (
                    <p className={muted}>路侧分布：{sides.map(s => s + " " + arms.filter(a => a.side === s).length + " 盏").join(" / ")}</p>
                  )}
                  {effects.length > 0 && (
                    <p className={muted}>{effects.map(e => e + " " + arms.filter(a => a.effect === e).length).join(" / ")}</p>
                  )}
                  {!effects.includes("辅道灯") && <p className={warning}>没有辅道灯，请按实际用途编排。</p>}
                  {!relay && preview.silent.length > 0 && (
                    <button type="button" className={cn(pill, warning, "border-orange-500/40 bg-orange-500/10")} onClick={() => channel(true)}>
                      <PlugZap className="mr-1 inline size-3.5" aria-hidden />
                      单灯控制器没有回复，改用配电箱定时开关
                    </button>
                  )}
                </div>
              )}
            </section>

            {/* Step 02 */}
            {!transfer && (
              <section className={card}>
                <h3 className={cn(title, "inline-flex items-center gap-1.5")}>
                  <Settings2 className="size-4 text-primary" aria-hidden />
                  <span>02 / 方案属性与保护</span>
                </h3>

                <input
                  className={cn(input, "h-9 w-full font-medium")}
                  maxLength={80}
                  aria-label="方案名称"
                  value={spec.name}
                  onChange={e => update({ name: e.target.value })}
                />

                <div className="flex flex-wrap items-center gap-2">
                  <select className={input} aria-label="方案层级" value={Number(spec.holiday)} onChange={e => update({ holiday: e.target.value === "1" })}>
                    <option value="0">全年常态循环</option>
                    <option value="1">节假日迎检临时优先</option>
                  </select>
                  <input className={cn(input, "font-mono")} type="date" aria-label="生效日期" value={spec.start} onChange={e => update({ start: e.target.value })} />
                  <span className="text-muted-foreground">至</span>
                  <input className={cn(input, "font-mono")} type="date" aria-label="结束日期" value={spec.end} onChange={e => update({ end: e.target.value })} />
                </div>

                <div className="flex flex-wrap items-center gap-2 pt-0.5">
                  <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-border/70 bg-muted/25 px-2.5 py-1.5">
                    <input type="checkbox" className="accent-primary" checked={spec.protect} onChange={e => update({ protect: e.target.checked })} />
                    <span>特殊灯源保护，夜间保持全亮</span>
                  </label>
                  {!relay && (
                    <>
                      <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-border/70 bg-muted/25 px-2.5 py-1.5">
                        <input type="checkbox" className="accent-primary" checked={spec.stagger} onChange={e => update({ stagger: e.target.checked })} />
                        <span>双侧梅花交错</span>
                      </label>
                      <label className="inline-flex items-center gap-1.5 rounded-lg border border-border/70 bg-muted/25 px-2.5 py-1">
                        <span>离线循环补发</span>
                        <select className="rounded border border-border bg-background px-1.5 py-0.5 text-xs" value={spec.cycle} onChange={e => update({ cycle: +e.target.value })}>
                          {[1, 3, 7].map(n => <option key={n} value={n}>{n} 天</option>)}
                        </select>
                      </label>
                    </>
                  )}
                </div>
              </section>
            )}

            {/* Step 03 */}
            <section className={card}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className={cn(title, "inline-flex items-center gap-1.5")}>
                  <Clock className="size-4 text-primary" aria-hidden />
                  <span>{transfer ? "" : "03 / "}分时动作 / {spec.nodes.length} 个时段</span>
                </h3>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-7 gap-1 text-xs"
                  disabled={spec.nodes.length >= 32}
                  onClick={() => {
                    const nodes = [...spec.nodes];
                    const i = nodes.length - 1;
                    nodes.splice(i, 0, { kind: "fixed", clock: "23:00", offset: 0, units: [fresh()] });
                    update({ nodes });
                    setIndex(i);
                  }}
                >
                  <Plus className="size-3" aria-hidden />
                  添加时段
                </Button>
              </div>

              <p className="text-[11px] text-muted-foreground">
                请按傍晚到次日清晨的顺序排列。未设置的灯臂沿用上一时段的亮度。隔杆按同侧杆序计算，梅花交错时西侧和北侧错开一位。
              </p>

              <div className="space-y-2.5">
                {spec.nodes.map((node, i) => (
                  <article
                    key={i}
                    className={cn(
                      "space-y-2.5 rounded-xl border p-3 transition-colors",
                      i === index ? "border-primary/60 bg-primary/[0.05] shadow-sm" : "border-border/70 bg-muted/15",
                    )}
                    onFocus={() => setIndex(i)}
                    onClick={() => setIndex(i)}
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        className={cn(
                          "rounded-md px-2 py-0.5 text-xs font-bold",
                          i === index ? "bg-primary text-primary-foreground" : "bg-primary/10 text-primary",
                        )}
                      >
                        第 {i + 1} 段
                      </button>
                      <select aria-label="时间基准" className={input} value={node.kind} onChange={e => patchNode(i, { kind: e.target.value })}>
                        <option value="sunset">按日落时间</option>
                        <option value="fixed">固定钟点</option>
                        <option value="sunrise">按日出时间</option>
                      </select>
                      {node.kind === "fixed" ? (
                        <input
                          aria-label="固定钟点"
                          type="time"
                          className={cn(input, "font-mono")}
                          value={node.clock}
                          onChange={e => patchNode(i, { clock: e.target.value })}
                        />
                      ) : (
                        <label className="inline-flex flex-wrap items-center gap-1.5 text-[11px]">
                          <input
                            className={cn(input, "w-20 font-mono")}
                            aria-label="相对日出或日落的提前和推迟时间（分钟）"
                            type="number"
                            min="-180"
                            max="180"
                            value={node.offset}
                            onChange={e => patchNode(i, { offset: +e.target.value })}
                          />
                          <span className="text-muted-foreground">分钟，负数提前，正数推迟</span>
                        </label>
                      )}
                      <div className="ml-auto flex items-center gap-2">
                        <button
                          type="button"
                          className="rounded-md bg-primary/10 px-2 py-1 text-[11px] font-medium text-primary hover:bg-primary/15"
                          onClick={() => patchNode(i, { units: [...node.units, fresh()] })}
                        >
                          ＋ 添加灯具规则
                        </button>
                        <button
                          type="button"
                          className="inline-flex items-center gap-0.5 rounded-md px-1.5 py-1 text-[11px] text-muted-foreground hover:bg-destructive/10 hover:text-destructive disabled:opacity-40"
                          disabled={spec.nodes.length === 1}
                          onClick={e => {
                            e.stopPropagation();
                            setIndex(0);
                            update({ nodes: spec.nodes.filter((_, j) => j !== i) });
                          }}
                        >
                          <Trash2 className="size-3" aria-hidden />
                          移除时段
                        </button>
                      </div>
                    </div>

                    <div className="space-y-1.5">
                      {node.units.map((unit, j) => {
                        const edit = (patch: Partial<Unit>) => patchNode(i, { units: node.units.map((u, k) => k === j ? { ...u, ...patch } : u) });
                        return (
                          <div className="flex flex-wrap items-center gap-1.5 rounded-lg border border-border/60 bg-card p-2" key={j}>
                            {relay ? (
                              <select className={input} aria-label="接触器支路" value={unit.branch} onChange={e => edit({ branch: e.target.value })}>
                                <option value="">所有可控支路</option>
                                {(preview?.branches ?? []).map(b => <option key={b}>{b}</option>)}
                              </select>
                            ) : (
                              <>
                                <select className={input} aria-label="路侧" value={unit.side} onChange={e => edit({ side: e.target.value })}>
                                  <option value="">全部路侧</option>
                                  {unique([unit.side, ...arms.map(a => a.side)]).map(s => <option key={s}>{s}</option>)}
                                </select>
                                <select className={input} aria-label="灯具用途" value={unit.effect} onChange={e => edit({ effect: e.target.value })}>
                                  <option value="">全部用途</option>
                                  {unique([unit.effect, ...effects]).map(s => <option key={s}>{s}</option>)}
                                </select>
                              </>
                            )}
                            <select className={input} aria-label="亮灯模式" value={unit.mode} onChange={e => edit({ mode: e.target.value })}>
                              <option value="all">{relay ? "合闸" : "全亮或调光"}</option>
                              {!relay && (
                                <>
                                  <option value="odd">隔一亮一 / 奇亮偶灭</option>
                                  <option value="even">隔一亮一 / 偶亮奇灭</option>
                                  <option value="third">隔二亮一</option>
                                </>
                              )}
                              <option value="off">{relay ? "分闸" : "关灯"}</option>
                            </select>
                            {!relay && unit.mode !== "off" && (
                              <label className="inline-flex items-center gap-1">
                                <input
                                  className={cn(input, "w-16 font-mono")}
                                  aria-label="调光百分比"
                                  type="number"
                                  min={0}
                                  max={100}
                                  value={unit.pct}
                                  onChange={e => edit({ pct: Math.min(100, Math.max(0, +e.target.value)) })}
                                />
                                <span className="text-muted-foreground">%</span>
                              </label>
                            )}
                            {node.units.length > 1 && (
                              <button
                                type="button"
                                className="ml-auto rounded px-1.5 py-0.5 text-[11px] text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                                onClick={() => patchNode(i, { units: node.units.filter((_, k) => k !== j) })}
                              >
                                删除规则
                              </button>
                            )}
                            {!!unit.roads?.length && <small className="text-muted-foreground">{unit.roads.join("、")}</small>}
                            {!!unit.numbers?.length && <small className="text-muted-foreground">限定杆号 {unit.numbers.join("、")}</small>}
                          </div>
                        );
                      })}
                    </div>
                  </article>
                ))}
              </div>
            </section>
          </div>

          {/* Right Column: Pole Matrix Preview -> 24h Load & Savings -> Conflict & Linkage Gate */}
          <div className="sl-control-col-6 min-w-0 space-y-3.5">
            <section className={card}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className={cn(title, "inline-flex items-center gap-1.5")}>
                  <Moon className="size-4 text-primary" aria-hidden />
                  <span>道路双侧逐杆亮灭预览</span>
                </h3>
                <div className="flex flex-wrap items-center gap-1.5">
                  <div className="inline-flex rounded-lg border border-border/60 bg-muted/60 p-0.5">
                    {(["today", "winter", "summer"] as const).map((s, i) => (
                      <button
                        type="button"
                        key={s}
                        aria-pressed={season === s}
                        className={cn(
                          "rounded-md px-2.5 py-1 text-[11px] font-medium transition-all",
                          season === s ? "bg-primary font-semibold text-primary-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
                        )}
                        onClick={() => setSeason(s)}
                      >
                        {["当前", "冬至", "夏至"][i]}
                      </button>
                    ))}
                  </div>
                  <span className="inline-flex items-center gap-1 rounded-full bg-muted/60 px-2.5 py-1 text-[11px] text-muted-foreground">
                    <Sun className="size-3 text-orange-500" aria-hidden />
                    日落 {sun.sunset} / 日出 {sun.sunrise}
                  </span>
                </div>
              </div>

              {pending && preview && (
                <p className="rounded-lg bg-orange-500/10 px-2.5 py-1 text-[11px] font-medium text-orange-800 dark:text-orange-300">
                  重新测算中，以下为上次结果
                </p>
              )}

              {preview ? (
                <>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[11px] text-muted-foreground">切换时段节点：</span>
                    {preview.curve.map((point, i) => (
                      <button
                        type="button"
                        className={cn(pill, "font-mono")}
                        key={i}
                        aria-pressed={i === index}
                        onClick={() => setIndex(i)}
                      >
                        {point.time}
                      </button>
                    ))}
                  </div>
                  <PoleMatrix preview={preview} index={Math.min(index, preview.curve.length - 1)} />
                  <p className="text-[11px] text-muted-foreground">
                    显示目标亮度，不代表现场实测。故障和指定关灯不按保护灯估算，单灯方案跳过无近期应答灯具。
                  </p>
                </>
              ) : (
                <p className="rounded-lg border border-dashed border-border/70 bg-muted/20 p-4 text-center text-muted-foreground">
                  {failed ? "请检查草案" : "正在核对方案，请填全名称、日期与时段"}
                </p>
              )}
            </section>

            {preview && (
              <>
                <Savings data={preview} />

                <section className={card}>
                  <div className="flex items-center justify-between gap-2">
                    <h3 className={cn(title, "inline-flex items-center gap-1.5")}>
                      <ShieldCheck className="size-4 text-primary" aria-hidden />
                      <span>{transfer ? "确认模拟临时调光" : "冲突与联动检查"}</span>
                    </h3>
                  </div>

                  {pending && <p className={warning}>请填全方案属性，等待最新测算。</p>}
                  {preview.errors.map(e => (
                    <p className="rounded-lg border border-orange-500/30 bg-orange-500/10 px-2.5 py-1.5 font-medium text-orange-800 dark:text-orange-300" key={e}>
                      {e}
                    </p>
                  ))}

                  {preview.conflicts.length ? (
                    <p className="rounded-lg border border-orange-500/30 bg-orange-500/10 px-3 py-2 font-medium text-orange-800 dark:text-orange-300">
                      同路段已有方案：{preview.conflicts.join("、")}。{spec.holiday ? "临时优先，结束后恢复" : "同级方案按新方案模拟，请确认范围"}
                    </p>
                  ) : (
                    <p className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/25 bg-emerald-500/10 px-3 py-2 font-medium text-emerald-700 dark:text-emerald-300">
                      <Check className="size-3.5 shrink-0" aria-hidden />
                      <span>该路段没有其他方案，可直接应用。</span>
                    </p>
                  )}

                  {!transfer && (
                    <div className="space-y-2">
                      <div className="space-y-1.5 rounded-xl border border-border/70 bg-muted/20 p-2.5">
                        <label className="flex cursor-pointer items-center gap-2 font-medium text-foreground">
                          <input
                            type="checkbox"
                            className="accent-primary"
                            checked={spec.sync_relay || relay}
                            disabled={relay}
                            onChange={e => update({ sync_relay: e.target.checked })}
                          />
                          <span>同步调整配电箱接触器开关时间 / {preview.close} 合闸，{preview.open} 分闸</span>
                        </label>
                        <details className="pl-5 text-[11px]">
                          <summary className="cursor-pointer font-medium text-primary hover:underline">
                            涉及 {preview.targets.length} 路，可选 {preview.branches.length} 路 / 跳过 {preview.blocked} 路，含共路、停用及 24小时常供电保护（禁断电）
                          </summary>
                          <p className="mt-1 text-muted-foreground">{preview.targets.join("、") || "无安全独立支路"}</p>
                        </details>
                      </div>

                      <div className="space-y-1.5 rounded-xl border border-border/70 bg-muted/20 p-2.5">
                        <label className="flex cursor-pointer items-center gap-2 font-medium text-foreground">
                          <input
                            type="checkbox"
                            className="accent-primary"
                            checked={spec.sync_rating}
                            onChange={e => update({ sync_rating: e.target.checked })}
                          />
                          <span>同步更新各时段回路正常电流标准 / {preview.ratings.length} 条</span>
                        </label>
                        <details className="pl-5 text-[11px]">
                          <summary className="cursor-pointer font-medium text-primary hover:underline">
                            按额定电流和分时功率比折算，仅计归属与功率完整的回路
                          </summary>
                          <div className="mt-1 max-h-36 space-y-0.5 overflow-auto font-mono text-muted-foreground">
                            {preview.ratings.map(r => <p key={r.line}>{r.rtu} / {formatCircuitAddr(r.addr)}：{r.amps.join(" / ")} A</p>)}
                          </div>
                        </details>
                      </div>
                    </div>
                  )}

                  {transfer && (
                    <label className="inline-flex items-center gap-2">
                      <span className="font-medium">自动恢复策略</span>
                      <select className={input} value={recovery} onChange={e => setRecovery(e.target.value)}>
                        <option value="next">下一方案节点</option>
                        <option value="hour">一小时后</option>
                        <option value="sunrise">日出时</option>
                      </select>
                    </label>
                  )}

                  <p className="text-[11px] text-muted-foreground">
                    仅保存在工作台，不向现场下发。季节切换仅供比较，保存与核验请切回当前。
                  </p>

                  <div className="flex flex-wrap items-center gap-2 border-t border-border/60 pt-2.5">
                    <Button
                      onClick={commit}
                      disabled={pending || !!preview.errors.length || season !== "today"}
                      className="h-9 px-4 text-xs font-semibold shadow-sm"
                    >
                      {transfer ? "确认模拟临时调光" : "保存并启用工作台方案"}
                    </Button>
                    {!relay && (
                      <Button
                        variant="outline"
                        disabled={pending || season !== "today"}
                        onClick={verify}
                        className="h-9 gap-1.5 text-xs"
                      >
                        <ListChecks className="size-3.5 text-primary" aria-hidden />
                        昨夜实际亮灯核对
                      </Button>
                    )}
                    {transfer && (
                      <Button
                        type="button"
                        variant="outline"
                        className="h-9 text-xs text-primary"
                        onClick={() => transfer({ spec: { ...spec, holiday: false } })}
                      >
                        转为长期自动方案（用 AI 细化）
                      </Button>
                    )}
                  </div>

                  {notice && (
                    <p className="rounded-lg bg-primary/10 px-2.5 py-1.5 font-medium text-primary">
                      {notice}
                    </p>
                  )}
                </section>
              </>
            )}
          </div>
        </fieldset>
      )}

      {checks && (
        <Sheet open onOpenChange={open => { if (!open) setChecks(undefined); }}>
          <SheetContent className="w-[96vw] space-y-3 overflow-y-auto bg-card p-4 text-xs sm:max-w-[760px] [&>*]:shrink-0">
            <SheetTitle className="pr-9 text-base">昨夜实际亮灯核对</SheetTitle>
            <SheetDescription>按上一轮日落至日出窗口（凌晨时段为本轮夜间至今）最新一次巡检数据对比本方案。历史回执仅供参考，不代表本方案已下发。</SheetDescription>

            <p className="rounded-xl border border-border/70 bg-muted/40 px-3.5 py-2.5 font-semibold tabular-nums text-foreground">
              共 {checks.length} 盏（相符 {sameCount} / 有差异 {differences.length} / 待核 {checks.length - sameCount - differences.length}）
            </p>

            <div className="flex flex-wrap items-center gap-2">
              <div className="relative min-w-0 grow basis-44">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
                <input
                  aria-label="筛选核验记录"
                  placeholder="杆号、控制器或核验结果..."
                  className={cn(input, "w-full pl-8")}
                  value={checkFilter}
                  onChange={e => setCheckFilter(e.target.value)}
                />
              </div>
              <div role="group" aria-label="核验状态" data-testid="studio-verify-filter" className="inline-flex rounded-lg border border-border/60 bg-muted/60 p-0.5">
                {[false, true].map(diff => (
                  <button
                    key={String(diff)}
                    type="button"
                    aria-pressed={diffOnly === diff}
                    className={cn(
                      "rounded-md px-2.5 py-1 text-xs font-medium transition-all",
                      diffOnly === diff
                        ? "bg-primary font-semibold text-primary-foreground shadow-sm"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                    onClick={() => setDiffOnly(diff)}
                  >
                    {diff ? "仅看有差异" : "全部"} ({diff ? differences.length : checks.length})
                  </button>
                ))}
              </div>
              <Button
                size="sm"
                className="h-8 gap-1 text-xs"
                disabled={!resendCount || busy || pending || !!preview?.errors.length || relay}
                onClick={() => void perform(async () => {
                  const result = await rpc<{ receipt: string; count: number }>({ action: "resend", spec });
                  setNotice(`模拟补发记录 ${result.receipt}，涉及 ${result.count} 盏有差异的灯具，未下发到现场。`);
                })}
              >
                <RotateCcw className="size-3" aria-hidden />
                模拟补发差异灯具（{resendCount} 盏）
              </Button>
            </div>

            {notice && <p className="rounded-lg bg-primary/10 px-3 py-1.5 font-medium text-primary">{notice}</p>}
            {!visibleChecks.length && (
              <p className="rounded-xl border border-dashed border-border/70 bg-muted/20 p-6 text-center text-muted-foreground">
                {diffOnly ? "当前无差异记录" : "没有匹配的核验记录"}
              </p>
            )}

            <div className="space-y-2">
              {visibleChecks.map((c, i) => (
                <article key={i} className="space-y-1.5 rounded-xl border border-border/70 bg-muted/15 p-3 [overflow-wrap:anywhere]">
                  <p className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <b className="text-foreground">{[c.pole, c.side, c.effect].filter(Boolean).join(" / ")}</b>
                    <strong
                      className={cn(
                        "whitespace-nowrap rounded-full px-2 py-0.5 text-[11px]",
                        c.state === "有差异"
                          ? "bg-orange-500/15 text-orange-800 dark:text-orange-300"
                          : c.state === "相符"
                            ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                            : "border border-border/70 bg-muted text-muted-foreground",
                      )}
                    >
                      {c.state}
                    </strong>
                    <span className="ml-auto text-muted-foreground max-sm:w-full">控制器 {c.controller || "待核"}</span>
                  </p>
                  <p className="flex flex-wrap gap-x-3 gap-y-1 font-mono text-[11px]">
                    <span className="text-muted-foreground max-sm:w-full">{c.stamp || "昨夜缺测"}</span>
                    <span>目标 {c.target == null ? (c.skipped ? "本轮跳过" : "待核") : c.target + "%"}</span>
                    <span>实测 {c.watts == null ? "待核" : c.watts + " W"}</span>
                    <span>调光 {c.pct == null ? (c.watts != null ? "未上报" : "待核") : c.pct + "%"}</span>
                  </p>
                  <p className="text-[11px] text-muted-foreground">
                    {c.sent ? "末次发令 " + c.sent + " / 回执 " + (c.received || "未返回") : "暂无历史指令记录"}
                  </p>
                </article>
              ))}
            </div>
          </SheetContent>
        </Sheet>
      )}
    </div>
  );
}
