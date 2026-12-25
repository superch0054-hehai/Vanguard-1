"""Frozen analysis semantics, independent of vendor mappings."""
from copy import deepcopy
import hashlib
import json
from measurement_contract import ContractError

_PROFILE = {
    "id": "legacy_neware_soh_v1", "version": "1.0",
    "system": "legacy_neware_project_convention",
    "ce": "charge_capacity / discharge_capacity * 100",
    "energy_efficiency": "discharge_energy / charge_energy * 100",
    "baseline_cycle": 4,
    "cycle_basis": "absolute_when_proven; legacy_reports_window_local",
    "capacity_semantics": "steps_total; points_last_per_step",
    "energy_semantics": "steps_total; points_last_per_step",
    "unfinished_tail": "drop_last_discharging_cycle_if_at_least_two_and_finished_false",
    "missing": "null_with_reason; never_integrate_or_impute",
}
SUPPORTED_PROFILES = frozenset({_PROFILE["id"]})


def profile_spec(identifier, *, required=True):
    if identifier is None and not required:
        return None
    if not isinstance(identifier, str) or identifier not in SUPPORTED_PROFILES:
        raise ContractError("必须显式绑定已支持的 analysis_profile")
    spec = deepcopy(_PROFILE)
    spec["sha256"] = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
    return spec


def require_profile(mapping):
    if mapping.definition["kind"] != "cycler":
        raise ContractError("该分析配置仅支持 cycler")
    return profile_spec(mapping.definition.get("analysis_profile"))
