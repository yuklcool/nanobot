import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
} from "react";

const MIN_CANVAS_WIDTH = 460;
const MIN_COPILOT_WIDTH = 360;
const STORAGE_KEY = "nanobot.smartlight.canvasWidth.v1";

function readStoredWidth(): number | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = Number(raw);
    return Number.isFinite(parsed) && parsed >= MIN_CANVAS_WIDTH ? Math.round(parsed) : null;
  } catch {
    return null;
  }
}

function writeStoredWidth(width: number): void {
  try {
    localStorage.setItem(STORAGE_KEY, String(Math.round(width)));
  } catch {
    // Storage persistence is best-effort.
  }
}

function resolveShellWidth(shell: HTMLElement | null): number {
  const rectWidth = shell?.getBoundingClientRect().width ?? 0;
  if (rectWidth > 0) return rectWidth;
  return typeof window !== "undefined" && window.innerWidth > 0 ? window.innerWidth : 1280;
}

function clampCanvasWidth(desired: number, shellWidth: number): number {
  const maxAllowed = Math.max(MIN_CANVAS_WIDTH, Math.floor(shellWidth - MIN_COPILOT_WIDTH));
  return Math.min(Math.max(Math.round(desired), MIN_CANVAS_WIDTH), maxAllowed);
}

export function useSmartLightCanvasResize(
  shellRef: RefObject<HTMLElement>,
  active: boolean,
) {
  const panelRef = useRef<HTMLElement | null>(null);
  const [userWidth, setUserWidth] = useState<number | null>(() => readStoredWidth());
  const [shellWidth, setShellWidth] = useState<number>(() => resolveShellWidth(shellRef.current));
  const cleanupRef = useRef<(() => void) | null>(null);

  const defaultWidth = Math.round(shellWidth * 0.56);
  const width = clampCanvasWidth(userWidth ?? defaultWidth, shellWidth);
  const widthRef = useRef(width);

  useEffect(() => {
    widthRef.current = width;
  }, [width]);

  const cancelResize = useCallback(() => {
    cleanupRef.current?.();
  }, []);

  useLayoutEffect(() => {
    if (!active) cancelResize();
    return cancelResize;
  }, [active, cancelResize]);

  useEffect(() => {
    const syncWidth = () => {
      setShellWidth(resolveShellWidth(shellRef.current));
    };
    syncWidth();
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(syncWidth);
    if (shellRef.current) observer?.observe(shellRef.current);
    window.addEventListener("resize", syncWidth);
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", syncWidth);
    };
  }, [active, shellRef]);

  const startResize = useCallback(
    (event: ReactPointerEvent<HTMLButtonElement>) => {
      cleanupRef.current?.();
      event.preventDefault();
      event.stopPropagation();

      const currentShellWidth = resolveShellWidth(shellRef.current);
      const shellRect = shellRef.current?.getBoundingClientRect();
      const rightEdge = shellRect && shellRect.width > 0 ? shellRect.right : currentShellWidth;
      const panel = panelRef.current;
      const originalCursor = document.body.style.cursor;
      const originalSelect = document.body.style.userSelect;
      const initialWidth = widthRef.current;
      let nextWidth = initialWidth;
      let rafId: number | null = null;

      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";

      const applyClientX = (clientX: number) => {
        nextWidth = clampCanvasWidth(rightEdge - clientX, currentShellWidth);
        widthRef.current = nextWidth;
        if (rafId !== null) return;
        rafId = window.requestAnimationFrame(() => {
          rafId = null;
          if (panel) {
            panel.style.width = `${nextWidth}px`;
          }
        });
      };

      const onMove = (moveEv: PointerEvent) => {
        moveEv.preventDefault();
        applyClientX(moveEv.clientX);
      };

      const stop = (commit: boolean) => {
        if (rafId !== null) {
          window.cancelAnimationFrame(rafId);
          rafId = null;
        }
        if (panel) {
          panel.style.width = panel.dataset.fullscreen === "true" ? "" : `${commit ? nextWidth : initialWidth}px`;
        }
        if (!commit) widthRef.current = initialWidth;
        if (commit) {
          setUserWidth(nextWidth);
          writeStoredWidth(nextWidth);
        }
        document.body.style.cursor = originalCursor;
        document.body.style.userSelect = originalSelect;
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", onCancel);
        cleanupRef.current = null;
      };

      const onUp = () => stop(true);
      const onCancel = () => stop(false);
      cleanupRef.current = onCancel;

      applyClientX(event.clientX);
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", onCancel);
    },
    [shellRef],
  );

  return { width, shellWidth, panelRef, startResize, cancelResize };
}
