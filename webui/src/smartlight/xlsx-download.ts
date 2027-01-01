import type { CanvasExportXlsxResponse } from "./types";

export function decodeBase64Bytes(base64: string): Uint8Array<ArrayBuffer> {
  const clean = base64.replace(/\s+/g, "");
  const binary = atob(clean);
  const buffer = new ArrayBuffer(binary.length);
  const bytes = new Uint8Array(buffer);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

export function triggerBase64XlsxDownload(payload: CanvasExportXlsxResponse): void {
  if (!payload.base64) {
    throw new Error("未收到导出文件，请重试");
  }
  const bytes = decodeBase64Bytes(payload.base64);
  const blob = new Blob([bytes], {
    type: payload.mime_type || "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  });
  triggerBlobDownload(blob, payload.filename || "照明现场导出单.xlsx");
}

function csvCell(value: string | number | null | undefined) {
  if (typeof value !== "string") return value ?? "";
  const text = /^\s*[=+@-]/.test(value) ? "'" + value : value;
  return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
}

export function triggerCsvDownload(filename: string, rows: (string | number | null | undefined)[][]) {
  const content = rows.map(row => row.map(csvCell).join(",")).join("\r\n");
  const csv = new Blob(["\uFEFF", content], { type: "text/csv;charset=utf-8" });
  triggerBlobDownload(csv, filename.replace(/[\\/:*?"<>|\p{Cc}]/gu, "_"));
}

export function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.rel = "noopener";
  anchor.style.display = "none";
  document.body.appendChild(anchor);
  try {
    anchor.click();
  } finally {
    anchor.remove();
    window.setTimeout(() => {
      URL.revokeObjectURL(url);
    }, 0);
  }
}
