import { LocalToastViewport, ToastProvider } from "@/components/ui/toast";
import { hasHezhouCoord } from "./types";
import { CopyCoordinatesButton } from "./CopyCoordinatesButton";
import { useState } from "react";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { cn } from "@/lib/utils";
import { repairStates, type RepairOrder, type RepairStatus, type WorkBoard, type BoardAction, type SmartLightCanvasFocusTarget } from "./types";

const advance = {
  pending: ["in_progress", "指派并开始抢修"], in_progress: ["verified", "确认复亮验收"],
  verified: ["closed", "关闭工单"], closed: null,
} as const;
const priority: Record<string, string> = { critical: "紧急", high: "高", medium: "中", low: "低" };
const field = "min-w-0 rounded-lg border border-border bg-background p-2 text-xs";
const action = "rounded-lg border border-border px-2.5 py-2 hover:bg-accent disabled:opacity-50";
type Actions = { changeOrder: BoardAction; busy: boolean; onLocate: (focus: SmartLightCanvasFocusTarget) => void };

function OrderCard({ order, changeOrder, busy, onLocate }: Actions & { order: RepairOrder }) {
  const [crew, setCrew] = useState(order.crew === "待指派" ? "" : order.crew);
  const [note, setNote] = useState(order.note);
  const [deleting, setDeleting] = useState(false);
  const next = advance[order.status];
  const checking = order.status === "in_progress";
  const assigned = !!crew.trim() && crew.trim() !== "待指派";
  const save = (status: RepairStatus) => void changeOrder({
    action: "update_status", status, order_id: order.order_id, revision: order.revision,
    crew: crew.trim() || "待指派", note: note.trim(),
  });
  const place = [order.road, order.cabinet_code, order.pole_code].filter(Boolean).join(" / ");
  return (
    <article className="space-y-2.5 rounded-xl border border-border bg-card p-3 [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center gap-2">
        <span className="rounded-md bg-primary/10 px-2 py-1 font-semibold text-primary">{repairStates[order.status]}</span>
        <span className={cn(["critical", "high"].includes(order.severity) && "text-destructive")}>优先级 / {priority[order.severity]}</span>
        <span className="ml-auto font-mono text-muted-foreground">{order.order_id}</span>
      </div>
      <h3 className="text-sm font-semibold">{order.title}</h3>
      {place && <button className="max-w-full text-left font-medium text-primary underline underline-offset-2" type="button"
        onClick={() => onLocate(order.pole_code ? { pole_code: order.pole_code, road: order.road || undefined }
          : order.cabinet_code ? { cabinet_code: order.cabinet_code, scope_mode: "cabinet" } : { road: order.road })}>
        查看地图位置 / {place} {hasHezhouCoord(order) ? `(${order.lng.toFixed(5)}, ${order.lat.toFixed(5)})` : ""}
      </button>}
      <CopyCoordinatesButton point={order} road={order.road} name={order.pole_code || order.cabinet_code || order.title} />
      {order.diagnosis && <p className="whitespace-pre-wrap leading-relaxed">{order.diagnosis}</p>}
      {order.suggested_parts && <p className="rounded-lg bg-muted/70 p-2">建议备件 / {order.suggested_parts}</p>}
      {next ? <>
        <label className="flex flex-wrap items-center gap-2">班组
          <input className={cn(field, "flex-1")} value={crew} disabled={busy} maxLength={60} placeholder="待指派"
            onChange={(e) => setCrew(e.target.value)} />
        </label>
        <label className="block">现场备注与复亮验收说明
          <textarea className={cn(field, "mt-1 w-full")} disabled={busy} maxLength={2000} value={note} rows={2}
            placeholder={checking ? "验收前请填写复亮时间与现场检查结果" : "记录现场情况或待跟进事项"}
            onChange={(e) => setNote(e.target.value)} />
        </label>
        <div className="flex flex-wrap gap-1.5">
          <button type="button" className={action} disabled={busy || (order.status !== "pending" && !assigned)
            || (order.status === "verified" && !note.trim())} onClick={() => save(order.status)}>保存修改</button>
          <button type="button" className="rounded-lg bg-primary px-3 py-2 text-primary-foreground disabled:opacity-50"
            disabled={busy || !assigned || (checking && !note.trim())} onClick={() => save(next[0])}>{next[1]}</button>
        </div>
      </> : <p className="whitespace-pre-wrap">{order.crew} / {order.note}</p>}
      <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
        <span className="mr-auto">创建 {order.created_at} / 更新 {order.updated_at}</span>
        {deleting ? <>
          <button className={cn(action, "text-destructive")} type="button" disabled={busy}
            onClick={() => void changeOrder({ action: "delete", order_id: order.order_id, revision: order.revision })}>
            确认永久删除工单
          </button>
          <button className={action} type="button" onClick={() => setDeleting(false)}>取消</button>
        </> : <button className="py-1" type="button" onClick={() => setDeleting(true)}>删除工单</button>}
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
  const rows = (board?.orders ?? []).filter((o) => (filter === "all" || o.status === filter)
    && [o.order_id, o.title, o.road, o.cabinet_code, o.pole_code, o.crew].some((v) => v.toLowerCase().includes(q)));
  return (
    <Sheet open onOpenChange={(open) => { if (!open) onClose(); }}>
      <SheetContent className="w-[calc(100vw-1rem)] gap-2 overflow-y-auto bg-card p-3 text-xs sm:max-w-[680px] sm:p-4">
        <SheetTitle className="pr-8 text-base">抢修工单看板</SheetTitle>
        <SheetDescription className="text-xs">本地记录，时间为北京时间。派单后请另行通知班组，现场核实复亮后再验收。工单不会自动消警或控灯。</SheetDescription>
        <div className="flex flex-wrap gap-1">
          {Object.entries({ all: "全部", ...repairStates }).map(([key, label]) => (
            <button type="button" key={key} aria-pressed={filter === key}
              className={cn("rounded-full px-2.5 py-1.5", filter === key ? "bg-primary text-primary-foreground" : "bg-muted")}
              onClick={() => setFilter(key)}>{label} ({board?.orders.filter((o) => key === "all" || o.status === key).length ?? 0})</button>
          ))}
        </div>
        <input className={cn(field, "w-full")} type="search" aria-label="筛选抢修工单" placeholder="工单号、班组、道路或设备"
          value={keyword} onChange={(ev) => setKeyword(ev.target.value)} />
        <ToastProvider scopeKey="repair-orders">
          <LocalToastViewport surface="preview" />
          <div className="min-h-0 space-y-2 overflow-y-auto pb-4">
            {rows.map((order) => <OrderCard key={order.order_id + ":" + order.revision} order={order} {...actions} />)}
            {!rows.length && <div className="flex flex-wrap items-center gap-2 p-3">
              <p className="text-muted-foreground">{board ? "没有匹配工单" : "正在读取工单..."}</p>
              {board && board.orders.length > 0 && <button type="button" className={cn(action, "font-medium text-blue-800 dark:text-blue-200")}
                onClick={() => { setFilter("all"); setKeyword(""); }}>清空筛选</button>}
            </div>}
          </div>
        </ToastProvider>
      </SheetContent>
    </Sheet>
  );
}
