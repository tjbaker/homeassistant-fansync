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

from custom_components.fansync.client import FanSyncClient
from typing import cast
from pytest_homeassistant.common import MockConfigEntry
from tests.fakes import FakeFanSyncClient
import logging
from unittest.mock import AsyncMock

from homeassistant.core import HomeAssistant
import pytest

from custom_components.fansync.coordinator import FanSyncCoordinator


class DummyClient(FakeFanSyncClient):
    def __init__(self) -> None:
        super().__init__()
        self.device_id = "dev"
        self.device_ids: list[str] = []  # single-device path
        self.get_status = AsyncMock()
        self.async_get_status = self.get_status


async def test_poll_logs_mismatch_single_device(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, mock_config_entry: MockConfigEntry
) -> None:
    caplog.set_level(logging.DEBUG)
    client = DummyClient()
    coord = FanSyncCoordinator(hass, cast(FanSyncClient, client), mock_config_entry)

    # Seed current data with one value
    coord.async_set_updated_data({"dev": {"H02": 20}})
    # Next poll returns different value
    client.get_status.return_value = {"H02": 33}

    result = await coord._async_update_data()

    assert result == {"dev": {"H02": 33}}
    msgs = [r.getMessage() for r in caplog.records]
    assert any("poll sync start" in m for m in msgs)
    assert any("poll mismatch d=dev" in m for m in msgs)
    assert any("poll sync done devices=1" in m for m in msgs)


async def test_first_poll_records_no_mismatch(
    hass: HomeAssistant, patch_client: FakeFanSyncClient, mock_config_entry: MockConfigEntry
) -> None:
    """The first read of a device has nothing to disagree with.

    Comparing it to an empty status listed every register as a mismatch in a
    diagnostics download taken in the first minute after setup.
    """
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    coordinator = mock_config_entry.runtime_data["coordinator"]

    diag = coordinator.diagnostics_data()
    assert diag["last_poll_mismatch_keys"] == {}
    assert [entry["mismatch_keys"] for entry in diag["last_poll_mismatch_history"]] == [{}]

    # A later poll that does differ is still recorded.
    patch_client.status = {**patch_client.status, "H02": 77}
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.diagnostics_data()["last_poll_mismatch_keys"] == {
        patch_client.device_id: ["H02"]
    }
