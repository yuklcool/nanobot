import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";

export type StudioRpc = <T>(payload: Record<string, unknown>) => Promise<T>;
type Road = { road: string; poles: number; count: number; online: number; plans: string[]; effects: string[]; unmatched: boolean };
type Sun = { sunset: string; sunrise: string };
type Season = "today" | "winter" | "summer";
type Point = { minute: number; time: string; kw: number };
type Saved = { id: string; name: string; roads: string[]; active: boolean; start: string; end: string;
  holiday: boolean; curve: Point[]; close: string; open: string; branches: number; ratings: number };
export type StudioCatalog = { today: string; solar: Record<Season, Sun>; roads: Road[]; saved: Saved[] };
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
type Check = { pole: string; effect: string; side: string; controller: string | null; state: string;
  stamp: string | null; target: number | null; watts: number | null; pct: number | null; sent?: string; received?: string };
export type Seed = { plan_id?: string; roads?: string[]; verify?: boolean; intent?: string; cabinet?: string; pole?: string; spec?: Spec };
const input = "min-w-0 max-w-full rounded-md border border-border bg-background px-2 py-1.5 text-xs text-foreground";
const card = "sl-card min-w-0 space-y-3 rounded-xl p-3.5";
const title = "text-sm font-bold text-foreground";
const muted = "text-muted-foreground";
const warning = "text-orange-800 dark:text-orange-300";
const wrap = "flex flex-wrap items-center gap-2";
const pill = "rounded-lg border border-border px-2.5 py-1.5 hover:bg-accent aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-primary";
const scenarioPresets = [
  ["迎检保障（整夜全亮）", "重大活动迎检保障：日落全亮保持 100% 至日出关灯"],
  ["常规节能（两段调光）", "常规夜间节能：日落全亮，22:00 调至 70%，00:00 调至 50%，日出关灯"],
  ["深夜关辅灯（保主道）", "深夜省电：日落全亮，23:00 辅道灯关闭、主道灯调至 70%，日出关灯"],
] as const;
const fresh = (): Unit => ({ side: "", effect: "", branch: "", mode: "all", pct: 100 });
const unique = (values: string[]) => [...new Set(values.filter(Boolean))];

export function StudioSavedPlans({ catalog, launch, restore }: {
  catalog: StudioCatalog; launch: (seed: Seed) => void; restore: (id: string) => void;
}) {
  if (!catalog.saved.length) return null;
  return <section className={cn(card, "text-xs")}>
    <h3 className={title}>工作台方案预演 / {catalog.saved.length} 套</h3>
    <p className={muted}>独立于现场运行统计。共路时临时方案优先，同级取最近保存的方案，到期或撤销后恢复。</p>
    {catalog.saved.map(p => <article key={p.id} className="space-y-2 border-t pt-2">
      <div className={wrap}><b>{p.name}</b><span className="text-primary">{p.active ? "生效期内" : "生效期外"}</span>
        {p.holiday && "临时优先"} {p.start} 至 {p.end}
        <Button size="sm" variant="outline" onClick={() => launch({ plan_id: p.id })}>去 AI 方案页编辑与预览</Button>
        <Button size="sm" variant="outline" onClick={() => restore(p.id)}>撤销工作台方案</Button></div>
      <p>{p.roads.join("、")} / 分时负荷 {p.curve.map(v => v.time + " " + v.kw + " kW").join(" → ")}</p>
      <p className={muted}>{p.branches > 0 && `支路 ${p.branches} 路，${p.close} 合闸至 ${p.open} 分闸 / `}分时电流基准 {p.ratings} 条</p>
    </article>)}
  </section>;
}

