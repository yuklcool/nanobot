import { useToastAttempt } from "@/hooks/useToastAttempt";
import { copyTextToClipboard } from "@/lib/clipboard";
import { hasHezhouCoord } from "./types";

export function CopyCoordinatesButton({ point, name, road }: {
  point: { lng?: number; lat?: number };
  name: string;
  road: string;
}) {
  const begin = useToastAttempt("navigation-copy");
  const position = hasHezhouCoord(point) ? point.lng.toFixed(6) + "," + point.lat.toFixed(6) : "";
  async function copy() {
    if (!position) return;
    const attempt = begin();
    const ok = await copyTextToClipboard([name, road, "GCJ-02 " + position].filter(Boolean).join(" / "));
    attempt.show?.(ok ? { tone: "success", message: "已复制设备与定位坐标" }
      : { tone: "error", message: "无法复制，请检查剪贴板权限" });
  }
  return (
    <button type="button" disabled={!position} onClick={() => void copy()} title={position || "台账暂缺坐标"}
      className="rounded-md border bg-background px-2 py-1 text-xs hover:bg-accent disabled:opacity-60">
      {position ? "📍 复制定位坐标" : "台账暂缺坐标"}
    </button>
  );
}
