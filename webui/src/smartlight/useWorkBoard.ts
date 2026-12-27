import { useCallback, useEffect, useRef, useState } from "react";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import type { NanobotClient } from "@/lib/nanobot-client";
import { normalizeWorkBoard, type RepairDraft, type WorkBoard, type SmartLightCanvasFocusTarget } from "./types";

export function useWorkBoard(client: NanobotClient, open: boolean, tab: string, focusSeq: number, focus: SmartLightCanvasFocusTarget | null) {
  const [board, setBoard] = useState<WorkBoard | null>(null);
  const [drawer, setDrawer] = useState<{ query: string; status?: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const version = useRef(0);
  const begin = useToastAttempt("lighting-maintenance");
  const consumed = useRef(-1);

  const refresh = useCallback(async () => {
    if (client.status !== "open") return;
    const id = ++version.current;
    try {
      const raw = await client.requestMutation("smartlight.canvas.work_orders", {});
      if (id === version.current) setBoard(normalizeWorkBoard(raw));
    } catch {
      if (id === version.current) begin().show?.({ tone: "error", message: "运维台账读取失败，请刷新重试" });
    }
  }, [client, begin]);

  useEffect(() => {
    if (!open) { setDrawer(null); return; }
    if (tab === "alarms" || tab === "briefing" || tab === "audit") void refresh();
    if (focusSeq !== consumed.current) {
      consumed.current = focusSeq;
      if (focus?.category === "work_orders" && tab === "alarms") {
        setDrawer({ query: focus.target ?? "", status: focus.source });
      } else {
        setDrawer(null);
      }
    }
    return () => { version.current++; };
  }, [open, tab, focusSeq, focus?.category, focus?.source, focus?.target, refresh, client.status]);

  async function act(action: "work_order_act" | "shift_note_act", payload: Record<string, unknown>) {
    if (pending.current) return false;
    pending.current = true;
    setBusy(true);
    const attempt = begin();
    try {
      const result = await client.requestMutation("smartlight.canvas." + action, payload) as {
        order?: { order_id: string }; duplicate?: boolean;
      };
      await refresh();
      if (result.order && payload.action === "create") {
        setDrawer({ query: result.order.order_id });
        attempt.show?.({ tone: "success", message: (result.duplicate ? "已有工单，已打开 " : "已建本地工单 ") + result.order.order_id });
      }
      return true;
    } catch {
      await refresh();
      attempt.show?.({ tone: "error", message: "未能确认台账更新，请核对最新记录和填写内容后重试" });
      return false;
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return {
    board, busy, drawer, setDrawer, refresh,
    create: (draft: RepairDraft) => { void act("work_order_act", { action: "create", ...draft }); },
    changeOrder: (payload: Record<string, unknown>) => act("work_order_act", payload),
    changeNote: (payload: Record<string, unknown>) => act("shift_note_act", payload),
  };
}
