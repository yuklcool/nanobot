import { LocalToastViewport, ToastProvider } from "@/components/ui/toast";
import { Check, Copy, Download, Search, Trash2, Wrench } from "@/icons";
import { Button } from "@/components/ui/button";
import { hasHezhouCoord } from "./types";
import { triggerCsvDownload } from "./xlsx-download";
import { CopyCoordinatesButton } from "./CopyCoordinatesButton";
import { useState } from "react";
import { useCopyFeedback } from "@/hooks/useCopyFeedback";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { cn } from "@/lib/utils";
import { repairStates, type RepairOrder, type RepairStatus, type WorkBoard, type BoardAction, type SmartLightCanvasFocusTarget } from "./types";

const advance = {
  pending: ["in_progress", "指派并开始抢修"], in_progress: ["verified", "确认复亮验收"],
  verified: ["closed", "关闭工单"], closed: null,
} as const;
const statusFilters = { all: "全部", pending: "待指派", in_progress: "抢修中", done: "已办结" };
function matchesStatus(status: RepairStatus, filter: string) {
  return filter === "all" || status === filter || (filter === "done" && (status === "verified" || status === "closed"));
}

const priority: Record<string, string> = { critical: "紧急", high: "高", medium: "中", low: "低" };
const field = "min-w-0 rounded-lg border border-border/80 bg-background px-2.5 py-2 text-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring";
const action = "rounded-lg border border-border/80 bg-card px-2.5 py-1.5 font-medium transition-colors hover:bg-accent disabled:opacity-50";
type Actions = { changeOrder: BoardAction; busy: boolean; onLocate: (focus: SmartLightCanvasFocusTarget) => void };

