import { useEffect, useRef, useState } from "react";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import type { NanobotClient } from "@/lib/nanobot-client";
import { cn } from "@/lib/utils";
import { cabinetGroup, cabinetLabels, cabinetReadings, normalizeSearch, type CanvasPoleStatus, type DirectoryActions, type SmartLightCanvasFocusTarget } from "./types";
import { poleStatusLabel } from "./map-geometry";
import { cabinetIconSvg, resolveCabinetVisualKind, resolvePoleVisualKind, type PoleVisualKind } from "./map-icons";

const recentKey = "smartlight_recent_searches";
const recentLimit = 6;

function readRecent(): string[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(recentKey) ?? "[]");
    if (!Array.isArray(saved)) return [];
    const words = saved.filter((word): word is string => typeof word === "string" && word.length <= 80);
    return [...new Set(words.map(word => word.trim()).filter(Boolean))].slice(0, recentLimit);
  } catch {
    return [];
  }
}

const searchHint = "输入道路、箱号、灯杆号或告警类型";
const searchExamples = "（如 0085、漏电、过流）";

const poleTone: Record<PoleVisualKind, string> = {
  lit: "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300",
  lit_alarm: "bg-orange-500/15 text-orange-800 dark:text-orange-300",
  unlit: "bg-destructive/10 text-destructive",
  controller_offline: "bg-slate-700 text-white",
  night_interrupted: "bg-sky-500/15 text-sky-800 dark:text-sky-200",
  daytime_off: "bg-blue-500/10 text-blue-800 dark:text-blue-300",
  unmonitored: "bg-muted text-muted-foreground",
};

interface Hit {
  group: string;
  title: string;
  detail: string;
  focus: SmartLightCanvasFocusTarget;
  code?: string;
  poleCode?: string;
  icon?: string;
  badge?: { label: string; tone: string };
}

function hits(raw: unknown): Hit[] {
  const data = normalizeSearch(raw);
  return [
    ...data.streets.map((s) => ({
      group: "道路", title: s.road, focus: { road: s.road },
      detail: `${s.pole_count ?? "未知"} 杆 / 异常 ${s.fault_poles ?? "未知"} 杆 / ${s.report_date || "最近"} 亮灯率 ${s.open_rate_pct === undefined ? "暂无" : s.open_rate_pct + "%"}`,
    })),
    ...data.cabinets.map((c) => ({
      group: "配电箱", title: c.cabinet_code + " " + c.name, code: c.rtu_code,
      icon: cabinetIconSvg(resolveCabinetVisualKind(cabinetGroup(c)), 16),
      focus: { cabinet_code: c.rtu_code, scope_mode: "cabinet" as const },
      detail: [
        [c.rtu_code, cabinetLabels[cabinetGroup(c)] + (c.status === "downstream_warn" ? " " + c.downstream_faults + " 杆" : ""),
          c.status !== "downstream_warn" && c.downstream_faults > 0 && "异常杆 " + c.downstream_faults].filter(Boolean).join(" / "),
        ...cabinetReadings(c), c.cop_date && "巡测 " + c.cop_date,
      ].filter(Boolean).join("\n"),
    })),
    ...data.poles.map((p) => {
      const pole = { ...p, status: p.status as CanvasPoleStatus };
      const kind = resolvePoleVisualKind(pole);
      const label = poleStatusLabel(pole);
      return {
        group: "灯杆", title: p.pole_code, poleCode: p.pole_code, focus: { road: p.road || undefined, pole_code: p.pole_code },
        badge: Object.hasOwn(poleTone, kind) ? {
          label,
          tone: poleTone[kind],
        } : { label: "未知", tone: poleTone.unmonitored },
        detail: [!p.pole_code.startsWith(p.road) && p.road, p.cabinet_code && "配电箱 " + p.cabinet_code,
          p.coord_source === "interpolated" ? "估算位置" : p.coord_source === "map_picked" ? "手动标注位置"
            : !p.coord_source && "无坐标", p.alarms, p.non_current_alarms && "历史未解除：" + p.non_current_alarms].filter(Boolean).join(" / "),
      };
    }),
    ...data.alarms.map((a) => {
      const isPlan = a.kind === "plan_false";
      const isRec = !isPlan && (a.kind === "recovered" || a.recovered);
      const group = isPlan ? "疑似误报（未解除）" : isRec ? "历史未解除告警" : "待办告警";
      const category = isPlan ? "plan_false" : isRec ? "recovered" : undefined;
      const stateLabel = isPlan ? (a.periodic ? "历史未解除" : "当前未解除") : isRec ? "历史未解除" : "";
      return {
        group, title: a.title.replace(/\s*·\s*/g, " / "),
        focus: { event_id: a.event_id, alarm_type: a.title, ...(category ? { category } : {}) },
        detail: [!a.title.includes(a.road) && !a.device_code.includes(a.road) && a.road,
          !a.title.includes(a.device_code) && a.device_code, stateLabel, a.raw_count + " 条告警", a.detail].filter(Boolean).join(" / "),
      };
    }),
  ];
}

