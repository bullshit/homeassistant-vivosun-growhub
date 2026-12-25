"""Shared entity helper utilities for Vivosun GrowHub platforms."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, cast

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import ChildDeviceInfo, DeviceInfo

from .const import DOMAIN
from .shadow import cfan_shadow_to_percentage, dfan_shadow_to_percentage
from .vseed import STAGES

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

    from .coordinator import VivosunCoordinator


def build_device_info(coordinator: VivosunCoordinator, device_id: str) -> DeviceInfo:
    """Build a device registry descriptor for a specific Vivosun device."""
    device = coordinator.get_device(device_id)
    if device is None:
        device = coordinator.device
    return DeviceInfo(
        identifiers={(DOMAIN, device.device_id)},
        name=device.name,
        manufacturer="VIVOSUN",
        model=device.model,
    )


def seed_stage_identifier(device_id: str, phase: int) -> str:
    """Stable registry identity for one VSeed growth stage, distinct from any cloud device id."""
    return f"{device_id}:stage{phase}"


def seed_stage_parent_id(
    hass: HomeAssistant, entry: ConfigEntry, coordinator: VivosunCoordinator, device_id: str
) -> str:
    """Registry id of the physical VSeed, registered first because stage child devices need it."""
    registry = dr.async_get(hass)
    row = registry.async_get_device_by_identifier((DOMAIN, device_id), entry.entry_id)
    if row is None:
        device = coordinator.get_device(device_id) or coordinator.device
        row = registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, device_id)},
            name=device.name, manufacturer="VIVOSUN", model=device.model,
        )
    return row.id


def seed_stage_device_info(parent_device_id: str, device_id: str, phase: int) -> ChildDeviceInfo:
    """One child device per stage recipe; HA prefixes entity names with the VSeed's own (user) name."""
    if phase not in (1, 2, 3):
        raise ValueError("Unsupported VSeed stage")
    return ChildDeviceInfo(
        identifiers={(DOMAIN, seed_stage_identifier(device_id, phase))},
        name=STAGES[phase],
        parent_device_id=parent_device_id,
    )


def control_attributes(state: Mapping[str, object], primary: str) -> dict[str, object]:
    basis = state.get("vpd")
    if type(basis) is not int or basis not in (0, 1):
        return {}
    if basis == 0:
        return {"control_basis": primary}
    attrs: dict[str, object] = {"control_basis": "vpd"}
    target = state.get("target_vpd")
    if type(target) is int and 0 <= target <= 2000:
        attrs["target_vpd_kpa"] = target / 100
    return attrs


def is_entity_available(coordinator: VivosunCoordinator, device_id: str) -> bool:
    """Return availability based on MQTT state and per-device shadow connectivity."""
    if not coordinator.is_mqtt_connected:
        return False
    device = coordinator.get_device(device_id)
    if device is None or device.mqtt_route is None:
        return False

    data = coordinator.data
    if not isinstance(data, Mapping):
        return True

    shadows = data.get("shadows")
    if not isinstance(shadows, Mapping):
        return True

    device_shadow = shadows.get(device_id)
    if not isinstance(device_shadow, Mapping):
        return True

    connection = device_shadow.get("connection")
    if not isinstance(connection, Mapping):
        return True

    connected = connection.get("connected")
    if connected is None:
        return True
    return bool(connected)


def shadow_slice(coordinator: VivosunCoordinator, device_id: str, key: str) -> Mapping[str, object]:
    """Extract a shadow sub-key for a specific device."""
    data = coordinator.data
    if not isinstance(data, Mapping):
        return {}

    shadows = data.get("shadows")
    if not isinstance(shadows, Mapping):
        return {}

    device_shadow = shadows.get(device_id)
    if not isinstance(device_shadow, Mapping):
        return {}

    value = device_shadow.get(key)
    if not isinstance(value, Mapping):
        return {}

    return cast("Mapping[str, object]", value)


def sensor_slice(coordinator: VivosunCoordinator, device_id: str) -> Mapping[str, object]:
    """Extract sensor state for a specific device."""
    data = coordinator.data
    if not isinstance(data, Mapping):
        return {}

    sensors = data.get("sensors")
    if not isinstance(sensors, Mapping):
        return {}

    device_sensors = sensors.get(device_id)
    if not isinstance(device_sensors, Mapping):
        return {}

    return cast("Mapping[str, object]", device_sensors)


def cycle_attributes(channel: str, state: Mapping[str, object]) -> dict[str, object]:
    """Display reported stored targets, never the current output or schedule phase."""
    raw = state.get("cycle")
    if not isinstance(raw, Mapping):
        return {}
    values: dict[str, object] = {}
    for wire, label in (("onDur", "on_minutes"), ("offDur", "off_minutes")):
        seconds = raw.get(wire)
        if type(seconds) is int and seconds >= 0 and seconds % 60 == 0:
            values[label] = seconds // 60
    if channel == "light":
        for wire, label in (("lv", "on_brightness_percent"), ("spec", "on_spectrum")):
            value = raw.get(wire)
            if type(value) is int and 0 <= value <= 100:
                values[label] = value
        rate = raw.get("rate")
        if type(rate) is int and rate in (0, 600):
            values["sunrise_sunset_enabled"] = rate == 600
    else:
        convert = cfan_shadow_to_percentage if channel == "cFan" else dfan_shadow_to_percentage
        for wire, label in (("lvOn", "on_speed_percent"), ("lvOff", "off_speed_percent")):
            value = raw.get(wire)
            if type(value) is int and 0 <= value <= 100:
                speed = convert(value)
                if speed is not None:
                    values[label] = speed
    return {"cycle_settings": values} if values else {}
