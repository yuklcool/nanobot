import { useEffect, useRef, useState } from "react";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import type { NanobotClient } from "@/lib/nanobot-client";
import { normalizeCabinets, type CabinetHealth } from "./types";

export function useCabinetMatrix(client: NanobotClient, revision = 0, replay = false) {
  const [snapshot, setSnapshot] = useState<{ rows: CabinetHealth[]; label: string; replay: boolean }>();
  const previous = useRef(revision);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const begin = useToastAttempt("cabinet-matrix");
  useEffect(() => {
    let current = true;
    const force = previous.current !== revision;
    previous.current = revision;
    void client.requestMutation<{ replay_window_label?: string; window_mode?: string }>("smartlight.canvas.cabinet_matrix", {
      ...(replay && { window_mode: "last_night" }), ...(force && { force_refresh: true }),
    }).then((raw) => {
      if (replay !== (raw.window_mode === "last_night") || (replay && !raw.replay_window_label)) throw new Error("巡测时段不符");
      if (current) {
        setSnapshot({ rows: normalizeCabinets(raw), label: raw.replay_window_label ?? "", replay });
        setFailed(false);
      }
    }).catch(() => {
      if (!current) return;
      setFailed(true);
      begin().show?.({ tone: "error", message: "无法加载配电箱健康矩阵，请稍后重试" });
    });
    return () => { current = false; };
  }, [client, begin, revision, replay, attempt]);

  const match = snapshot?.replay === replay ? snapshot : undefined;
  return { data: match?.rows ?? null, label: match?.label ?? "", failed, retry: () => { setFailed(false); setAttempt((n) => n + 1); } };
}