export function GlobalSearchPalette({ client, onClose, onNavigate, onHistory, onPatrol }: DirectoryActions & { client: NanobotClient }) {
  const [{ input, immediate }, setQuery] = useState({ input: "", immediate: false });
  const [results, setResults] = useState<Hit[] | null>(null);
  const [index, setIndex] = useState(0);
  const [recent, setRecent] = useState(readRecent);
  const [failed, setFailed] = useState(false);
  const active = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const begin = useToastAttempt("lighting-search");

  function updateQuery(value: string, quick = false) {
    setQuery({ input: value, immediate: quick });
    setResults(null);
    setIndex(0);
    setFailed(false);
    if (quick) field.current?.focus();
  }

  useEffect(() => {
    if (!input.trim()) return;
    let current = true;
    async function search() {
      try {
        const response = await client.requestMutation("smartlight.canvas.global_search", { query: input.trim(), limit: 8 });
        if (current) setResults(hits(response));
      } catch {
        if (!current) return;
        setFailed(true);
        begin().show?.({ tone: "error", message: "搜索暂时不可用，请稍后重试" });
      }
    }
    const timer = window.setTimeout(search, immediate ? 0 : 180);
    return () => { current = false; window.clearTimeout(timer); };
  }, [input, immediate, begin, client]);

  useEffect(() => {
    active.current?.scrollIntoView?.({ block: "nearest" });
  }, [index, results]);

  function saveRecent(words: string[]) {
    setRecent(words);
    try {
      if (words.length) localStorage.setItem(recentKey, JSON.stringify(words));
      else localStorage.removeItem(recentKey);
    } catch {
      // Storage may be disabled. Keep the current search usable.
    }
  }

  function remember() {
    const word = input.trim();
    if (word) saveRecent([word, ...recent.filter(value => value !== word)].slice(0, recentLimit));
  }

  function choose(item: Hit) {
    remember();
    onNavigate(item.focus.event_id ? "alarms" : "topology", item.focus);
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent className="flex max-h-[min(80dvh,680px)] w-full max-w-2xl flex-col gap-2 overflow-hidden bg-card p-4"
        onOpenAutoFocus={(e) => { e.preventDefault(); field.current?.focus(); }}>
        <DialogTitle className="pr-8 text-base">全局搜索</DialogTitle>
        <DialogDescription className="text-xs">方向键选择结果，回车定位。</DialogDescription>
        <div className="relative shrink-0">
          <input type="search" ref={field} value={input} maxLength={80} aria-label="搜索道路、配电箱、灯杆或告警"
            className="h-14 w-full rounded-lg border border-border bg-background px-3 text-sm placeholder:text-transparent focus-visible:outline-primary sm:h-10 sm:placeholder:text-muted-foreground"
            placeholder={searchHint + searchExamples}
            onChange={(e) => updateQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || !input.trim()) return;
              if (!results?.length) {
                if (e.key === "Enter") {
                  e.preventDefault();
                  remember();
                  if (!immediate) updateQuery(input, true);
                }
                return;
              }
              if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                setIndex((index + (e.key === "ArrowDown" ? 1 : -1) + results.length) % results.length);
              } else if (e.key === "Enter") {
                e.preventDefault();
                choose(results[index]);
              }
            }} />
          {!input && <span aria-hidden className="pointer-events-none absolute inset-x-3 top-1/2 -translate-y-1/2 text-sm leading-5 text-muted-foreground sm:hidden">
            {searchHint}<br />{searchExamples}
          </span>}
        </div>
        <div className="min-h-0 overflow-y-auto overscroll-contain text-xs">
          {!input.trim() && recent.length > 0 && (
            <section data-testid="global-search-recent" className="space-y-1.5 border-b pb-2">
              <div className="flex items-center justify-between">
                <h3 className="font-semibold">最近搜索</h3>
                <button type="button" className="px-2 py-1 text-muted-foreground hover:text-primary"
                  onClick={() => saveRecent([])}>清空</button>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {recent.map(word => <button key={word} type="button" title={word}
                  className="max-w-full truncate rounded-full bg-muted px-2.5 py-1.5 hover:bg-accent"
                  onClick={() => updateQuery(word, true)}>{word}</button>)}
              </div>
            </section>
          )}
          {!input.trim() && (
            <section data-testid="search-quick-chips" className="space-y-2 pt-2">
              <h3 className="font-semibold">高频安全与故障快捷搜索</h3>
              <div className="flex flex-wrap gap-2">
                {["漏电", "过流", "灯源异常灭灯", "灯源异常亮灯", "不在线"].map(word => (
                  <button key={word} type="button" onClick={() => updateQuery(word, true)}
                    className="rounded-full border border-primary/25 bg-primary/10 px-3 py-2 font-medium text-blue-800 hover:bg-primary/20 dark:text-blue-200">
                    {word}
                  </button>
                ))}
              </div>
            </section>
          )}
          {!!input.trim() && !failed && !results?.length &&
            <p role="status" className="p-3 text-muted-foreground">{results ? "未找到匹配的设施或待办告警" : "正在搜索…"}</p>}
          {results?.map((item, i) => (
            <div key={i}>
              {results[i - 1]?.group !== item.group && <h3 className="px-2 py-1.5 font-semibold text-muted-foreground">{item.group}</h3>}
              <div ref={i === index ? active : undefined}
                className={cn("flex flex-wrap items-center gap-1 rounded-lg px-2 hover:bg-muted", i === index && "bg-primary/10 ring-1 ring-inset ring-primary/30")}>
                <button type="button" aria-current={i === index} onClick={() => choose(item)}
                  className="min-w-0 flex-1 basis-44 break-words py-2 text-left">
                  <span className="flex flex-wrap items-center gap-1.5">
                    {item.icon && <span className="shrink-0" dangerouslySetInnerHTML={{ __html: item.icon }} />}
                    <strong className="min-w-0">{item.title}</strong>
                    {item.badge && <span className={cn("rounded-full px-2 py-0.5 font-medium", item.badge.tone)}>{item.badge.label}</span>}
                  </span>
                  <span className="mt-0.5 block whitespace-pre-line leading-5 text-muted-foreground">{item.detail}</span>
                </button>
                {item.code && <div className="flex gap-1 py-1">
                  <button className="rounded-md border bg-card px-2 py-1.5" type="button" onClick={() => { remember(); onHistory(item.code!); }}>历史曲线</button>
                  <button className="rounded-md border bg-card px-2 py-1.5" type="button"
                    onClick={() => { remember(); onNavigate("control", { target_type: "cabinet", target: item.code, cabinet_code: item.code }); }}>模拟控灯</button>
                </div>}
                {item.poleCode && onPatrol && <div className="flex gap-1 py-1">
                  <button className="rounded-md border bg-card px-2 py-1.5" type="button" onClick={() => { remember(); onPatrol(item.poleCode!); }}>监测核查</button>
                </div>}
              </div>
            </div>
          ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}
