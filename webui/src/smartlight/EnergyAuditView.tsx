import { repairStates, type CreateRepair, type RepairDraft, type WorkBoard } from "./types";
import type { PatrolTarget } from "./PolePatrolDrawer";
import { HealthScoreBanner } from "./HealthScoreBanner";
import { useEffect, useMemo, useRef, useState } from "react";
import { Activity, Download, MessageSquare, RefreshCw, Search, Settings2, Wrench, Zap } from "@/icons";
import { Button } from "@/components/ui/button";
import { useToastAttempt } from "@/hooks/useToastAttempt";
import { cn } from "@/lib/utils";
import { TrendChartsPanel } from "./TrendChartsPanel";
import type {
  CanvasAuditResponse,
  CanvasEnergyAnomalyRow,
  CanvasTrends,
  CanvasExportXlsxResponse,
  CanvasHealthCard,
  GovernanceDomain, GovernanceOverview,
  SmartLightCanvasFocusTarget,
  SmartLightCanvasTab,
} from "./types";
import { triggerBase64XlsxDownload, triggerCsvDownload } from "./xlsx-download";

const POLE_COL_KEYS = ["杆号", "灯杆编号", "灯杆名称", "路灯杆", "pole_code", "lamp_post_code", "lamppost_code"];
const CAB_COL_KEYS = ["RTU编号", "控制箱编码", "控制箱编号", "配电箱编号", "配电箱编码", "终端编号", "箱号", "rtu_code", "cabinet_code"];
const ROAD_COL_KEYS = ["道路名称", "街道名称", "道路", "路段", "所属道路", "街道", "road", "street_name"];

const healthCategories: Record<string, string> = {
  safety: "安全与供电隐患", hardware: "光源与硬件衰减", meter: "计量与电表健康", records: "通信与档案完整性",
};
const riskLabels: Record<string, string> = { critical: "紧急", high: "高", medium: "中", low: "低" };

function severityBadgeClass(sev: string): string {
  if (sev === "critical" || sev === "high") return "bg-destructive text-destructive-foreground";
  if (sev === "medium") return "bg-orange-500/20 text-orange-800 dark:text-orange-200";
  return "border border-border/70 bg-card text-foreground";
}

function findRowField(row: Record<string, unknown>, candidates: readonly string[]): string {
  for (const key of candidates) {
    const val = row[key];
    if (typeof val === "string" && val.trim()) return val.trim();
    if (typeof val === "number" && Number.isFinite(val)) return String(val);
  }
  for (const [k, val] of Object.entries(row)) {
    const lower = k.toLowerCase();
    if (candidates.some((cand) => lower.includes(cand.toLowerCase()))) {
      if (typeof val === "string" && val.trim()) return val.trim();
      if (typeof val === "number" && Number.isFinite(val)) return String(val);
    }
  }
  return "";
}

function resolveHealthRowFocus(row: Record<string, unknown>): SmartLightCanvasFocusTarget | null {
  const poleCode = findRowField(row, POLE_COL_KEYS);
  const cabinetCode = findRowField(row, CAB_COL_KEYS);
  const roadName = findRowField(row, ROAD_COL_KEYS)
    || (!poleCode && !cabinetCode && typeof row["名称"] === "string" ? row["名称"].trim() : "");

  if (poleCode) {
    return {
      ...(roadName ? { road: roadName } : {}),
      pole_code: poleCode,
    };
  }
  if (cabinetCode) {
    return {
      ...(roadName ? { road: roadName } : {}),
      cabinet_code: cabinetCode,
      scope_mode: "cabinet",
    };
  }
  if (roadName) {
    return { road: roadName };
  }
  return null;
}

const meterParts = "电表通信模块、采集线、备用电表";
const parts: Record<string, string> = {
  safety: "漏电保护器、接触器、熔断器",
  hardware: "LED 驱动电源、光源模组、单灯控制器",
  meter: meterParts,
  records: "通信卡、天线、备用控制器",
};

function meterIssue(item: CanvasEnergyAnomalyRow) {
  return item.flag === "missing_upload" || item.status_code === "MISSING_METER_UPLOAD"
    || item.status_code === "INVALID_METER_READING";
}

function meterReading(item: CanvasEnergyAnomalyRow) {
  const isMissingUpload = item.flag === "missing_upload" || item.status_code === "MISSING_METER_UPLOAD";
  const invalid = item.status_code === "INVALID_METER_READING";
  const disabled = item.status_code === "DISABLED";
  const noReading = isMissingUpload || invalid || item.has_target_reading === false;
  const comparable = !noReading && !disabled && item.prior_days !== 0 && item.comparable !== false;
  let label = item.status_label;
  if (invalid) label = "电表读数异常，需现场核实";
  else if (isMissingUpload) label = "未抄表，需补抄";
  else if (!label) {
    if (disabled) label = "停用，不参与核查";
    else if (item.status_code === "ZERO_METER_READING") label = "回传零电量";
    else if (!comparable) label = "暂不比较";
    else label = item.flag === "drop" ? "电量骤降" : item.flag === "spike" ? "电量激增" : "正常";
  }
  return { isMissingUpload, invalid, disabled, noReading, comparable, label };
}

function FilterPills<T extends string>({ label, testId, options, value, onChange }: {
  label: string;
  testId?: string;
  options: [T, string, number][];
  value: T;
  onChange: (key: T) => void;
}) {
  return <div role="group" aria-label={label} data-testid={testId}
    className="inline-flex flex-wrap gap-1 rounded-xl border border-border/60 bg-muted/60 p-1 tabular-nums">
    {options.map(([key, title, count]) => (
      <button key={key} type="button" aria-pressed={value === key} onClick={() => onChange(key)}
        className={cn("rounded-lg px-2.5 py-1 font-medium transition-all",
          value === key ? "bg-primary font-semibold text-primary-foreground shadow-sm dark:bg-blue-700 dark:text-white" : "text-muted-foreground hover:bg-card hover:text-foreground")}>
        {title} ({count})
      </button>
    ))}
  </div>;
}

