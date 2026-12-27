import type { NanobotClient } from "@/lib/nanobot-client";
import { CityCabinetMap } from "./CityCabinetMap";
import type { CreateRepair } from "./types";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { RefreshCw, Search, Zap } from "@/icons";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { CabinetWiringDiagram, type WiringSelection } from "./CabinetWiringDiagram";
import { LeafletMapCanvas, type MapFlyTarget } from "./LeafletMapCanvas";
import { SpatialAssetDrawer, type SelectedSpatialEntity } from "./SpatialAssetDrawer";
import {
  hasValidCoord,
  isPoleFaultStatus,
  poleBelongsToCabinet,
  type GisBasemapLayer,
} from "./map-geometry";
import type {
  CanvasCabinetNode,
  CanvasPoleNode,
  CanvasStreetOption,
  CanvasTopologyResponse,
  CanvasTopologyScopeMode,
  SmartLightCanvasFocusTarget,
  SmartLightCanvasTab,
} from "./types";

function verdictBadgeClass(level: string): string {
  if (level === "cabinet_root_cause") return "bg-destructive text-destructive-foreground";
  if (level === "isolated_lamp") return "bg-orange-500/20 text-orange-800 dark:text-orange-200";
  if (level === "daytime_cut") return "bg-sky-500/15 text-sky-700 dark:text-sky-300";
  return "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300";
}

function formatRoadDropdownOption(st: CanvasStreetOption): string {
  const reportRate = (st.report_open_rate_pct ?? st.open_rate_pct).toFixed(1);
  if (typeof st.live_fault_poles === "number") {
    if (st.live_fault_poles > 0) {
      return `${st.street_name} (${st.pole_count}杆 / 实时异常${st.live_fault_poles}杆 / 最新日报${reportRate}%)`;
    }
    if (st.open_rate_pct < 50 && (st.live_lit_poles ?? 0) > st.pole_count * 0.8) {
      return `${st.street_name} (${st.pole_count}杆 / 今晚已亮${st.live_lit_poles}杆 / 最新日报${reportRate}%)`;
    }
    return `${st.street_name} (${st.pole_count}杆 / 实时异常0杆 / 最新日报${reportRate}%)`;
  }
  return `${st.street_name} (${st.pole_count}杆 / 最新日报${reportRate}%)`;
}

