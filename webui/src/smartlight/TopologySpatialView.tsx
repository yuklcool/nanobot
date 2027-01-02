import type { NanobotClient } from "@/lib/nanobot-client";
import { CityCabinetMap } from "./CityCabinetMap";
import type { CoordAction, CoordItem, CoordPreview, CreateRepair } from "./types";
import { CoordGovernanceDrawer } from "./CoordGovernanceDrawer";
import type { PatrolTarget } from "./PolePatrolDrawer";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { RefreshCw, Search, Zap } from "@/icons";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { CabinetWiringDiagram, type WiringSelection } from "./CabinetWiringDiagram";
import { CircuitGovernanceDrawer } from "./CircuitGovernanceDrawer";
import { LeafletMapCanvas, type MapFlyTarget } from "./LeafletMapCanvas";
import { SpatialAssetDrawer, type DrawerTab, type PoleStatusFilter, type SelectedSpatialEntity } from "./SpatialAssetDrawer";
import {
  hasValidCoord,
  isOfflinePole,
  isPoleFaultStatus,
  isUndercurrentOnlyPole,
  isUnmonitoredPole,
  poleBelongsToCabinet,
  type GisBasemapLayer,
} from "./map-geometry";
import {
  replayTitle,
  type CanvasCabinetNode,
  type CanvasPoleLastLitResponse,
  type PowerActions,
  type CanvasPoleNode,
  type CanvasStreetOption,
  type CanvasTopologyResponse,
  type CanvasTopologyScopeMode,
  type SmartLightCanvasFocusTarget,
  type SmartLightCanvasTab,
} from "./types";

function verdictBadgeClass(level: string): string {
  if (level === "disabled" || level === "unknown") return "bg-muted text-muted-foreground";
  if (level === "cabinet_root_cause") return "bg-destructive text-destructive-foreground";
  if (level === "isolated_lamp") return "bg-orange-500/20 text-orange-800 dark:text-orange-200";
  if (level === "daytime_cut") return "bg-sky-500/15 text-sky-700 dark:text-sky-300";
  return "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300";
}

function formatRoadDropdownOption(st: CanvasStreetOption): string {
  const rate = st.report_open_rate_pct ?? st.open_rate_pct;
  const report = st.report_online_rate_pct === undefined
    ? `最新日报${rate.toFixed(1)}%`
    : `${st.report_date?.slice(5) || "日报"} 亮灯${rate.toFixed(2)}% / 上线${st.report_online_rate_pct.toFixed(2)}%`;
  if (typeof st.live_fault_poles === "number") {
    if (st.live_fault_poles > 0) {
      return `${st.street_name} (${st.pole_count}杆 / 巡测异常${st.live_fault_poles}杆 / ${report})`;
    }
    if (st.open_rate_pct < 50 && (st.live_lit_poles ?? 0) > st.pole_count * 0.8) {
      return `${st.street_name} (${st.pole_count}杆 / 末次巡测亮灯${st.live_lit_poles}杆 / ${report})`;
    }
    return `${st.street_name} (${st.pole_count}杆 / 巡测异常0杆 / ${report})`;
  }
  return `${st.street_name} (${st.pole_count}杆 / ${report})`;
}