export function EnergyAuditView({
  board,
  onViewOrder,
  data,
  trends,
  onRepair,
  onHistory,
  onPatrol,
  loading,
  chartMode,
  selectedHealthNode,
  focusHealth,
  governance, onGovernance,
  search, onSearch, dimension, onDimension,
  onSelectChartMode,
  onSelectHealthNode,
  onExportXlsx,
  onNavigateTab,
  onSendPrompt,
}: {
  data: CanvasAuditResponse | null;
  trends?: CanvasTrends | null;
  board?: WorkBoard | null;
  onViewOrder?: (id: string) => void;
  onRepair?: CreateRepair;
  onHistory?: (code: string) => void;
  onPatrol?: (target: PatrolTarget) => void;
  loading: boolean;
  chartMode: "rate" | "energy";
  selectedHealthNode: string | null;
  focusHealth?: boolean;
  governance?: GovernanceOverview;
  onGovernance?: (domain: GovernanceDomain) => void;
  search?: string;
  onSearch?: (value: string) => void;
  dimension?: string;
  onDimension?: (value: string) => void;
  onSelectChartMode: (mode: "rate" | "energy") => void;
  onSelectHealthNode: (node: string | null) => void;
  onExportXlsx: (kind: "subhealth_sheet" | "energy_audit", node?: string) => Promise<CanvasExportXlsxResponse>;
  onNavigateTab: (tab: SmartLightCanvasTab, focus?: SmartLightCanvasFocusTarget) => void;
  onSendPrompt: (prompt: string) => void;
}) {
  const beginAttempt = useToastAttempt("smartlight-audit");
  const [exportingKey, setExportingKey] = useState<string | null>(null);
  const [localSearch, setLocalSearch] = useState("");
  const searchQuery = search ?? localSearch;
  const setSearchQuery = onSearch ?? setLocalSearch;
  const [showAllRows, setShowAllRows] = useState<boolean>(false);
  const [energyFilter, setEnergyFilter] = useState<"all" | "abnormal" | "swing" | "meter_issue">("all");
  const [rateFilter, setRateFilter] = useState<"all" | "unlit" | "offline">("all");
  const [rateSort, setRateSort] = useState("unlit");
  const [allChecks, setAllChecks] = useState(false);
  const [detailSearch, setDetailSearch] = useState("");
  const [localFilter, setLocalFilter] = useState("all");
  const filter = dimension ?? localFilter;
  const setFilter = onDimension ?? setLocalFilter;
  const orders = useMemo(() => new Map((board?.orders ?? [])
    .filter((order) => order.source_kind === "subhealth" && order.status !== "closed")
    .map((order) => [order.source_ref, order])), [board]);
  function repairButton(draft: RepairDraft, label = "转整改工单") {
    if (!onRepair) return null;
    const order = orders.get(draft.source_ref) ?? orders.get(draft.source_ref.split("/").slice(0, 2).join("/"));
    return (
      <button type="button" className="relative z-10 mr-1 inline-flex items-center gap-1 rounded-md border border-border bg-card px-2 py-1 font-sans text-xs hover:bg-accent"
        onClick={() => order ? onViewOrder?.(order.order_id) : onRepair(draft)}>
        {order ? order.order_id + " / " + repairStates[order.status] : <><Wrench className="h-3 w-3 text-primary" aria-hidden /><span>{label}</span></>}
      </button>
    );
  }
  const healthRef = useRef<HTMLDivElement>(null);
  const focused = useRef(false);
  useEffect(() => {
    if (!focusHealth || !data || focused.current) return;
    focused.current = true;
    healthRef.current?.scrollIntoView?.({ block: "start" });
  }, [focusHealth, data]);
  const detailPanelRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setShowAllRows(false);
  }, [chartMode, energyFilter, rateFilter, rateSort]);

  useEffect(() => { setDetailSearch(""); }, [selectedHealthNode]);

  useEffect(() => {
    if (selectedHealthNode && data?.health_detail?.node === selectedHealthNode && detailPanelRef.current?.scrollIntoView) {
      detailPanelRef.current.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [selectedHealthNode, data?.health_detail?.node]);

  async function handleExport(kind: "subhealth_sheet" | "energy_audit", node?: string) {
    if (exportingKey) return;
    const key = `${kind}:${node ?? ""}`;
    setExportingKey(key);
    const attempt = beginAttempt();
    try {
      const res = await onExportXlsx(kind, node);
      triggerBase64XlsxDownload(res);
      if (!attempt.current()) return;
      attempt.show?.({
        tone: "success",
        message: `已导出《${res.filename}》（共 ${res.row_count} 行）`,
      });
    } catch (err) {
      if (!attempt.current()) return;
      attempt.show?.({
        tone: "error",
        message: err instanceof Error ? err.message : "导出清单 Excel 失败",
      });
    } finally {
      setExportingKey(null);
    }
  }

  // Fix E-02: Only ONE health card can be highlighted as selected!
  const activeHealthNode = selectedHealthNode;

  const activeCard = data?.health_cards.find((c) => c.node === activeHealthNode);
  const categoryCards = (data?.health_cards ?? []).filter((c) => filter === "all" || filter === c.category)
    .sort((a, b) => (b.deduction ?? 0) - (a.deduction ?? 0));
  const issueCards = categoryCards.filter(c => c.count > 0 || c.available === false);
  const showAllChecks = allChecks || activeCard?.count === 0 || categoryCards.every(c => !c.count);
  const cards = showAllChecks ? categoryCards : issueCards;
  const detailVisible = filter === "all" || filter === activeCard?.category;

  function exportHealth() {
    triggerCsvDownload("照明设备隐患巡检清单.csv", [
      ["分类", "检查项名称", "风险等级", "异常数量", "说明", "处理建议"],
      ...cards.map(c => [healthCategories[c.category ?? ""] ?? "未分类", c.title, riskLabels[c.severity] ?? "待核实",
        c.available === false ? "获取失败" : c.count, c.summary, c.advice]),
    ]);
  }

  useEffect(() => {
    if (selectedHealthNode && activeCard?.category && filter !== "all" && filter !== activeCard.category) setFilter("all");
  }, [selectedHealthNode, activeCard?.category, filter, setFilter]);

  function handleHealthCardClick(card: CanvasHealthCard) {
    const nextNode = activeHealthNode === card.node ? null : card.node;
    onSelectHealthNode(nextNode);
  }

  const normalizedSearch = searchQuery.trim().toLowerCase();

  const rateGroups = useMemo(() => {
    const all = (data?.rate_ranking ?? []).filter(r => r.road.toLowerCase().includes(normalizedSearch));
    return {
      all,
      unlit: all.filter(r => (r.unlit_count ?? 0) > 0),
      offline: all.filter(r => r.online_rate_pct != null && r.online_rate_pct < 95),
    };
  }, [data?.rate_ranking, normalizedSearch]);
  const filteredRateRows = useMemo(() => {
    const rows = rateGroups[rateFilter];
    if (rateSort === "unlit") return rows;
    const key = rateSort === "open" ? "open_rate_pct" : "online_rate_pct";
    return [...rows].sort((a, b) => (a[key] ?? Infinity) - (b[key] ?? Infinity));
  }, [rateGroups, rateFilter, rateSort]);

  function exportRates() {
    triggerCsvDownload("道路亮灯率与在线率排名.csv", [
      ["道路名称", "日报日期", "亮灯率(%)", "在线率(%)", "未亮盏数", "总盏数"],
      ...filteredRateRows.map(row => [
        row.road, row.report_date, row.open_rate_pct, row.online_rate_pct, row.unlit_count, row.lamp_count,
      ]),
    ]);
  }

  const matchingEnergyRows = useMemo(() => {
    const all = data?.energy_anomalies ?? [];
    if (!normalizedSearch) return all;
    return all.filter(
      (item) =>
        item.rtu_code.toLowerCase().includes(normalizedSearch)
        || item.name.toLowerCase().includes(normalizedSearch)
        || item.road.toLowerCase().includes(normalizedSearch),
    );
  }, [data?.energy_anomalies, normalizedSearch]);

  const energyGroups = useMemo(() => ({
    all: matchingEnergyRows,
    abnormal: matchingEnergyRows.filter(item => item.flag !== "normal" || item.status_code === "ZERO_METER_READING" || meterIssue(item)),
    swing: matchingEnergyRows.filter(item => item.flag === "drop" || item.flag === "spike"),
    meter_issue: matchingEnergyRows.filter(meterIssue),
  }), [matchingEnergyRows]);
  const filteredEnergyRows = energyGroups[energyFilter];
  function exportEnergy() {
    triggerCsvDownload("配电箱日用电异常清单.csv", [
      ["终端编号", "配电箱名称", "所属道路", "抄表日期", "前7天日均(kWh)", "最新日电量(kWh)", "变化率(%)", "状态说明"],
      ...filteredEnergyRows.map(item => {
        const { noReading, comparable, label } = meterReading(item);
        return [
          item.rtu_code, item.name, item.road, item.target_date, item.prior_days === 0 ? undefined : item.prev_avg_kwh,
          noReading ? undefined : item.latest_kwh, comparable ? item.delta_pct : undefined, label,
        ];
      }),
    ]);
  }

  const visibleRateRows = showAllRows ? filteredRateRows : filteredRateRows.slice(0, 10);
  const visibleEnergyRows = showAllRows ? filteredEnergyRows : filteredEnergyRows.slice(0, 10);

  const maxKwh = Math.max(
    1,
    ...(data?.energy_anomalies ?? []).flatMap((item) => [item.prev_avg_kwh, item.latest_kwh]),
  );

  const isFetchingNewDetail =
    detailVisible && selectedHealthNode !== null
    && loading
    && data?.health_detail?.node !== selectedHealthNode;

  const currentDetail =
    detailVisible && activeHealthNode !== null && data?.health_detail?.node === activeHealthNode
      ? data.health_detail
      : null;

  const detailPreviewRows = useMemo(
    () => (currentDetail?.rows ?? []).slice(0, 50),
    [currentDetail?.rows],
  );
  const detailQuery = detailSearch.trim().toLowerCase();
  const detailRows = detailQuery ? detailPreviewRows.filter(row =>
    currentDetail?.columns.some(col => formatCellValue(row[col], col).toLowerCase().includes(detailQuery))) : detailPreviewRows;

  const anyLocatableDetailRow = useMemo(
    () => detailPreviewRows.some((r) => resolveHealthRowFocus(r) !== null),
    [detailPreviewRows],
  );

  return (
    <div className="space-y-3.5 px-3.5 pb-20 pt-3.5 sm:px-4 sm:pt-4" data-testid="smartlight-view-audit">
      {/* Header & Chart Mode Switcher */}
      <div className="sl-card flex flex-wrap items-center justify-between gap-3 rounded-xl p-3.5 sm:px-4">
        <div className="flex items-center gap-2.5">
          <div className="flex size-9 shrink-0 items-center justify-center rounded-xl border border-primary/25 bg-primary/10 text-primary">
            <Activity className="size-4" aria-hidden />
          </div>
          <div>
            <h2 className="text-sm font-bold text-foreground">用电异常排查与设备隐患巡检</h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              考核日报 {data?.rate_ranking[0]?.report_date || "待发布"} / 电表日用电 {data?.energy_anomalies[0]?.target_date || "待回传"}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          {data?.health_summary && data.health_summary.score != null && (
            <button
              type="button"
              onClick={() => healthRef.current?.scrollIntoView({ behavior: "smooth", block: "start" })}
              className={cn(
                "inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-semibold transition-colors",
                data.health_summary.score >= 75
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 hover:bg-emerald-500/15 dark:text-emerald-300"
                  : data.health_summary.score >= 60
                    ? "border-orange-500/30 bg-orange-500/10 text-orange-700 hover:bg-orange-500/15 dark:text-orange-300"
                    : "border-destructive/30 bg-destructive/10 text-destructive hover:bg-destructive/15",
              )}
            >
              <span>健康分 {data.health_summary.score}</span>
              <span className="opacity-75">({data.health_summary.grade})</span>
              <span>↓ 28项巡检</span>
            </button>
          )}
          <div className="inline-flex flex-wrap gap-1 rounded-xl border border-border/70 bg-muted/60 p-1">
            <button
              type="button"
              aria-pressed={chartMode === "rate"}
              onClick={() => { if (chartMode !== "rate") setSearchQuery(""); onSelectChartMode("rate"); }}
              className={cn(
                "rounded-lg px-3 py-1.5 font-medium transition-all",
                chartMode === "rate"
                  ? "bg-primary font-semibold text-primary-foreground shadow-sm"
                  : "text-muted-foreground hover:bg-card hover:text-foreground",
              )}
            >
              道路亮灯率与在线率
            </button>
            <button
              type="button"
              aria-pressed={chartMode === "energy"}
              onClick={() => { if (chartMode !== "energy") setSearchQuery(""); onSelectChartMode("energy"); }}
              className={cn(
                "rounded-lg px-3 py-1.5 font-medium transition-all",
                chartMode === "energy"
                  ? "bg-primary font-semibold text-primary-foreground shadow-sm"
                  : "text-muted-foreground hover:bg-card hover:text-foreground",
              )}
            >
              配电箱日用电异常排查
            </button>
          </div>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={exportingKey !== null}
            onClick={() => { void handleExport("energy_audit"); }}
            className="h-8 gap-1.5 px-2.5 text-xs font-medium"
          >
            <Download className="h-3.5 w-3.5" aria-hidden />
            {exportingKey?.startsWith("energy_audit") ? "导出中..." : "导出用电排查表"}
          </Button>
        </div>
      </div>

      {trends && <TrendChartsPanel data={trends} />}

      {/* Visual Horizontal Bar / Comparison Chart + Search & Expand All (E-01) */}
      <div className="sl-card space-y-2.5 rounded-xl p-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="font-semibold text-foreground">
            {chartMode === "rate"
              ? rateSort === "unlit" ? "按日报未亮盏数从多到少排列" : rateSort === "open" ? "按亮灯率从低到高排列" : "按在线率从低到高排列"
              : "与前 7 日有效日均电量比，变化达 50% 标记异常"}
          </span>

          <div className="flex min-w-0 flex-wrap items-center gap-2">
            {chartMode === "energy" ? (
              <>
                <FilterPills label="电表状态筛选" testId="energy-filter-group" value={energyFilter} onChange={setEnergyFilter}
                  options={[
                    ["all", "全部", energyGroups.all.length], ["abnormal", "仅看异常与未抄表", energyGroups.abnormal.length],
                    ["swing", "剧烈波动 ≥50%", energyGroups.swing.length], ["meter_issue", "未抄表与读数异常", energyGroups.meter_issue.length],
                  ]} />
                {filteredEnergyRows.length > 0 && (
                  <Button type="button" size="sm" variant="outline" className="h-8 gap-1 px-2 text-xs"
                    data-testid="audit-export-energy-csv" onClick={exportEnergy}>
                    <Download className="size-3.5" aria-hidden />导出当前筛选 CSV
                  </Button>
                )}
              </>
            ) : (
              <>
                <FilterPills label="道路亮灯状态筛选" value={rateFilter} onChange={setRateFilter}
                  options={[
                    ["all", "全部", rateGroups.all.length], ["unlit", "存在未亮", rateGroups.unlit.length],
                    ["offline", "在线率 < 95%", rateGroups.offline.length],
                  ]} />
                <select aria-label="道路排行排序" value={rateSort} onChange={e => setRateSort(e.target.value)}
                  className="h-8 rounded-lg border border-border/80 bg-background px-2.5 text-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring">
                  <option value="unlit">未亮盏数最多</option>
                  <option value="open">亮灯率最低</option>
                  <option value="online">在线率最低</option>
                </select>
                {filteredRateRows.length > 0 && (
                  <Button type="button" size="sm" variant="outline" className="h-8 gap-1 px-2.5 text-xs"
                    data-testid="audit-export-rates-csv" onClick={exportRates}>
                    <Download className="size-3.5" aria-hidden />导出排名 CSV
                  </Button>
                )}
              </>
            )}
            <div className="relative">
              <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
              <input
                type="text"
                aria-label="筛选道路或配电箱"
                data-testid="audit-search-input"
                value={searchQuery}
                onChange={(ev) => setSearchQuery(ev.target.value)}
                placeholder={chartMode === "rate" ? "搜道路名称..." : "搜箱号、名称或路段"}
                className="h-8 w-44 rounded-lg border border-border/80 bg-background pr-2.5 pl-8 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              />
            </div>
          </div>
        </div>

        {chartMode === "rate" ? (
          filteredRateRows.length === 0 ? (
            <div className="py-4 text-xs text-muted-foreground">
              {loading ? "正在加载道路亮灯率排行..." : normalizedSearch || rateFilter !== "all" ? "无匹配道路记录" : "暂无道路亮灯率排行数据"}
            </div>
          ) : (
            <div className="space-y-2 pt-1">
              {visibleRateRows.map((row) => {
                const open = row.open_rate_pct == null ? "暂无数据" : row.open_rate_pct.toFixed(2) + "%";
                const online = row.online_rate_pct == null ? "暂无数据" : row.online_rate_pct.toFixed(2) + "%";
                const isBad = row.status === "critical" || (row.open_rate_pct != null && row.open_rate_pct < 85);
                const isWarn = !isBad && (row.status === "warn" || (row.open_rate_pct != null && row.open_rate_pct < 95));
                return (
                  <div
                    key={row.road}
                    className={cn(
                      "rounded-xl border border-border/70 border-l-4 bg-card/85 p-2.5 transition-all hover:border-primary/50 hover:shadow-sm",
                      isBad ? "border-l-destructive" : isWarn ? "border-l-orange-500" : "border-l-emerald-500",
                    )}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                      <button
                        type="button"
                        onClick={() => onNavigateTab("topology", { road: row.road })}
                        className="flex items-center gap-1.5 font-semibold text-foreground hover:text-primary"
                      >
                        <Zap className="h-3.5 w-3.5 text-primary" aria-hidden />
                        <span>
                          {row.road}（{row.poles}杆）
                        </span>
                      </button>
                      <div className="flex flex-wrap items-center gap-2 font-mono tabular-nums">
                        <span
                          className={cn(
                            "rounded-md px-2 py-0.5",
                            isBad
                              ? "bg-destructive/10 font-semibold text-destructive"
                              : isWarn
                                ? "bg-orange-500/10 font-medium text-orange-800 dark:text-orange-300"
                                : "bg-emerald-500/10 font-medium text-emerald-700 dark:text-emerald-300",
                          )}
                        >
                          {row.report_date?.slice(5) || "最新日报"} 亮灯 {open}
                        </span>
                        <span className="text-muted-foreground">在线率 {online}</span>
                        {(row.unlit_count ?? 0) > 0 ? (
                          <span className="rounded bg-destructive/10 px-1.5 py-0.5 font-semibold text-destructive">日报考核未亮 {row.unlit_count} 盏</span>
                        ) : null}
                        <button
                          type="button"
                          onClick={() =>
                            onSendPrompt(
                              `请核查 ${row.road} ${row.report_date || "最近一期"} 日报，${row.poles} 杆，在线率 ${online}，亮灯率 ${open}（日报考核未亮${row.unlit_count == null ? "盏数待核" : " " + row.unlit_count + " 盏"}），请按末次巡测核对未亮或待核的灯杆及配电箱`,
                            )
                          }
                          className="rounded-md border border-border/80 bg-background px-2 py-0.5 font-sans text-[11px] font-medium text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary"
                        >
                          问小羲
                        </button>
                      </div>
                    </div>
                    <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-muted">
                      <div
                        className={cn(
                          "h-full rounded-full transition-all",
                          isBad ? "bg-destructive" : isWarn ? "bg-orange-500" : "bg-emerald-500",
                        )}
                        style={{ width: `${Math.min(100, Math.max(0, row.open_rate_pct ?? 0))}%` }}
                      />
                    </div>
                  </div>
                );
              })}

              {filteredRateRows.length > 10 ? (
                <button
                  type="button"
                  data-testid="audit-expand-toggle"
                  onClick={() => setShowAllRows((v) => !v)}
                  className="w-full rounded-lg border border-border/70 bg-background py-1.5 text-center text-xs font-medium text-primary hover:bg-accent"
                >
                  {showAllRows ? "收起前 10 条" : `展开全部 ${filteredRateRows.length} 条`}
                </button>
              ) : null}
            </div>
          )
        ) : filteredEnergyRows.length === 0 ? (
          <div className="py-4 text-xs text-muted-foreground">
            {loading
              ? "正在加载配电箱日用电异常排查..."
              : normalizedSearch && !matchingEnergyRows.length
                ? "无匹配配电箱记录"
                : energyFilter === "abnormal" ? "当前没有用电异常或未抄表的配电箱" : "暂无符合条件的电表记录"}
          </div>
        ) : (
          <div className="space-y-2 pt-1">
            <p className="text-xs text-muted-foreground">停用箱不参与。前 7 天中用电大于零不足 4 天或日均低于 5 kWh 时，不计算变化率。</p>
            {visibleEnergyRows.map((item) => {
              const { isMissingUpload, invalid, disabled, noReading, comparable, label } = meterReading(item);
              const isDrop = item.flag === "drop";
              const isSpike = item.flag === "spike";
              const prevWidth = Math.min(100, (item.prev_avg_kwh / maxKwh) * 100);
              const currWidth = noReading ? 0 : Math.min(100, (item.latest_kwh / maxKwh) * 100);
              const prior = item.prior_days === 0 ? "没有历史用电记录" : `前 7 日均值 ${item.prev_avg_kwh} kWh`;
              const evidence = [
                item.target_date || "最新日用电", prior,
                isMissingUpload ? "抄表缺失，需补抄并检查采集链路" : !noReading && `当日 ${item.latest_kwh} kWh`,
                invalid ? "电表读数异常，需现场核实" : comparable ? `变化 ${item.delta_pct}%` : !isMissingUpload && item.status_label,
              ].filter(Boolean).join("，");

              const leftAccent = disabled
                ? "border-l-border"
                : invalid || isSpike
                  ? "border-l-orange-500"
                  : isDrop
                    ? "border-l-destructive"
                    : isMissingUpload || !comparable
                      ? "border-l-sky-500"
                      : "border-l-emerald-500";

              return (
                <div
                  key={item.rtu_code}
                  data-testid={`energy-row-${item.rtu_code}`}
                  className={cn(
                    "relative rounded-xl border border-border/70 border-l-4 bg-card/85 p-2.5 transition-all hover:border-primary/50 hover:shadow-sm",
                    leftAccent,
                  )}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <button
                      type="button"
                      onClick={() =>
                        onNavigateTab("topology", {
                          road: item.road || undefined,
                          cabinet_code: item.rtu_code,
                          scope_mode: "cabinet",
                        })
                      }
                      className="relative z-10 rounded-md border border-border/80 bg-background px-2 py-0.5 text-[11px] font-medium text-foreground transition-colors hover:border-primary/40 hover:text-primary"
                    >
                      定位地图
                    </button>
                    <button type="button" className="mr-auto text-left font-semibold text-primary after:absolute after:inset-0 after:rounded-xl" onClick={() => onHistory?.(item.rtu_code)}>
                      {item.rtu_code} {item.name} / 历史曲线
                    </button>
                    <div className="flex flex-wrap items-center gap-2 font-mono tabular-nums">
                      <span className="text-muted-foreground">
                        {prior}
                        {!noReading && <strong className="text-foreground"> / 当日 {item.latest_kwh} kWh</strong>}
                      </span>
                      <span
                        data-testid={`energy-badge-${item.rtu_code}`}
                        className={cn(
                          "rounded-md px-2 py-0.5 text-[11px] font-semibold",
                          invalid ? "bg-orange-500/20 font-sans text-orange-800 dark:text-orange-200" : !comparable
                            ? "bg-sky-500/15 font-sans text-sky-700 dark:text-sky-300"
                            : isDrop
                              ? "bg-destructive/15 text-destructive"
                              : isSpike
                                ? "bg-orange-500/20 text-orange-800 dark:text-orange-200"
                                : "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
                        )}
                      >
                        {!comparable ? label
                          : item.delta_pct > 0
                            ? `+${item.delta_pct.toFixed(1)}%`
                            : `${item.delta_pct.toFixed(1)}%`}
                      </span>

                      {(item.status_code === "INSUFFICIENT_HISTORY"
                        || (item.status_code === "LOW_BASELINE" && item.nonzero_prior_days !== undefined && item.nonzero_prior_days < 4))
                        && item.nonzero_prior_days !== undefined && (
                          <span className="font-sans text-[11px] text-muted-foreground">
                            前 7 天有 {item.nonzero_prior_days} 天用电大于零
                          </span>
                        )}
                      {item.status_code === "LOW_BASELINE" && (item.nonzero_prior_days === undefined || item.nonzero_prior_days >= 4) && (
                        <span className="font-sans text-[11px] text-muted-foreground">日均低于 5 kWh，不计波动率</span>
                      )}
                      {!disabled && repairButton({
                        source_kind: "subhealth",
                        source_ref: (isMissingUpload ? "missing_upload/" : item.flag === "normal" ? "meter_check/" : "rtu_energy/") + item.rtu_code,
                        title: (item.name + " / " + (isMissingUpload ? "未抄表，需补抄" : isDrop ? "电量骤降核查" : isSpike ? "电量激增核查" : "表计核查")).slice(0, 240),
                        cabinet_code: item.rtu_code, road: item.road, suggested_parts: meterParts,
                        severity: item.flag === "drop" || item.flag === "spike" ? "high" : "medium",
                        diagnosis: evidence,
                      }, "建表计核查单")}
                      <button
                        type="button"
                        onClick={() => onSendPrompt(`请核查配电箱 ${item.name}（${item.rtu_code}）的每日用电记录。${evidence}`)}
                        className="relative z-10 rounded-md border border-border/80 bg-background px-2 py-0.5 font-sans text-[11px] font-medium text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary"
                      >
                        问小羲
                      </button>
                    </div>
                  </div>
                  <div className="mt-1.5 space-y-1">
                    <div className="flex items-center gap-2 text-[10px] text-muted-foreground">
                      <span className="w-8 shrink-0">日均</span>
                      <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted">
                        <div
                          className="h-full rounded-full bg-muted-foreground/55"
                          style={{ width: `${prevWidth}%` }}
                        />
                      </div>
                    </div>
                    <div className="flex items-center gap-2 text-[10px] text-muted-foreground">
                      <span className="w-8 shrink-0">{item.target_date?.slice(5) || "最新"}</span>
                      {noReading ? (
                        <div className="h-2 flex-1 rounded-full border border-dashed border-sky-500/50 bg-sky-500/10" />
                      ) : (
                        <div className="h-2 flex-1 overflow-hidden rounded-full bg-muted">
                          <div
                            className={cn(
                              "h-full rounded-full",
                              isDrop ? "bg-destructive" : isSpike ? "bg-orange-500" : !comparable ? "bg-sky-500" : "bg-emerald-500",
                            )}
                            style={{ width: `${currWidth}%` }}
                          />
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}

            {filteredEnergyRows.length > 10 ? (
              <button
                type="button"
                data-testid="audit-expand-toggle"
                onClick={() => setShowAllRows((v) => !v)}
                className="w-full rounded-lg border border-border/70 bg-background py-1.5 text-center text-xs font-medium text-primary hover:bg-accent"
              >
                {showAllRows ? "收起前 10 条" : `展开全部 ${filteredEnergyRows.length} 条`}
              </button>
            ) : null}
          </div>
        )}
      </div>

      {/* Sub-health cards */}
      <div ref={healthRef} className="space-y-3">
        <div className="sl-card flex flex-wrap items-center justify-between gap-2 rounded-xl p-3 text-xs">
          <div className="flex items-center gap-2">
            <span className="text-sm font-bold text-foreground">设备隐患巡检</span>
            <span className="rounded-full bg-muted px-2 py-0.5 font-mono text-[11px] text-muted-foreground">
              {issueCards.length} 项检出异常 / 共 {categoryCards.length} 项
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <FilterPills label="检查项显示范围" value={showAllChecks ? "all" : "issues"}
              options={[["issues", "仅看有异常项", issueCards.length], ["all", "全部检查项", categoryCards.length]]}
              onChange={key => {
                setAllChecks(key === "all");
                if (key === "issues" && activeCard?.count === 0) onSelectHealthNode(null);
              }} />
            <Button type="button" size="sm" variant="outline" className="h-8 gap-1 px-2.5 text-xs"
              data-testid="audit-health-export-csv" disabled={!cards.length} onClick={exportHealth}>
              <Download className="size-3.5" aria-hidden />导出巡检 CSV
            </Button>
          </div>
        </div>

        {data?.health_summary && (
          <HealthScoreBanner report={data.health_summary} filter={filter} onFilter={(next) => {
            setFilter(next);
            if (selectedHealthNode && next !== "all" && next !== activeCard?.category) onSelectHealthNode(null);
          }} />
        )}

        {data?.plan_checks ? <section className="grid gap-2.5 text-xs sm:grid-cols-2" aria-label="节能方案检查">
          <div className="sl-card flex flex-col justify-between gap-1.5 rounded-xl border-l-4 border-l-orange-500 p-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span>即将到期方案 <strong className="font-mono text-sm text-foreground">{data.plan_checks.expiring} 套</strong></span>
              {data.plan_checks.expired > 0 && <button type="button"
                className="inline-flex items-center gap-1.5 rounded-md border border-destructive/25 bg-destructive/10 px-2.5 py-1 font-semibold text-destructive transition-colors hover:bg-destructive/15"
                onClick={() => onNavigateTab("control", { category: "expired_plans" })}>
                <span>已过期 {data.plan_checks.expired} 套</span>
                <span className="opacity-85">/ 查看续期</span>
              </button>}
            </div>
            <span className="text-muted-foreground">
              {data.plan_checks.native_expiring === 0 && (data.plan_checks.expired > 0 || data.plan_checks.renewed > 0)
                ? `原台账已到期 ${data.plan_checks.expired + data.plan_checks.renewed} 套，工作台已续期 ${data.plan_checks.renewed} 套`
                : `原台账 ${data.plan_checks.native_expiring} 套，工作台已续期 ${data.plan_checks.renewed} 套`}
            </span>
          </div>
          <div className="sl-card flex flex-col justify-between gap-1.5 rounded-xl border-l-4 border-l-primary p-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span>未配方案道路 <strong className="font-mono text-sm text-foreground">{data.plan_checks.gaps} 条</strong></span>
              <button type="button"
                className="inline-flex items-center gap-1 rounded-md border border-primary/25 bg-primary/10 px-2.5 py-1 font-semibold text-primary transition-colors hover:bg-primary/15"
                onClick={() => onNavigateTab("control", { category: "plan_gaps" })}>
                查看覆盖盲区
              </button>
            </div>
            <span className="text-muted-foreground">原台账 {data.plan_checks.native_gaps} 条，工作台已配置 {data.plan_checks.configured} 条</span>
          </div>
        </section> : <p className="text-xs text-muted-foreground">暂未取得节能方案检查结果</p>}

        {governance && <section aria-label="台账配置进度" className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2 px-0.5 text-xs">
            <span className="flex items-center gap-1.5 font-semibold text-foreground">
              <Settings2 className="size-3.5 text-primary" aria-hidden />
              <span>台账与规则配置治理进度</span>
            </span>
            <span className="text-muted-foreground">以下是配置进度。复查确认异常减少后，评分才会提高。</span>
          </div>
          <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
            {governance.domains.map(d => {
              const pct = d.original > 0 ? Math.min(100, Math.round((d.applied / d.original) * 100)) : 0;
              return (
                <button key={d.domain} type="button" onClick={() => onGovernance?.(d.domain)}
                  data-testid={"audit-governance-" + d.domain}
                  className="sl-card group flex flex-col justify-between space-y-2 rounded-xl p-3.5 text-left text-xs transition-all hover:border-primary/60 hover:shadow-sm">
                  <div className="space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-bold text-foreground">{d.title}</span>
                      <span className="rounded-full bg-primary/10 px-2 py-0.5 font-mono text-[10.5px] font-semibold text-primary">
                        {pct}%
                      </span>
                    </div>
                    {d.note && <span className="block leading-relaxed text-muted-foreground">{d.note}</span>}
                  </div>
                  <div className="space-y-1.5 pt-1">
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
                      <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${pct}%` }} />
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-muted-foreground">{d.domain === "alarms"
                        ? `原系统已有 ${d.original} 类规则，本地新增启用 ${d.applied} 类`
                        : `原系统有 ${d.original} 项，工作台已配置 ${d.applied} 项`}</span>
                      <span className="shrink-0 font-semibold text-primary group-hover:underline">去批量处理 →</span>
                    </div>
                  </div>
                </button>
              );
            })}
          </div>
        </section>}

        <div className="sl-health-grid">
          {cards.map((card) => {
            const selected = activeHealthNode === card.node;
            const leftBar = card.severity === "critical" || card.severity === "high"
              ? "border-l-4 border-l-destructive"
              : card.severity === "medium"
                ? "border-l-4 border-l-orange-500"
                : "border-l-4 border-l-primary";
            return (
              <article
                key={card.node}
                className={cn(
                  "sl-card flex min-w-0 flex-col overflow-hidden rounded-xl transition-all hover:border-primary/60 hover:shadow-sm",
                  leftBar,
                  selected && "border-primary bg-primary/[0.05] ring-1 ring-primary/30",
                )}
              >
                <button
                  type="button"
                  data-testid={`health-card-${card.node}`}
                  aria-pressed={selected}
                  onClick={() => handleHealthCardClick(card)}
                  className="flex flex-1 items-start justify-between gap-2.5 p-3 text-left text-xs"
                >
                  <div className="min-w-0 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-bold text-foreground">{card.title}</span>
                      {card.category && healthCategories[card.category] && (
                        <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground">
                          {healthCategories[card.category]}
                        </span>
                      )}
                    </div>
                    {card.summary && card.summary !== card.advice && <p className="leading-relaxed text-muted-foreground">{card.summary}</p>}
                    {card.advice && <p className="leading-relaxed text-muted-foreground">{card.advice}</p>}
                    {!!card.deduction && (
                      <span className="inline-block rounded-md bg-destructive/10 px-2 py-0.5 text-[11px] font-semibold text-destructive">
                        此项扣 {card.deduction} 分
                      </span>
                    )}
                  </div>
                  <span
                    className={cn(
                      "shrink-0 rounded-md px-2 py-0.5 font-mono font-semibold shadow-sm",
                      severityBadgeClass(card.severity),
                    )}
                  >
                    {card.available === false ? "获取失败" : card.count.toLocaleString() + " 条"}
                  </span>
                </button>
                {card.governance_domain && onGovernance && (
                  <div className="flex items-center justify-end border-t border-border/60 bg-muted/25 px-3 py-1.5">
                    <Button
                      size="sm"
                      variant="outline"
                      className="h-7 border-primary/30 bg-card px-2.5 text-xs font-semibold text-primary hover:bg-primary/10"
                      onClick={() => { if (card.governance_domain) onGovernance(card.governance_domain); }}
                    >
                      去批量处理
                    </Button>
                  </div>
                )}
              </article>
            );
          })}
        </div>

        {/* Inline Health Detail Table with Loading Guard (E-02) & 1-Click [定位地图] (E-03) */}
        {isFetchingNewDetail ? (
          <div
            ref={detailPanelRef}
            data-testid="health-detail-panel"
            className="flex items-center gap-2 rounded-xl border border-primary/40 bg-card p-4 text-xs text-muted-foreground"
          >
            <RefreshCw className="h-3.5 w-3.5 animate-spin text-primary" aria-hidden />
            <span data-testid="health-detail-loading">正在读取排查明细...</span>
          </div>
        ) : currentDetail ? (
          <div
            ref={detailPanelRef}
            data-testid="health-detail-panel"
            className="space-y-2.5 rounded-xl border border-primary/40 bg-card p-3 text-xs"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <span className="font-semibold text-foreground">{currentDetail.title}</span>
                <span className="ml-2 text-muted-foreground">
                  {activeCard?.available === false ? "检查暂不可用" :
                    "共检出 " + currentDetail.total_count.toLocaleString() + " 条，当前预览前 " + detailPreviewRows.length + " 条"}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <Button
                  type="button"
                  size="sm"
                  disabled={exportingKey !== null || activeCard?.available === false}
                  onClick={() => { void handleExport("subhealth_sheet", currentDetail.node); }}
                  className="h-7 gap-1 px-2.5 text-xs"
                >
                  <Download className="h-3 w-3" aria-hidden />
                  <span>
                    {exportingKey === `subhealth_sheet:${currentDetail.node}`
                      ? "导出中..."
                      : "导出整改清单 Excel"}
                  </span>
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() =>
                    onSendPrompt(`检查项“${currentDetail.title}”本次检出 ${currentDetail.total_count} 条。`
                      + (detailPreviewRows[0] ? "首条样例：" + currentDetail.columns
                        .filter((key) => detailPreviewRows[0][key] != null && !/生产编号|识别码/.test(key))
                        .map((key) => detailHeader(key) + " " + formatCellValue(detailPreviewRows[0][key], key)).join("，") + "。" : "")
                      + "请核实风险，按优先级给出现场整改步骤，不自动建单。")
                  }
                  className="h-7 gap-1 px-2 text-xs"
                >
                  <MessageSquare className="h-3 w-3" aria-hidden />
                  <span>让小羲生成整改建议</span>
                </Button>
              </div>
            </div>

            {detailPreviewRows.length > 0 && <div className="flex flex-wrap items-center gap-2">
              <div className="relative min-w-0 flex-1 basis-52">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
                <input type="search" data-testid="health-detail-search" aria-label="搜索排查明细"
                  className="h-8 w-full rounded-lg border border-border/80 bg-background pl-8 pr-2.5 text-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                  placeholder="搜本表杆号、箱号、道路或关键字..." value={detailSearch}
                  onChange={e => setDetailSearch(e.target.value)} />
              </div>
              <span className="rounded-md bg-muted px-2 py-1 font-mono tabular-nums text-muted-foreground">匹配 {detailRows.length} 条</span>
              {detailSearch && <button type="button" onClick={() => setDetailSearch("")}
                className="rounded-md border border-border/80 px-2 py-1 text-primary hover:bg-accent">清空</button>}
            </div>}
            {detailPreviewRows.length === 0 ? (
              <div className="py-3 text-muted-foreground">{activeCard?.available === false ? "检查结果获取失败，请刷新重试。" : "当前检查项暂无异常明细。"}</div>
            ) : !detailRows.length ? (
              <p className="py-3 text-muted-foreground">前 50 条预览中未找到匹配记录，可导出完整清单核对。</p>
            ) : (
              <div className="max-h-[min(26rem,60vh)] overflow-auto rounded-lg border border-border/70">
                <table className="sl-health-details w-full border-collapse text-left text-xs">
                  <thead className="sticky top-0 z-20 bg-muted text-muted-foreground">
                    <tr>
                      {currentDetail.columns.map((col) => (
                        <th
                          key={col}
                          className="whitespace-nowrap border-b border-border/70 px-2.5 py-1.5 font-medium"
                        >
                          {detailHeader(col)}
                        </th>
                      ))}
                      {anyLocatableDetailRow || onRepair ? (
                        <th className="sticky right-0 whitespace-nowrap border-b border-border/70 bg-muted px-2.5 py-1.5 text-center font-medium">
                          操作
                        </th>
                      ) : null}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/50">
                    {detailRows.map((row, rIdx) => {
                      const rowFocus = anyLocatableDetailRow ? resolveHealthRowFocus(row) : null;
                      const targetId =
                        rowFocus?.pole_code || rowFocus?.cabinet_code || rowFocus?.road || String(rIdx);
                      const columns = currentDetail.columns.filter(col => row[col] != null && row[col] !== "");
                      const evidence = columns.map(col => detailHeader(col) + " " + formatCellValue(row[col], col)).join("，");
                      // Preserve existing order references for rows without a device or road.
                      const device = rowFocus ? targetId : columns.map(col => col + " " + formatCellValue(row[col])).join("，");
                      const pole = rowFocus?.pole_code;
                      const cabinet = rowFocus?.cabinet_code;
                      const subDevice = ["灯源用途", "支路号", "支路序号", "相别", "回路号"].filter((k) => row[k] != null)
                        .map((k) => k + row[k]).join("/");
                      const ref = [currentDetail.node, device, subDevice].filter(Boolean).join("/").slice(0, 400);
                      return (
                        <tr key={rIdx} className="hover:bg-muted/40">
                          {currentDetail.columns.map((col) => (
                            <td
                              key={col}
                              data-column={detailHeader(col)}
                              className="whitespace-nowrap px-2.5 py-1.5 font-mono text-foreground"
                            >
                              {formatCellValue(row[col], col)}
                            </td>
                          ))}
                          {anyLocatableDetailRow || onRepair ? (
                            <td className="sl-health-actions sticky right-0 w-36 min-w-36 bg-card px-1.5 py-1.5 text-center shadow-[-2px_0_4px_#0001] [&_button]:my-0.5">
                              {repairButton({
                                source_kind: "subhealth", source_ref: ref,
                                title: (currentDetail.title + " / " + (rowFocus ? targetId : "隐患复核")).slice(0, 240),
                                road: rowFocus?.road, cabinet_code: findRowField(row, CAB_COL_KEYS),
                                pole_code: rowFocus?.pole_code, severity: activeCard?.severity ?? "medium",
                                diagnosis: [evidence, activeCard?.advice].filter(Boolean).join("。").slice(0, 2000),
                                suggested_parts: parts[activeCard?.category ?? ""],
                              })}
                              {rowFocus && <div className="flex items-center justify-center gap-1">
                                <button
                                  type="button"
                                  data-testid={`health-locate-${targetId}`}
                                  onClick={() => onNavigateTab("topology", rowFocus)}
                                  className={detailAction}
                                >
                                  定位地图
                                </button>
                                {pole && onPatrol && <button type="button" className={detailAction}
                                  onClick={() => onPatrol({ pole_code: pole })}>查监测</button>}
                                {!pole && cabinet && onHistory && <button type="button" className={detailAction}
                                  onClick={() => onHistory(cabinet)}>查用电</button>}
                              </div>}
                            </td>
                          ) : null}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        ) : null}
      </div>
    </div>
  );
}

const detailAction = "whitespace-nowrap rounded border border-primary/40 bg-primary/10 px-1.5 py-1 text-[11px] font-medium text-primary hover:bg-primary/20";

const DETAIL_HEADER_EXACT: Record<string, string> = {
  名称: "道路名称",
  控制箱编码: "配电箱编号",
  控制箱名称: "配电箱名称",
  末次巡测: "末次监测时间",
  今日亮灯率: "报表日亮灯率",
  昨日亮灯率: "前一日亮灯率",
  今日在线率: "报表日在线率",
  昨日在线率: "前一日在线率",
  故障率: "故障率(%)",
  回路额定电流: "回路额定电流(A)",
  当前电流: "当前电流(A)",
  前一天电流: "前一天电流(A)",
  前两天电流: "前两天电流(A)",
  灯源1额定功率: "灯源1额定功率(W)",
  灯源1实际功率: "灯源1实际功率(W)",
  灯源2额定功率: "灯源2额定功率(W)",
  灯源2实际功率: "灯源2实际功率(W)",
};

function detailHeader(column: string): string {
  if (Object.hasOwn(DETAIL_HEADER_EXACT, column)) {
    return DETAIL_HEADER_EXACT[column]!;
  }
  return column.replace("RTU编号", "终端编号").replace("RTU名称", "配电箱名称")
    .replace("巡测时间", "监测时间").replace("巡测日期", "监测日期");
}

function formatCellValue(val: unknown, column = ""): string {
  if (val === null || val === undefined || val === "") return "-";
  if (/比例|占比|变化率|突变率|波动率|偏差率|在线率|亮灯率|故障率|[%％]/.test(column)) {
    const text = String(val).trim().replace(/[%％]$/, "").trim();
    if (text && Number.isFinite(Number(text))) return Number(text).toFixed(1) + "%";
  }
  if (typeof val === "number") {
    return Number.isInteger(val) ? String(val) : val.toFixed(2);
  }
  if (typeof val === "boolean") return val ? "是" : "否";
  if (typeof val === "string") {
    if (/^\d{4}-\d{2}-\d{2}T.*(?:Z|[+-]\d{2}:?\d{2})$/.test(val) && Number.isFinite(Date.parse(val))) {
      return new Date(val).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
    }
    return val;
  }
  return JSON.stringify(val);
}