export function TopologySpatialView({
  data,
  loading,
  isActive = true,
  focus,
  focusSeq,
  onQuery,
  onMatrix,
  client,
  matrixRevision = 0,
  cabinetCount,
  onRepair,
  onHistory,
  onNavigateTab,
  onSendPrompt,
}: {
  data: CanvasTopologyResponse | null;
  loading: boolean;
  isActive?: boolean;
  focus: SmartLightCanvasFocusTarget | null;
  focusSeq: number;
  onMatrix?: (missing?: boolean) => void;
  client?: NanobotClient;
  matrixRevision?: number;
  cabinetCount?: number;
  onRepair?: CreateRepair;
  onHistory?: (code: string) => void;
  onQuery: (params: {
    road?: string;
    cabinet_code?: string;
    search?: string;
    scope_mode?: CanvasTopologyScopeMode;
  }) => void;
  onNavigateTab: (tab: SmartLightCanvasTab, focus?: SmartLightCanvasFocusTarget) => void;
  onSendPrompt: (prompt: string) => void;
}) {
  const [city, setCity] = useState(false);
  const [roadInput, setRoadInput] = useState<string>("");
  const [originRoad, setOriginRoad] = useState<string>("");
  const [scopeMode, setScopeMode] = useState<CanvasTopologyScopeMode>("road");
  const [searchInput, setSearchInput] = useState<string>("");
  const [selection, setSelection] = useState<WiringSelection | null>(null);
  const mapPanel = useRef<HTMLDivElement>(null);
  const [drawerFilter, setDrawerFilter] = useState<string>("");
  const [selectedKey, setSelectedKey] = useState<string>("");
  const [mapLayer, setMapLayer] = useState<GisBasemapLayer>("street");
  const [showCables, setShowCables] = useState<boolean>(true);
  const [expanded, setExpanded] = useState<boolean>(false);
  const [flyTarget, setFlyTarget] = useState<MapFlyTarget | null>(null);

  const flySeqRef = useRef<number>(0);
  const consumedLocalFocusSeqRef = useRef<number>(0);
  const preserveFitCounterRef = useRef<number>(0);
  const [fitGeneration, setFitGeneration] = useState<number>(1);
  const prevDatasetSigRef = useRef<string>("");

  const triggerFlyTo = useCallback((lng: number, lat: number, zoom?: number) => {
    if (!hasValidCoord(lng, lat)) return;
    flySeqRef.current += 1;
    setFlyTarget({ lng, lat, zoom, seq: flySeqRef.current });
  }, []);

  // Sync scopeMode & initial road from backend response without clobbering originRoad in cabinet mode
  useEffect(() => {
    if (!data || loading) return;
    const serverScope = data.scope_mode ?? data.selected.scope_mode;
    if (serverScope === "cabinet" || serverScope === "road") {
      setScopeMode(serverScope);
    }
    if (data.selected.origin_road) {
      setOriginRoad(data.selected.origin_road);
    }
    if (data.selected.road && !roadInput && serverScope !== "cabinet") {
      setRoadInput(data.selected.road);
      if (!originRoad) setOriginRoad(data.selected.road);
    } else if (data.selected.road && !roadInput && !originRoad) {
      setRoadInput(data.selected.road);
    }
  }, [data, loading, originRoad, roadInput]);

  // Consume external cross-tab focus exactly once per focusSeq
  useEffect(() => {
    if (!isActive || !focus || focusSeq <= consumedLocalFocusSeqRef.current) return;
    consumedLocalFocusSeqRef.current = focusSeq;
    setCity(focus.category === "city_map");
    setFlyTarget(null);
    if (focus.category === "city_map") return;
    setSelection(null);
    setSelectedKey("");
    setDrawerFilter("");
    prevDatasetSigRef.current = "";
    preserveFitCounterRef.current = 0;
    const nextScope = focus.scope_mode ?? ((focus.cabinet_code || focus.rtu_code) && !focus.road ? "cabinet" : "road");
    setScopeMode(nextScope);
    if (nextScope === "cabinet" && !focus.road) {
      setOriginRoad("");
      setRoadInput("");
    }
    if (focus.road !== undefined) {
      setRoadInput(focus.road);
      if (focus.road) setOriginRoad(focus.road);
    }
    if (focus.pole_code) {
      setSearchInput(focus.pole_code);
    } else if ((focus.cabinet_code || focus.rtu_code) && !focus.road) {
      setSearchInput(focus.cabinet_code ?? focus.rtu_code ?? "");
    } else {
      setSearchInput("");
    }
  }, [focus, focusSeq, isActive]);

  const allCabinets = data?.cabinets ?? [];
  const allPoles = data?.poles ?? [];

  const datasetSignature = useMemo(() => {
    const firstPole = allPoles[0]?.pole_code ?? "";
    const lastPole = allPoles[allPoles.length - 1]?.pole_code ?? "";
    const firstCab = allCabinets[0]?.rtu_code ?? "";
    return `${scopeMode}|${data?.selected.road ?? ""}|${data?.selected.search ?? ""}|${allCabinets.length}:${firstCab}|${allPoles.length}:${firstPole}:${lastPole}`;
  }, [allCabinets, allPoles, data?.selected.road, data?.selected.search, scopeMode]);

  useEffect(() => {
    if (!data) return;
    if (datasetSignature === prevDatasetSigRef.current) return;
    prevDatasetSigRef.current = datasetSignature;
    if (preserveFitCounterRef.current > 0) {
      preserveFitCounterRef.current -= 1;
      return;
    }
    // If specific pole search matched 1 pole, fly directly to it at Z17.5
    const q = (data.selected.search || "").trim().toLowerCase();
    if (q) {
      const matchedPole = allPoles.find(
        (p) => p.pole_code.toLowerCase() === q || (allPoles.length === 1 && p.pole_code.toLowerCase().includes(q)),
      );
      if (matchedPole && hasValidCoord(matchedPole.lng, matchedPole.lat)) {
        triggerFlyTo(matchedPole.lng, matchedPole.lat, 17.5);
        return;
      }
    }
    setFitGeneration((g) => g + 1);
  }, [allPoles, data, datasetSignature, triggerFlyTo]);

  const scopedCabinet = useMemo<CanvasCabinetNode | null>(() => {
    if (!data?.selected.cabinet_code) return null;
    const code = data.selected.cabinet_code.trim().toLowerCase();
    if (!code) return null;
    return (
      allCabinets.find(
        (c) =>
          c.rtu_code.toLowerCase() === code
          || c.cabinet_code.toLowerCase() === code
          || c.cabinet_id.toLowerCase() === code,
      )
      ?? allCabinets.find(
        (c) => c.rtu_code.toLowerCase().includes(code) || c.cabinet_code.toLowerCase().includes(code),
      )
      ?? null
    );
  }, [allCabinets, data?.selected.cabinet_code]);

  const selectedEntity = useMemo<SelectedSpatialEntity | null>(() => {
    if (!data) return null;
    if (selectedKey.startsWith("cab:")) {
      const id = selectedKey.slice(4);
      const found = allCabinets.find(
        (c) => (c.cabinet_id || c.rtu_code) === id || c.rtu_code === id || c.cabinet_code === id,
      );
      if (found) return { kind: "cabinet", item: found };
    }
    if (selectedKey.startsWith("pole:")) {
      const id = selectedKey.slice(5);
      const found = allPoles.find((p) => (p.pole_id || p.pole_code) === id || p.pole_code === id);
      if (found) return { kind: "pole", item: found };
    }
    if (focus?.pole_code) {
      const fp = allPoles.find((p) => p.pole_code === focus.pole_code)
        ?? allPoles.find((p) => p.pole_code.includes(focus.pole_code!));
      if (fp) return { kind: "pole", item: fp };
    }
    if (scopedCabinet) {
      return { kind: "cabinet", item: scopedCabinet };
    }
    if (data.causal_chain.focus_cabinet_code) {
      const primaryCode = data.causal_chain.focus_cabinet_code.toLowerCase();
      const drivingCab = allCabinets.find(
        (c) =>
          c.rtu_code.toLowerCase() === primaryCode
          || c.cabinet_code.toLowerCase() === primaryCode
          || c.cabinet_id.toLowerCase() === primaryCode,
      );
      if (drivingCab) return { kind: "cabinet", item: drivingCab };
    }
    const anomalousCab = allCabinets.find(
      (c) => c.status === "alarm" || c.status === "offline" || c.alarm_count > 0,
    );
    if (anomalousCab) return { kind: "cabinet", item: anomalousCab };
    const downstreamWarnCab = allCabinets.find((c) => c.status === "downstream_warn");
    if (downstreamWarnCab) return { kind: "cabinet", item: downstreamWarnCab };
    if (allCabinets[0]) return { kind: "cabinet", item: allCabinets[0] };
    if (allPoles[0]) return { kind: "pole", item: allPoles[0] };
    return null;
  }, [allCabinets, allPoles, data, focus?.pole_code, scopedCabinet, selectedKey]);

  const activeCabinet = useMemo<CanvasCabinetNode | null>(() => {
    if (selectedEntity?.kind === "cabinet") return selectedEntity.item;
    if (selectedEntity?.kind === "pole") {
      return allCabinets.find((c) => poleBelongsToCabinet(selectedEntity.item, c)) ?? null;
    }
    return scopedCabinet ?? allCabinets[0] ?? null;
  }, [allCabinets, scopedCabinet, selectedEntity]);

  const activeRoadName = roadInput || originRoad || data?.selected.origin_road || data?.selected.road || "";

  // Road vs Full-Cabinet Scope Switcher Metadata
  const scopeBannerMeta = useMemo(() => {
    if (!activeCabinet) return null;
    const localCabPoles = allPoles.filter((p) => poleBelongsToCabinet(p, activeCabinet));
    const localCabFaults = localCabPoles.filter((p) => isPoleFaultStatus(p.status)).length;
    const totalPoles = activeCabinet.total_poles ?? activeCabinet.downstream_poles ?? localCabPoles.length;
    const totalFaults = activeCabinet.total_fault_poles ?? activeCabinet.downstream_faults ?? localCabFaults;
    const breakdown = activeCabinet.street_breakdown ?? [];
    const streetCount = breakdown.length;

    const roadEntry = activeRoadName ? breakdown.find((b) => b.road === activeRoadName) : undefined;
    const roadOption = activeRoadName
      ? (data?.streets ?? []).find((s) => s.street_name === activeRoadName)
      : undefined;

    const roadPoles =
      scopeMode === "road"
        ? allPoles.length
        : (roadOption?.pole_count ?? roadEntry?.poles ?? activeCabinet.road_poles ?? 0);
    const roadFaults =
      scopeMode === "road"
        ? allPoles.filter((p) => isPoleFaultStatus(p.status)).length
        : (roadOption?.live_fault_poles ?? roadEntry?.fault_poles ?? activeCabinet.road_fault_poles ?? 0);

    const isCrossStreet =
      Boolean(activeCabinet.is_cross_street)
      || streetCount > 1
      || totalPoles > localCabPoles.length
      || scopeMode === "cabinet";

    if (!isCrossStreet && !scopedCabinet) return null;

    const shortCode = (activeCabinet.cabinet_code || activeCabinet.rtu_code).slice(-4);
    return {
      cabinet: activeCabinet,
      shortCode,
      totalPoles,
      totalFaults,
      streetCount: Math.max(streetCount, totalPoles > roadPoles && roadPoles > 0 ? 2 : 1),
      breakdown,
      roadName: activeRoadName || activeCabinet.registered_road || activeCabinet.road,
      roadPoles,
      roadFaults,
    };
  }, [activeCabinet, activeRoadName, allPoles, data?.streets, scopeMode, scopedCabinet]);

  const handleSelectPole = useCallback(
    (pole: CanvasPoleNode, opts?: { flyTo?: boolean }) => {
      // 0ms pure local selection — ZERO network reload!
      setSelectedKey(`pole:${pole.pole_id || pole.pole_code}`);
      if (opts?.flyTo && hasValidCoord(pole.lng, pole.lat)) {
        triggerFlyTo(pole.lng, pole.lat, 18);
      }
    },
    [triggerFlyTo],
  );

  const handleSelectCabinet = useCallback(
    (cab: CanvasCabinetNode, opts?: { flyTo?: boolean }) => {
      setSelection(null);
      const key = cab.cabinet_id || cab.rtu_code;
      setSelectedKey(`cab:${key}`);
      if (opts?.flyTo && hasValidCoord(cab.lng, cab.lat)) {
        triggerFlyTo(cab.lng, cab.lat, 17);
      }

      const cabCode = cab.rtu_code || cab.cabinet_code;
      // If already in cabinet scope for this cabinet, or single-cabinet road with all poles already loaded and matching causal chain, skip redundant RPC!
      if (scopeMode === "cabinet" && data?.selected.cabinet_code === cabCode) {
        return;
      }
      const localCabPoles = allPoles.filter((p) => poleBelongsToCabinet(p, cab));
      const totalCabPoles = cab.total_poles ?? cab.downstream_poles ?? localCabPoles.length;
      const singleCabCompleteOnRoad =
        allCabinets.length === 1
        && localCabPoles.length === allPoles.length
        && totalCabPoles === localCabPoles.length
        && (data?.causal_chain.focus_cabinet_code === cab.rtu_code
          || data?.causal_chain.focus_cabinet_code === cab.cabinet_code)
        && data?.selected.cabinet_code === cabCode;
      if (singleCabCompleteOnRoad) {
        return;
      }

      preserveFitCounterRef.current += 1;
      onQuery({
        road: activeRoadName || cab.road || undefined,
        cabinet_code: cabCode,
        ...(scopeMode === "cabinet" ? { scope_mode: "cabinet" } : {}),
      });
    },
    [activeRoadName, allCabinets.length, allPoles, data, onQuery, scopeMode, triggerFlyTo],
  );

  const handleSwitchToCabinetScope = useCallback(
    (cab: CanvasCabinetNode) => {
      const remRoad = activeRoadName || data?.selected.road || "";
      if (remRoad) setOriginRoad(remRoad);
      setScopeMode("cabinet");
      setSelectedKey(`cab:${cab.cabinet_id || cab.rtu_code}`);
      setDrawerFilter("");
      onQuery({
        ...(remRoad ? { road: remRoad } : {}),
        cabinet_code: cab.rtu_code || cab.cabinet_code,
        scope_mode: "cabinet",
      });
    },
    [activeRoadName, data?.selected.road, onQuery],
  );

  const handleSwitchToRoadScope = useCallback(
    (targetRoad?: string) => {
      const nextRoad = targetRoad ?? (originRoad || roadInput || data?.selected.road || "");
      setScopeMode("road");
      setRoadInput(nextRoad);
      setSelection(null);
      setSelectedKey("");
      setDrawerFilter("");
      onQuery({
        road: nextRoad || undefined,
        scope_mode: "road",
      });
    },
    [data?.selected.road, onQuery, originRoad, roadInput],
  );

  function handleRoadChange(nextRoad: string) {
    setRoadInput(nextRoad);
    setOriginRoad(nextRoad);
    setScopeMode("road");
    setSelection(null);
    setSelectedKey("");
    setDrawerFilter("");
    onQuery({
      road: nextRoad || undefined,
      search: searchInput.trim() || undefined,
      scope_mode: "road",
    });
  }

  const executeGlobalSearch = useCallback(
    (rawQuery: string) => {
      const q = rawQuery.trim();
      setSelection(null);
      setSearchInput(q);
      if (q) {
        const localPole = allPoles.find((p) => p.pole_code.toLowerCase() === q.toLowerCase());
        if (localPole) {
          setSelectedKey(`pole:${localPole.pole_id || localPole.pole_code}`);
          if (hasValidCoord(localPole.lng, localPole.lat)) {
            triggerFlyTo(localPole.lng, localPole.lat, 18);
          }
          return;
        }
      }
      onQuery({
        road: q ? undefined : roadInput || undefined,
        search: q || undefined,
      });
    },
    [allPoles, onQuery, roadInput, triggerFlyTo],
  );

  function handleSearchSubmit(ev: FormEvent) {
    ev.preventDefault();
    setSelection(null);
    const q = searchInput.trim();
    if (q) {
      const matchedPole = allPoles.find((p) => p.pole_code.toLowerCase().includes(q.toLowerCase()));
      if (matchedPole) {
        setSelectedKey(`pole:${matchedPole.pole_id || matchedPole.pole_code}`);
        if (hasValidCoord(matchedPole.lng, matchedPole.lat)) {
          triggerFlyTo(matchedPole.lng, matchedPole.lat, 17.5);
        }
      }
    }
    onQuery({
      road: roadInput || undefined,
      search: q || undefined,
    });
  }

  function handleShowFullRoadSummary() {
    preserveFitCounterRef.current += 1;
    setScopeMode("road");
    setSelection(null);
    setSelectedKey("");
    onQuery({
      road: activeRoadName || undefined,
      search: searchInput.trim() || undefined,
      scope_mode: "road",
    });
  }

  const relay = activeCabinet && selection?.cabinet === activeCabinet.rtu_code
    ? activeCabinet.wiring?.relays.find((r) => r.relay_no === selection.relay) : undefined;
  const circuit = relay?.circuits.find((c) => c.circuit_no === selection?.circuit);
  const filtered = !!relay && (!selection?.circuit || !!circuit);
  const wiringKey = filtered ? [selection?.cabinet, selection?.relay, selection?.circuit].join(":") : "";
  const visiblePoles = useMemo(() => {
    if (!filtered || !relay || !activeCabinet) return allPoles;
    const codes = new Set(circuit?.pole_codes ?? relay.circuits.flatMap((c) => c.pole_codes));
    return allPoles.filter((p) => poleBelongsToCabinet(p, activeCabinet) && codes.has(p.pole_code));
  }, [activeCabinet, allPoles, circuit, filtered, relay]);

  function selectWiring(next: WiringSelection | null) {
    setSelection(next);
    setDrawerFilter("");
    if (!next || !activeCabinet) return;
    setSelectedKey(`cab:${activeCabinet.cabinet_id || activeCabinet.rtu_code}`);
    const local = new Set(allPoles.filter((p) => poleBelongsToCabinet(p, activeCabinet)).map((p) => p.pole_code));
    const feeders = activeCabinet.wiring?.relays.find((r) => r.relay_no === next.relay)?.circuits ?? [];
    if (feeders.some((c) => (!next.circuit || next.circuit === c.circuit_no) && c.pole_codes.some((code) => !local.has(code)))) {
      handleSwitchToCabinetScope(activeCabinet);
    }
    mapPanel.current?.scrollIntoView?.({ block: "nearest" });
  }

  const selectedKind = selectedEntity?.kind ?? null;
  const selectedId = selectedEntity
    ? selectedEntity.kind === "cabinet"
      ? selectedEntity.item.cabinet_id || selectedEntity.item.rtu_code
      : selectedEntity.item.pole_id || selectedEntity.item.pole_code
    : "";

  const fitTriggerKey = `${fitGeneration}:${scopeMode}:${data?.selected.road ?? ""}:${allPoles.length}:${allCabinets.length}`;

  const modes = client && (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="inline-flex flex-wrap gap-1 rounded-xl bg-muted p-1 text-xs font-medium">
        {[false, true].map((overview) => (
          <button type="button" key={String(overview)} aria-pressed={city === overview}
            onClick={() => { setFlyTarget(null); setCity(overview); }}
            className={cn("rounded-lg px-3 py-2", city === overview ? "bg-card text-primary shadow-sm" : "text-muted-foreground hover:text-foreground")}>
            {overview ? "全城鸟瞰" + (cabinetCount ? " (" + cabinetCount + "箱)" : "") : "当前道路/单箱"}
          </button>
        ))}
      </div>
      {onMatrix && <Button size="sm" variant="outline" onClick={() => onMatrix()}>配电箱健康矩阵</Button>}
    </div>
  );

  if (city && client) return (
    <div className="space-y-3 p-3.5 sm:p-4" data-testid="smartlight-view-topology">
      {modes}
      <CityCabinetMap client={client} revision={matrixRevision} layer={mapLayer} onLayer={setMapLayer}
        isActive={isActive} onMissing={() => onMatrix?.(true)}
        onDrill={(code) => {
          setCity(false);
          onNavigateTab("topology", { cabinet_code: code, scope_mode: "cabinet" });
        }} />
    </div>
  );

  return (
    <div className="space-y-3.5 p-3.5 sm:p-4" data-testid="smartlight-view-topology">
      {modes}
      {/* Compact Top Control Bar: Title + Road Dropdown (Live Faults + Dated Report Rate) + Global Search */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-foreground">供电拓扑因果图谱 &amp; GIS 空间工作台</h2>
          <p className="text-xs text-muted-foreground">
            选择配电箱查看接线图，点击回路定位灯杆，逐臂核对巡测数据
          </p>
        </div>

        <form onSubmit={handleSearchSubmit} className="flex flex-wrap items-center gap-1.5">
          <select
            aria-label="选择道路"
            value={roadInput}
            onChange={(ev) => handleRoadChange(ev.target.value)}
            className="h-8 max-w-[290px] rounded-lg border border-border/80 bg-background px-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          >
            <option value="">重点路段总览</option>
            {(data?.streets ?? []).map((st) => (
              <option key={st.street_id || st.street_name} value={st.street_name}>
                {formatRoadDropdownOption(st)}
              </option>
            ))}
          </select>

          <div className="flex items-center gap-1">
            <input
              type="text"
              aria-label="搜索道路或设备编码"
              value={searchInput}
              onChange={(ev) => {
                setSearchInput(ev.target.value);
                setDrawerFilter(ev.target.value);
              }}
              placeholder="搜全城道路/RTU/灯杆号..."
              className="h-8 w-36 rounded-lg border border-border/80 bg-background px-2.5 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring sm:w-44"
            />
            <Button type="submit" size="sm" variant="outline" disabled={loading} className="h-8 px-2.5 text-xs">
              <Search className="h-3.5 w-3.5" aria-hidden />
              <span className="ml-1">查询</span>
            </Button>
          </div>
        </form>
      </div>

      {/* Prominent Dual-Scope Switcher Bar (Road View <-> Full Cross-Street Cabinet Jurisdiction View) */}
      {scopeBannerMeta ? (
        <div
          data-testid="topology-scope-switcher"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-primary/35 bg-primary/5 px-3 py-2 text-xs"
        >
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-semibold text-foreground">空间视野范围:</span>
            {scopeBannerMeta.roadName ? (
              <button
                type="button"
                data-testid="scope-btn-road"
                aria-pressed={scopeMode === "road"}
                onClick={() => handleSwitchToRoadScope(scopeBannerMeta.roadName)}
                className={cn(
                  "rounded-lg px-2.5 py-1 font-medium transition-colors",
                  scopeMode === "road"
                    ? "bg-primary text-primary-foreground"
                    : "border border-border/80 bg-background text-foreground hover:bg-accent",
                )}
              >
                按道路查看: {scopeBannerMeta.roadName} ({scopeBannerMeta.roadPoles}杆 | 异常{scopeBannerMeta.roadFaults})
              </button>
            ) : null}

            <button
              type="button"
              data-testid="scope-btn-cabinet"
              aria-pressed={scopeMode === "cabinet"}
              onClick={() => handleSwitchToCabinetScope(scopeBannerMeta.cabinet)}
              className={cn(
                "rounded-lg px-2.5 py-1 font-medium transition-colors",
                scopeMode === "cabinet"
                  ? "bg-primary text-primary-foreground"
                  : "border border-border/80 bg-background text-foreground hover:bg-accent",
              )}
            >
              按配电箱全辖查看: {scopeBannerMeta.shortCode} {scopeBannerMeta.cabinet.name} ({scopeBannerMeta.totalPoles}杆
              {scopeBannerMeta.streetCount > 1 ? ` | 跨${scopeBannerMeta.streetCount}条路` : ""} | 异常
              {scopeBannerMeta.totalFaults}杆)
            </button>
          </div>

          {scopeBannerMeta.breakdown.length > 1 ? (
            <div className="text-[11px] text-muted-foreground">
              跨街明细:{" "}
              {scopeBannerMeta.breakdown
                .map((b) => `${b.road} ${b.poles}杆${b.fault_poles > 0 ? `(异常${b.fault_poles})` : ""}`)
                .join(" / ")}
            </div>
          ) : null}
        </div>
      ) : null}

      {filtered && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-primary/10 px-3 py-2 text-xs">
          <span role="status">
            支路 {relay?.relay_no}{circuit ? " / 回路 " + circuit.circuit_no : ""}，当前范围 {visiblePoles.length} 杆
          </span>
          <Button size="sm" variant="outline" onClick={() => selectWiring(null)}>显示全部灯杆</Button>
        </div>
      )}

      {/* Container-Responsive 8:4 GIS Workbench (Leaflet Map + Docked SpatialAssetDrawer) */}
      <div className="sl-workbench-grid">
        <div
          ref={mapPanel}
          data-testid="topology-map-card"
          className={cn(expanded ? "sl-workbench-full-col" : "sl-workbench-map-col")}
        >
          <LeafletMapCanvas
            layer={mapLayer}
            expanded={expanded}
            loading={loading}
            isActive={isActive}
            showCables={showCables}
            includeAllCabinetsInFit={!activeRoadName && scopeMode !== "cabinet"}
            fitTriggerKey={fitTriggerKey + ":" + wiringKey + ":" + visiblePoles.length}
            wiringFocused={filtered}
            flyTarget={flyTarget}
            cabinets={filtered && activeCabinet ? [activeCabinet] : allCabinets}
            poles={visiblePoles}
            selectedKind={selectedKind}
            selectedId={selectedId}
            onSelectLayer={setMapLayer}
            onToggleCables={() => setShowCables((v) => !v)}
            onToggleExpand={() => setExpanded((v) => !v)}
            onSelectPole={(pole) => handleSelectPole(pole)}
            onSelectCabinet={(cab) => handleSelectCabinet(cab)}
            onPatrolCabinet={(cab) => setSelectedKey("cab:" + (cab.cabinet_id || cab.rtu_code))}
          />
        </div>

        <div className={cn(expanded ? "sl-workbench-full-col" : "sl-workbench-drawer-col")}>
          <SpatialAssetDrawer
            key={wiringKey}
            cabinets={allCabinets}
            poles={visiblePoles}
            coveragePoles={allPoles}
            activeRoadName={activeRoadName}
            scopeMode={scopeMode}
            filterQuery={drawerFilter}
            onFilterQueryChange={setDrawerFilter}
            onExecuteGlobalSearch={executeGlobalSearch}
            selectedEntity={selectedEntity}
            onSelectCabinet={handleSelectCabinet}
            onSelectPole={handleSelectPole}
            onSwitchToCabinetScope={handleSwitchToCabinetScope}
            onSendCabinetToControl={(cab) =>
              onNavigateTab("control", {
                target_type: "cabinet",
                target: cab.rtu_code || cab.cabinet_code,
                cabinet_code: cab.rtu_code || cab.cabinet_code,
                road: activeRoadName || cab.road || undefined,
              })
            }
            onSendPoleToControl={(pole) =>
              onNavigateTab("control", {
                target_type: "pole",
                target: pole.pole_code,
                road: pole.road || activeRoadName || undefined,
                pole_code: pole.pole_code,
              })
            }
            onRepair={onRepair}
            onHistory={onHistory}
            onAskAi={onSendPrompt}
          />
        </div>
      </div>

      {activeCabinet?.wiring && (
        <CabinetWiringDiagram
          cabinet={activeCabinet}
          selection={filtered ? selection : null}
          selectedPole={selectedEntity?.kind === "pole" ? selectedEntity.item.pole_code : undefined}
          onSelect={selectWiring}
          loading={loading}
        />
      )}

      {/* 9-Layer Supply Causal Topology Chain with Loading Shimmer Guard */}
      <div
        className={cn(
          "relative space-y-2.5 rounded-xl border border-border/70 bg-muted/30 p-3 transition-opacity",
          loading && "opacity-75",
        )}
        data-testid="topology-causal-chain"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5 text-xs font-semibold text-foreground">
            <Zap className="h-3.5 w-3.5 text-primary" aria-hidden />
            <span>AI 9层供电拓扑根因推理链（道路 -&gt; 箱变 -&gt; RTU -&gt; 继电器 -&gt; 支路 -&gt; 回路 -&gt; 灯杆 -&gt; 控制器 -&gt; 灯头）</span>
            {data ? (
              <span
                data-testid="topology-causal-scope-pill"
                className="rounded-md border border-border/70 bg-background px-2 py-0.5 text-[11px] font-medium text-foreground"
              >
                {scopeMode === "cabinet" && activeCabinet
                  ? `当前诊断范围：${activeCabinet.cabinet_code || activeCabinet.rtu_code} ${activeCabinet.name}（配电箱全辖 ${allPoles.length}杆）`
                  : scopedCabinet
                    ? `当前诊断范围：${
                        scopedCabinet.name.startsWith(scopedCabinet.cabinet_code || scopedCabinet.rtu_code)
                          ? scopedCabinet.name
                          : `${scopedCabinet.cabinet_code || scopedCabinet.rtu_code} ${scopedCabinet.name}`
                      }（单箱）`
                    : `当前诊断范围：${activeRoadName || "当前路段"}（全段汇总 ${allCabinets.length}箱）`}
              </span>
            ) : null}
            {(scopedCabinet || scopeMode === "cabinet") && activeRoadName ? (
              <button
                type="button"
                data-testid="topology-scope-reset-road"
                onClick={handleShowFullRoadSummary}
                className="rounded-md border border-primary/40 bg-primary/10 px-2 py-0.5 text-[11px] font-medium text-primary transition-colors hover:bg-primary/20 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              >
                查看{activeRoadName}全段汇总
              </button>
            ) : null}
          </div>

          {loading ? (
            <span
              data-testid="topology-causal-loading"
              className="inline-flex items-center gap-1 rounded bg-secondary px-2 py-0.5 text-xs font-medium text-muted-foreground"
            >
              <RefreshCw className="h-3 w-3 animate-spin" aria-hidden />
              <span>正在同步9层拓扑诊断...</span>
            </span>
          ) : data?.causal_chain.verdict_title ? (
            <span className={cn("rounded px-2 py-0.5 text-xs font-semibold", verdictBadgeClass(data.causal_chain.verdict_level))}>
              {data.causal_chain.verdict_title}
            </span>
          ) : null}
        </div>

        {loading ? (
          <div className="h-4 w-2/3 animate-pulse rounded bg-muted" />
        ) : (
          <>
            {data?.causal_chain.verdict_detail ? (
              <p className="text-xs text-muted-foreground">{data.causal_chain.verdict_detail}</p>
            ) : null}
            {data?.causal_chain.cross_street_note ? (
              <p className="rounded border border-orange-500/40 bg-orange-500/10 px-2.5 py-1 text-xs text-foreground">
                {data.causal_chain.cross_street_note}
              </p>
            ) : null}
          </>
        )}

        <div className="sl-causal-grid text-xs">
          {(data?.causal_chain.nodes ?? []).map((node, index) => {
            const isFault = !loading && node.status === "fault";
            const isWarn = !loading && node.status === "warn";
            return (
              <div
                key={`${node.layer}-${index}`}
                className={cn(
                  "rounded-lg bg-card p-2.5",
                  loading
                    ? "animate-pulse border border-border/50"
                    : isFault
                      ? "border-2 border-destructive"
                      : isWarn
                        ? "border border-orange-500/60"
                        : "border border-border/70",
                )}
              >
                <div className={cn("text-[11px] font-medium", isFault ? "font-semibold text-destructive" : "text-muted-foreground")}>
                  {/^\d+\./.test(node.layer) ? node.layer : `${index + 1}. ${node.layer}`}
                </div>
                <div className="mt-0.5 truncate font-semibold text-foreground" title={node.title}>
                  {node.title}
                </div>
                <div
                  className={cn(
                    "mt-1 text-[11px]",
                    isFault
                      ? "text-destructive"
                      : isWarn
                        ? "text-orange-700 dark:text-orange-300"
                        : "text-emerald-600 dark:text-emerald-400",
                  )}
                >
                  {isFault ? "▲ " : "● "}
                  {node.subtitle}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
