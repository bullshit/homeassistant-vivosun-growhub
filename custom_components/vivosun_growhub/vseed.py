"""VSeed S40 reported state and restricted native command mappings."""

from __future__ import annotations

import math
from collections.abc import Mapping

STAGES = ("Standby", "Germination", "Rooting", "Seedling")
POINT_LOG_KEYS = ("rTemp", "hTemp", "pTemp", "pHumi", "pVpd", "rssi", "seed_dfan", "seed_sample_time")
# A REST fan sample must be this much newer than the MQTT dfanLv report to override it, so a one-minute sample
# taken just before a reported change never masks that change.
FAN_SAMPLE_GRACE_SECONDS = 60
SETTING_LIMITS: dict[str, tuple[int, int, int]] = {
    "tTemp": (2000, 3200, 10),
    "tHumi": (100, 9900, 100),
    "lgtLv": (25, 100, 1),
    "lgtOnDur": (0, 86400, 60),  # whole minutes, as the app writes them
    "lgtOnTime": (0, 86399, 1),
    "lgtEn": (0, 1, 1),
    "pumpEn": (0, 1, 1),
    "pumpMode": (1, 2, 1),
    "pumpOnTime": (0, 86399, 1),
    "pumpDailyRuns": (1, 4, 1),
}

PUMP_MODES: dict[int, str] = {1: "Light-Dependent", 2: "Custom Schedule"}
_POINT_LOG_RANGES: dict[str, tuple[int, int]] = {
    "rTemp": (-5000, 10000),
    "hTemp": (-5000, 10000),
    "pTemp": (-5000, 10000),
    "pHumi": (0, 10000),
    "pVpd": (0, 2000),
    "rssi": (-150, 0),
}