function OrderCard({ order, changeOrder, busy, onLocate }: Actions & { order: RepairOrder }) {
  const [crew, setCrew] = useState(order.crew === "待指派" ? "" : order.crew);
  const [note, setNote] = useState(order.note);
  const [deleting, setDeleting] = useState(false);
  const next = advance[order.status];
  const checking = order.status === "in_progress";
  const assigned = !!crew.trim() && crew.trim() !== "待指派";
  const isDone = order.status === "verified" || order.status === "closed";
  const isUrgent = ["critical", "high"].includes(order.severity);
  const save = (status: RepairStatus) => void changeOrder({
    action: "update_status", status, order_id: order.order_id, revision: order.revision,
    crew: crew.trim() || "待指派", note: note.trim(),
  });
  const place = [order.road, order.cabinet_code, order.pole_code].filter(Boolean).join(" / ");
  const location = [order.road, order.cabinet_code && "配电箱 " + order.cabinet_code,
    order.pole_code && "灯杆 " + order.pole_code].filter(Boolean).join(" / ");
  const { copied, copy } = useCopyFeedback([
    "【路灯抢修】" + order.title,
    "工单号：" + order.order_id,
    "地点：" + (location || "待核实"),
    "级别：" + (priority[order.severity] || "待核实"),
    "班组：" + (crew.trim() || "待指派"),
    "诊断：" + (order.diagnosis || "待现场核实"),
    "建议备件：" + (order.suggested_parts || "待确认"),
  ].join("\n"));
  return (
    <article className={cn(
      "space-y-2.5 rounded-xl border border-border/80 border-l-4 bg-card p-3.5 shadow-sm [overflow-wrap:anywhere]",
      isDone ? "border-l-emerald-500" : isUrgent ? "border-l-destructive" : "border-l-orange-500",
    )}>
      <div className="flex flex-wrap items-center gap-2">
        <span className={cn(
          "rounded-md px-2 py-0.5 font-semibold",
          isDone ? "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300" : "bg-primary/10 text-primary",
        )}>
          {repairStates[order.status]}
        </span>
        <span className={cn(
          "rounded-md px-2 py-0.5 font-medium",
          isUrgent ? "bg-destructive/10 text-destructive" : "bg-muted text-muted-foreground",
        )}>
          优先级 / {priority[order.severity]}
        </span>
        <span className="ml-auto font-mono text-[11px] text-muted-foreground">{order.order_id}</span>
      </div>
      <h3 className="text-sm font-bold text-foreground">{order.title}</h3>
      {place && <button className="max-w-full text-left font-medium text-primary underline underline-offset-2 hover:opacity-85" type="button"
        onClick={() => onLocate(order.pole_code ? { pole_code: order.pole_code, road: order.road || undefined }
          : order.cabinet_code ? { cabinet_code: order.cabinet_code, scope_mode: "cabinet" } : { road: order.road })}>
        查看地图位置 / {place} {hasHezhouCoord(order) ? `(${order.lng.toFixed(5)}, ${order.lat.toFixed(5)})` : ""}
      </button>}
      <div className="flex flex-wrap items-center gap-1.5">
        <button type="button" data-testid="work-order-copy" onClick={() => void copy()}
          className="inline-flex items-center gap-1 rounded-md border border-primary/30 bg-primary/10 px-2.5 py-1 font-medium text-primary transition-colors hover:bg-primary/15">
          {copied ? <Check className="size-3" aria-hidden /> : <Copy className="size-3" aria-hidden />}
          {copied ? "已复制" : "复制派单信息"}
        </button>
        <CopyCoordinatesButton point={order} road={order.road} name={order.pole_code || order.cabinet_code || order.title} />
      </div>
      {order.diagnosis && <p className="whitespace-pre-wrap rounded-lg border border-border/50 bg-muted/25 p-2.5 leading-relaxed">{order.diagnosis}</p>}
      {order.suggested_parts && <p className="rounded-lg border border-border/60 bg-muted/55 p-2 font-medium">建议备件 / {order.suggested_parts}</p>}
      {next ? <div className="space-y-2 rounded-xl border border-border/60 bg-muted/20 p-2.5">
        <label className="flex flex-wrap items-center gap-2 font-medium">班组
          <input className={cn(field, "h-8 flex-1")} value={crew} disabled={busy} maxLength={60} placeholder="待指派"
            onChange={(e) => setCrew(e.target.value)} />
        </label>
        <label className="block font-medium">现场备注与复亮验收说明
          <textarea className={cn(field, "mt-1 w-full")} disabled={busy} maxLength={2000} value={note} rows={2}
            placeholder={checking ? "验收前请填写复亮时间与现场检查结果" : "记录现场情况或待跟进事项"}
            onChange={(e) => setNote(e.target.value)} />
        </label>
        <div className="flex flex-wrap gap-1.5 pt-0.5">
          <button type="button" className={action} disabled={busy || (order.status !== "pending" && !assigned)
            || (order.status === "verified" && !note.trim())} onClick={() => save(order.status)}>保存修改</button>
          <button type="button" className="rounded-lg bg-primary px-3 py-1.5 font-semibold text-primary-foreground shadow-sm transition-opacity hover:opacity-90 disabled:opacity-50"
            disabled={busy || !assigned || (checking && !note.trim())} onClick={() => save(next[0])}>{next[1]}</button>
        </div>
      </div> : <p className="whitespace-pre-wrap rounded-lg bg-muted/35 p-2">{[order.crew, order.note].filter(Boolean).join(" / ")}</p>}
      <div className="flex flex-wrap items-center gap-1.5 border-t border-border/50 pt-2 text-[11px] text-muted-foreground">
        <span className="mr-auto font-mono">创建 {order.created_at} / 更新 {order.updated_at}</span>
        {deleting ? <>
          <button className={cn(action, "border-destructive/40 bg-destructive/10 text-destructive hover:bg-destructive/15")} type="button" disabled={busy}
            onClick={() => void changeOrder({ action: "delete", order_id: order.order_id, revision: order.revision })}>
            确认永久删除工单
          </button>
          <button className={action} type="button" onClick={() => setDeleting(false)}>取消</button>
        </> : (
          <button className="inline-flex items-center gap-1 rounded px-2 py-1 text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive" type="button" onClick={() => setDeleting(true)}>
            <Trash2 className="size-3" aria-hidden />
            删除工单
          </button>
        )}
      </div>
    </article>
  );
}

