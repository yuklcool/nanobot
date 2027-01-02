import { useEffect, useRef, useState } from "react";
import { ArrowRight, Check, Copy, Download, Search, Settings2 } from "@/icons";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { useCopyFeedback } from "@/hooks/useCopyFeedback";
import { cn } from "@/lib/utils";
import type { CanvasExportXlsxResponse, GovernanceDomain, GovernanceOverview } from "./types";
import { triggerBase64XlsxDownload } from "./xlsx-download";

export type GovernanceRequest = { action: "apply_all_recommended" | "restore_all"; domain?: GovernanceDomain; alone_lamp_id?: string };

export function GovernanceCenterDrawer({ data, focus, loading, error, reload, close, act, details, download }: {
  data?: GovernanceOverview;
  focus?: GovernanceDomain;
  loading: boolean;
  error: boolean;
  reload: () => void;
  close: () => void;
  act: (payload: GovernanceRequest) => Promise<boolean>;
  details: (key: GovernanceDomain, pole?: string) => void;
  download: () => Promise<CanvasExportXlsxResponse>;
}) {
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState(20);
  const power = data?.power?.filter(r => (r.pole_code + r.effect).toLowerCase().includes(query.trim().toLowerCase())) ?? [];
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const target = useRef<HTMLElement>(null);
  const { copied, copy } = useCopyFeedback(data ? [
    "【智慧照明配置治理汇总】",
    `可一键配置 ${data.totals.automatic} 项，已生效 ${data.totals.applied} 项，需人工 ${data.totals.manual} 项`,
    ...data.comparisons.map(c => `${c.title}：原系统 ${c.before ?? "待评"}，工作台 ${c.after ?? "待评"}`),
    ...data.domains.map(d => `${d.title}${d.domain === "alarms" ? "（按规则计）" : ""}：原有 ${d.original}，`
      + `待处理 ${d.automatic + d.manual}，可自动 ${d.automatic}，已生效 ${d.applied}，需人工 ${d.manual}`),
  ].join("\n") : "");
  const ready = !!data;
  useEffect(() => {
    if (ready) target.current?.scrollIntoView?.({ block: "center" });
  }, [focus, ready]);

  async function change(restore: boolean, group?: GovernanceOverview["domains"][number]) {
    const title = group?.title ?? "全部六类配置";
    const question = restore ? "撤销此范围内全部工作台设置，含人工补录和自定义修改？"
      : "按最新台账应用已确认可靠的推荐配置？保留已有设置，跳过需人工核实项。";
    if (busy || !window.confirm(title + "，" + question)) return;
    setBusy(true);
    setMessage("正在核对台账与监测记录…");
    try {
      const changed = await act({ action: restore ? "restore_all" : "apply_all_recommended", domain: group?.domain });
      setMessage(!changed ? "没有符合条件的变化。" : restore ? "已撤销工作台配置。" : "推荐配置已在工作台生效。");
    } catch {
      setMessage("未能确认变更，请刷新后核对。");
      reload();
    } finally {
      setBusy(false);
    }
  }

  async function exportList() {
    setBusy(true);
    setMessage("正在生成七张清单…");
    try {
      triggerBase64XlsxDownload(await download());
      setMessage("已生成配置治理清单。");
    } catch {
      setMessage("导出失败，请刷新后重试。");
    } finally {
      setBusy(false);
    }
  }

  return <Sheet open onOpenChange={open => { if (!open && !busy) close(); }}>
    <SheetContent data-testid="governance-drawer"
      className="flex w-[calc(100vw-1rem)] flex-col gap-3 overflow-y-auto bg-card p-4 text-xs tabular-nums sm:max-w-[720px] sm:p-5 [&>*]:shrink-0">
      <SheetTitle className="flex items-center gap-2 pr-7 text-base font-bold">
        <Settings2 className="size-4 text-primary" aria-hidden />
        <span>一键修正配置与台账</span>
      </SheetTitle>
      <SheetDescription className="text-xs leading-relaxed">
        安全预演保护中。配置在工作台保存并同步到各页面，不下发设备，不改现场台账。可导出清单或撤销。
      </SheetDescription>
      {(error || loading || message) && (
        <div role="status" className="sticky top-0 z-10 rounded-lg border border-primary/25 bg-card/95 px-3 py-1.5 font-medium text-primary shadow-sm">
          {error ? <Button size="sm" variant="outline" onClick={reload}>台账读取失败，重新读取</Button>
            : loading ? "正在核对全城台账…" : message}
        </div>
      )}
      {data && <fieldset disabled={busy || loading || error} className="min-w-0 shrink-0 space-y-3.5">
        <section className="space-y-3 rounded-xl border border-primary/30 bg-gradient-to-br from-primary/[0.08] via-primary/[0.02] to-transparent p-3.5 shadow-sm">
          <div className="grid grid-cols-3 gap-2">
            <div className="rounded-lg border border-primary/25 bg-card/90 p-2.5">
              <span className="text-muted-foreground">可一键配置</span>
              <strong className="mt-0.5 block font-mono text-xl font-bold text-primary">{data.totals.automatic} 项</strong>
            </div>
            <div className="rounded-lg border border-emerald-500/25 bg-card/90 p-2.5">
              <span className="text-muted-foreground">已生效</span>
              <strong className="mt-0.5 block font-mono text-xl font-bold text-emerald-700 dark:text-emerald-300">{data.totals.applied} 项</strong>
            </div>
            <div className="rounded-lg border border-border/70 bg-card/90 p-2.5">
              <span className="text-muted-foreground">需人工核实</span>
              <strong className="mt-0.5 block font-mono text-xl font-bold text-foreground">{data.totals.manual} 项</strong>
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" className="h-auto whitespace-normal py-2 font-semibold shadow-sm" disabled={!data.totals.automatic}
              onClick={() => void change(false)}>一键应用全部已确认可靠的配置</Button>
            <Button size="sm" variant="outline" className="gap-1.5" onClick={() => void exportList()}>
              <Download className="size-3.5" aria-hidden />导出配置治理清单 Excel
            </Button>
            <Button type="button" size="sm" variant="outline" className="gap-1.5" onClick={copy}>
              {copied ? <Check className="size-3.5 text-emerald-600" aria-hidden /> : <Copy className="size-3.5 text-primary" aria-hidden />}
              {copied ? "已复制" : "复制治理汇总"}
            </Button>
            {!!data.totals.saved && <Button size="sm" variant="outline" onClick={() => void change(true)}>全部撤销恢复原值</Button>}
          </div>
        </section>

        {data.comparisons.length > 0 && (
          <section className="space-y-1.5">
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4" aria-label="原系统台账与工作台对比">
              {data.comparisons.map(c => (
                <div key={c.title} className="rounded-xl border border-border/70 bg-muted/35 p-2.5">
                  <p className="text-[11px] text-muted-foreground">{c.title}</p>
                  <span className="mt-1 flex items-center gap-1.5 font-mono text-sm">
                    <span className="text-muted-foreground">{c.before ?? "待评"}</span>
                    <ArrowRight className="size-3 text-primary" aria-hidden />
                    <strong className="text-foreground">{c.after ?? "待评"}</strong>
                  </span>
                </div>
              ))}
            </div>
            <p className="text-[11px] text-muted-foreground">左为原系统台账，右为工作台。每项配置计一次，告警按规则数统计。</p>
          </section>
        )}

        {data.domains.map(d => {
          const pct = d.original > 0 ? Math.min(100, Math.round((d.applied / d.original) * 100)) : 0;
          return (
            <article key={d.domain} ref={focus === d.domain ? target : undefined}
              data-testid={"governance-" + d.domain} data-focused={focus === d.domain}
              className={cn(
                "space-y-2.5 rounded-xl border border-border/80 bg-card p-3.5 shadow-sm transition-colors",
                focus === d.domain && "border-primary bg-primary/[0.05] ring-1 ring-primary",
              )}>
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="text-sm font-bold text-foreground">{d.title}</h3>
                {d.domain === "alarms" && <>
                  <span className="rounded-full border border-border/70 bg-muted/60 px-2 py-0.5 font-medium">按规则计</span>
                  {data.pending_noise != null && (
                    <span className="rounded-full border border-primary/25 bg-primary/10 px-2.5 py-0.5 font-semibold text-blue-800 dark:text-blue-200">
                      待处理误报 {data.pending_noise.toLocaleString()} 条
                    </span>
                  )}
                </>}
                <span className="ml-auto font-mono text-[11px] font-semibold text-primary">{pct}%</span>
              </div>

              <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
                <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${pct}%` }} />
              </div>

              <div className="grid grid-cols-4 gap-1.5 rounded-xl border border-border/60 bg-muted/25 p-2 text-center">
                {([[d.domain === "alarms" ? "总规则" : "待处理总数", d.original], ["可自动", d.automatic],
                  [d.domain === "alarms" ? "已启用" : "已生效", d.applied], [d.domain === "alarms" ? "需手动选择" : "需人工", d.manual]] as const)
                  .map(([title, count]) => (
                    <div key={title} className="rounded-lg bg-card/85 py-1.5">
                      <span className="text-[11px] text-muted-foreground">{title}</span>
                      <strong className="mt-0.5 block font-mono text-base text-foreground">{count}</strong>
                    </div>
                  ))}
              </div>

              {d.note && <p className="leading-relaxed text-muted-foreground">{d.note}</p>}

              <div className="flex flex-wrap items-center gap-2 border-t border-border/50 pt-2">
                <Button size="sm" className="h-8 text-xs font-semibold" disabled={!d.automatic} onClick={() => void change(false, d)}>本项一键配置</Button>
                <Button size="sm" variant="outline" className="h-8 text-xs" disabled={!d.saved} onClick={() => void change(true, d)}>本项撤销</Button>
                {d.domain !== "power" && <Button size="sm" variant="ghost" className="ml-auto h-8 text-xs font-semibold text-primary"
                  data-testid={"governance-details-" + d.domain} onClick={() => details(d.domain)}>打开专项明细配置 →</Button>}
              </div>

              {d.domain === "power" && <details open={focus === "power"} className="space-y-2 rounded-lg border border-border/60 bg-muted/20 p-2.5">
                <summary data-testid="governance-details-power" className="cursor-pointer font-semibold text-primary hover:underline">查看灯臂与监测记录</summary>
                <div className="relative pt-1">
                  <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
                  <input className="h-8 w-full rounded-lg border border-border/80 bg-background pl-8 pr-2.5 text-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring" value={query}
                    aria-label="筛选校准灯臂" placeholder="搜索杆号或灯臂" onChange={e => { setQuery(e.target.value); setLimit(20); }} />
                </div>
                <div className="max-h-80 divide-y divide-border/50 overflow-y-auto">
                  {!power.length && <p className="py-2 text-muted-foreground">暂无匹配的灯臂。</p>}
                  {power.slice(0, limit).map(r => <div key={r.alone_lamp_id} className="space-y-1 py-2">
                    <button type="button" className="text-left font-semibold text-primary hover:underline"
                      onClick={() => details("power", r.pole_code)}>{r.pole_code} {r.effect} / 查看地图位置 →</button>
                    <p className="font-medium">台账 {r.catalog_w}W，{r.applied ? "已校准" : "建议"} <strong className="text-primary">{r.calibrated_w}W</strong></p>
                    <p className="leading-relaxed text-muted-foreground">{r.basis}</p>
                  </div>)}
                  {power.length > limit && <Button variant="ghost" size="sm" onClick={() => setLimit(n => n + 20)}>加载更多</Button>}
                </div>
              </details>}
            </article>
          );
        })}

        {data.recent.length > 0 && <section className="space-y-2 rounded-xl border border-border/75 bg-muted/20 p-3.5">
          <h3 className="font-bold text-foreground">最近保存的配置</h3>
          {data.recent.map((r, i) => <div key={i} className="flex flex-wrap justify-between gap-1 border-t border-border/50 pt-2">
            <span className="font-medium">{r.title} / {r.label}</span><time className="font-mono text-muted-foreground">{r.time}</time>
          </div>)}
        </section>}
      </fieldset>}
    </SheetContent>
  </Sheet>;
}
