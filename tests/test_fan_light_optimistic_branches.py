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

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from tests.fakes import FakeFanSyncClient
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry


class BranchClient(FakeFanSyncClient):
    def __init__(self) -> None:
        super().__init__()
        # Fan on 20%, forward, normal; light off
        self.status = {"H00": 1, "H02": 20, "H06": 0, "H01": 0, "H0B": 0, "H0C": 0}
        self.device_ids = ["dev"]
        self.device_id = "dev"
        self._cb: Callable[[str, dict[str, Any]], None] | None = None

    async def async_connect(self) -> None:
        return None

    async def async_disconnect(self) -> None:
        return None

    async def async_get_status(self, device_id: str | None = None) -> dict[str, Any]:
        return dict(self.status)

    async def async_set(self, data: dict[str, int], *, device_id: str | None = None) -> None:
        # Immediate confirmation path
        self.status.update(data)
        if self._cb:
            self._cb(self.device_id, dict(self.status))

    def set_status_callback(self, cb: Callable[[str, dict[str, Any]], None]) -> None:
        self._cb = cb


async def setup(hass: HomeAssistant, client: BranchClient) -> None:
    entry = MockConfigEntry(
        domain="fansync",
        title="FanSync",
        data={"email": "u@e.com", "password": "p", "verify_ssl": True},
        unique_id="branches",
    )
    entry.add_to_hass(hass)
    with patch("custom_components.fansync.FanSyncClient", return_value=client):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def test_fan_turn_on_with_percentage_and_preset(hass: HomeAssistant) -> None:
    client = BranchClient()
    client.status.update({"H00": 0})  # start off
    await setup(hass, client)

    await hass.services.async_call(
        "fan",
        "turn_on",
        {"entity_id": "fan.fansync_fan", "percentage": 55, "preset_mode": "fresh_air"},
        blocking=True,
    )
    state = hass.states.get("fan.fansync_fan")
    assert state.state == "on"
    assert state.attributes.get("percentage") == 55
    assert state.attributes.get("preset_mode") == "fresh_air"


async def test_fan_turn_off_success(hass: HomeAssistant) -> None:
    client = BranchClient()
    await setup(hass, client)

    await hass.services.async_call(
        "fan", "turn_off", {"entity_id": "fan.fansync_fan"}, blocking=True
    )
    state = hass.states.get("fan.fansync_fan")
    assert state.state == "off"


async def test_fan_set_direction_success(hass: HomeAssistant) -> None:
    client = BranchClient()
    await setup(hass, client)

    await hass.services.async_call(
        "fan",
        "set_direction",
        {"entity_id": "fan.fansync_fan", "direction": "reverse"},
        blocking=True,
    )
    state = hass.states.get("fan.fansync_fan")
    assert state.attributes.get("direction") == "reverse"


async def test_fan_set_preset_mode_success(hass: HomeAssistant) -> None:
    client = BranchClient()
    await setup(hass, client)

    await hass.services.async_call(
        "fan",
        "set_preset_mode",
        {"entity_id": "fan.fansync_fan", "preset_mode": "fresh_air"},
        blocking=True,
    )
    state = hass.states.get("fan.fansync_fan")
    assert state.attributes.get("preset_mode") == "fresh_air"


async def test_light_turn_on_without_brightness(hass: HomeAssistant) -> None:
    client = BranchClient()
    await setup(hass, client)

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": "light.fansync_light"}, blocking=True
    )
    state = hass.states.get("light.fansync_light")
    assert state.state == "on"


async def test_light_turn_off_success(hass: HomeAssistant) -> None:
    client = BranchClient()
    client.status.update({"H0B": 1, "H0C": 50})
    await setup(hass, client)

    await hass.services.async_call(
        "light", "turn_off", {"entity_id": "light.fansync_light"}, blocking=True
    )
    state = hass.states.get("light.fansync_light")
    assert state.state == "off"
