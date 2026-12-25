"""Versioned, request-scoped analysis; legacy report calculations stay frozen."""
from collections import defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path

from analysis_profile import require_profile
from measurement_contract import ContractError
import probe

METRICS = frozenset({"capacity", "ce", "energy", "energy_efficiency", "average_voltage",
                     "retention", "dcir", "voltage_time", "current_time"})


def analyze(dataset, requested, *, table="steps", mode="absolute"):
    profile = require_profile(dataset.source.mapping)
    requested = list(dict.fromkeys(requested))
    if not requested or set(requested) - METRICS or mode not in {"absolute", "legacy"}:
        raise ContractError("未知指标或圈号模式")
    if table not in {"steps", "points"}:
        raise ContractError("分析只支持 steps/points")
    meta = dataset.metadata()
    rows = list(dataset.iter_table(table)) if table in dataset.table_names() else []
    result = analyze_rows(rows, requested, table=table, profile=profile, mode=mode,
                          finished=meta["acquisition"]["finished"])
    result["source"] = meta["provenance"]
    result["cycle_rule"] = dataset.source.mapping.definition["cycle_rule"]
    result["result_sha256"] = hashlib.sha256(json.dumps({
        "result": result, "implementation": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    }, sort_keys=True).encode()).hexdigest()
    return result


