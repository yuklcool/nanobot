import { useEffect, useState } from "react";
import { PlugZap, Search } from "@/icons";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import type { NanobotClient } from "@/lib/nanobot-client";
import { cn } from "@/lib/utils";

type Mode = "mute_empty" | "tune_rating";
type Line = {
  rturoad_id: string; addr: string; rated_a: number | null; warn_enabled: boolean;
  current_a: number | null; peak_a: number | null; pole_count: number; lamp_count: number;
  mode: Mode | null; saved: Mode | null; applied: boolean; recommended_a: number | null;
  dimmed_a: number | null; basis: string; loaded_missing: boolean; target: boolean;
};
type Lamp = {
  pole_code: string; road: string; rturoad_id: string | null; suggested_id?: string; basis: string;
};
type Box = { rtu_code: string; name: string; circuits: Line[]; lamps: Lamp[] };
type Preview = { boxes: Box[]; summary: { unbound: number; automatic: number; manual: number } };
type Action = Mode | "restore_config" | "bind_suggested" | "bind_manual" | "restore_bindings";
type Request = {
  action: Action; scope: "all" | "cabinet" | "pole" | "circuit";
  rtu_code?: string; rturoad_id?: string; pole_codes?: string[];
};
type Apply = (label: string, request: Request) => void;
const field = "h-8 w-full min-w-0 rounded-lg border border-border/80 bg-background px-2.5 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring";
const amps = (a: number | null) => a == null ? "暂无数据" : a.toFixed(2) + "A";
const actions = { mute_empty: "屏蔽空载", tune_rating: "调整额定电流" };
const needsAction = (c: Line) => !!c.mode && !c.saved;
function circuitLabel(addr: string) {
  const m = /^(\d+)-([ABC])-(\d+)$/.exec(addr);
  return m ? `第${m[1]}支路${m[2]}相第${m[3]}回路` : "";
}
function formatCircuit(addr: string | undefined) {
  if (!addr) return "";
  const label = circuitLabel(addr);
  return label ? `${addr}（${label}）` : addr;
}

