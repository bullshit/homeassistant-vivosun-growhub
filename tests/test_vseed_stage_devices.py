"""VSeed stage recipes on per-stage child devices in the real Home Assistant registries."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, cast

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import EntityPlatform, current_platform
from pytest_homeassistant.common import MockConfigEntry

from custom_components.vivosun_growhub import number, select, switch, time
from custom_components.vivosun_growhub.const import DOMAIN
from custom_components.vivosun_growhub.coordinator import VivosunCoordinator
from custom_components.vivosun_growhub.models import DeviceInfo, MqttRoute, RuntimeData

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity import Entity


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    coordinator = VivosunCoordinator(hass, cast("object", None), email="synthetic@example.invalid", password="test")
    seed = DeviceInfo("seed-1", "VSSBS40", MqttRoute("vivosun-VSSBS40-seed-1", "topic/seed-1"),
                      "VSeed S40", True, 0, "vseed")
    coordinator._devices = [seed]
    coordinator._all_devices = [seed]
    coordinator.data = coordinator._build_state_snapshot()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = RuntimeData(entry_id=entry.entry_id, coordinator=coordinator)
    for module, domain in ((number, "number"), (switch, "switch"), (select, "select"), (time, "time")):
        platform = EntityPlatform(
            hass=hass, logger=logging.getLogger(__name__), domain=domain, platform_name=DOMAIN,
            platform=None, scan_interval=timedelta(minutes=5), entity_namespace=None,
        )
        platform.config_entry = entry

        def add_entities(entities: list[Entity], platform: EntityPlatform = platform) -> None:
            hass.async_create_task(platform.async_add_entities(entities))

        token = current_platform.set(platform)
        try:
            await module.async_setup_entry(hass, entry, add_entities)
        finally:
            current_platform.reset(token)
    await hass.async_block_till_done()


async def test_stage_settings_move_to_child_devices_named_after_the_vseed(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="Account", data={})
    entry.add_to_hass(hass)
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    # An existing install: the VSeed renamed by the user and a stage setting still on the VSeed itself.
    parent = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "seed-1")}, name="VSeed S40",
    )
    devices.async_update_device(parent.id, name_by_user="Tango18 VSeed S40")
    existing = entities.async_get_or_create(
        "number", DOMAIN, "vivosun_growhub_seed-1_seed_stage2_tTemp",
        config_entry=entry, device_id=parent.id, suggested_object_id="tango18_vseed_s40_rooting_root_temperature",
    )

    await _setup(hass, entry)

    stages = {
        stage: devices.async_get_child_device_by_identifier((DOMAIN, f"seed-1:stage{phase}"), entry.entry_id)
        for phase, stage in ((1, "Germination"), (2, "Rooting"), (3, "Seedling"))
    }
    for stage, device in stages.items():
        assert isinstance(device, dr.ChildDeviceEntry)
        assert (device.name, device.parent_device_id) == (stage, parent.id)
    rooting = stages["Rooting"]
    assert rooting is not None

    moved = entities.async_get(existing.entity_id)
    assert moved is not None
    assert (moved.entity_id, moved.device_id) == ("number.tango18_vseed_s40_rooting_root_temperature", rooting.id)
    # HA's computed name (new UI, search, new entity ids) follows the VSeed's own, user-set name;
    # the legacy friendly_name only joins the child device and entity names.
    assert er.async_get_full_entity_name(hass, moved) == "Tango18 VSeed S40 Rooting Root Temperature"
    state = hass.states.get(moved.entity_id)
    assert state is not None and state.name == "Rooting Root Temperature"

    light = entities.async_get_entity_id("switch", DOMAIN, "vivosun_growhub_seed-1_seed_stage2_lgtEn")
    assert light is not None
    light_entry = entities.async_get(light)
    assert light_entry is not None and light_entry.device_id == rooting.id
    assert er.async_get_full_entity_name(hass, light_entry) == "Tango18 VSeed S40 Rooting Light Enabled"
    for domain, unique_id in (("time", "seed_stage2_lgtOnTime"), ("time", "seed_stage2_pumpOnTime"),
                              ("select", "seed_stage2_pumpMode")):
        entity_id = entities.async_get_entity_id(domain, DOMAIN, f"vivosun_growhub_seed-1_{unique_id}")
        row = entities.async_get(entity_id) if entity_id else None
        assert row is not None and row.device_id == rooting.id, unique_id
    stage = entities.async_get_entity_id("select", DOMAIN, "vivosun_growhub_seed-1_seed_stage")
    stage_row = entities.async_get(stage) if stage else None
    assert stage_row is not None and stage_row.device_id == parent.id
    # Operated controls stay on the VSeed.
    quick = entities.async_get_entity_id("switch", DOMAIN, "vivosun_growhub_seed-1_seed_quick_irrigation")
    quick_entry = entities.async_get(quick) if quick else None
    assert quick_entry is not None and quick_entry.device_id == parent.id


async def test_stage_devices_register_the_vseed_first_on_a_fresh_install(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="Account", data={})
    entry.add_to_hass(hass)
    await _setup(hass, entry)
    devices = dr.async_get(hass)
    parent = devices.async_get_device_by_identifier((DOMAIN, "seed-1"), entry.entry_id)
    child = devices.async_get_child_device_by_identifier((DOMAIN, "seed-1:stage3"), entry.entry_id)
    assert parent is not None and isinstance(child, dr.ChildDeviceEntry)
    assert child.parent_device_id == parent.id
    entity_id = er.async_get(hass).async_get_entity_id("number", DOMAIN, "vivosun_growhub_seed-1_seed_stage3_lgtOnDur")
    assert entity_id == "number.vseed_s40_seedling_light_duration"
