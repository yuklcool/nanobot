import { useRef, useState, type MouseEvent } from "react";
import { useTranslation } from "react-i18next";
import { ShieldAlert, TriangleAlert } from "@/icons";
import { Button } from "@/components/ui/button";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import type { OperationCommand, OperationEntry, OperationStatus } from "./operation-contract";

const BADGE = "inline-flex items-center rounded-full px-2 py-0.5 text-caption font-medium";
const RISK_CLASS = {
  low: "bg-muted text-muted-foreground",
  medium: "bg-amber-500/15 text-amber-800 dark:text-amber-300",
  high: "bg-destructive/15 text-destructive",
} as const;
const STATUS_CLASS: Record<OperationStatus, string> = {
  prepared: "bg-blue-500/10 text-blue-700 dark:text-blue-300",
  unknown: "bg-amber-500/15 text-amber-800 dark:text-amber-300",
  applied: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
  failed: "bg-destructive/15 text-destructive",
  conflict: "bg-amber-500/15 text-amber-800 dark:text-amber-300",
  cancelled: "bg-muted text-muted-foreground",
};

function errorKey(error: unknown): string {
  const message = error instanceof Error ? error.message : "";
  if (/STALE_(REVISION|GENERATION|OPERATION)/.test(message)) return "openui.operation.errorStale";
  if (message.includes("SMARTLIGHT_UNAVAILABLE")) return "openui.operation.errorUnavailable";
  return "openui.operation.errorRequest";
}

/**
 * Human confirmation surface for a gateway-prepared SmartLight operation. The model can only
 * propose; execution happens in the gateway after an explicit two-step confirmation here.
 */