function recommendations(roads: Road[]) {
  const sorted = [...roads].sort((a, b) => b.online / b.count - a.online / a.count);
  const gap = sorted.find(r => r.online && !r.plans.length && r.effects.length > 1)
    ?? sorted.find(r => r.online && !r.plans.length);
  const festival = sorted.find(r => r.online && r.effects.some(e => /景观|人行/.test(e)));
  const fix = sorted.find(r => r.unmatched && r.online && r.effects.length === 1);
  const offline = roads.filter(r => !r.online).sort((a,b) => b.poles - a.poles)[0];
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
  return <>
    <div className={wrap}><input className={cn(input, "grow")} placeholder="查杆号、用途或保护标记" aria-label="查找灯杆"
      value={filter} onChange={e => setFilter(e.target.value)} />
      <span data-testid="studio-pole-slot-summary" className="font-medium text-foreground">
        亮灯 {lit} 盏 / 关灯 {off} 盏 / 跳过 {skipped} 盏
      </span></div>
    <div className="grid max-h-80 items-start gap-2 overflow-auto rounded-xl bg-slate-950 p-3 text-slate-100" data-testid="studio-poles">
      {[...groups].map(([key, poles]) => <section key={key}>
        <h4 className="mb-2 flex items-center gap-2 text-sky-200">{key} / {poles.size} 杆<span className="grow border-t border-dashed border-slate-600" /></h4>
        <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,126px),1fr))] gap-1.5">
          {[...poles].map(([pole, arms]) => <article key={pole} className="rounded-lg bg-slate-800 px-2 py-1.5">
            <b className="text-[11px]">{pole}</b>
            {arms.map(a => {
              const v = a.values[index];
              return <div key={a.id} className="mt-1 flex items-center gap-1 text-[11px]">
                <span className="size-2 shrink-0 rounded-full" style={{ background: v ? "#fde68a" : "#64748b",
                  boxShadow: v ? `0 0 ${v / 8}px #fbbf24` : undefined, opacity: v ? .4 + .006*v : 1 }} />
                <span>{a.effect}{a.special && " / " + a.special}</span>
                <b className={cn("ml-auto", v ? "text-yellow-200" : "text-slate-300")}>{v == null ? "跳过" : v + "%"}</b>
              </div>;
            })}
          </article>)}
        </div>
      </section>)}
      {!groups.size && "没有匹配的灯杆"}
    </div>
  </>;
}