function Bindings({ box, apply }: { box: Box; apply: Apply }) {
  const [target, setTarget] = useState("");
  const [street, setStreet] = useState("");
  const [checked, setChecked] = useState<string[]>([]);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const poles = new Map<string, Lamp[]>();
  for (const lamp of box.lamps) {
    if (!street || lamp.road === street) {
      const group = poles.get(lamp.pole_code) ?? [];
      group.push(lamp);
      poles.set(lamp.pole_code, group);
    }
  }
  const codes = [...poles.keys()].sort((a, b) => a.localeCompare(b, "zh", { numeric: true }));
  const pending = codes.filter(code => poles.get(code)?.some(h => !h.rturoad_id));
  const targets = box.circuits.filter(c => c.target);
  const address = (key: string) => formatCircuit(box.circuits.find(c => c.rturoad_id === key)?.addr);
  const rtu_code = box.rtu_code;
  if (!box.lamps.length) return <p className="rounded-lg border border-border/60 bg-muted/20 p-3 text-muted-foreground">该箱灯具均已在原系统台账绑定。</p>;
  return <>
    <section className="space-y-2.5 rounded-xl border border-border/75 bg-muted/25 p-3">
      <h4 className="font-bold text-foreground">人工指定本箱有负载的回路</h4>
      <select className={field} value={street} aria-label="补绑路段"
        onChange={e => { setStreet(e.target.value); setChecked([]); setStart(""); setEnd(""); }}>
        <option value="">本箱全部路段</option>
        {[...new Set(box.lamps.map(h => h.road).filter(Boolean))].map(r => <option key={r}>{r}</option>)}
      </select>
      <select className={field} value={target} aria-label="目标回路" onChange={e => setTarget(e.target.value)}>
        <option value="">{targets.length ? "请选择有负载的回路" : "暂无可安全指定的回路"}</option>
        {targets.map(c => <option key={c.rturoad_id} value={c.rturoad_id}>
          {c.addr}{circuitLabel(c.addr) ? `（${circuitLabel(c.addr)}）` : ""} 实测 {amps(c.current_a)} 峰值 {amps(c.peak_a)} 已绑 {c.pole_count} 杆
        </option>)}
      </select>
      {pending.length > 1 && <div className="grid grid-cols-2 gap-2">
        <select className={field} value={start} aria-label="起始杆号"
          onChange={e => { setStart(e.target.value); setEnd(""); setChecked([]); }}>
          <option value="">选择起始杆</option>
          {pending.map(p => <option key={p}>{p}</option>)}
        </select>
        <select className={field} value={end} disabled={!start} aria-label="截止杆号"
          onChange={e => {
            setEnd(e.target.value);
            setChecked(pending.slice(pending.indexOf(start), pending.indexOf(e.target.value) + 1));
          }}>
          <option value="">选择截止杆</option>
          {pending.slice(pending.indexOf(start)).map(p => <option key={p}>{p}</option>)}
        </select>
      </div>}
      <div className="flex flex-wrap items-center gap-2 pt-0.5">
        <Button size="sm" variant="outline" className="h-8 text-xs" disabled={!pending.length}
          onClick={() => { setStart(""); setEnd(""); setChecked(checked.length === pending.length ? [] : pending); }}>
          {pending.length && checked.length === pending.length ? "清空选择" : "全选本段未绑杆"}
        </Button>
        <Button size="sm" className="h-8 text-xs font-semibold" disabled={!target || !checked.length}
          onClick={() => apply("将所选 " + checked.length + " 杆的全部未绑灯具指定到 " + address(target),
            { action: "bind_manual", scope: "pole", rtu_code, rturoad_id: target, pole_codes: checked })}>
          指定绑定 {checked.length} 杆
        </Button>
      </div>
    </section>
    {codes.map(code => {
      const lamps = poles.get(code)!;
      const first = lamps.find(h => !h.rturoad_id);
      const bound = lamps.find(h => h.rturoad_id);
      const args = { scope: "pole" as const, rtu_code, pole_codes: [code] };
      return <article className={cn(
        "space-y-1.5 rounded-xl border border-border/75 border-l-4 bg-card p-3",
        bound?.rturoad_id ? "border-l-emerald-500" : first?.suggested_id ? "border-l-primary" : "border-l-orange-500",
      )} key={code}>
        <label className="flex cursor-pointer items-center gap-2 font-semibold text-foreground">
          {first && <input type="checkbox" className="accent-primary" checked={checked.includes(code)} onChange={e => {
            setStart(""); setEnd("");
            setChecked(e.target.checked ? [...checked, code] : checked.filter(p => p !== code));
          }} />}
          {code}（{lamps.length} 盏）
        </label>
        {bound?.rturoad_id && <p className="font-medium text-emerald-700 dark:text-emerald-300">已补绑 {address(bound.rturoad_id)}，{bound.basis}</p>}
        {first && <p>{first.suggested_id && <strong className="text-primary">推荐 {address(first.suggested_id)} </strong>}{first.basis}</p>}
        <div className="flex flex-wrap gap-1.5 pt-0.5">
          {first?.suggested_id && <Button size="sm" variant="outline" className="h-7 text-xs"
            onClick={() => apply("补绑 " + code + " 到 " + address(first.suggested_id!), { ...args, action: "bind_suggested" })}>采用推荐</Button>}
          {bound && <Button size="sm" variant="outline" className="h-7 text-xs"
            onClick={() => apply("撤销 " + code + " 的补绑", { ...args, action: "restore_bindings" })}>撤销补绑</Button>}
        </div>
      </article>;
    })}
  </>;
}