def analyze_rows(rows, requested, *, table, profile, mode="absolute", finished=None):
    # Local indices are evidence of window order only, never evidence of absolute cycles.
    local = probe.cycle_index_of(rows) if rows else None
    proven = bool(rows) and all(r.get("cycle") is not None for r in rows)
    groups = defaultdict(list)
    if mode == "legacy" and local:
        for index, row in zip(local, rows):
            groups[index].append(row)
    elif proven:
        for row in rows:
            groups[row["cycle"]].append(row)
    elif local:
        for index, row in zip(local, rows):
            groups[index].append(row)
    elif rows:
        groups[None] = rows
    cycles = []
    for ordinal, (coordinate, records) in enumerate(groups.items(), 1):
        endpoints = records
        if table == "points":
            last = {}
            for row in records:
                key = row.get("step_index")
                if key is None:
                    key = row.get("step")
                last[key] = row
            endpoints = list(last.values())
        charge = [r for r in endpoints if r["kind"] in probe.CHARGING_STEPTYPES]
        discharge = [r for r in endpoints if r["kind"] in probe.DISCHARGING_STEPTYPES]
        def total(branch, field):
            values = [r.get(field) for r in branch]
            return sum(values) if values and all(v is not None for v in values) else None
        c, d = total(charge, "capacity_ah"), total(discharge, "capacity_ah")
        ec, ed = total(charge, "energy_wh"), total(discharge, "energy_wh")
        reasons = {}
        def missing(name, why):
            reasons.setdefault(name, []).append(why)
        for name, field in (("capacity", "capacity_ah"), ("energy", "energy_wh")):
            for label, branch in (("charge", charge), ("discharge", discharge)):
                if not branch:
                    missing(name, "missing_" + label + "_branch")
                elif any(r.get(field) is None for r in branch):
                    missing(name, "missing_" + label + "_" + field)
        coordinates = {r.get("cycle") for r in records}
        known = next(iter(coordinates)) if len(coordinates) == 1 and None not in coordinates else None
        values = {"capacity": {"charge_ah": c, "discharge_ah": d},
                  "energy": {"charge_wh": ec, "discharge_wh": ed},
                  "ce": probe.ce_pct(c, d),
                  "energy_efficiency": ed / ec * 100 if ed is not None and ec else None,
                  "average_voltage": {"charge_v": ec / c if ec is not None and c else None,
                                      "discharge_v": ed / d if ed is not None and d else None}}
        for name, dependencies in (("ce", ("capacity",)), ("energy_efficiency", ("energy",)),
                                   ("average_voltage", ("capacity", "energy"))):
            for dep in dependencies:
                for reason in reasons.get(dep, []):
                    missing(name, reason)
        if c is not None and c <= 0:
            missing("ce", "nonpositive_charge_capacity")
        if d is not None and d <= 0:
            missing("ce", "nonpositive_discharge_capacity")
        if ec == 0:
            missing("energy_efficiency", "zero_charge_energy")
        if c == 0 or d == 0:
            missing("average_voltage", "zero_capacity")
        dcirs = [r["dcir_mohm"] for r in discharge if r.get("dcir_mohm") is not None and r["dcir_mohm"] > 0]
        values["dcir"] = dcirs[-1] if dcirs and table == "steps" else None
        if values["dcir"] is None:
            missing("dcir", "missing_step_discharge_dcir")
        if mode == "absolute" and known is None:
            for name in METRICS - {"voltage_time", "current_time"}:
                missing(name, "absolute_cycle_unavailable")
                if isinstance(values.get(name), dict):
                    values[name] = dict.fromkeys(values[name])
                else:
                    values[name] = None
        cycles.append({"analysis_index": ordinal, "cycle": known,
                       "source_cycles": sorted({r["source_cycle"] for r in records if r.get("source_cycle") is not None}),
                       "values": values, "reasons": reasons, "eligible": True})
    usable = [c for c in cycles if (c["values"]["capacity"]["discharge_ah"] or 0) > 0]
    if finished is False and len(usable) >= 2 and usable[-1] is cycles[-1]:
        cycles[-1]["eligible"] = False
    base = next((c for c in cycles if (c["cycle"] if mode == "absolute" else c["analysis_index"])
                 == profile["baseline_cycle"] and c["eligible"]), None)
    base_capacity = base["values"]["capacity"]["discharge_ah"] if base else None
    if base_capacity is not None and base_capacity <= 0:
        base_capacity = None
    for cycle in cycles:
        d = cycle["values"]["capacity"]["discharge_ah"]
        cycle["values"]["retention"] = d / base_capacity * 100 if d is not None and base_capacity else None
        if d is None:
            cycle["reasons"].setdefault("retention", []).append("missing_discharge_capacity")
        if not base_capacity:
            cycle["reasons"].setdefault("retention", []).append("baseline_cycle_unavailable")
    availability = {}
    time_series = {}
    for metric in requested:
        if metric in {"voltage_time", "current_time"}:
            field = "voltage_v" if metric == "voltage_time" else "current_a"
            times = [datetime.fromisoformat(r["t_abs"]) if r.get("t_abs") else None for r in rows]
            valid = table == "points" and bool(rows) and all(t is not None for t in times)
            ordered = valid and all(a <= b for a, b in zip(times, times[1:]))
            reason = [] if ordered else ["missing_or_unordered_absolute_time" if table == "points" else "points_required"]
            time_series[metric] = [{"t_abs": r["t_abs"], field: r[field]} for r in rows] if ordered else None
            availability[metric] = {"status": "available" if ordered else "unavailable", "reasons": reason}
            continue
        for cycle in cycles:
            if not cycle["eligible"]:
                cycle["reasons"].setdefault(metric, []).append("unfinished_tail_excluded")
        flags = [not c["reasons"].get(metric) for c in cycles]
        availability[metric] = {"status": "available" if flags and all(flags) else "partial" if any(flags) else "unavailable",
                                "cycles": [{"cycle": c["cycle"], "analysis_index": c["analysis_index"],
                                            "reasons": c["reasons"].get(metric, [])} for c in cycles],
                                "reasons": [] if cycles else ["missing_" + table + "_input"]}
    for cycle in cycles:
        cycle["values"] = {m: cycle["values"][m] for m in requested if m not in time_series}
        cycle["reasons"] = {m: r for m, r in cycle["reasons"].items() if m in requested}
    return {"version": "analysis-v2.1", "profile": profile, "mode": mode, "table": table,
            "cycle_basis": "absolute" if mode == "absolute" else "window_local",
            "absolute_cycle_status": "available" if proven else "unavailable",
            "baseline": {"cycle": profile["baseline_cycle"],
                         "basis": "absolute" if mode == "absolute" else "window_local",
                         "capacity_ah": base_capacity,
                         "reason": None if base_capacity else "baseline_cycle_unavailable"},
            "capabilities": availability, "cycles": cycles, "time_series": time_series}