def parse_point_log(rows: list[object], *, now: int) -> dict[str, int | None]:
    """Return a complete S40 poll, with missing readings explicitly invalidated."""
    valid_rows: list[tuple[int, Mapping[str, object]]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        timestamp = row.get("time")
        try:
            timestamp_number = float(timestamp)  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(timestamp_number) or not 0 < timestamp_number <= now + 60:
            continue
        valid_rows.append((int(timestamp_number), row))
    values: dict[str, int | None] = dict.fromkeys(POINT_LOG_KEYS)
    if not valid_rows:
        return values
    sample_time, latest = max(valid_rows, key=lambda item: item[0])
    values["seed_sample_time"] = sample_time
    fan = latest.get("seed.dfan")
    if type(fan) is int and 0 <= fan <= 100:
        values["seed_dfan"] = fan
    for key, (minimum, maximum) in _POINT_LOG_RANGES.items():
        raw = latest.get(key)
        if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
            continue
        try:
            number = float(raw)
        except (ValueError, OverflowError):
            continue
        if number == -6666 or not math.isfinite(number) or not minimum <= number <= maximum:
            continue
        if number.is_integer():
            values[key] = int(number)
    return values


def reported_fan_timestamp(document: Mapping[str, object]) -> int | None:
    """AWS metadata time of a reported seed.dfanLv leaf in a shadow document, if it carries one."""
    body = document.get("current", document)
    if not isinstance(body, Mapping):
        return None
    state = body.get("state")
    reported = state.get("reported") if isinstance(state, Mapping) else None
    seed = reported.get("seed") if isinstance(reported, Mapping) else None
    if not isinstance(seed, Mapping) or "dfanLv" not in seed:
        return None
    leaf: object = body.get("metadata")
    for key in ("reported", "seed", "dfanLv", "timestamp"):
        leaf = leaf.get(key) if isinstance(leaf, Mapping) else None
    return leaf if type(leaf) is int and leaf >= 0 else None


def live_fan_level(
    seed: Mapping[str, object], reported_at: object, sensors: Mapping[str, object],
) -> int | None:
    """Fan level from the newer of the MQTT dfanLv report and the REST point-log fan sample.

    Captured after a power cycle: the boot report repeated dfanLv 51 while the point-log sampled 0, the dome
    humidity rose and the fan was off. MQTT stays authoritative for short runs the one-minute samples miss.
    """
    level = seed.get("dfanLv")
    mqtt = level if type(level) is int and 0 <= level <= 100 else None
    sample = sensors.get("seed_dfan")
    stamp = sensors.get("seed_sample_time")
    if type(sample) is int and type(stamp) is int and (
        mqtt is None or type(reported_at) is not int or stamp >= reported_at + FAN_SAMPLE_GRACE_SECONDS
    ):
        return sample
    return mqtt


def stage_name(state: int) -> str | None:
    """Map confirmed application stage codes without inferring active hardware."""
    return STAGES[state] if type(state) is int and 0 <= state < len(STAGES) else None


def pump_mode_name(raw: object) -> str | None:
    """Map the firmware pumpMode code to the app's irrigation mode label."""
    return PUMP_MODES.get(raw) if type(raw) is int else None


def pump_running(seed: Mapping[str, object]) -> bool | None:
    """Live water pump state from reported wtpumpLv, whatever the reason the pump runs.

    Captured: 0 idle and 100 running, both for irrigation (Quick Irrigation, scheduled runs) and for
    circulation while the heater runs (15 s on every minute), so a running pump does not mean irrigating.
    """
    level = seed.get("wtpumpLv")
    return level > 0 if type(level) is int and 0 <= level <= 100 else None


def heating_circulation(seed: Mapping[str, object]) -> bool | None:
    """Whether the pump runs while the heater heats, when circulation pulses happen (captured while heaterLv > 0).

    It reports overlap, not cause: an irrigation run during heating reads true as well.
    """
    running = pump_running(seed)
    heater = seed.get("heaterLv")
    if running is None or type(heater) is not int or heater < 0:
        return None
    return running and heater > 0


def low_water(seed: Mapping[str, object]) -> bool | None:
    """Reported lackWater (captured: set when a pump run finds the tank empty, reset when the next run starts)."""
    raw = seed.get("lackWater")
    return raw > 0 if type(raw) is int and raw >= 0 else None


_LIGHT_SCHEDULE = ("lgtLv", "lgtOnTime", "lgtOnDur")
_CUSTOM_SCHEDULE = ("pumpOnTime", "pumpDailyRuns")


def stage_setting_applies(stage: object, key: str) -> bool:
    """Whether a stage recipe setting is in use, from that stage's own reported switches.

    Light settings need the stage's light on; irrigation mode needs irrigation on; start time and runs per day
    belong to the Custom Schedule mode. Missing or unknown switches count as in use, so nothing hides on
    incomplete data.
    """
    if not isinstance(stage, Mapping):
        return True
    if key in _LIGHT_SCHEDULE:
        return stage.get("lgtEn") != 0
    if key == "pumpMode":
        return stage.get("pumpEn") != 0
    if key in _CUSTOM_SCHEDULE:
        return stage.get("pumpEn") != 0 and stage.get("pumpMode") != 1
    return True


def reported_seed(coordinator: object, device_id: str) -> Mapping[str, object]:
    """Read only the reported seed subtree, never a desired acknowledgement."""
    from .entity_helpers import shadow_slice

    seed = shadow_slice(coordinator, device_id, "reported_supported").get("seed")  # type: ignore[arg-type]
    return seed if isinstance(seed, Mapping) else {}


def fan_reported_at(coordinator: object, device_id: str) -> int | None:
    """AWS time of the last genuine MQTT dfanLv report the coordinator accepted."""
    data = getattr(coordinator, "data", None)
    shadows = data.get("shadows") if isinstance(data, Mapping) else None
    shadow = shadows.get(device_id) if isinstance(shadows, Mapping) else None
    stamp = shadow.get("seed_fan_reported_at") if isinstance(shadow, Mapping) else None
    return stamp if type(stamp) is int else None


def command(path: tuple[str, ...], value: int) -> dict[str, object]:
    """Build a single allowlisted VSSBS40 desired update, without retries."""
    if type(value) is not int:
        raise ValueError("VSeed settings require integer protocol values")
    if path == ("state",):
        if not 0 <= value <= 3:
            raise ValueError("Unsupported VSeed stage")
        seed: dict[str, object] = {"state": value}
    elif path == ("quickAct", "waterTime"):
        if value not in (0, 600):
            raise ValueError("Quick Irrigation only supports 600 seconds or stop")
        seed = {"quickAct": {"waterTime": value}}
    elif len(path) == 2 and path[0] in ("stage1", "stage2", "stage3") and path[1] in SETTING_LIMITS:
        low, high, step = SETTING_LIMITS[path[1]]
        if not low <= value <= high or value % step:
            raise ValueError("VSeed setting out of supported range")
        seed = {path[0]: {path[1]: value}}
    else:
        raise ValueError("Unsupported VSeed command path")
    return {"state": {"desired": {"seed": seed}}}
