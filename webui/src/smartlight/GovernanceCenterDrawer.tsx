import { useEffect, useRef, useState } from "react";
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
      className="flex w-[calc(100vw-1rem)] flex-col gap-3 overflow-y-auto bg-card p-4 text-xs tabular-nums sm:max-w-[700px]">
      <SheetTitle className="pr-7">一键修正配置与台账</SheetTitle>
      <SheetDescription className="text-xs leading-5">
        安全预演保护中。配置在工作台保存并同步到各页面，不下发设备，不改现场台账。可导出清单或撤销。
      </SheetDescription>
      <div role="status" className="sticky top-0 z-10 bg-card font-medium text-primary">
        {error ? <Button size="sm" variant="outline" onClick={reload}>台账读取失败，重新读取</Button>
          : loading ? "正在核对全城台账…" : message}
      </div>
      {data && <fieldset disabled={busy || loading || error} className="min-w-0 shrink-0 space-y-3">
        <section className="space-y-3 rounded-xl border border-primary/30 bg-primary/5 p-3">
          <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
            <span>可一键配置 <strong className="text-2xl text-primary">{data.totals.automatic}</strong> 项</span>
            <span>已生效 {data.totals.applied} 项</span><span>需人工 {data.totals.manual} 项</span>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" className="h-auto whitespace-normal py-2" disabled={!data.totals.automatic}
              onClick={() => void change(false)}>一键应用全部已确认可靠的配置</Button>
            <Button size="sm" variant="outline" onClick={() => void exportList()}>导出配置治理清单 Excel</Button>
            <Button type="button" size="sm" variant="outline" onClick={copy}>{copied ? "已复制" : "复制治理汇总"}</Button>
            {!!data.totals.saved && <Button size="sm" variant="outline" onClick={() => void change(true)}>全部撤销恢复原值</Button>}
          </div>
        </section>
        <section className="grid grid-cols-2 gap-2 sm:grid-cols-4" aria-label="原系统台账与工作台对比">
          {data.comparisons.map(c => <div key={c.title} className="rounded-lg bg-muted/60 p-2">
            <p className="text-muted-foreground">{c.title}</p>
            <span className="text-sm">{c.before ?? "待评"} → <strong>{c.after ?? "待评"}</strong></span>
          </div>)}
        </section>
        <p className="text-muted-foreground">左为原系统台账，右为工作台。每项配置计一次，告警按规则数统计。</p>
        {data.domains.map(d => <article key={d.domain} ref={focus === d.domain ? target : undefined}
          data-testid={"governance-" + d.domain} data-focused={focus === d.domain}
          className={cn("space-y-2.5 rounded-xl border p-3", focus === d.domain && "border-primary bg-primary/5 ring-1 ring-primary")}>
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold">{d.title}</h3>
            {d.domain === "alarms" && <>
              <span className="rounded-full bg-muted px-2 py-1 font-medium">按规则计</span>
              {data.pending_noise != null && (
                <span className="rounded-full bg-primary/10 px-2 py-1 font-semibold text-blue-800 dark:text-blue-200">
                  待处理误报 {data.pending_noise.toLocaleString()} 条
                </span>
              )}
            </>}
          </div>
          <div className="grid grid-cols-4 text-center">
            {([[d.domain === "alarms" ? "总规则" : "待处理总数", d.original], ["可自动", d.automatic],
              [d.domain === "alarms" ? "已启用" : "已生效", d.applied], [d.domain === "alarms" ? "需手动选择" : "需人工", d.manual]] as const)
              .map(([title, count]) => <div key={title}><span className="text-muted-foreground">{title}</span>
                <strong className="block text-base">{count}</strong></div>)}
          </div>
          <p className="leading-5">{d.note}</p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" disabled={!d.automatic} onClick={() => void change(false, d)}>本项一键配置</Button>
            <Button size="sm" variant="outline" disabled={!d.saved} onClick={() => void change(true, d)}>本项撤销</Button>
            {d.domain !== "power" && <Button size="sm" variant="ghost" className="text-primary"
              data-testid={"governance-details-" + d.domain} onClick={() => details(d.domain)}>打开专项明细配置 →</Button>}
          </div>
          {d.domain === "power" && <details open={focus === "power"} className="space-y-2">
            <summary data-testid="governance-details-power" className="cursor-pointer font-medium text-primary">查看灯臂与监测记录</summary>
            <input className="h-8 w-full rounded-md border bg-background px-2" value={query}
              aria-label="筛选校准灯臂" placeholder="搜索杆号或灯臂" onChange={e => { setQuery(e.target.value); setLimit(20); }} />
            <div className="max-h-80 divide-y overflow-y-auto">
              {!power.length && <p>暂无匹配的灯臂。</p>}
              {power.slice(0, limit).map(r => <div key={r.alone_lamp_id} className="space-y-1 py-2">
                <button type="button" className="text-left font-semibold text-primary hover:underline"
                  onClick={() => details("power", r.pole_code)}>{r.pole_code} {r.effect} / 查看地图位置 →</button>
                <p>台账 {r.catalog_w}W，{r.applied ? "已校准" : "建议"} {r.calibrated_w}W</p>
                <p className="leading-5 text-muted-foreground">{r.basis}</p>
              </div>)}
              {power.length > limit && <Button variant="ghost" size="sm" onClick={() => setLimit(n => n + 20)}>加载更多</Button>}
            </div>
          </details>}
        </article>)}
        {data.recent.length > 0 && <section className="space-y-2 rounded-xl border p-3">
          <h3 className="font-semibold">最近保存的配置</h3>
          {data.recent.map((r, i) => <div key={i} className="flex flex-wrap justify-between gap-1 border-t pt-2">
            <span>{r.title} / {r.label}</span><time className="text-muted-foreground">{r.time}</time>
          </div>)}
        </section>}
      </fieldset>}
    </SheetContent>
  </Sheet>;
}
