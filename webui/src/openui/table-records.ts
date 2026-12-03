import type { DisplayTable } from "./data-contract";

type TableRow = DisplayTable["rows"][number];

type RowAction = TableRow["alarm_action"] | TableRow["lighting_action"];

export function rowActionLabel(action: RowAction, fallback: string) {
  if (action === "lamp_evidence") return "openui.affectedPoles";
  if (action === "daily_energy") return "openui.dailyEnergy";
  if (action === "details") return "openui.alarmDetails";
  if (action === "analyze") return "openui.analyzeAlarm";
  return fallback;
}

const alarmGroupLabels = new Set(["报警类型", "alarm type", "道路", "道路名称", "控制箱", "控制箱编号", "rtu编号", "road", "controller"]);

export function matchTableRecords(headers: string[], rows: string[][], tables: DisplayTable[]) {
  const matches = rows.map(() => new Array<{ data_ref: string; record_id: string; action?: RowAction }>());
  const labels = headers.map((name) => name.trim());
  for (const table of tables) {
    const shared = Object.entries(table.columns).flatMap(([key, label]) => {
      const percent = table.rows.some((row) => row.lighting_action) && label.normalize("NFKC").endsWith("(%)");
      const positions = labels.flatMap((header, index) => header === key || header.normalize("NFKC") === label.normalize("NFKC")
        || (percent && header === label.normalize("NFKC").slice(0, -3)) ? [index] : []);
      return positions.length === 1 ? [{ key, index: positions[0], percent }] : [];
    });
    if (!shared.length || new Set(shared.map(({ index }) => index)).size !== shared.length) continue;
    const signature = (row: string[]) => JSON.stringify(shared.map(({ index, percent }) => {
      const value = row[index]?.trim() ?? "";
      return percent && /^\d+(?:\.\d+)?\s*[%％]$/.test(value) ? String(Number.parseFloat(value)) : value;
    }));
    const signatures = rows.map(signature);
    for (const record of table.rows) {
      if (record.lighting_action && shared.length !== Object.keys(table.columns).length) continue;
      if (record.alarm_action) {
        // A coincidentally unique count or device name cannot identify an alarm in a different report.
        const required = Object.entries(table.columns).filter(([key, label]) => record.values[key] != null
          && (record.alarm_action === "analyze" || alarmGroupLabels.has(label.toLowerCase())));
        if (!required.length || required.some(([key]) => !shared.some((column) => column.key === key))) continue;
      }
      const values = shared.map(({ key }) => String(record.values[key] ?? "").trim());
      if (values.every((value) => !value)) continue;
      const id = JSON.stringify(values);
      const index = signatures.indexOf(id);
      if (index !== -1 && index === signatures.lastIndexOf(id)) {
        matches[index].push({ data_ref: table.data_ref, record_id: record.id, action: record.lighting_action ?? record.alarm_action });
      }
    }
  }
  return matches.map((candidates) => candidates.length === 1 && candidates[0].action !== "none" ? candidates[0] : undefined);
}