function Savings({ data }: { data: Preview }) {
  const peak = Math.max(.001, data.rated);
  const path = data.curve.map(p => `H${p.minute / 2}V${125-p.kw/peak*112}`).join(" ");
  return <section className={card}>
    <h3 className={title}>24 小时加权负荷与收益</h3>
    {data.errors.length || !data.rated ? <p className={warning}>暂不估算，请核对时段、灯具和供电范围。</p> : <>
      <div className={wrap}><b>参与测算 {data.rated} kW</b><span>最低负荷 {data.minimum}%</span></div>
      <svg viewBox="0 0 720 132" className="w-full text-primary" role="img" aria-label="正午到次日正午负荷阶梯图">
        {[13, 69, 125].map(y => <path key={y} d={`M0 ${y}H720`} stroke="currentColor" opacity=".25" strokeDasharray="5 4" />)}
        <path d={`M0 125${path}H720`} stroke="currentColor" strokeWidth="3" fill="currentColor" fillOpacity=".14" />
      </svg>
      <div className="flex justify-between text-muted-foreground">{["12:00","18:00","00:00","06:00","12:00"].map((t,i) => <span key={i}>{t}</span>)}</div>
      <div className={wrap}>{data.curve.map((p,i) => <span key={i}>{p.time} / {p.kw} kW</span>)}</div>
      <div className="grid grid-cols-2 gap-2">
        {[["单晚耗电",data.energy+" kWh"],["单晚节电",data.saving+" kWh"],["月省电费",data.month+" 元"],["年省电费",data.year+" 元"]].map(([k,v]) =>
          <div key={k} className="rounded-lg bg-primary/5 p-2"><p className={muted}>{k}</p><b className="text-base text-primary">{v}</b></div>)}
      </div>
      <p className={muted}>按参与调光灯具的额定功率和亮度比例计算，以相同时长整夜全亮为对比。电价按 0.78 元/度，按每月 30 晚、每年 365 晚推算，未参与调光的灯具不计入。</p>
    </>}
  </section>;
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
  const [checks, setChecks] = useState<Check[]>();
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
          const info = await rpc<{ rows: Check[] }>({ action: "verify", spec: result.spec });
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
      setChecks((await rpc<{ rows: Check[] }>({ action: "verify", spec })).rows);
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
  const differences = checks?.filter(c => c.state === "有差异") ?? [];
  const sameCount = checks?.filter(c => c.state === "相符").length ?? 0;
  const resendCount = differences.filter(c => c.controller).length;
  const visibleChecks = (diffOnly ? differences : checks ?? []).filter(c =>
    [c.pole, c.controller, c.state, c.effect].some(v => v?.includes(checkFilter)));
  const sun = catalog.solar[season];
  const presets = <section className={cn(card, "border-primary/30 bg-gradient-to-r from-primary/10 to-transparent")}>
    <div className={wrap}><h2 className={title}>AI 智能定制控灯方案</h2><span className={muted}>描述道路、时段与亮度，生成可编辑的模拟方案</span></div>
    <div data-testid="ai-strategy-presets" role="group" aria-label="快捷填入控灯需求" className="flex flex-wrap items-center gap-1.5">
      <span className={muted}>快捷填入</span>
      {scenarioPresets.map(([label, text]) => <button key={label} type="button" disabled={busy}
        className="rounded-full bg-primary/10 px-2.5 py-1 text-primary hover:bg-primary/15 disabled:opacity-50"
        onClick={() => setIntent((spec?.roads.join("、") || "该道路") + " " + text)}>{label}</button>)}
    </div>
    <div className={wrap}>
      <textarea rows={2} className={cn(input, "grow basis-80 resize-y")} aria-label="控灯需求描述" value={intent} onChange={e => setIntent(e.target.value)}
        placeholder={`例如：${fallback?.road ?? "所选道路"}日落提前10分钟全亮，22:00东侧主道灯70%，00:00双侧梅花隔一亮一50%，日出关灯`} />
      <Button disabled={!intent.trim() || busy} onClick={() => generate(intent)}>生成控灯方案</Button>
    </div>
    <div className={wrap}>{scenes.map(({ r, label, text }) => r && <button type="button" className={pill} key={label} disabled={busy}
      onClick={() => generate(r.road + text, [r.road])}>{label} / {r.road}</button>)}</div>
    {notes.map((n,i) => <p key={i} className={warning}>{n}</p>)}
  </section>;
  return <div className="min-w-0 space-y-3 text-xs leading-relaxed tabular-nums" data-testid="strategy-studio">
    {!transfer && presets}
    {failed && <p className={warning}>暂未取得有效方案，请核对台账或重新生成草案。</p>}
    {busy && <p className="text-primary">正在核对道路与巡测记录…</p>}
    {spec && <fieldset disabled={busy} className="sl-control-grid min-w-0">
      <div className="sl-control-col-6 min-w-0 space-y-3">
        <section className={card}>
          <div className={wrap}><h3 className={title}>{transfer ? "临时精细控灯预演" : "01 / 道路与控制通道"}</h3>
            <button className={pill} aria-pressed={!relay} onClick={() => channel(false)}>单灯调光方案</button>
            <button className={pill} aria-pressed={relay} onClick={() => channel(true)}>配电箱接触器分路计划</button>
          </div>
          {spec.pole || spec.cabinet ? <p>限定范围：{spec.pole || spec.cabinet} / {spec.roads.join("、")}</p> : !transfer ? <>
            <input className={cn(input, "w-full")} aria-label="检索道路" placeholder="输入道路名，支持组合勾选" value={query} onChange={e => setQuery(e.target.value)} />
            <div className="flex max-h-36 flex-wrap gap-1.5 overflow-auto">
              {catalog.roads.filter(r => r.road.includes(query)).map(r => {
                const checked = spec.roads.includes(r.road);
                return <button key={r.road} className={pill} aria-pressed={checked} disabled={checked && spec.roads.length === 1}
                  onClick={() => {
                    const roads = checked ? spec.roads.filter(x => x !== r.road) : [...spec.roads, r.road];
                    const available = unique(catalog.roads.filter(x => roads.includes(x.road)).flatMap(x => x.effects));
                    const nodes = spec.nodes.map(n => ({ ...n, units: n.units.map(u =>
                      u.effect && !available.includes(u.effect) && available.length === 1 ? { ...u, effect: available[0] } : u) }));
                    if (JSON.stringify(nodes) !== JSON.stringify(spec.nodes)) setNotes(["原灯臂未匹配，已改为" + available[0] + "，请复核"]);
                    update({ roads, nodes });
                  }}>{checked ? "✓ " : ""}{r.road} <small className={muted}>{!r.online ? "无在线单灯控制器" : r.unmatched ? "未匹配灯具" : r.plans.length ? "在运行" : "未配方案"}</small></button>;
              })}
            </div>
            <p className="text-primary">已选 {spec.roads.join("、")}</p>
          </> : <p>{spec.roads.join("、")}</p>}
          {preview && <div className="space-y-1.5 rounded-lg bg-muted/60 p-2.5">
            <b>设备情况 / {new Set(arms.map(a => a.pole)).size} 杆，{arms.length} 盏，{(arms.reduce((s,a) => s+a.watts,0)/1000).toFixed(2)} kW，关联 {unique(arms.map(a => a.cabinet)).length} 箱</b>
            <p>近 48 小时应答 {arms.length ? (100 * arms.filter(a => a.online).length / arms.length).toFixed(1) + "%" : "暂无"} / 最近一小时在线 {arms.filter(a => a.live).length} 盏</p>
            <p>路口及保护灯 {arms.filter(a => a.special === "保护").length} 盏 / 故障或指定关灯 {arms.filter(a => a.special && a.special !== "保护").length} 盏</p>
            <p className={muted}>{effects.map(e => e+" "+arms.filter(a => a.effect === e).length).join(" / ")}</p>
            {!effects.includes("辅道灯") && <p className={warning}>没有辅道灯，请按实际用途编排。</p>}
            {!relay && preview.silent.length > 0 && <button className={cn(pill, warning)} onClick={() => channel(true)}>单灯控制器没有回复，改用配电箱定时开关</button>}
          </div>}
        </section>
        {!transfer && <section className={card}>
          <h3 className={title}>02 / 方案属性</h3>
          <input className={cn(input, "w-full")} maxLength={80} aria-label="方案名称" value={spec.name} onChange={e => update({ name: e.target.value })} />
          <div className={wrap}>
            <select className={input} aria-label="方案层级" value={Number(spec.holiday)} onChange={e => update({ holiday: e.target.value === "1" })}>
              <option value="0">全年常态循环</option><option value="1">节假日迎检临时优先</option>
            </select>
            <input className={input} type="date" aria-label="生效日期" value={spec.start} onChange={e => update({ start: e.target.value })} />
            至<input className={input} type="date" aria-label="结束日期" value={spec.end} onChange={e => update({ end: e.target.value })} />
          </div>
          <div className={wrap}>
            <label><input type="checkbox" checked={spec.protect} onChange={e => update({ protect: e.target.checked })} /> 特殊灯源保护，夜间保持全亮</label>
            {!relay && <><label><input type="checkbox" checked={spec.stagger} onChange={e => update({ stagger: e.target.checked })} /> 双侧梅花交错</label>
              <label>离线循环补发 <select className={input} value={spec.cycle} onChange={e => update({ cycle: +e.target.value })}>
                {[1,3,7].map(n => <option key={n} value={n}>{n} 天</option>)}</select></label></>}
          </div>
        </section>}

        <section className={card}>
          <div className={wrap}><h3 className={title}>分时动作 / {spec.nodes.length} 个时段</h3>
            <button className={pill} disabled={spec.nodes.length >= 32} onClick={() => {
              const nodes = [...spec.nodes]; const i = nodes.length - 1;
              nodes.splice(i, 0, { kind: "fixed", clock: "23:00", offset: 0, units: [fresh()] });
              update({ nodes }); setIndex(i);
            }}>＋ 添加时段</button>
          </div>
          <p className={muted}>请按傍晚到次日清晨的顺序排列。未设置的灯臂沿用上一时段的亮度。隔杆按同侧杆序计算，梅花交错时西侧和北侧错开一位。</p>
          {spec.nodes.map((node, i) => <article key={i} className={cn("space-y-2 rounded-lg border p-2", i === index ? "border-primary/60 bg-primary/5" : "border-border")}
            onFocus={() => setIndex(i)} onClick={() => setIndex(i)}>
            <div className={wrap}>
              <button className="font-bold text-primary">第 {i+1} 段</button>
              <select aria-label="时间基准" className={input} value={node.kind} onChange={e => patchNode(i, { kind: e.target.value })}>
                <option value="sunset">按日落时间</option><option value="fixed">固定钟点</option><option value="sunrise">按日出时间</option>
              </select>
              {node.kind === "fixed" ? <input aria-label="固定钟点" type="time" className={input} value={node.clock} onChange={e => patchNode(i, { clock: e.target.value })} />
                : <label><input className={cn(input, "w-20")} aria-label="相对日出或日落的提前和推迟时间（分钟）" type="number" min="-180" max="180" value={node.offset}
                    onChange={e => patchNode(i, { offset: +e.target.value })} /> 分钟，负数提前，正数推迟</label>}
              <button className="text-primary" onClick={() => patchNode(i, { units: [...node.units, fresh()] })}>＋ 添加灯具规则</button>
              <button className={muted} disabled={spec.nodes.length === 1} onClick={e => {
                e.stopPropagation(); setIndex(0); update({ nodes: spec.nodes.filter((_,j) => j !== i) });
              }}>移除时段</button>
            </div>
            {node.units.map((unit,j) => {
              const edit = (patch: Partial<Unit>) => patchNode(i, { units: node.units.map((u,k) => k === j ? { ...u, ...patch } : u) });
              return <div className={wrap} key={j}>
                {relay ? <select className={input} aria-label="接触器支路" value={unit.branch} onChange={e => edit({ branch: e.target.value })}>
                  <option value="">所有可控支路</option>{(preview?.branches ?? []).map(b => <option key={b}>{b}</option>)}
                </select> : <>
                  <select className={input} aria-label="路侧" value={unit.side} onChange={e => edit({ side: e.target.value })}>
                    <option value="">全部路侧</option>{unique([unit.side,...arms.map(a => a.side)]).map(s => <option key={s}>{s}</option>)}
                  </select>
                  <select className={input} aria-label="灯具用途" value={unit.effect} onChange={e => edit({ effect: e.target.value })}>
                    <option value="">全部用途</option>{unique([unit.effect,...effects]).map(s => <option key={s}>{s}</option>)}
                  </select></>}
                <select className={input} aria-label="亮灯模式" value={unit.mode} onChange={e => edit({ mode: e.target.value })}>
                  <option value="all">{relay ? "合闸" : "全亮或调光"}</option>
                  {!relay && <><option value="odd">隔一亮一 / 奇亮偶灭</option><option value="even">隔一亮一 / 偶亮奇灭</option>
                    <option value="third">隔二亮一</option></>}
                  <option value="off">{relay ? "分闸" : "关灯"}</option>
                </select>
                {!relay && unit.mode !== "off" && <label><input className={cn(input,"w-16")} aria-label="调光百分比" type="number" min={0} max={100}
                  value={unit.pct} onChange={e => edit({ pct: Math.min(100,Math.max(0,+e.target.value)) })} />%</label>}
                {node.units.length > 1 && <button className={muted} onClick={() => patchNode(i, { units: node.units.filter((_, k) => k !== j) })}>删除规则</button>}
                {!!unit.roads?.length && <small>{unit.roads.join("、")}</small>}
                {!!unit.numbers?.length && <small>限定杆号 {unit.numbers.join("、")}</small>}
              </div>;
            })}
          </article>)}
        </section>
      </div>
      <div className="sl-control-col-6 min-w-0 space-y-3">
        <section className={card}>
          <div className={wrap}><h3 className={title}>道路双侧逐杆亮灭预览</h3>
            {(["today","winter","summer"] as const).map((s,i) => <button key={s} aria-pressed={season === s} className={pill}
              onClick={() => setSeason(s)}>{["当前","冬至","夏至"][i]}</button>)}
            <span className={muted}>日落 {sun.sunset} / 日出 {sun.sunrise}</span>
          </div>
          {pending && preview && <p className={warning}>重新测算中，以下为上次结果</p>}
          {preview ? <>
            <div className={wrap}>{preview.curve.map((point,i) => <button className={pill} key={i} aria-pressed={i === index}
              onClick={() => setIndex(i)}>{point.time}</button>)}</div>
            <PoleMatrix preview={preview} index={Math.min(index, preview.curve.length-1)} />
            <p className={muted}>显示目标亮度，不代表现场实测。故障和指定关灯不按保护灯估算，单灯方案跳过无近期应答灯具。</p>
          </> : <p className={muted}>{failed ? "请检查草案" : "正在核对方案，请填全名称、日期与时段"}</p>}
        </section>
        {preview && <>
          <Savings data={preview} />
          <section className={card}>
            <h3 className={title}>{transfer ? "确认模拟临时调光" : "冲突与联动检查"}</h3>
            {pending && <p className={warning}>请填全方案属性，等待最新测算。</p>}
            {preview.errors.map(e => <p className={warning} key={e}>{e}</p>)}
            {preview.conflicts.length ? <p className={warning}>同路段已有方案：{preview.conflicts.join("、")}。{spec.holiday ? "临时优先，结束后恢复" : "同级方案按新方案模拟，请确认范围"}</p>
              : <p className="text-primary">该路段没有其他方案，可直接应用。</p>}
            {!transfer && <>
              <label className="block"><input type="checkbox" checked={spec.sync_relay || relay} disabled={relay} onChange={e => update({ sync_relay: e.target.checked })} />
                同步调整配电箱接触器开关时间 / {preview.close} 合闸，{preview.open} 分闸</label>
              <details><summary className="cursor-pointer text-primary">涉及 {preview.targets.length} 路，可选 {preview.branches.length} 路 / 跳过 {preview.blocked} 路，含共路、停用及 24小时常供电保护（禁断电）</summary>
                <p>{preview.targets.join("、") || "无安全独立支路"}</p></details>
              <label className="block"><input type="checkbox" checked={spec.sync_rating} onChange={e => update({ sync_rating: e.target.checked })} />
                同步更新各时段回路正常电流标准 / {preview.ratings.length} 条</label>
              <details><summary className="cursor-pointer text-primary">按额定电流和分时功率比折算，仅计归属与功率完整的回路</summary>
                <div className="max-h-36 overflow-auto">{preview.ratings.map(r => <p key={r.line}>{r.rtu} / {r.addr}：{r.amps.join(" / ")} A</p>)}</div>
              </details>
            </>}
            {transfer && <label>自动恢复策略 <select className={input} value={recovery} onChange={e => setRecovery(e.target.value)}>
              <option value="next">下一方案节点</option><option value="hour">一小时后</option><option value="sunrise">日出时</option>
            </select></label>}
            <p className={muted}>仅保存在工作台，不向现场下发。季节切换仅供比较，保存与核验请切回当前。</p>
            <div className={wrap}>
              <Button onClick={commit} disabled={pending || !!preview.errors.length || season !== "today"}>{transfer ? "确认模拟临时调光" : "保存并启用工作台方案"}</Button>
              {!relay && <Button variant="outline" disabled={pending || season !== "today"} onClick={verify}>昨夜实际亮灯核对</Button>}
              {transfer && <button className={pill} onClick={() => transfer({ spec: { ...spec, holiday: false } })}>转为长期自动方案（用 AI 细化）</button>}
            </div>
            {notice && <p className="text-primary">{notice}</p>}
          </section>
        </>}
      </div>
    </fieldset>}
    {checks && <Sheet open onOpenChange={open => { if (!open) setChecks(undefined); }}>
      <SheetContent className="w-[96vw] overflow-y-auto bg-card p-4 text-xs sm:max-w-[760px]">
        <SheetTitle className="pr-9">昨夜实际亮灯核对</SheetTitle>
        <SheetDescription>按昨夜最后一次巡检数据对比本方案。历史回执仅供参考，不代表本方案已下发。</SheetDescription>
        <p className="rounded-lg bg-muted/60 px-3 py-2 font-medium tabular-nums">
          共 {checks.length} 盏（相符 {sameCount} / 有差异 {differences.length} / 待核 {checks.length - sameCount - differences.length}）
        </p>
        <div className={wrap}><input aria-label="筛选核验记录" placeholder="杆号、控制器或核验结果" className={cn(input, "grow")} value={checkFilter} onChange={e => setCheckFilter(e.target.value)} />
          <div role="group" aria-label="核验状态" data-testid="studio-verify-filter" className={wrap}>
            {[false, true].map(diff => <button key={String(diff)} type="button" aria-pressed={diffOnly === diff}
              className={cn(pill, "rounded-full aria-pressed:text-blue-800 dark:aria-pressed:text-blue-200")}
              onClick={() => setDiffOnly(diff)}>
              {diff ? "仅看有差异" : "全部"} ({diff ? differences.length : checks.length})
            </button>)}
          </div>
          <Button size="sm" disabled={!resendCount || busy || pending || !!preview?.errors.length || relay} onClick={() => void perform(async () => {
            const result = await rpc<{ receipt: string; count: number }>({ action: "resend", spec });
            setNotice(`模拟补发记录 ${result.receipt}，涉及 ${result.count} 盏有差异的灯具，未下发到现场。`);
          })}>模拟补发差异灯具（{resendCount} 盏）</Button></div>
        {notice && <p className="text-primary">{notice}</p>}
        {!visibleChecks.length && <p className={muted}>{diffOnly ? "当前无差异记录" : "没有匹配的核验记录"}</p>}
        {visibleChecks.map((c,i) =>
          <article key={i} className="space-y-1 border-b py-2 [overflow-wrap:anywhere]">
            <p className="flex flex-wrap items-center gap-x-2">
              <b>{c.pole} / {c.side} / {c.effect}</b>
              <strong className={cn("whitespace-nowrap", c.state === "有差异" ? warning : "text-primary")}>{c.state}</strong>
              <span className="max-sm:w-full">控制器 {c.controller || "待核"}</span>
            </p>
            <p className="flex flex-wrap gap-x-2">
              <span className="max-sm:w-full">{c.stamp || "昨夜缺测"}</span>
              <span>目标 {c.target == null ? "待核" : c.target+"%"}</span>
              <span>实测 {c.watts == null ? "待核" : c.watts+" W"}</span>
              <span>调光 {c.pct == null ? "待核" : c.pct+"%"}</span>
            </p>
            <p className={muted}>{c.sent ? "末次发令 "+c.sent+" / 回执 "+(c.received || "未返回") : "暂无历史指令记录"}</p>
          </article>)}
      </SheetContent>
    </Sheet>}
  </div>;
}