export function WorkOrderDrawer({ board, onClose, query, status, ...actions }: Actions & {
  board: WorkBoard | null; onClose: () => void; query: string; status?: string;
}) {
  const [filter, setFilter] = useState(status || "all");
  const [keyword, setKeyword] = useState(query);
  const q = keyword.trim().toLowerCase();
  const orders = board?.orders ?? [];
  const rows = orders.filter((o) => matchesStatus(o.status, filter)
    && [o.order_id, o.title, o.road, o.cabinet_code, o.pole_code, o.crew].some((v) => v.toLowerCase().includes(q)));
  function exportOrders() {
    triggerCsvDownload("抢修工单清单.csv", [
      ["工单号", "状态", "优先级", "标题", "道路", "配电箱", "灯杆", "班组", "诊断说明", "建议备件", "现场备注", "创建时间", "更新时间"],
      ...rows.map(o => [o.order_id, repairStates[o.status], priority[o.severity] || "待核实", o.title, o.road,
        o.cabinet_code, o.pole_code, o.crew, o.diagnosis, o.suggested_parts, o.note, o.created_at, o.updated_at]),
    ]);
  }
  return (
    <Sheet open onOpenChange={(open) => { if (!open) onClose(); }}>
      <SheetContent className="w-[calc(100vw-1rem)] gap-2.5 overflow-y-auto bg-card p-3.5 text-xs sm:max-w-[700px] sm:p-5 [&>*]:shrink-0">
        <SheetTitle className="flex items-center gap-2 pr-8 text-base font-bold">
          <Wrench className="size-4 text-primary" aria-hidden />
          <span>抢修工单看板</span>
        </SheetTitle>
        <SheetDescription className="text-xs leading-relaxed">本地记录，时间为北京时间。派单后请另行通知班组，现场核实复亮后再验收。工单不会自动消警或控灯。</SheetDescription>
        <div data-testid="work-order-status-filter" role="group" aria-label="工单状态" className="flex flex-wrap items-center gap-1.5">
          <div className="inline-flex flex-wrap gap-1 rounded-xl border border-border/60 bg-muted/60 p-1">
            {Object.entries(statusFilters).map(([key, label]) => (
              <button type="button" key={key} aria-pressed={filter === key}
                className={cn("rounded-lg px-2.5 py-1 font-medium transition-all", filter === key ? "bg-primary font-semibold text-primary-foreground shadow-sm" : "text-muted-foreground hover:bg-card hover:text-foreground")}
                onClick={() => setFilter(key)}>{label} ({orders.filter(o => matchesStatus(o.status, key)).length})</button>
            ))}
          </div>
          {(filter === "verified" || filter === "closed") && <span className="text-muted-foreground">
            仅显示{repairStates[filter]}
          </span>}
          <Button type="button" size="sm" variant="outline" data-testid="work-orders-export-csv" disabled={!rows.length} onClick={exportOrders}
            className="ml-auto h-8 gap-1.5 px-2.5 text-xs">
            <Download className="size-3.5" aria-hidden />导出工单 CSV
          </Button>
        </div>
        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <input className={cn(field, "h-9 w-full pl-8")} type="search" aria-label="筛选抢修工单" placeholder="工单号、班组、道路或设备"
            value={keyword} onChange={(ev) => setKeyword(ev.target.value)} />
        </div>
        <ToastProvider scopeKey="repair-orders">
          <LocalToastViewport surface="preview" />
          <div className="space-y-2.5 pb-4">
            {rows.map((order) => <OrderCard key={order.order_id + ":" + order.revision} order={order} {...actions} />)}
            {!rows.length && <div className="flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-border/80 bg-muted/20 px-5 py-7 text-center">
              <div className="flex size-9 items-center justify-center rounded-full border border-primary/20 bg-primary/10 text-primary">
                <Wrench className="size-4" aria-hidden />
              </div>
              <p className="font-semibold text-foreground">{board ? "没有匹配工单" : "正在读取工单..."}</p>
              {board && board.orders.length === 0 && (
                <p className="max-w-md text-[11px] leading-relaxed text-muted-foreground">
                  可在「告警筛查与处置」、「地图与故障定位」详情或「设备隐患巡检」明细中点击「一键转抢修工单 / 建抢修单」，工单将汇总至此处并随值班交接单导出。
                </p>
              )}
              {board && board.orders.length > 0 && <button type="button" className={cn(action, "font-medium text-blue-800 dark:text-blue-200")}
                onClick={() => { setFilter("all"); setKeyword(""); }}>清空筛选</button>}
            </div>}
          </div>
        </ToastProvider>
      </SheetContent>
    </Sheet>
  );
}