export function TopologySpatialView({
  data,
  loading,
  isActive = true,
  alarmSource,
  focus,
  focusSeq,
  onQuery,
  onMatrix,
  onCoordinates,
  onCircuitsChanged,
  client,
  matrixRevision = 0,
  today,
  onRealtime,
  cabinetCount,
  onRepair,
  onHistory,
  onPatrol,
  power,
  onNavigateTab,
  onSendPrompt,
}: {
  data: CanvasTopologyResponse | null;
  loading: boolean;
  isActive?: boolean;
  alarmSource?: string;
  focus: SmartLightCanvasFocusTarget | null;
  focusSeq: number;
  onMatrix?: (missing?: boolean) => void;
  onCoordinates?: (preview: CoordPreview) => void;
  onCircuitsChanged?: () => void;
  client?: NanobotClient;
  matrixRevision?: number;
  today?: string;
  onRealtime?: () => void;
  cabinetCount?: number;
  onRepair?: CreateRepair;
  onHistory?: (code: string) => void;
  onPatrol?: (target: PatrolTarget) => void;
  power?: PowerActions;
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
  const [coordOpen, setCoordOpen] = useState(false);
  const [initialBinding, setInitialBinding] = useState(false);
  const [circuitBox, setCircuitBox] = useState<string | null>(null);
  const [chainOpen, setChainOpen] = useState(() => window.innerWidth >= 640);
  const [positions, setPositions] = useState<CoordPreview | null>(null);
  const [picking, setPicking] = useState<CoordItem | null>(null);
  const [coordBusy, setCoordBusy] = useState(false);
  const [coordMessage, setCoordMessage] = useState("");
  const coordPending = useRef(false);
  const [roadInput, setRoadInput] = useState<string>("");
  const [originRoad, setOriginRoad] = useState<string>("");
  const [scopeMode, setScopeMode] = useState<CanvasTopologyScopeMode>("road");
  const [searchInput, setSearchInput] = useState<string>("");
  const [selection, setSelection] = useState<WiringSelection | null>(null);
  const mapPanel = useRef<HTMLDivElement>(null);
  const [drawerTab, setDrawerTab] = useState<DrawerTab>("poles");
  const [drawerFilter, setDrawerFilter] = useState("");
  const [fitFilter, setFitFilter] = useState("");
  useEffect(() => {
    if (!drawerFilter) {
      setFitFilter("");
      return;
    }
    const timeout = window.setTimeout(() => setFitFilter(drawerFilter), 180);
    return () => window.clearTimeout(timeout);
  }, [drawerFilter]);
  const [statusFilter, setStatusFilter] = useState<PoleStatusFilter>("all");
  const [hideUndercurrent, setHideUndercurrent] = useState(false);
  const [roadFilter, setRoadFilter] = useState("all");
  const resetFilters = useCallback(() => {
    setStatusFilter("all");
    setHideUndercurrent(false);
    setRoadFilter("all");
    setDrawerFilter("");
  }, []);
  const [selectedKey, setSelectedKey] = useState<string>("");
  const [mapLayer, setMapLayer] = useState<GisBasemapLayer>("street");
  const [showCables, setShowCables] = useState<boolean>(true);
  const [expanded, setExpanded] = useState<boolean>(false);
  const [flyTarget, setFlyTarget] = useState<MapFlyTarget | null>(null);

  const flySeqRef = useRef<number>(0);
  const consumedLocalFocusSeqRef = useRef<number>(0);
  const [fitGeneration, setFitGeneration] = useState<number>(1);
  const prevDatasetSigRef = useRef<string>("");

  const triggerFlyTo = useCallback((lng: number, lat: number, zoom?: number) => {
    if (!hasValidCoord(lng, lat)) return;
    flySeqRef.current += 1;
    setFlyTarget({ lng, lat, zoom, seq: flySeqRef.current });
  }, []);

  useEffect(() => {
    if (!data || loading) return;
    setScopeMode(data.scope_mode ?? data.selected.scope_mode ?? "road");
    setRoadInput(data.selected.road || data.selected.origin_road || "");
    setOriginRoad(data.selected.origin_road || data.selected.road || "");
  }, [data, loading]);

  // Consume external cross-tab focus exactly once per focusSeq
  useEffect(() => {
    if (!isActive || !focus || focusSeq <= consumedLocalFocusSeqRef.current) return;
    consumedLocalFocusSeqRef.current = focusSeq;
    setPicking(null);
    setCoordOpen(focus.category === "configure_coords");
    if (focus.category?.startsWith("configure_")) {
      setPositions(null);
      setCity(false);
      setExpanded(false);
      setInitialBinding(focus.category === "configure_bindings");
      setCircuitBox(focus.category === "configure_coords" ? null : "");
      return;
    }
    setCircuitBox(null);
    setInitialBinding(false);
    setCity(focus.category === "city_map");
    setFlyTarget(null);
    setSelection(null);
    const cabinet = focus.cabinet_code || focus.rtu_code;
    setSelectedKey(focus.pole_code ? "pole:" + focus.pole_code : cabinet ? "cab:" + cabinet : "");
    setDrawerTab(focus.pole_code || cabinet ? "detail" : "poles");
    resetFilters();
    if (focus.category === "city_map") return;
    if (focus.category === "fault_poles") setStatusFilter("fault");
    prevDatasetSigRef.current = "";
    const nextScope = focus.scope_mode ?? ((focus.cabinet_code || focus.rtu_code) && !focus.road ? "cabinet" : "road");
    setScopeMode(nextScope);
    setOriginRoad(focus.road ?? "");
    setRoadInput(focus.road ?? "");
    if (focus.pole_code) {
      setSearchInput(focus.pole_code);
    } else if ((focus.cabinet_code || focus.rtu_code) && !focus.road) {
      setSearchInput(focus.cabinet_code ?? focus.rtu_code ?? "");
    } else {
      setSearchInput("");
    }
  }, [focus, focusSeq, isActive, resetFilters]);

  const allCabinets = data?.cabinets ?? [];
  const allPoles = data?.poles ?? [];

  const datasetSignature = useMemo(() => {
    const firstPole = allPoles[0]?.pole_code ?? "";
    const lastPole = allPoles[allPoles.length - 1]?.pole_code ?? "";
    const firstCab = allCabinets[0]?.rtu_code ?? "";
    return `${scopeMode}|${data?.selected.road ?? ""}|${data?.selected.search ?? ""}|${allCabinets.length}:${firstCab}|${allPoles.length}:${firstPole}:${lastPole}`;
  }, [allCabinets, allPoles, data?.selected.road, data?.selected.search, scopeMode]);

  useEffect(() => {
    if (!data || loading) return;
    if (datasetSignature === prevDatasetSigRef.current) return;
    prevDatasetSigRef.current = datasetSignature;
    // If specific pole search matched 1 pole, fly directly to it at Z17.5
    const q = (data.selected.pole_code || data.selected.search || "").trim().toLowerCase();
    if (q) {
      const matchedPole = allPoles.find(
        (p) => p.pole_code.toLowerCase() === q || (allPoles.length === 1 && p.pole_code.toLowerCase().includes(q)),
      );
      if (matchedPole) {
        setSelectedKey("pole:" + matchedPole.pole_code);
        setDrawerTab("detail");
        if (hasValidCoord(matchedPole.lng, matchedPole.lat)) triggerFlyTo(matchedPole.lng, matchedPole.lat, 17.5);
        return;
      }
      const box = allCabinets.find(c => [c.rtu_code, c.cabinet_code].some(id => id.toLowerCase() === q));
      if (box) {
        setSelectedKey("cab:" + box.rtu_code);
        setDrawerTab("detail");
        if (hasValidCoord(box.lng, box.lat)) triggerFlyTo(box.lng, box.lat, 17);
        return;
      }
    }
    setFitGeneration((g) => g + 1);
  }, [allCabinets, allPoles, data, datasetSignature, loading, triggerFlyTo]);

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
      return found ? { kind: "cabinet", item: found } : null;
    }
    if (selectedKey.startsWith("pole:")) {
      const id = selectedKey.slice(5);
      const found = allPoles.find((p) => (p.pole_id || p.pole_code) === id || p.pole_code === id);
      return found ? { kind: "pole", item: found } : null;
    }
    const poleCode = data.selected.pole_code || data.selected.search;
    if (poleCode) {
      const fp = allPoles.find((p) => p.pole_code === poleCode);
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
  }, [allCabinets, allPoles, data, scopedCabinet, selectedKey]);

  const activeCabinet = useMemo<CanvasCabinetNode | null>(() => {
    if (selectedEntity?.kind === "cabinet") return selectedEntity.item;
    if (selectedEntity?.kind === "pole") {
      return allCabinets.find((c) => poleBelongsToCabinet(selectedEntity.item, c)) ?? null;
    }
    return scopedCabinet ?? allCabinets[0] ?? null;
  }, [allCabinets, scopedCabinet, selectedEntity]);

  const activeRoadName = (scopeMode === "cabinet" && originRoad) || roadInput || data?.selected.road || "";
  const singlePole = allPoles.length === 1 && Boolean(data?.selected.pole_code
    || (data?.selected.search && allPoles[0]?.pole_code === data.selected.search));
  const singleBox = Boolean(scopedCabinet || scopeMode === "cabinet" || allCabinets.length === 1);
  const diagnosticScope = singlePole ? "单杆" : singleBox ? "单箱" : "整路";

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

    if (!isCrossStreet || singlePole) return null;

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
  }, [activeCabinet, activeRoadName, allPoles, data?.streets, scopeMode, singlePole]);

  // While a cabinet query is pending the selected box is newer than the returned chain.
  const diagnosticCabinet = loading && selectedKey ? activeCabinet : scopedCabinet;
  const handleSelectPole = useCallback(
    (pole: CanvasPoleNode, opts?: { flyTo?: boolean }) => {
      setDrawerTab("detail");
      if (diagnosticCabinet && !poleBelongsToCabinet(pole, diagnosticCabinet)) {
        const next = allCabinets.find((cab) => poleBelongsToCabinet(pole, cab));
        if (next) {
          setSelection(null);
          onQuery({ road: activeRoadName || undefined, cabinet_code: next.rtu_code || next.cabinet_code, scope_mode: scopeMode });
        }
      }
      setSelectedKey(`pole:${pole.pole_id || pole.pole_code}`);
      if (opts?.flyTo && hasValidCoord(pole.lng, pole.lat)) {
        triggerFlyTo(pole.lng, pole.lat, 18);
      }
    },
    [activeRoadName, allCabinets, diagnosticCabinet, onQuery, scopeMode, triggerFlyTo],
  );

  const loadPoleLastLit = useCallback(
    (poleCode: string, lookbackDays: 30 | 90 = 30) => {
      if (!client) return Promise.reject(new Error("no client"));
      return client.requestMutation<CanvasPoleLastLitResponse>("smartlight.canvas.pole_last_lit", {
        pole_code: poleCode,
        lookback_days: lookbackDays,
      });
    },
    [client],
  );

  const handleSelectCabinet = useCallback(
    (cab: CanvasCabinetNode, opts?: { flyTo?: boolean }) => {
      setSelection(null);
      setDrawerTab("detail");
      const key = cab.cabinet_id || cab.rtu_code;
      setSelectedKey(`cab:${key}`);
      if (opts?.flyTo && hasValidCoord(cab.lng, cab.lat)) {
        triggerFlyTo(cab.lng, cab.lat, 17);
      }

      const cabCode = cab.rtu_code || cab.cabinet_code;
      // If already in cabinet scope for this cabinet, or single-cabinet road with all poles already loaded and matching causal chain, skip redundant RPC!
      if (!singlePole && diagnosticCabinet === cab) {
        return;
      }
      const localCabPoles = allCabinets.length === 1 ? allPoles.filter((p) => poleBelongsToCabinet(p, cab)) : [];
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

      onQuery({
        road: activeRoadName || cab.road || undefined,
        cabinet_code: cabCode,
        ...(scopeMode === "cabinet" ? { scope_mode: "cabinet" } : {}),
      });
    },
    [activeRoadName, allCabinets.length, allPoles, data, diagnosticCabinet, onQuery, scopeMode, singlePole, triggerFlyTo],
  );

  const handleSwitchToCabinetScope = useCallback(
    (cab: CanvasCabinetNode, nextSelection?: WiringSelection | null) => {
      const remRoad = activeRoadName || data?.selected.road || "";
      if (remRoad) setOriginRoad(remRoad);
      setScopeMode("cabinet");
      setDrawerTab("poles");
      setSelectedKey(`cab:${cab.cabinet_id || cab.rtu_code}`);
      resetFilters();
      setSelection(nextSelection ?? null);
      onQuery({
        ...(remRoad ? { road: remRoad } : {}),
        cabinet_code: cab.rtu_code || cab.cabinet_code,
        scope_mode: "cabinet",
      });
    },
    [activeRoadName, data?.selected.road, onQuery, resetFilters],
  );

  const handleSwitchToRoadScope = useCallback(
    (targetRoad?: string) => {
      const nextRoad = targetRoad ?? (originRoad || roadInput || data?.selected.road || "");
      setScopeMode("road");
      setFlyTarget(null);
      setRoadInput(nextRoad);
      setSearchInput("");
      setSelection(null);
      setDrawerTab("poles");
      setSelectedKey("");
      resetFilters();
      onQuery({
        road: nextRoad || undefined,
        scope_mode: "road",
      });
    },
    [data?.selected.road, onQuery, originRoad, resetFilters, roadInput],
  );

  function handleRoadChange(nextRoad: string) {
    setPicking(null);
    setFlyTarget(null);
    setRoadInput(nextRoad);
    setOriginRoad(nextRoad);
    setSearchInput("");
    setScopeMode("road");
    setSelection(null);
    setDrawerTab("poles");
    setSelectedKey("");
    resetFilters();
    onQuery({
      road: nextRoad || undefined,
      scope_mode: "road",
    });
  }

  const executeGlobalSearch = useCallback(
    (rawQuery: string) => {
      const q = rawQuery.trim();
      setSelection(null);
      setSearchInput(q);
      resetFilters();
      setDrawerTab("poles");
      setSelectedKey("");
      if (q) {
        const localPole = allPoles.find((p) => p.pole_code.toLowerCase() === q.toLowerCase());
        if (localPole) {
          handleSelectPole(localPole, { flyTo: true });
          return;
        }
      }
      prevDatasetSigRef.current = "";
      setFlyTarget(null);
      onQuery({
        road: q ? undefined : roadInput || undefined,
        search: q || undefined,
      });
    },
    [allPoles, handleSelectPole, onQuery, resetFilters, roadInput],
  );

  function handleSearchSubmit(ev: FormEvent) {
    ev.preventDefault();
    setSelection(null);
    const q = searchInput.trim();
    resetFilters();
    setDrawerTab("poles");
    setSelectedKey("");
    prevDatasetSigRef.current = "";
    setFlyTarget(null);
    onQuery({
      road: q ? undefined : roadInput || undefined,
      search: q || undefined,
    });
  }

  function handleShowFullRoadSummary() {
    handleSwitchToRoadScope(activeRoadName);
  }

  useEffect(() => {
    if (!client || !coordOpen || positions) return;
    let active = true;
    setCoordMessage("");
    void client.requestMutation<CoordPreview>("smartlight.canvas.coords_preview", {}).then(result => {
      if (active) setPositions(result);
    }).catch(() => { if (active) setCoordMessage("坐标台账读取失败，请重新打开。"); });
    return () => { active = false; };
  }, [client, coordOpen, positions]);

  async function coordinates(request: CoordAction) {
    if (!client || coordPending.current) return;
    coordPending.current = true;
    setCoordBusy(true);
    setCoordMessage("");
    try {
      const result = await client.requestMutation<CoordPreview>("smartlight.canvas.coords_act", request);
      setPositions(result);
      onCoordinates?.(result);
      setCoordMessage(request.action === "restore" ? "已撤销 " + result.changed + " 杆补录"
        : "工作台已补录 " + result.changed + " 杆");
      if (request.action !== "restore") {
        if (statusFilter === "unmapped") setStatusFilter("all");
        if ("pole_code" in request && !coordOpen) {
          const point = result.items.find(i => i.pole_code === request.pole_code);
          if (point?.lng && point.lat) {
            setPicking(null);
            setSelectedKey("pole:" + point.pole_code);
            triggerFlyTo(point.lng, point.lat, 19);
            mapPanel.current?.scrollIntoView?.({ block: "nearest" });
          }
        }
      }
    } catch {
      setCoordMessage("未能确认补录结果，请刷新后核对。");
    } finally {
      coordPending.current = false;
      setCoordBusy(false);
    }
  }

  function startPick(item: CoordItem) {
    setCoordOpen(false);
    setCoordMessage("");
    setCity(false);
    resetFilters();
    setSelection(null);
    if (!allPoles.some(p => p.pole_code === item.pole_code)) handleRoadChange(item.road);
    setDrawerTab("detail");
    setSelectedKey("pole:" + item.pole_code);
    setPicking(item);
  }

  const pickedPole = picking && allPoles.find(p => p.pole_code === picking.pole_code);
  useEffect(() => {
    if (!picking) return;
    if (!isActive || city || (!loading && (!pickedPole || selectedEntity?.kind !== "pole"
      || selectedEntity.item.pole_code !== picking.pole_code))) {
      setPicking(null);
      return;
    }
    if (loading) return;
    const x = picking.lng || picking.suggested_lng || picking.cabinet_lng;
    const y = picking.lat || picking.suggested_lat || picking.cabinet_lat;
    if (x && y) triggerFlyTo(x, y, picking.lng || picking.suggested_lng ? 19 : 17);
    mapPanel.current?.scrollIntoView?.({ block: "nearest" });
    const cancel = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      // The mobile workbench itself is a Sheet. Cancel only the innermost map interaction.
      event.preventDefault();
      event.stopPropagation();
      if (!coordPending.current) {
        setPicking(null);
        setCoordMessage("");
      }
    };
    window.addEventListener("keydown", cancel, true);
    return () => window.removeEventListener("keydown", cancel, true);
  }, [city, isActive, loading, pickedPole, picking, selectedEntity, triggerFlyTo]);

  const coordActions = client && {
    open: () => { setPicking(null); setPositions(null); setCoordOpen(true); },
    act: (req: CoordAction) => { void coordinates(req); },
    pick: startPick,
    busy: coordBusy || loading,
  };

  const relay = activeCabinet && selection?.cabinet === activeCabinet.rtu_code
    ? activeCabinet.wiring?.relays.find((r) => r.relay_no === selection.relay) : undefined;
  const circuit = relay?.circuits.find((c) => c.circuit_no === selection?.circuit && c.phase === selection.phase);
  const filtered = !!relay && (!selection?.circuit || !!circuit);
  const wiringKey = filtered ? [selection?.cabinet, selection?.relay, selection?.phase, selection?.circuit].join(":") : "";
  const wiredPoles = useMemo(() => {
    if (!filtered || !relay || !activeCabinet) return allPoles;
    const codes = new Set(circuit?.pole_codes ?? relay.circuits.flatMap((c) => c.pole_codes));
    return allPoles.filter((p) => poleBelongsToCabinet(p, activeCabinet) && codes.has(p.pole_code));
  }, [activeCabinet, allPoles, circuit, filtered, relay]);

  const matchedPoles = useMemo(() => {
    const normalizedQuery = drawerFilter.trim().toLowerCase();
    if (!normalizedQuery && roadFilter === "all" && statusFilter === "all") return wiredPoles;
    return wiredPoles.filter((p) => {
      if (roadFilter !== "all" && (p.road.trim() || "未标注路段") !== roadFilter) {
        return false;
      }
      if (statusFilter === "fault" && !isPoleFaultStatus(p.status)) return false;
      if (statusFilter === "offline" && !isOfflinePole(p)) return false;
      if (statusFilter === "interrupted" && p.sub_status !== "night_interrupted") return false;
      if (statusFilter === "unlit" && !(p.status === "unlit" || (p.status === "alarm" && !p.is_lit))) {
        return false;
      }
      if (statusFilter === "lit_alarm" && !(p.status === "lit_alarm" || (p.status === "alarm" && Boolean(p.is_lit)))) {
        return false;
      }
      if (statusFilter === "unmonitored" && !isUnmonitoredPole(p)) return false;
      if (statusFilter === "unmapped" && hasValidCoord(p.lng, p.lat)) return false;
      if (statusFilter === "normal" && (isPoleFaultStatus(p.status) || isUnmonitoredPole(p))) return false;
      if (normalizedQuery) {
        return (
          p.pole_code.toLowerCase().includes(normalizedQuery)
          || p.road.toLowerCase().includes(normalizedQuery)
          || p.cabinet_code.toLowerCase().includes(normalizedQuery)
        );
      }
      return true;
    });
  }, [drawerFilter, roadFilter, statusFilter, wiredPoles]);

  const undercurrentOnlyCount = useMemo(() => {
    if (statusFilter !== "all" && statusFilter !== "fault" && statusFilter !== "lit_alarm") return 0;
    return matchedPoles.filter(isUndercurrentOnlyPole).length;
  }, [matchedPoles, statusFilter]);
  const visiblePoles = useMemo(() => hideUndercurrent && undercurrentOnlyCount > 0
    ? matchedPoles.filter((pole) => !isUndercurrentOnlyPole(pole))
    : matchedPoles, [hideUndercurrent, matchedPoles, undercurrentOnlyCount]);

  const wiringRoadScope = useMemo(() => {
    if (scopeMode !== "road" || singlePole || !activeRoadName || !activeCabinet) return undefined;
    const roadPoleCodes = new Set(allPoles.map((p) => p.pole_code));
    const cabPoles = allPoles.filter((p) => poleBelongsToCabinet(p, activeCabinet));
    return {
      roadName: activeRoadName,
      roadPoleCodes,
      cabinetRoadPoleCount: cabPoles.length,
    };
  }, [activeCabinet, activeRoadName, allPoles, scopeMode, singlePole]);

  const wiredBox = filtered ? activeCabinet : null;
  const mappedBoxes = useMemo(() => {
    if (wiredBox) return [wiredBox];
    if (!drawerFilter.trim() && roadFilter === "all" && statusFilter === "all") return allCabinets;
    const query = drawerFilter.trim().toLowerCase();
    return allCabinets.filter((cab) => visiblePoles.some((pole) => poleBelongsToCabinet(pole, cab))
      || (query && [cab.name, cab.cabinet_code, cab.rtu_code].some((v) => v.toLowerCase().includes(query))));
  }, [wiredBox, allCabinets, drawerFilter, roadFilter, statusFilter, visiblePoles]);

  function selectWiring(next: WiringSelection | null) {
    setSelection(next);
    setDrawerTab("poles");
    resetFilters();
    if (!next || !activeCabinet) return;
    setSelectedKey(`cab:${activeCabinet.cabinet_id || activeCabinet.rtu_code}`);
    const local = new Set(allPoles.filter((p) => poleBelongsToCabinet(p, activeCabinet)).map((p) => p.pole_code));
    const feeders = activeCabinet.wiring?.relays.find((r) => r.relay_no === next.relay)?.circuits ?? [];
    if (feeders.some((c) => (!next.circuit || (next.circuit === c.circuit_no && next.phase === c.phase)) && c.pole_codes.some((code) => !local.has(code)))) {
      handleSwitchToCabinetScope(activeCabinet, next);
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

  const replayLabel = data?.window_mode === "last_night" ? data.replay_window_label : undefined;
  const replayPrefix = replayTitle(replayLabel, today);
  const replayNotice = replayLabel && (
    <section aria-label={replayPrefix + "提示"} data-testid="topology-replay" className="flex flex-wrap items-center gap-2 rounded-lg border border-primary/40 bg-primary/5 p-2.5 text-xs leading-5">
      <strong>{replayPrefix} {replayLabel}</strong>
      <span>电压、电流、开关和亮灭取自历史记录，不代表当前状态。配电箱通信、告警、控灯与配置仍按实时数据核对。</span>
      <button type="button" onClick={onRealtime} className="font-semibold text-primary underline">切回当前实时</button>
    </section>
  );
  const modes = client && (
    <div className="flex flex-wrap items-center gap-2">
      <div className="inline-flex flex-wrap gap-1 rounded-lg border border-border bg-muted/60 p-0.5 text-xs font-semibold">
        {[false, true].map((overview) => (
          <button type="button" key={String(overview)} aria-pressed={city === overview}
            onClick={() => { setFlyTarget(null); setCity(overview); }}
            className={cn("rounded-md px-3 py-1.5 transition-colors", city === overview ? "bg-primary text-primary-foreground shadow-sm" : "text-muted-foreground hover:bg-card hover:text-foreground")}>
            {overview ? "全城总览" + (cabinetCount ? " (" + cabinetCount + "箱)" : "") : "当前道路/单箱"}
          </button>
        ))}
      </div>
      {onMatrix && <Button size="sm" variant="outline" className="h-8 text-xs" onClick={() => onMatrix()}>配电箱状态总表</Button>}
      {coordActions && <Button size="sm" variant="outline" className="h-8 border-primary/30 bg-primary/5 text-xs font-semibold text-primary hover:bg-primary/10" data-testid="coord-open"
        disabled={coordActions.busy} onClick={coordActions.open}>缺失位置补填</Button>}
      {coordActions && coordOpen && <CoordGovernanceDrawer data={positions} actions={coordActions}
        message={coordMessage} close={() => { setCoordOpen(false); setCoordMessage(""); }} />}
      {!coordOpen && !picking && coordMessage && <span role="status" className="text-xs text-primary">{coordMessage}</span>}
    </div>
  );

  const alarmReturn = alarmSource && (
    <div className="flex flex-wrap items-center justify-between gap-1.5 rounded-lg border border-primary/30 bg-primary/10 px-3 py-1.5 text-xs">
      <span className="break-all">从告警列表跳转：<strong>{alarmSource}</strong></span>
      <Button size="sm" className="h-7 text-xs" onClick={() => onNavigateTab("alarms")}>← 返回告警列表</Button>
    </div>
  );

  if (city && client) return (
    <div className="space-y-3 px-3.5 pb-20 pt-3.5 sm:px-4 sm:pt-4" data-testid="smartlight-view-topology">
      {replayNotice}
      <div className="sl-card rounded-xl p-2.5">{modes}</div>
      {alarmReturn}
      <CityCabinetMap replay={!!replayLabel} today={today} client={client} revision={matrixRevision} layer={mapLayer} onLayer={setMapLayer}
        isActive={isActive} onMissing={() => onMatrix?.(true)}
        onDrill={(code) => {
          setCity(false);
          onNavigateTab("topology", { cabinet_code: code, scope_mode: "cabinet" });
        }} />
    </div>
  );

  return (
    <div className="space-y-3 px-3.5 pb-20 pt-3.5 sm:px-4 sm:pt-4" data-testid="smartlight-view-topology">
      {replayNotice}
      {/* Unified Single-Card Spatial Command Toolbar */}
      <div className="sl-card space-y-2.5 rounded-xl p-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex min-w-0 items-center gap-2.5">
            <div className="flex size-9 shrink-0 items-center justify-center rounded-xl border border-primary/25 bg-primary/10 text-primary">
              <Zap className="size-4" aria-hidden />
            </div>
            <div className="min-w-0">
              <h2 className="text-sm font-bold text-foreground">配电箱与灯杆地图排查</h2>
              <p className="mt-0.5 text-xs text-muted-foreground">
                日报按灯具数量统计。地图按灯杆数量统计最近一次监测中未亮、亮灭待确认或亮灯有告警的灯杆。设备离线时只显示历史读数。
              </p>
            </div>
          </div>
          {modes}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-2.5">
          <form onSubmit={handleSearchSubmit} className="flex min-w-0 max-w-full flex-wrap items-center gap-1.5">
            <select
              aria-label="选择道路"
              value={roadInput}
              title={
                roadInput
                  ? (() => {
                      const cur = (data?.streets ?? []).find((s) => s.street_name === roadInput);
                      return cur ? formatRoadDropdownOption(cur) : roadInput;
                    })()
                  : "重点路段总览"
              }
              onChange={(ev) => handleRoadChange(ev.target.value)}
              className="h-8 w-full min-w-0 max-w-full truncate rounded-lg border border-border/80 bg-background pl-2.5 pr-7 text-xs font-medium text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring sm:w-auto sm:max-w-[440px]"
            >
              <option value="">重点路段总览</option>
              {(data?.streets ?? []).map((st) => (
                <option key={st.street_id || st.street_name} value={st.street_name}>
                  {scopeMode === "cabinet" && st.street_name === roadInput
                    ? st.street_name + "（全路 " + st.pole_count + " 杆，当前仅看单箱）"
                    : formatRoadDropdownOption(st)}
                </option>
              ))}
            </select>

            <div className="flex items-center gap-1">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
                <input
                  type="text"
                  aria-label="搜索道路或设备编码"
                  value={searchInput}
                  onChange={(ev) => setSearchInput(ev.target.value)}
                  placeholder="搜全城道路/终端号/灯杆号..."
                  className="h-8 w-40 rounded-lg border border-border/80 bg-background pl-8 pr-2.5 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring sm:w-52"
                />
              </div>
              <Button type="submit" size="sm" variant="outline" disabled={loading} className="h-8 px-2.5 text-xs font-medium">
                <Search className="h-3.5 w-3.5 text-primary" aria-hidden />
                <span className="ml-1">查询</span>
              </Button>
            </div>
          </form>

          {scopeBannerMeta ? (
            <div
              data-testid="topology-scope-switcher"
              className="flex flex-wrap items-center gap-1.5 text-xs"
            >
              <span className="font-semibold text-muted-foreground">当前查看范围：</span>
              {scopeBannerMeta.roadName ? (
                <button
                  type="button"
                  data-testid="scope-btn-road"
                  aria-pressed={scopeMode === "road"}
                  onClick={() => handleSwitchToRoadScope(scopeBannerMeta.roadName)}
                  className={cn(
                    "rounded-lg px-2.5 py-1 font-semibold transition-colors",
                    scopeMode === "road"
                      ? "bg-primary text-primary-foreground shadow-sm"
                      : "border border-border bg-muted/50 text-foreground hover:bg-accent",
                  )}
                >
                  按道路查看： {scopeBannerMeta.roadName} ({scopeBannerMeta.roadPoles}杆 | 异常{scopeBannerMeta.roadFaults})
                </button>
              ) : null}

              <button
                type="button"
                data-testid="scope-btn-cabinet"
                aria-pressed={scopeMode === "cabinet"}
                onClick={() => { setSelection(null); handleSwitchToCabinetScope(scopeBannerMeta.cabinet); }}
                className={cn(
                  "rounded-lg px-2.5 py-1 font-semibold transition-colors",
                  scopeMode === "cabinet"
                    ? "bg-primary text-primary-foreground shadow-sm"
                    : "border border-border bg-muted/50 text-foreground hover:bg-accent",
                )}
              >
                看该箱全部供电范围： {scopeBannerMeta.shortCode} {scopeBannerMeta.cabinet.name} ({scopeBannerMeta.totalPoles}杆
                {scopeBannerMeta.streetCount > 1 ? ` | 跨${scopeBannerMeta.streetCount}条路` : ""} | 异常
                {scopeBannerMeta.totalFaults}杆)
              </button>

              {scopeBannerMeta.breakdown.length > 1 ? (
                <span className="text-[11px] text-muted-foreground">
                  涉及路段：{" "}
                  {scopeBannerMeta.breakdown
                    .map((b) => `${b.road} ${b.poles}杆${b.fault_poles > 0 ? `(异常${b.fault_poles})` : ""}`)
                    .join(" / ")}
                </span>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>

      {alarmReturn}
      {singlePole && activeRoadName && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-primary/25 bg-primary/10 p-2.5 text-xs">
          <span>单杆检索，当前仅显示 {allPoles[0]?.pole_code}
            {!hasValidCoord(allPoles[0].lng, allPoles[0].lat) && "（无坐标，请看灯杆详情）"}</span>
          <Button size="sm" variant="outline" onClick={() => handleSwitchToRoadScope(activeRoadName)}>
            查看整条路（{activeRoadName}）全部灯杆
          </Button>
        </div>
      )}

      {filtered && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-primary/10 px-3 py-2 text-xs">
          <span role="status">
            当前按 {activeCabinet?.cabinet_code} 支路 {relay?.relay_no}{circuit ? " / 回路 " + circuit.circuit_no : ""} 筛选（{visiblePoles.length} 杆），下方逐级排查仍按{diagnosticScope}显示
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
            today={today}
            picking={pickedPole && !loading ? {
              code: pickedPole.pole_code, busy: coordBusy, message: coordMessage,
              cancel: () => { setPicking(null); setCoordMessage(""); },
              save: (lng, lat) => {
                if (lng < 110.5 || lng > 112.5 || lat < 23.5 || lat > 25.5) {
                  setCoordMessage("请在有效地理坐标范围内选点。");
                  return;
                }
                void coordinates({ action: "set_point", pole_code: pickedPole.pole_code, lng, lat });
              },
            } : undefined}
            layer={mapLayer}
            expanded={expanded}
            loading={loading}
            isActive={isActive}
            showCables={showCables}
            includeAllCabinetsInFit={!activeRoadName && scopeMode !== "cabinet"}
            fitTriggerKey={fitTriggerKey + ":" + wiringKey + ":" + statusFilter + ":" + roadFilter + ":" + fitFilter + ":" + hideUndercurrent}
            wiringFocused={filtered}
            faultOnly={statusFilter === "fault"}
            onFaultOnlyChange={(next) => { setStatusFilter(next ? "fault" : "all"); setDrawerTab("poles"); }}
            roadScope={scopeMode === "road" && !singlePole}
            flyTarget={flyTarget}
            cabinets={mappedBoxes}
            poles={visiblePoles}
            corridorPoles={allPoles}
            selectedKind={selectedKind}
            selectedId={selectedId}
            onSelectLayer={setMapLayer}
            onToggleCables={() => setShowCables((v) => !v)}
            onToggleExpand={() => setExpanded((v) => !v)}
            onSelectPole={(pole) => handleSelectPole(pole)}
            onSelectCabinet={(cab) => handleSelectCabinet(cab)}
            onPatrolCabinet={(cab) => {
              setDrawerTab("detail");
              if (diagnosticCabinet && diagnosticCabinet !== cab) handleSelectCabinet(cab);
              else setSelectedKey("cab:" + (cab.cabinet_id || cab.rtu_code));
            }}
          />
        </div>

        <div className={cn(expanded ? "sl-workbench-full-col" : "sl-workbench-drawer-col")}>
          <SpatialAssetDrawer
            today={today}
            activeTab={drawerTab}
            setActiveTab={setDrawerTab}
            coordinates={coordActions}
            cabinets={allCabinets}
            poles={wiredPoles}
            matchedPoles={visiblePoles}
            undercurrentOnlyCount={undercurrentOnlyCount}
            hideUndercurrent={hideUndercurrent}
            setHideUndercurrent={setHideUndercurrent}
            statusFilter={statusFilter}
            setStatusFilter={setStatusFilter}
            roadFilter={roadFilter}
            setRoadFilter={setRoadFilter}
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
            onPatrol={onPatrol}
            onLoadLastLit={client ? loadPoleLastLit : undefined}
            power={power}
            onAskAi={prompt => onSendPrompt(replayLabel ? `正在回看 ${replayLabel} 的历史读数和亮灭情况，请与当前告警、实时运行分开判断。\n${prompt}` : prompt)}
          />
        </div>
      </div>

      {activeCabinet?.wiring && (
        <CabinetWiringDiagram
          replayLabel={replayLabel}
          today={today}
          configure={client ? () => setCircuitBox(activeCabinet.rtu_code) : undefined}
          cabinet={activeCabinet}
          roadScope={wiringRoadScope}
          onSwitchToCabinetScope={
            scopeMode === "road" && !singlePole
              ? (nextSel) => handleSwitchToCabinetScope(activeCabinet, nextSel)
              : undefined
          }
          selection={filtered ? selection : null}
          selectedPole={selectedEntity?.kind === "pole" ? selectedEntity.item.pole_code : undefined}
          onSelect={selectWiring}
          loading={loading && !selectedKey}
        />
      )}

      {client && circuitBox !== null && <CircuitGovernanceDrawer client={client} initialBox={circuitBox}
        road={activeRoadName} initialBinding={initialBinding} close={() => { setCircuitBox(null); setInitialBinding(false); }} changed={onCircuitsChanged} />}

      {/* 9-Layer Supply Causal Topology Chain with Loading Shimmer Guard */}
      <div
        className={cn(
          "sl-card relative space-y-3 rounded-xl p-3.5 transition-opacity",
          loading && "opacity-75",
        )}
        data-testid="topology-causal-chain"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5 text-xs font-semibold text-foreground">
            <h3 className="min-w-0 basis-full whitespace-normal break-words leading-5">
              <Zap className="mr-1 inline-block h-3.5 w-3.5 text-primary" aria-hidden />
              {"供电逐级故障排查（道路 → 配电箱 → 终端 → 支路 → 出线开关 → 回路 → 灯杆 → 单灯控制器 → 灯头）"}
            </h3>
            {allCabinets.length >= 2 && activeCabinet && !singlePole && (
              <>
                <Button size="sm" variant={singleBox ? "outline" : "default"} disabled={loading}
                  aria-pressed={!singleBox} onClick={handleShowFullRoadSummary}>
                  整条路汇总（{allCabinets.length} 箱）
                </Button>
                <Button size="sm" variant={singleBox ? "default" : "outline"} disabled={loading}
                  className="h-auto max-w-full whitespace-normal" aria-pressed={singleBox}
                  onClick={() => handleSelectCabinet(activeCabinet)}>
                  仅看当前箱（{activeCabinet.cabinet_code} {activeCabinet.name}）
                </Button>
              </>
            )}
            {scopedCabinet && allCabinets.length > 1 && !loading && !filtered && (
              <span className="text-muted-foreground">地图和列表保留整路范围，选其他箱或灯杆可切换诊断</span>
            )}
            {data && !loading ? (
              <span
                data-testid="topology-causal-scope-pill"
                className="rounded-md border border-border/70 bg-background px-2 py-0.5 text-[11px] font-medium text-foreground"
              >
                {singlePole ? "当前诊断范围：单杆 " + allPoles[0]?.pole_code
                  : scopeMode === "cabinet" && activeCabinet
                  ? `当前诊断范围：${activeCabinet.cabinet_code || activeCabinet.rtu_code} ${activeCabinet.name}（该箱共管灯杆 ${allPoles.length}杆）`
                  : scopedCabinet
                    ? `当前诊断范围：${
                        scopedCabinet.name.startsWith(scopedCabinet.cabinet_code || scopedCabinet.rtu_code)
                          ? scopedCabinet.name
                          : `${scopedCabinet.cabinet_code || scopedCabinet.rtu_code} ${scopedCabinet.name}`
                      }（单箱）`
                    : `当前诊断范围：${activeRoadName || "当前路段"}（全段汇总 ${allCabinets.length}箱）`}
              </span>
            ) : null}
            {!singlePole && allCabinets.length === 1 && (scopedCabinet || scopeMode === "cabinet") && activeRoadName ? (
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
              <span>正在更新逐级排查结论...</span>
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

        <div className="flex flex-wrap items-center justify-between gap-2">
          <Button size="sm" variant="outline" className="h-8 text-xs font-medium" aria-expanded={chainOpen} onClick={() => setChainOpen(!chainOpen)}>
            {chainOpen ? "收起" : "展开"} 逐级排查明细
          </Button>
        </div>
        {chainOpen && <div className="sl-causal-grid text-xs">
          {(data?.causal_chain.nodes ?? []).map((node, index) => {
            const isFault = !loading && node.status === "fault";
            const isWarn = !loading && node.status === "warn";
            return (
              <div
                key={`${node.layer}-${index}`}
                className={cn(
                  "rounded-xl p-3 transition-colors",
                  loading
                    ? "animate-pulse border border-border/50 bg-muted/30"
                    : isFault
                      ? "border border-destructive/60 border-l-4 border-l-destructive bg-destructive/5 shadow-sm"
                      : isWarn
                        ? "border border-orange-500/50 border-l-4 border-l-orange-500 bg-orange-500/5 shadow-sm"
                        : "border border-border/80 border-l-4 border-l-emerald-500 bg-card shadow-sm",
                )}
              >
                <div className={cn("text-[11px] font-medium", isFault ? "font-semibold text-destructive" : "text-muted-foreground")}>
                  {/^\d+\./.test(node.layer) ? node.layer : `${index + 1}. ${node.layer}`}
                </div>
                <div className="mt-0.5 font-semibold break-words text-foreground" title={node.title}>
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
                {index === 5 && client && <Button size="sm" variant="outline"
                  className="mt-2 h-auto w-full whitespace-normal px-1 py-1.5 text-xs"
                  onClick={() => setCircuitBox(activeCabinet?.rtu_code ?? "")}>管理回路与未绑定灯杆</Button>}
              </div>
            );
          })}
        </div>}
      </div>
    </div>
  );
}
