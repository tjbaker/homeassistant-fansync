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

"""Per-fan "Light installed" configuration switch.

The lightless option used to live only in the integration's Configure form,
which is hard to find. The switch surfaces it on each fan's device page and
writes the same option, so the two stay in sync.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from tests.fakes import FakeFanSyncClient
from unittest.mock import patch

import pytest
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.fansync.const import OPTION_LIGHTLESS_DEVICES


class MetaLightClient(FakeFanSyncClient):
    def __init__(self, device_ids: list[str], metadata: dict[str, dict] | None = None) -> None:
        super().__init__()
        self.device_ids = list(device_ids)
        self.device_id = device_ids[0]
        self._metadata = metadata or {}
        self.status_by_id = {
            d: {"H00": 1, "H02": 20, "H06": 0, "H01": 0, "H0B": 1, "H0C": 50} for d in device_ids
        }

    async def async_connect(self) -> None:
        return None

    async def async_disconnect(self) -> None:
        return None

    async def async_get_status(self, device_id: str | None = None) -> dict[str, Any]:
        return dict(self.status_by_id.get(device_id or self.device_ids[0], {}))

    async def async_set(self, data: dict[str, int], *, device_id: str | None = None) -> None:
        self.status_by_id.get(device_id or self.device_id, {}).update(data)

    def set_status_callback(self, cb: Callable[[str, dict[str, Any]], None]) -> None:
        self._cb = cb

    def device_metadata(self, device_id: str) -> dict:
        return self._metadata.get(device_id, {})


async def _setup(hass: HomeAssistant, client: MetaLightClient, options: dict) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain="fansync",
        title="FanSync",
        data={"email": "u@e.com", "password": "p", "verify_ssl": True},
        options=options,
        unique_id="light-installed-switch",
    )
    entry.add_to_hass(hass)
    with patch("custom_components.fansync.FanSyncClient", return_value=client):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def _entity_id_or_none(hass: HomeAssistant, domain: str, device_id: str, suffix: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        domain, "fansync", f"fansync_{device_id}_{suffix}"
    )


def _entity_id(hass: HomeAssistant, domain: str, device_id: str, suffix: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        domain, "fansync", f"fansync_{device_id}_{suffix}"
    )
    assert entity_id is not None, "entity was not created"
    return entity_id


async def _call(hass: HomeAssistant, service: str, entity_id: str, client: Any) -> None:
    with patch("custom_components.fansync.FanSyncClient", return_value=client):
        await hass.services.async_call("switch", service, {"entity_id": entity_id}, blocking=True)
        await hass.async_block_till_done()


async def test_switch_exists_per_fan_as_config_entity_and_defaults_on(hass: HomeAssistant) -> None:
    client = MetaLightClient(["dev1", "dev2"])
    await _setup(hass, client, options={})

    for did in ("dev1", "dev2"):
        entity_id = _entity_id(hass, "switch", did, "light_installed")
        assert entity_id is not None
        entry = er.async_get(hass).async_get(entity_id)
        assert entry is not None and entry.entity_category == EntityCategory.CONFIG
        assert hass.states.get(entity_id).state == "on"
        assert _entity_id(hass, "light", did, "light") is not None


async def test_turning_off_hides_that_fans_light_only(hass: HomeAssistant) -> None:
    client = MetaLightClient(["dev1", "dev2"])
    entry = await _setup(hass, client, options={})

    await _call(hass, "turn_off", _entity_id(hass, "switch", "dev1", "light_installed"), client)

    assert entry.options[OPTION_LIGHTLESS_DEVICES] == ["dev1"]
    assert hass.states.get(_entity_id(hass, "switch", "dev1", "light_installed")).state == "off"
    assert hass.states.get(_entity_id(hass, "switch", "dev2", "light_installed")).state == "on"
    assert _entity_id_or_none(hass, "light", "dev1", "light") is None
    assert _entity_id(hass, "light", "dev2", "light") is not None


async def test_turning_on_restores_the_light(hass: HomeAssistant) -> None:
    client = MetaLightClient(["dev1"])
    entry = await _setup(hass, client, options={OPTION_LIGHTLESS_DEVICES: ["dev1"]})
    switch = _entity_id(hass, "switch", "dev1", "light_installed")
    assert hass.states.get(switch).state == "off"
    assert _entity_id_or_none(hass, "light", "dev1", "light") is None

    await _call(hass, "turn_on", switch, client)

    assert entry.options[OPTION_LIGHTLESS_DEVICES] == []
    assert hass.states.get(switch).state == "on"
    assert _entity_id(hass, "light", "dev1", "light") is not None


async def test_cloud_flagged_fan_is_off_and_cannot_be_turned_on(hass: HomeAssistant) -> None:
    client = MetaLightClient(["dev1"], metadata={"dev1": {"properties": {"hideLightDimmer": True}}})
    entry = await _setup(hass, client, options={})
    switch = _entity_id(hass, "switch", "dev1", "light_installed")
    assert hass.states.get(switch).state == "off"

    with pytest.raises(HomeAssistantError) as raised:
        await _call(hass, "turn_on", switch, client)
    assert raised.value.translation_key == "light_hidden_by_app"
    # turning off a cloud-flagged fan records nothing; the flag already hides it
    await _call(hass, "turn_off", switch, client)
    assert OPTION_LIGHTLESS_DEVICES not in entry.options


async def test_toggle_does_not_reload_entry_or_disturb_the_fan(hass: HomeAssistant) -> None:
    """Hiding and restoring the light happens in place: no reload, fan stays on."""
    client = MetaLightClient(["dev1"])
    entry = await _setup(hass, client, options={})
    fan = _entity_id(hass, "fan", "dev1", "fan")
    switch = _entity_id(hass, "switch", "dev1", "light_installed")
    assert hass.states.get(fan).state == "on"

    seen: list[str] = []
    hass.bus.async_listen(
        "state_changed",
        lambda ev: (
            seen.append(ev.data["new_state"].state)
            if ev.data["entity_id"] == fan and ev.data["new_state"] is not None
            else None
        ),
    )

    with patch.object(hass.config_entries, "async_reload") as reload:
        await _call(hass, "turn_off", switch, client)
        assert _entity_id_or_none(hass, "light", "dev1", "light") is None
        assert hass.states.get("light.fansync_light") is None
        assert hass.states.get(switch).state == "off"

        await _call(hass, "turn_on", switch, client)
        assert _entity_id(hass, "light", "dev1", "light") is not None
        assert hass.states.get(switch).state == "on"
        reload.assert_not_called()

    assert entry.state.name == "LOADED"
    assert hass.states.get(fan).state == "on"
    assert "unavailable" not in seen


async def test_configure_form_path_is_also_in_place(hass: HomeAssistant) -> None:
    """Writing the option directly (what the Configure form does) behaves the same."""
    client = MetaLightClient(["dev1", "dev2"])
    entry = await _setup(hass, client, options={})

    with patch.object(hass.config_entries, "async_reload") as reload:
        hass.config_entries.async_update_entry(
            entry, options={OPTION_LIGHTLESS_DEVICES: ["dev1", "dev2"]}
        )
        await hass.async_block_till_done()
        assert _entity_id_or_none(hass, "light", "dev1", "light") is None
        assert _entity_id_or_none(hass, "light", "dev2", "light") is None
        for did in ("dev1", "dev2"):
            assert (
                hass.states.get(_entity_id(hass, "switch", did, "light_installed")).state == "off"
            )

        hass.config_entries.async_update_entry(entry, options={OPTION_LIGHTLESS_DEVICES: ["dev2"]})
        await hass.async_block_till_done()
        assert _entity_id(hass, "light", "dev1", "light") is not None
        assert _entity_id_or_none(hass, "light", "dev2", "light") is None
        reload.assert_not_called()
