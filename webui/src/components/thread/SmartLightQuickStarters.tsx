import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Activity, BellRing, Search, ShieldCheck, Zap, ListChecks, type IconComponent } from "@/icons";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import type { NanobotClient } from "@/lib/nanobot-client";

export const SMARTLIGHT_STARTERS: ReadonlyArray<{ id: string; icon: IconComponent }> = [
  { id: "overview", icon: Activity },
  { id: "alarms", icon: BellRing },
  { id: "lightingRate", icon: Search },
  { id: "darkArea", icon: Zap },
  { id: "control", icon: ShieldCheck },
  { id: "dataHealth", icon: ListChecks },
];

/** Tracks whether the attached gateway advertises the SmartLight console. */
export function useSmartLightEnabled(client: NanobotClient): boolean {
  const [enabled, setEnabled] = useState(() => client.getOpenUI()?.smartlight?.enabled === true);
  useEffect(() => {
    const update = () => setEnabled(client.getOpenUI()?.smartlight?.enabled === true);
    update();
    const unready = client.onReady(update);
    const unstatus = client.onStatus(update);
    return () => { unready(); unstatus(); };
  }, [client]);
  return enabled;
}

/** Empty-chat scenario cards for lighting operators; a click sends the prompt like typing it. */
export function SmartLightQuickStarters({ onSend, disabled = false }: {
  onSend: (content: string) => Promise<boolean> | boolean;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const beginAttempt = useToastAttempt("smartlight-starters");
  const pending = useRef(false);
  const [busy, setBusy] = useState(false);
  async function start(id: string) {
    if (disabled || pending.current) return;
    pending.current = true;
    setBusy(true);
    const attempt = beginAttempt();
    try {
      await onSend(t(`openui.smartlight.starters.${id}.prompt`));
    } catch {
      attempt.show?.({ tone: "error", message: t("openui.smartlight.sendFailed") });
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }
  return <nav aria-label={t("openui.smartlight.startersLabel")} className="relative w-full max-w-2xl px-4">
    <p className="mb-2 text-center text-caption text-muted-foreground">{t("openui.smartlight.startersTitle")}</p>
    <ul className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
      {SMARTLIGHT_STARTERS.map(({ id, icon: Icon }) => <li key={id}>
        <button type="button" disabled={disabled || busy} onClick={() => { void start(id); }}
          className="flex h-full w-full flex-col items-start gap-1 rounded-control border border-border/70 bg-background px-3 py-2.5 text-left transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50">
          <span className="flex items-center gap-1.5 text-reading-small font-medium text-foreground">
            <Icon className="h-4 w-4 text-muted-foreground" aria-hidden />
            {t(`openui.smartlight.starters.${id}.title`)}
          </span>
          <span className="text-caption text-muted-foreground">{t(`openui.smartlight.starters.${id}.description`)}</span>
        </button>
      </li>)}
    </ul>
  </nav>;
}
