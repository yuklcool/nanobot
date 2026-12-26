import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Activity, BellRing, Search, ShieldCheck, Zap, ListChecks, type IconComponent } from "@/icons";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import type { NanobotClient } from "@/lib/nanobot-client";
import type { SmartLightCanvasTab, SmartLightCapability } from "../../../../packages/client-events/openui";

export interface SmartLightStarterItem {
  id: "overview" | "alarms" | "lightingRate" | "darkArea" | "control" | "dataHealth";
  icon: IconComponent;
  targetTab: SmartLightCanvasTab;
  /** Canonical Chinese prompt sent to 小羲 regardless of browser UI locale. */
  prompt: string;
}

export const SMARTLIGHT_STARTERS: ReadonlyArray<SmartLightStarterItem> = [
  {
    id: "overview",
    icon: Activity,
    targetTab: "briefing",
    prompt: "查看今晚全区照明运行总览，汇总RTU和单灯的亮灯率、在线率、开关灯时间及当前重点异常",
  },
  {
    id: "alarms",
    icon: BellRing,
    targetTab: "alarms",
    prompt: "排查当前未处置的照明报警，按根因聚合统计并列出需要优先处置的报警明细",
  },
  {
    id: "lightingRate",
    icon: Search,
    targetTab: "audit",
    prompt: "查看近期各主要道路的单灯亮灯率和在线率，标出偏低道路并排查异常灯杆",
  },
  {
    id: "darkArea",
    icon: Zap,
    targetTab: "topology",
    prompt: "帮我诊断当前黑灯或大面积不亮区域的根因，区分控制箱支路跳闸与单灯故障并给出处理建议",
  },
  {
    id: "control",
    icon: ShieldCheck,
    targetTab: "control",
    prompt: "我要进行安全控灯或调光操作，请先帮我查询目标路段和灯杆状态，生成操作预览单待我确认后再执行",
  },
  {
    id: "dataHealth",
    icon: ListChecks,
    targetTab: "audit",
    prompt: "执行一次照明设备与数据健康体检，检查功率严重衰减、配电箱日用电骤降、沉默控制器及坐标缺失项",
  },
];

/** Tracks the full SmartLight capability advertised on the attached gateway. */
export function useSmartLightCapability(client: NanobotClient): SmartLightCapability | null {
  const [capability, setCapability] = useState<SmartLightCapability | null>(
    () => client.getOpenUI()?.smartlight ?? null,
  );
  useEffect(() => {
    const update = () => {
      const next = client.getOpenUI()?.smartlight ?? null;
      setCapability((prev) => {
        if (prev === next) return prev;
        if (!prev || !next) return next;
        if (
          prev.enabled === next.enabled
          && prev.source_mode === next.source_mode
          && prev.operations === next.operations
          && prev.canvas === next.canvas
          && prev.live_control === next.live_control
        ) {
          return prev;
        }
        return next;
      });
    };
    update();
    const unready = client.onReady(update);
    const unstatus = client.onStatus(update);
    return () => { unready(); unstatus(); };
  }, [client]);
  return capability;
}

/** Tracks whether the attached gateway advertises the SmartLight console. */
export function useSmartLightEnabled(client: NanobotClient): boolean {
  return useSmartLightCapability(client)?.enabled === true;
}

/** Empty-chat scenario cards for lighting operators; a click sends the canonical Chinese prompt. */
export function SmartLightQuickStarters({
  onSend,
  onSelectTab,
  disabled = false,
}: {
  onSend: (content: string) => Promise<boolean> | boolean;
  onSelectTab?: (tab: SmartLightCanvasTab) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const beginAttempt = useToastAttempt("smartlight-starters");
  const pending = useRef(false);
  const [busy, setBusy] = useState(false);

  async function start(item: SmartLightStarterItem) {
    if (disabled || pending.current) return;
    pending.current = true;
    setBusy(true);
    const attempt = beginAttempt();
    try {
      onSelectTab?.(item.targetTab);
      await onSend(item.prompt);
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
      {SMARTLIGHT_STARTERS.map((item) => {
        const { id, icon: Icon, targetTab } = item;
        return <li key={id}>
          <button type="button" disabled={disabled || busy} onClick={() => { void start(item); }}
            className="flex h-full w-full flex-col items-start justify-between gap-1.5 rounded-control border border-border/70 bg-background px-3 py-2.5 text-left transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50">
            <div className="w-full space-y-1">
              <div className="flex items-center justify-between gap-1.5">
                <span className="flex items-center gap-1.5 text-reading-small font-medium text-foreground">
                  <Icon className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
                  {t(`openui.smartlight.starters.${id}.title`)}
                </span>
                <span className="shrink-0 rounded-full border border-border/60 bg-muted/50 px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground">
                  {t(`openui.smartlight.tabsShort.${targetTab}`)} →
                </span>
              </div>
              <span className="block text-caption text-muted-foreground">{t(`openui.smartlight.starters.${id}.description`)}</span>
            </div>
          </button>
        </li>;
      })}
    </ul>
  </nav>;
}
