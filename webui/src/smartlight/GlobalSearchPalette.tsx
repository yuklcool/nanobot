import { useEffect, useRef, useState } from "react";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import type { NanobotClient } from "@/lib/nanobot-client";
import { cn } from "@/lib/utils";
import { cabinetGroup, cabinetLabels, cabinetReadings, normalizeSearch, type DirectoryActions, type SmartLightCanvasFocusTarget } from "./types";
import { poleStatusLabel } from "./map-geometry";

interface Hit {
  group: string;
  title: string;
  detail: string;
  focus: SmartLightCanvasFocusTarget;
  code?: string;
  poleCode?: string;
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
      focus: { cabinet_code: c.rtu_code, scope_mode: "cabinet" as const },
      detail: [
        [c.rtu_code, cabinetLabels[cabinetGroup(c)] + (c.status === "downstream_warn" ? " " + c.downstream_faults + " 杆" : ""),
          c.status !== "downstream_warn" && c.downstream_faults > 0 && "异常杆 " + c.downstream_faults].filter(Boolean).join(" / "),
        ...cabinetReadings(c), c.cop_date && "巡测 " + c.cop_date,
      ].filter(Boolean).join("\n"),
    })),
    ...data.poles.map((p) => ({
      group: "灯杆", title: p.pole_code, poleCode: p.pole_code, focus: { road: p.road || undefined, pole_code: p.pole_code },
      detail: [!p.pole_code.startsWith(p.road) && p.road, p.cabinet_code && "配电箱 " + p.cabinet_code, p.status === "lit" || p.status === "lit_alarm"
        || p.status === "unlit" || p.status === "unmonitored" || p.status === "daytime_off"
        ? poleStatusLabel({ ...p, status: p.status }) : "未知",
      p.coord_source === "interpolated" ? "推算补录坐标" : p.coord_source === "map_picked" ? "人工选点坐标"
        : !p.coord_source && "无坐标", p.alarms, p.non_current_alarms && "非当前未解除：" + p.non_current_alarms].filter(Boolean).join(" / "),
    })),
    ...data.alarms.map((a) => {
      const isPlan = a.kind === "plan_false";
      const isRec = !isPlan && (a.kind === "recovered" || a.recovered);
      const group = isPlan ? "未解除告警（配置与阈值类）" : isRec ? "未解除告警（非当前）" : "待办告警";
      const category = isPlan ? "plan_false" : isRec ? "recovered" : undefined;
      const stateLabel = isPlan ? (a.periodic ? "非当前未解除" : "当前未解除") : isRec ? "非当前未解除" : "";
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
  const [input, setInput] = useState("");
  const [results, setResults] = useState<Hit[] | null>(null);
  const [index, setIndex] = useState(0);
  const [failed, setFailed] = useState(false);
  const active = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const begin = useToastAttempt("lighting-search");

  useEffect(() => {
    if (!input.trim()) return;
    let current = true;
    const timer = window.setTimeout(async () => {
      try {
        const response = await client.requestMutation("smartlight.canvas.global_search", { query: input.trim(), limit: 8 });
        if (current) setResults(hits(response));
      } catch {
        if (!current) return;
        setFailed(true);
        begin().show?.({ tone: "error", message: "搜索暂时不可用，请稍后重试" });
      }
    }, 180);
    return () => { current = false; window.clearTimeout(timer); };
  }, [input, begin, client]);

  useEffect(() => {
    active.current?.scrollIntoView?.({ block: "nearest" });
  }, [index, results]);

  function choose(item: Hit) {
    onNavigate(item.focus.event_id ? "alarms" : "topology", item.focus);
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent className="flex max-h-[min(80dvh,680px)] w-full max-w-2xl flex-col gap-2 overflow-hidden bg-card p-4"
        onOpenAutoFocus={(e) => { e.preventDefault(); field.current?.focus(); }}>
        <DialogTitle className="pr-8 text-base">全域搜索</DialogTitle>
        <DialogDescription className="text-xs">输入道路、箱号、灯杆号或故障类型，方向键选择，回车定位。</DialogDescription>
        <input type="search" ref={field} value={input} maxLength={80} aria-label="搜索道路、配电箱、灯杆或告警"
          className="h-10 w-full shrink-0 rounded-lg border border-border bg-background px-3 text-sm focus-visible:outline-primary"
          placeholder="例如 0085、江北路042、漏电"
          onChange={(e) => { setInput(e.target.value); setResults(null); setIndex(0); setFailed(false); }}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || !results?.length) return;
            if (e.key === "ArrowDown" || e.key === "ArrowUp") {
              e.preventDefault();
              setIndex((index + (e.key === "ArrowDown" ? 1 : -1) + results.length) % results.length);
            } else if (e.key === "Enter") {
              e.preventDefault();
              choose(results[index]);
            }
          }} />
        <div className="min-h-0 overflow-y-auto overscroll-contain text-xs">
          {!!input.trim() && !failed && !results?.length &&
            <p role="status" className="p-3 text-muted-foreground">{results ? "未找到匹配的设施或待办告警" : "正在搜索…"}</p>}
          {results?.map((item, i) => (
            <div key={i}>
              {results[i - 1]?.group !== item.group && <h3 className="px-2 py-1.5 font-semibold text-muted-foreground">{item.group}</h3>}
              <div ref={i === index ? active : undefined}
                className={cn("flex flex-wrap items-center gap-1 rounded-lg px-2 hover:bg-muted", i === index && "bg-primary/10 ring-1 ring-inset ring-primary/30")}>
                <button type="button" aria-current={i === index} onClick={() => choose(item)}
                  className="min-w-0 flex-1 basis-44 break-words py-2 text-left">
                  <strong className="block">{item.title}</strong>
                  <span className="mt-0.5 block whitespace-pre-line leading-5 text-muted-foreground">{item.detail}</span>
                </button>
                {item.code && <div className="flex gap-1 py-1">
                  <button className="rounded-md border bg-card px-2 py-1.5" type="button" onClick={() => onHistory(item.code!)}>历史曲线</button>
                  <button className="rounded-md border bg-card px-2 py-1.5" type="button"
                    onClick={() => onNavigate("control", { target_type: "cabinet", target: item.code, cabinet_code: item.code })}>控灯沙盘</button>
                </div>}
                {item.poleCode && onPatrol && <div className="flex gap-1 py-1">
                  <button className="rounded-md border bg-card px-2 py-1.5" type="button" onClick={() => onPatrol(item.poleCode!)}>巡测核验</button>
                </div>}
              </div>
            </div>
          ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}
