import { useEffect, useRef, useState } from "react";
import { cn } from "@/lib/utils";
import type { BoardAction, WorkBoard } from "./types";

const button = "rounded-lg border border-border px-2.5 py-1.5 hover:bg-accent disabled:opacity-50";

export function ShiftNotesCard({ board, changeNote, busy, highlight }: {
  board: WorkBoard | null; changeNote: BoardAction; busy: boolean; highlight?: boolean;
}) {
  const [content, setContent] = useState("");
  const [author, setAuthor] = useState("");
  const [shift, setShift] = useState("交接提醒");
  const [deleting, setDeleting] = useState("");
  const card = useRef<HTMLElement>(null);
  useEffect(() => {
    if (highlight) card.current?.scrollIntoView?.({ block: "nearest" });
  }, [highlight]);
  return (
    <section ref={card} aria-label="当班值班交接备忘录" className={cn("space-y-2.5 rounded-xl border border-border bg-card p-3 text-xs", highlight && "ring-2 ring-primary")}>
      <div className="flex flex-wrap items-center justify-between gap-1">
        <h3 className="text-sm font-semibold">📝 当班值班交接备忘录</h3>
        <p className="text-muted-foreground">近 7 天及置顶事项将自动汇总进《早班值班交接单.xlsx》</p>
      </div>
      <form className="space-y-1.5" onSubmit={async (ev) => {
        ev.preventDefault();
        if (content.trim() && await changeNote({ action: "create", content: content.trim(), shift_type: shift,
          author: author.trim() || "当班值班长" })) setContent("");
      }}>
        <textarea disabled={busy} aria-label="备忘正文" className="w-full rounded-lg border border-border bg-background p-2"
          placeholder="记录未完事项、现场风险或下一班需要跟进的工作" rows={2} maxLength={1000} value={content}
          onChange={(ev) => setContent(ev.target.value)} />
        <div className="flex flex-wrap gap-1.5">
          <select className="rounded-lg border border-border bg-background px-2" aria-label="班次" value={shift}
            onChange={(ev) => setShift(ev.target.value)}>
            {["交接提醒", "白班", "夜班"].map((v) => <option key={v}>{v}</option>)}
          </select>
          <input className="min-w-0 flex-1 basis-24 rounded-lg border border-border bg-background px-2 py-1.5" aria-label="值班员"
            maxLength={60} placeholder="当班值班长" value={author} onChange={(ev) => setAuthor(ev.target.value)} />
          <button disabled={busy || !content.trim()} type="submit" className="rounded-lg bg-primary px-3 py-2 text-primary-foreground disabled:opacity-50">新增备忘</button>
        </div>
      </form>
      <div className="max-h-64 space-y-2 overflow-y-auto">
        {board?.notes.map((n) => (
          <article key={n.note_id} className={cn("space-y-1 rounded-lg bg-muted/50 p-2 [overflow-wrap:anywhere]", n.pinned && "border-l-2 border-primary bg-primary/5")}>
            <p className="whitespace-pre-wrap leading-relaxed">{n.pinned && <strong>重点 / </strong>}{n.content}</p>
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="mr-auto text-muted-foreground">{n.shift_type} / {n.author} / {n.created_at}</span>
              <button type="button" className={button} disabled={busy} onClick={() => void changeNote({ action: "toggle_pin", note_id: n.note_id })}>
                {n.pinned ? "取消置顶" : "置顶"}
              </button>
              {deleting === n.note_id ? <>
                <button type="button" className={cn(button, "text-destructive")} disabled={busy}
                  onClick={() => void changeNote({ action: "delete", note_id: n.note_id })}>确认删除</button>
                <button type="button" className={button} onClick={() => setDeleting("")}>取消</button>
              </> : <button type="button" className={button} onClick={() => setDeleting(n.note_id)}>删除</button>}
            </div>
          </article>
        ))}
        {board?.notes.length === 0 && <p className="text-muted-foreground">暂无交接备忘</p>}
      </div>
    </section>
  );
}
