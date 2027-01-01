import { useEffect, useRef, useState } from "react";
import { FileText } from "@/icons";
import { cn } from "@/lib/utils";
import type { BoardAction, WorkBoard } from "./types";

const presets = ["已通知班组", "待白班跟进", "已复核正常"];
const noteLimit = 1000;
const button = "rounded-lg border border-border bg-card px-2.5 py-1.5 hover:bg-accent disabled:opacity-50";

export function ShiftNotesCard({ board, changeNote, busy, highlight }: {
  board: WorkBoard | null; changeNote: BoardAction; busy: boolean; highlight?: boolean;
}) {
  const [content, setContent] = useState("");
  const [author, setAuthor] = useState("");
  const [shift, setShift] = useState("交接提醒");
  const [deleting, setDeleting] = useState("");
  const card = useRef<HTMLElement>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const preset = presets.find(label => content.startsWith("【" + label + "】"));
  const body = preset ? content.slice(preset.length + 2) : content;
  useEffect(() => {
    if (highlight) card.current?.scrollIntoView?.({ block: "nearest" });
  }, [highlight]);
  return (
    <section ref={card} aria-label="值班交接备忘录" className={cn("sl-card space-y-3 rounded-xl p-3.5 text-xs", highlight && "ring-2 ring-primary")}>
      <div className="space-y-1">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="flex items-center gap-1.5 text-sm font-bold text-foreground">
            <FileText className="size-4 text-primary" aria-hidden />
            <span>值班交接备忘录</span>
          </h3>
          <span className="rounded-full border border-primary/25 bg-primary/10 px-2 py-0.5 text-[11px] font-medium text-primary">
            自动汇入交接单
          </span>
        </div>
        <p className="text-muted-foreground">近 7 天及置顶事项将自动汇总进值班交接单 Excel</p>
      </div>
      <form className="space-y-2" onSubmit={async (ev) => {
        ev.preventDefault();
        if (content.trim() && await changeNote({ action: "create", content: content.trim(), shift_type: shift,
          author: author.trim() || "当班值班长" })) setContent("");
      }}>
        <div data-testid="shift-note-presets" className="flex flex-wrap gap-1">
          {presets.map(label => {
            const next = "【" + label + "】" + body;
            return (
              <button key={label} type="button" disabled={busy || next.length > noteLimit} aria-pressed={preset === label}
                className="rounded-full border border-primary/25 px-2 py-1 text-[11px] text-primary hover:bg-primary/5 aria-pressed:bg-primary/10 disabled:opacity-50"
                onClick={() => {
                  setContent(next);
                  textarea.current?.focus();
                }}>
                {label}
              </button>
            );
          })}
        </div>
        <textarea ref={textarea} disabled={busy} aria-label="备忘正文" className="w-full rounded-lg border border-border bg-muted/35 p-2.5 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          placeholder="记录未完事项、现场风险或下一班需要跟进的工作" rows={3} maxLength={noteLimit} value={content}
          onChange={(ev) => setContent(ev.target.value)} />
        <div className="flex flex-wrap gap-1.5">
          <select className="rounded-lg border border-border bg-muted/35 px-2.5 py-1.5" aria-label="班次" value={shift}
            onChange={(ev) => setShift(ev.target.value)}>
            {["交接提醒", "白班", "夜班"].map((v) => <option key={v}>{v}</option>)}
          </select>
          <input className="min-w-0 flex-1 basis-24 rounded-lg border border-border bg-muted/35 px-2.5 py-1.5" aria-label="值班员"
            maxLength={60} placeholder="当班值班长" value={author} onChange={(ev) => setAuthor(ev.target.value)} />
          <button disabled={busy || !content.trim()} type="submit" className="rounded-lg bg-primary px-3.5 py-1.5 font-semibold text-primary-foreground shadow-sm disabled:opacity-50">新增备忘</button>
        </div>
      </form>
      <div className="max-h-72 space-y-2 overflow-y-auto">
        {board?.notes.map((n) => (
          <article key={n.note_id} className={cn("space-y-1.5 rounded-lg border border-border/60 bg-muted/35 p-2.5 [overflow-wrap:anywhere]", n.pinned && "border-l-4 border-l-primary bg-primary/5")}>
            <p className="whitespace-pre-wrap leading-relaxed">{n.pinned && <strong className="text-primary">重点 / </strong>}{n.content}</p>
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
        {board?.notes.length === 0 && <p className="rounded-lg border border-dashed border-border bg-muted/20 p-3 text-center text-muted-foreground">暂无交接备忘</p>}
      </div>
    </section>
  );
}