export function OperationCard({ entry, enabled, request }: {
  entry: OperationEntry;
  enabled: boolean;
  request: (command: OperationCommand) => Promise<OperationStatus | null>;
}) {
  const { t } = useTranslation();
  const { proposal, status, result } = entry;
  const beginAttempt = useToastAttempt(proposal.operation_id);
  const pending = useRef(false);
  const [busy, setBusy] = useState<OperationCommand | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const live = proposal.source_mode === "live";
  const shownStatus: OperationStatus = status === "prepared" && uncertain ? "unknown" : status;
  const remaining = Math.max(0, proposal.target_count - proposal.targets.length);
  const disabled = !enabled || busy !== null;

  async function run(command: OperationCommand) {
    if (!enabled || pending.current) return;
    pending.current = true;
    setBusy(command);
    const attempt = beginAttempt();
    try {
      const next = await request(command);
      if (!attempt.current()) return;
      setReviewing(false);
      if (command !== "cancel") setUncertain(next === "unknown" || next === null);
      if (command === "status" && next === "unknown") {
        attempt.show?.({ tone: "info", message: t("openui.operation.stillUnknown") });
      }
    } catch (error) {
      if (!attempt.current()) return;
      setReviewing(false);
      // A confirm whose reply was lost may already be executing: never offer it again blindly.
      if (command === "confirm") setUncertain(true);
      attempt.show?.({
        tone: "error",
        message: t(command === "confirm" ? "openui.operation.confirmUncertain" : errorKey(error)),
        dedupeKey: `openui-operation:${proposal.operation_id}`,
      });
    } finally {
      pending.current = false;
      setBusy(null);
    }
  }
  function confirmClick(event: MouseEvent<HTMLButtonElement>) {
    // The second click of a double-click must never count as the deliberate second step.
    if (event.detail > 1) return;
    void run("confirm");
  }

  return <section aria-label={t("openui.operation.cardLabel", { title: proposal.title })}
    className="flex w-full max-w-2xl flex-col gap-3 rounded-control border border-border/70 bg-background p-4">
    <div className="flex flex-wrap items-center gap-2">
      <ShieldAlert className="h-4 w-4 text-muted-foreground" aria-hidden />
      <p className="mr-auto text-reading-small font-medium">{proposal.title}</p>
      <span className={cn(BADGE, RISK_CLASS[proposal.risk])}>{t(`openui.operation.risk.${proposal.risk}`)}</span>
      <span className={cn(BADGE, live ? "bg-destructive/15 text-destructive" : "bg-blue-500/10 text-blue-700 dark:text-blue-300")}
        title={t(live ? "openui.operation.sourceLiveHint" : "openui.operation.sourceDemoHint")}>
        {t(live ? "openui.operation.sourceLive" : "openui.operation.sourceDemo")}
      </span>
      <span className={cn(BADGE, STATUS_CLASS[shownStatus])}>{t(`openui.operation.status.${shownStatus}`)}</span>
    </div>
    {proposal.summary && <p className="whitespace-pre-wrap text-reading-small text-muted-foreground">{proposal.summary}</p>}
    {proposal.warnings.length > 0 && <div className="rounded-control bg-muted/60 px-3 py-2 text-reading-small">
      <p className="flex items-center gap-1.5 font-medium text-amber-800 dark:text-amber-300">
        <TriangleAlert className="h-3.5 w-3.5" aria-hidden />{t("openui.operation.warnings")}
      </p>
      <ul className="mt-1 list-disc space-y-0.5 pl-5">
        {proposal.warnings.map((warning, index) => <li key={index}>{warning}</li>)}
      </ul>
    </div>}
    {proposal.target_count > 0 && <div className="text-reading-small">
      <p className="font-medium">{t("openui.operation.targets", { count: proposal.target_count })}</p>
      {proposal.targets.length > 0 && <ul className="mt-1 divide-y divide-border/60 rounded-control border border-border/60">
        {proposal.targets.map((target, index) => <li key={index} className="flex flex-wrap gap-x-3 px-3 py-1.5">
          <span className="font-medium [overflow-wrap:anywhere]">{target.label}</span>
          <span className="text-muted-foreground [overflow-wrap:anywhere]">{target.detail}</span>
        </li>)}
      </ul>}
      {remaining > 0 && <p className="mt-1 text-muted-foreground">{t("openui.operation.moreTargets", { count: remaining })}</p>}
    </div>}

    {shownStatus === "prepared" && enabled && (reviewing ? <div
      className={cn("flex flex-col gap-2 rounded-control border p-3 text-reading-small",
        live ? "border-destructive/40 bg-destructive/5" : "border-border")}>
      <p className="font-medium">{t(live ? "openui.operation.reviewLive" : "openui.operation.reviewDemo",
        { count: proposal.target_count, title: proposal.title })}</p>
      <div className="flex flex-wrap gap-2">
        <Button type="button" size="sm" variant="outline" disabled={disabled} autoFocus
          onClick={() => setReviewing(false)}>{t("openui.operation.back")}</Button>
        <Button type="button" size="sm" variant={live ? "destructive" : "default"} disabled={disabled}
          onClick={confirmClick}>{t(busy === "confirm" ? "openui.operation.working" : "openui.operation.confirmFinal")}</Button>
      </div>
    </div> : <div className="flex flex-wrap gap-2">
      <Button type="button" size="sm" disabled={disabled} onClick={() => setReviewing(true)}>{t("openui.operation.confirm")}</Button>
      <Button type="button" size="sm" variant="outline" disabled={disabled}
        onClick={() => { void run("cancel"); }}>{t(busy === "cancel" ? "openui.operation.working" : "openui.operation.cancel")}</Button>
    </div>)}

    {shownStatus === "unknown" && <div className="flex flex-col gap-2 text-reading-small">
      <p>{t("openui.operation.unknownHint")}</p>
      {enabled && <Button type="button" size="sm" variant="outline" className="self-start" disabled={disabled}
        onClick={() => { void run("status"); }}>{t(busy === "status" ? "openui.operation.querying" : "openui.operation.queryStatus")}</Button>}
    </div>}

    {(shownStatus === "applied" || shownStatus === "failed" || shownStatus === "conflict") && <div
      className="flex flex-col gap-1 rounded-control bg-muted/50 px-3 py-2 text-reading-small">
      <p className="font-medium">{shownStatus === "applied"
        ? t("openui.operation.appliedReceipt", { count: result?.affected ?? 0 })
        : t(shownStatus === "failed" ? "openui.operation.failedHint" : "openui.operation.conflictHint")}</p>
      {result?.message && <p className="whitespace-pre-wrap text-muted-foreground">{result.message}</p>}
      {result?.receipt_code && <p className="text-muted-foreground">{t("openui.operation.receiptCode", { code: result.receipt_code })}</p>}
      {result && <p className="text-muted-foreground">{t("openui.operation.executedAt",
        { time: new Date(result.executed_at * 1000).toLocaleString() })}</p>}
    </div>}
    {shownStatus === "cancelled" && <p className="text-reading-small text-muted-foreground">{t("openui.operation.cancelledHint")}</p>}
    {!enabled && (shownStatus === "prepared" || shownStatus === "unknown")
      && <p className="text-reading-small text-muted-foreground">{t("openui.operation.unavailable")}</p>}
  </section>;
}
