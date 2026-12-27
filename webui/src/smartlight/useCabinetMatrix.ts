import { useEffect, useState } from "react";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import type { NanobotClient } from "@/lib/nanobot-client";
import { normalizeCabinets, type CabinetHealth } from "./types";

export function useCabinetMatrix(client: NanobotClient, revision = 0) {
  const [data, setData] = useState<CabinetHealth[] | null>(null);
  const begin = useToastAttempt("cabinet-matrix");
  useEffect(() => {
    let current = true;
    void client.requestMutation("smartlight.canvas.cabinet_matrix", {}).then((raw) => {
      if (current) setData(normalizeCabinets(raw));
    }).catch(() => {
      if (!current) return;
      setData([]);
      begin().show?.({ tone: "error", message: "无法加载配电箱健康矩阵，请稍后重试" });
    });
    return () => { current = false; };
  }, [client, begin, revision]);

  return data;
}
