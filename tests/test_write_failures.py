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

"""A write the cloud never acknowledged must not leave its value on screen.

Only RuntimeError used to revert. A TimeoutError kept the requested state in
the coordinator cache with no guard-expiry timer behind it, so a fan that was
still running showed as off until the next poll, or for good with polling off.
"""

from typing import Any

import httpx
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

DOMAIN = "fansync"
DEVICE = "test-device"


async def _setup(hass: HomeAssistant, unique_id: str) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="FanSync",
        data={"email": "u@e.com", "password": "p", "verify_ssl": False},
        # No fallback polling: nothing but the entity itself can correct the state.
        options={"fallback_poll_seconds": 0},
        unique_id=unique_id,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _fan(hass: HomeAssistant) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("fan", DOMAIN, f"{DOMAIN}_{DEVICE}_fan")
    assert entity_id is not None
    return entity_id


def _failing_set(mock_client: Any, error: Exception) -> None:
    async def _set(data: dict[str, int], *, device_id: str | None = None) -> None:
        raise error

    mock_client.async_set = _set


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        (TimeoutError("no ack"), "write_timeout"),
        (RuntimeError("WebSocket closed while sending"), "write_failed"),
        (OSError("network down"), "write_failed"),
        (httpx.ConnectError("refused"), "write_failed"),
    ],
)
async def test_failed_write_shows_the_device_state_again(
    hass: HomeAssistant,
    mock_client: Any,
    patch_client: Any,
    error: Exception,
    translation_key: str,
) -> None:
    mock_client.status = {"H00": 1, "H02": 41, "H06": 0, "H01": 0}
    entry = await _setup(hass, f"write-fail-{type(error).__name__}")
    fan = _fan(hass)
    assert hass.states.get(fan).state == "on"
    _failing_set(mock_client, error)

    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call("fan", "turn_off", {"entity_id": fan}, blocking=True)
    await hass.async_block_till_done()

    assert raised.value.translation_key == translation_key
    assert raised.value.__cause__ is error
    assert hass.states.get(fan).state == "on"
    assert entry.runtime_data["coordinator"].data[DEVICE]["H00"] == 1


async def test_failed_write_keeps_a_push_that_arrived_while_it_waited(
    hass: HomeAssistant, mock_client: Any, patch_client: Any
) -> None:
    """The revert restores the written registers, not a snapshot from before the write."""
    mock_client.status = {"H00": 1, "H02": 41, "H06": 0, "H01": 0}
    await _setup(hass, "write-fail-push")
    fan = _fan(hass)

    async def _set(data: dict[str, int], *, device_id: str | None = None) -> None:
        # Someone reverses the fan from the wall control while the write waits.
        mock_client._status_callback(DEVICE, {"H06": 1})
        await hass.async_block_till_done()
        raise TimeoutError("no ack")

    mock_client.async_set = _set

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "fan", "set_percentage", {"entity_id": fan, "percentage": 80}, blocking=True
        )
    await hass.async_block_till_done()

    state = hass.states.get(fan)
    assert state.attributes["percentage"] == 41
    assert state.attributes["direction"] == "reverse"
