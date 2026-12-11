# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2025 Trevor Baker, all rights reserved.
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#   http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Entities that depend on what a device reports must not need a reload.

Setup continues when the first status read fails. The Home Away switch, the
Error sensor and the Light were created only from the status available at that
moment, so a lost first read left them missing until the entry was reloaded.
"""

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

DOMAIN = "fansync"
DEVICE = "test-device"
FULL_STATUS = {"H00": 1, "H02": 41, "H06": 0, "H01": 0, "H0B": 1, "H0C": 50, "H0D": 0, "H0E": 0}
LATE = [("light", "light"), ("switch", "home_away"), ("sensor", "error")]


async def _setup(hass: HomeAssistant, unique_id: str) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="FanSync",
        data={"email": "u@e.com", "password": "p", "verify_ssl": False},
        unique_id=unique_id,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _entity_or_none(hass: HomeAssistant, platform: str, suffix: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{DOMAIN}_{DEVICE}_{suffix}")


def _entity(hass: HomeAssistant, platform: str, suffix: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{DOMAIN}_{DEVICE}_{suffix}"
    )
    assert entity_id is not None, "entity was not created"
    return entity_id


def _cloud_down(mock_client: Any) -> dict[str, bool]:
    """Make status reads fail until the returned switch is turned off."""
    switch = {"down": True}
    working = mock_client.async_get_status

    async def _get(device_id: str | None = None) -> dict[str, int]:
        if switch["down"]:
            raise RuntimeError("cloud hiccup")
        return await working(device_id)

    mock_client.async_get_status = _get
    return switch


async def test_entities_appear_after_a_failed_first_read(
    hass: HomeAssistant, mock_client: Any, patch_client: Any
) -> None:
    mock_client.status = dict(FULL_STATUS)
    cloud = _cloud_down(mock_client)
    entry = await _setup(hass, "late-poll")

    assert _entity(hass, "fan", "fan") is not None
    for platform, suffix in LATE:
        assert _entity_or_none(hass, platform, suffix) is None

    cloud["down"] = False
    await entry.runtime_data["coordinator"].async_refresh()
    await hass.async_block_till_done()

    for platform, suffix in LATE:
        entity_id = _entity(hass, platform, suffix)
        assert entity_id is not None, f"{platform} {suffix} still missing"
        assert hass.states.get(entity_id) is not None
    assert hass.states.get(_entity(hass, "switch", "home_away")).state == "off"
    assert hass.states.get(_entity(hass, "sensor", "error")).state == "none"
    assert hass.states.get(_entity(hass, "light", "light")).state == "on"


async def test_entities_appear_when_a_push_first_carries_the_register(
    hass: HomeAssistant, mock_client: Any, patch_client: Any
) -> None:
    mock_client.status = {"H00": 1, "H02": 41, "H06": 0, "H01": 0}
    await _setup(hass, "late-push")
    for platform, suffix in LATE:
        assert _entity_or_none(hass, platform, suffix) is None

    mock_client.push_status(DEVICE, {"H0D": 1})
    await hass.async_block_till_done()

    home_away = _entity(hass, "switch", "home_away")
    assert home_away is not None
    assert hass.states.get(home_away).state == "on"
    # Registers the device still has not reported create nothing.
    assert _entity_or_none(hass, "sensor", "error") is None
    assert _entity_or_none(hass, "light", "light") is None


async def test_each_entity_is_added_once(
    hass: HomeAssistant, mock_client: Any, patch_client: Any
) -> None:
    mock_client.status = dict(FULL_STATUS)
    entry = await _setup(hass, "late-once")
    registry = er.async_get(hass)
    before = sorted(
        e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    )

    coordinator = entry.runtime_data["coordinator"]
    for _ in range(3):
        await coordinator.async_refresh()
        mock_client.push_status(DEVICE, {"H0D": 0, "H0E": 0, "H0B": 1})
        await hass.async_block_till_done()

    after = sorted(e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id))
    assert after == before


async def test_a_lightless_fan_gets_no_late_light(
    hass: HomeAssistant, mock_client: Any, patch_client: Any
) -> None:
    mock_client.status = dict(FULL_STATUS)
    cloud = _cloud_down(mock_client)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="FanSync",
        data={"email": "u@e.com", "password": "p", "verify_ssl": False},
        options={"lightless_devices": [DEVICE]},
        unique_id="late-lightless",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    cloud["down"] = False
    await entry.runtime_data["coordinator"].async_refresh()
    await hass.async_block_till_done()

    assert _entity_or_none(hass, "light", "light") is None
    assert _entity(hass, "switch", "home_away") is not None