export function CircuitGovernanceDrawer({ client, initialBox, initialBinding, road, changed, close }: {
  client: NanobotClient; initialBox: string; initialBinding?: boolean; road: string; changed?: () => void; close: () => void;
}) {
  const [data, setData] = useState<Preview>();
  const [code, setCode] = useState(initialBox);
  const [boxQuery, setBoxQuery] = useState("");
  const [binding, setBinding] = useState(!!initialBinding);
  const [filter, setFilter] = useState<"all" | "pending" | "loaded">("all");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let active = true;
    void client.requestMutation<Preview>("smartlight.canvas.circuits_preview", {}).then(result => {
      if (active) setData(result);
    }).catch(() => { if (active) setMessage("暂时无法读取回路，请稍后重试。"); });
    return () => { active = false; };
  }, [client, revision]);

  const box = data?.boxes.find(b => b.rtu_code === code);
  const boxes = code ? (box ? [box] : []) : data?.boxes ?? [];
  const lines = boxes.flatMap(b => b.circuits);
  const lamps = boxes.flatMap(b => b.lamps);
  const pending = lamps.filter(h => !h.rturoad_id);
  const automatic = pending.filter(h => h.suggested_id).length;
  const unbound = data?.boxes.flatMap(b => b.lamps).filter(h => h.road === road && !h.rturoad_id).length;
  const scope = code ? { scope: "cabinet" as const, rtu_code: code } : { scope: "all" as const };
  const region = code ? "本箱" : "全城";
  const term = boxQuery.trim().toLowerCase();
  const matches = code ? [] : boxes.filter(b =>
    (binding ? b.lamps.length : b.circuits.length) && (!term || (b.rtu_code + b.name).toLowerCase().includes(term)
      || b.lamps.some(h => (h.road + h.pole_code).toLowerCase().includes(term))));
  const listed = !code && term ? matches.flatMap(b => b.circuits) : lines;
  const groups = {
    all: listed,
    pending: listed.filter(needsAction),
    loaded: listed.filter(c => c.loaded_missing),
  };
  const visibleLines = groups[filter];
  const visibleBoxes = binding || filter === "all" ? matches
    : matches.filter(b => b.circuits.some(filter === "pending" ? needsAction : c => c.loaded_missing));

  function apply(label: string, request: Request) {
    if (busy || !window.confirm((box?.name || region) + "，确认" + label + "？仅更新工作台。")) return;
    setBusy(true);
    setMessage("正在重新核对负载与灯具绑定情况…");
    void client.requestMutation<{ changed: number }>("smartlight.canvas.circuits_act", request).then(result => {
      setData(undefined);
      setMessage("已更新 " + result.changed + " 项");
      setRevision(v => v + 1);
      changed?.();
    }).catch(() => setMessage("未能完成操作，请刷新并核对当前负载与绑定情况。")).finally(() => setBusy(false));
  }

  return <Sheet open onOpenChange={open => { if (!open && !busy) close(); }}>
    <SheetContent data-testid="circuit-drawer"
      className="flex w-[calc(100vw-1rem)] flex-col gap-3 overflow-y-auto bg-card p-4 text-xs tabular-nums sm:max-w-[660px] sm:p-5 [&>*]:shrink-0">
      <SheetTitle className="flex items-center gap-2 pr-6 text-base font-bold">
        <PlugZap className="size-4 text-primary" aria-hidden />
        <span>回路与未绑灯具一键配置</span>
      </SheetTitle>
      <SheetDescription className="text-xs leading-relaxed">仅调整工作台参考值和告警显示，不修改现场保护设置或原系统台账。</SheetDescription>
      {(busy || message || !data) && (
        <div role="status" className="rounded-lg border border-primary/25 bg-primary/5 px-3 py-1.5 font-medium text-primary">
          {busy || message ? message : "正在核对近 48 小时回路负载…"}
        </div>
      )}
      {!data && message && !busy && <Button onClick={() => { setMessage(""); setRevision(v => v + 1); }}>重新读取</Button>}
      {data && <fieldset disabled={busy} className="min-w-0 space-y-3">
        <div className="rounded-xl border border-primary/25 bg-primary/[0.05] p-3 leading-relaxed">
          全城未绑 <strong className="font-mono text-foreground">{data.summary.unbound}</strong> 盏，可推算 <strong className="font-mono text-primary">{data.summary.automatic}</strong> 盏，需指定 <strong className="font-mono text-foreground">{data.summary.manual}</strong> 盏
          {road && <strong className="mt-0.5 block text-primary">{road}未绑 {unbound} 盏</strong>}
        </div>
        <select className={field} value={code} aria-label="回路配置范围" onChange={e => { setCode(e.target.value); setMessage(""); }}>
          <option value="">全城</option>
          {data.boxes.map(b => <option key={b.rtu_code} value={b.rtu_code}>{b.rtu_code} {b.name}</option>)}
        </select>
        <div className="grid grid-cols-2 gap-1 rounded-xl border border-border/70 bg-muted/60 p-1">
          {["空回路与额定电流调整", "未绑回路灯具补绑"].map((title, i) =>
            <button key={title} type="button" aria-pressed={binding === !!i}
              className={cn(
                "rounded-lg px-2.5 py-2 font-medium transition-all",
                binding === !!i ? "bg-primary font-semibold text-primary-foreground shadow-sm" : "text-muted-foreground hover:bg-card hover:text-foreground",
              )}
              onClick={() => setBinding(!!i)}>{title}</button>)}
        </div>
        {binding ? <>
          <p className="font-medium text-muted-foreground">{region}未绑 {pending.length} 盏，可推算 {automatic} 盏，需指定 {pending.length - automatic} 盏</p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" className="h-8 text-xs font-semibold" disabled={!automatic} onClick={() => apply("补绑 " + automatic + " 盏推荐灯具",
              { ...scope, action: "bind_suggested" })}>一键补绑{region}推荐回路</Button>
            <Button size="sm" variant="outline" className="h-8 text-xs" disabled={pending.length === lamps.length} onClick={() =>
              apply("撤销 " + (lamps.length - pending.length) + " 盏补绑，含人工指定", { ...scope, action: "restore_bindings" })}>
              撤销{region}补绑</Button>
          </div>
          {box && <Bindings key={code} box={box} apply={apply} />}
        </> : <>
          <p className="leading-relaxed text-muted-foreground">{region} {lines.length} 条回路，其中 <strong className="text-orange-700 dark:text-orange-300">{lines.filter(c => c.loaded_missing).length}</strong> 条有负载但未绑定灯杆，禁止清零。</p>
          <div className="flex flex-wrap gap-2">
            {(["mute_empty", "tune_rating"] as const).map(mode => {
              const count = lines.filter(c => c.mode === mode && !c.saved).length;
              const title = region + actions[mode] + " " + count + " 条";
              return <Button size="sm" className="h-8 text-xs font-semibold" key={mode} disabled={!count} onClick={() => apply(title, { ...scope, action: mode })}>{title}</Button>;
            })}
            <Button size="sm" variant="outline" className="h-8 text-xs" disabled={!lines.some(c => c.saved)} onClick={() =>
              apply("撤销全部空载屏蔽与额定电流调整", { ...scope, action: "restore_config" })}>撤销{region}额定电流调整与空载屏蔽</Button>
          </div>
          <div role="group" aria-label="回路筛选" data-testid="circuit-gov-filter" className="inline-flex flex-wrap gap-1 rounded-xl border border-border/60 bg-muted/60 p-1">
            {([["all", "全部回路"], ["pending", "仅看待处理"], ["loaded", "有电流未挂杆"]] as const).map(([key, label]) =>
              <button type="button" key={key} aria-pressed={filter === key} onClick={() => setFilter(key)}
                className={cn(
                  "rounded-lg px-2.5 py-1 font-medium transition-all",
                  filter === key ? "bg-primary font-semibold text-primary-foreground shadow-sm" : "text-muted-foreground hover:bg-card hover:text-foreground",
                )}>
                {label} ({groups[key].length})
              </button>)}
          </div>
          {box && !visibleLines.length && <p className="rounded-lg border border-dashed border-border/70 bg-muted/20 p-3 text-center text-muted-foreground">本箱没有符合条件的回路</p>}
          {box && visibleLines.map(c => {
            const args = { scope: "circuit" as const, rtu_code: code, rturoad_id: c.rturoad_id };
            const mode = c.mode;
            return <article key={c.rturoad_id} className={cn(
              "space-y-1.5 rounded-xl border border-border/75 border-l-4 bg-card p-3 leading-relaxed shadow-sm",
              c.loaded_missing ? "border-l-orange-500" : c.saved ? "border-l-emerald-500" : mode ? "border-l-primary" : "border-l-border",
            )}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <strong className="text-foreground">{c.addr}{circuitLabel(c.addr) ? " " + circuitLabel(c.addr) : ""} / {c.pole_count} 杆 {c.lamp_count} 盏</strong>
                {c.loaded_missing && <span className="rounded bg-orange-500/15 px-1.5 py-0.5 font-medium text-orange-800 dark:text-orange-300">实测有负载，台账未绑灯杆</span>}
                {c.saved ? <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() =>
                  apply("撤销 " + formatCircuit(c.addr) + " 的本地设置", { ...args, action: "restore_config" })}>撤销设置</Button>
                  : mode && <Button size="sm" className="h-7 text-xs" onClick={() =>
                    apply(actions[mode] + " " + formatCircuit(c.addr), { ...args, action: mode })}>{actions[mode]}</Button>}
              </div>
              <p className="font-mono text-[11px]">实测 {amps(c.current_a)} / 48 小时峰值 {amps(c.peak_a)} / 原额定电流 {amps(c.rated_a)} / 原告警{c.warn_enabled ? "开启" : "关闭"}</p>
              {mode && (!c.saved || c.applied) && <strong className="block text-primary">{c.applied ? "已应用" : "建议"} {amps(c.recommended_a)}
                {c.dimmed_a != null && "，调光参考 " + amps(c.dimmed_a)}</strong>}
              <p className="text-muted-foreground">{c.basis}</p>
            </article>;
          })}
        </>}
        {!code && <label className="block space-y-1.5">
          <span className="font-medium text-muted-foreground">查找配电箱（仅筛选下方列表，全城操作范围不变）</span>
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <input className={cn(field, "pl-8")} type="search" aria-label="查找配电箱" placeholder="箱号、箱名或未绑灯杆的道路、杆号"
              value={boxQuery} onChange={e => setBoxQuery(e.target.value)} />
          </div>
          {!visibleBoxes.length && <span className="block py-2 text-muted-foreground">没有符合条件的配电箱</span>}
        </label>}
        {visibleBoxes.map(b => {
          const todo = b.lamps.filter(h => !h.rturoad_id);
          const candidates = b.circuits.filter(needsAction);
          return <button key={b.rtu_code} type="button" onClick={e => {
            e.currentTarget.closest("fieldset")?.querySelector("select")?.focus();
            setCode(b.rtu_code);
          }}
            className="flex w-full flex-wrap items-center justify-between gap-2 rounded-xl border border-border/75 bg-card p-3 text-left transition-colors hover:border-primary/45 hover:bg-muted/40">
            <strong className="text-foreground">{b.rtu_code} {b.name}</strong>
            <span className="text-muted-foreground">
              {binding ? "未绑 " + todo.length + " 盏，可推算 " + todo.filter(h => h.suggested_id).length + " 盏"
                : filter === "loaded" ? "有电流未挂杆 " + b.circuits.filter(c => c.loaded_missing).length + " 条"
                : "可屏蔽 " + candidates.filter(c => c.mode === "mute_empty").length + " 条，可调整额定电流 " +
                  candidates.filter(c => c.mode === "tune_rating").length + " 条"}
            </span>
          </button>;
        })}
      </fieldset>}
    </SheetContent>
  </Sheet>;
}
