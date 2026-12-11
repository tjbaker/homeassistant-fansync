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

"""What setup leaves behind across reloads, and how it polls an empty account."""

from typing import cast

from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.fansync.client import FanSyncClient
from custom_components.fansync.coordinator import FanSyncCoordinator
from tests.fakes import FakeFanSyncClient


async def test_reload_does_not_stack_options_listeners(
    hass: HomeAssistant, patch_client: FakeFanSyncClient, mock_config_entry: MockConfigEntry
) -> None:
    """The entry object outlives a reload, so each setup must remove its listener.

    A listener left behind keeps acting on a disconnected client, and sends its
    own stale idea of which fans have no light.
    """
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert len(mock_config_entry.update_listeners) == 1

    for _ in range(2):
        assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert len(mock_config_entry.update_listeners) == 1

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.update_listeners == []


async def test_poll_with_no_devices_reads_nothing(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """An account that lists no fans is an empty result, not a failed update."""
    client = FakeFanSyncClient()
    client.device_id = ""
    client.device_ids = []
    assert client.device_ids == []
    coordinator = FanSyncCoordinator(hass, cast(FanSyncClient, client), mock_config_entry)

    assert await coordinator._async_update_data() == {}
    assert coordinator.diagnostics_data()["last_update_device_count"] == 0
