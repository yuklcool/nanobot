import { useEffect, useRef, useState } from "react";
import { FileText, Pin, PinOff, Plus, Trash2 } from "@/icons";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import type { BoardAction, WorkBoard } from "./types";

const presets = ["已通知班组", "待白班跟进", "已复核正常"];
const noteLimit = 1000;
const actionBtn = "inline-flex items-center gap-1 rounded-md border border-border/80 bg-card px-2 py-1 text-[11px] font-medium transition-colors hover:bg-accent disabled:opacity-50";

function shiftBadgeTone(shiftType: string) {
  if (shiftType === "夜班") return "bg-indigo-500/15 text-indigo-800 dark:text-indigo-200";
  if (shiftType === "白班") return "bg-sky-500/15 text-sky-800 dark:text-sky-200";
  return "bg-orange-500/15 text-orange-800 dark:text-orange-300";
}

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
    <section ref={card} aria-label="值班交接备忘录" className={cn("sl-card space-y-3 rounded-xl p-3.5 text-xs sm:p-4", highlight && "ring-2 ring-primary")}>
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
      <form className="space-y-2.5 rounded-xl border border-border/70 bg-muted/20 p-2.5" onSubmit={async (ev) => {
        ev.preventDefault();
        if (content.trim() && await changeNote({ action: "create", content: content.trim(), shift_type: shift,
          author: author.trim() || "当班值班长" })) setContent("");
      }}>
        <div className="flex flex-wrap items-center justify-between gap-1.5">
          <div data-testid="shift-note-presets" className="flex flex-wrap gap-1.5">
            {presets.map(label => {
              const next = "【" + label + "】" + body;
              return (
                <button key={label} type="button" disabled={busy || next.length > noteLimit} aria-pressed={preset === label}
                  className="rounded-full border border-primary/25 bg-card px-2.5 py-0.5 text-[11px] font-medium text-primary transition-colors hover:bg-primary/10 aria-pressed:border-primary aria-pressed:bg-primary/15 aria-pressed:font-semibold disabled:opacity-50"
                  onClick={() => {
                    setContent(next);
                    textarea.current?.focus();
                  }}>
                  {label}
                </button>
              );
            })}
          </div>
          <span className="font-mono text-[10.5px] tabular-nums text-muted-foreground">
            {content.length}/{noteLimit}
          </span>
        </div>
        <textarea ref={textarea} disabled={busy} aria-label="备忘正文" className="w-full rounded-lg border border-border/80 bg-card p-2.5 leading-relaxed text-foreground shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          placeholder="记录未完事项、现场风险或下一班需要跟进的工作" rows={3} maxLength={noteLimit} value={content}
          onChange={(ev) => setContent(ev.target.value)} />
        <div className="flex flex-wrap items-center gap-1.5">
          <select className="h-8 rounded-lg border border-border/80 bg-card px-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring" aria-label="班次" value={shift}
            onChange={(ev) => setShift(ev.target.value)}>
            {["交接提醒", "白班", "夜班"].map((v) => <option key={v}>{v}</option>)}
          </select>
          <input className="h-8 min-w-0 flex-1 basis-24 rounded-lg border border-border/80 bg-card px-2.5 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring" aria-label="值班员"
            maxLength={60} placeholder="当班值班长" value={author} onChange={(ev) => setAuthor(ev.target.value)} />
          <Button disabled={busy || !content.trim()} type="submit" size="sm" className="h-8 gap-1 px-3 text-xs font-semibold shadow-sm">
            <Plus className="size-3.5" aria-hidden />
            新增备忘
          </Button>
        </div>
      </form>
      <div className="max-h-72 space-y-2 overflow-y-auto pr-0.5">
        {board?.notes.map((n) => (
          <article key={n.note_id} className={cn(
            "space-y-2 rounded-xl border border-border/70 bg-muted/25 p-2.5 transition-colors [overflow-wrap:anywhere]",
            n.pinned && "border-l-4 border-l-primary bg-primary/[0.06]",
          )}>
            <p className="whitespace-pre-wrap leading-relaxed text-foreground">
              {n.pinned && <strong className="text-primary">重点 / </strong>}
              {n.content}
            </p>
            <div className="flex flex-wrap items-center gap-1.5 border-t border-border/50 pt-1.5">
              <span className={cn("rounded px-1.5 py-0.5 text-[10.5px] font-semibold", shiftBadgeTone(n.shift_type))}>
                {n.shift_type}
              </span>
              <span className="mr-auto text-[11px] text-muted-foreground">
                {n.author} / {n.created_at}
              </span>
              <button type="button" className={actionBtn} disabled={busy} onClick={() => void changeNote({ action: "toggle_pin", note_id: n.note_id })}>
                {n.pinned ? <PinOff className="size-3 text-primary" aria-hidden /> : <Pin className="size-3 text-primary" aria-hidden />}
                {n.pinned ? "取消置顶" : "置顶"}
              </button>
              {deleting === n.note_id ? <>
                <button type="button" className={cn(actionBtn, "border-destructive/40 bg-destructive/10 text-destructive hover:bg-destructive/15")} disabled={busy}
                  onClick={() => void changeNote({ action: "delete", note_id: n.note_id })}>确认删除</button>
                <button type="button" className={actionBtn} onClick={() => setDeleting("")}>取消</button>
              </> : (
                <button type="button" className={cn(actionBtn, "text-muted-foreground hover:text-destructive")} onClick={() => setDeleting(n.note_id)}>
                  <Trash2 className="size-3" aria-hidden />
                  删除
                </button>
              )}
            </div>
          </article>
        ))}
        {board?.notes.length === 0 && (
          <p className="rounded-xl border border-dashed border-border/80 bg-muted/15 p-4 text-center text-muted-foreground">
            暂无交接备忘
          </p>
        )}
      </div>
    </section>
  );
}
