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

from typing import Any
from tests.fakes import FakeFanSyncClient
from unittest.mock import Mock, patch

import httpx2
from homeassistant import data_entry_flow
from homeassistant.core import HomeAssistant


async def test_config_flow_cannot_connect(hass: HomeAssistant) -> None:
    # Start the config flow via Home Assistant to get a mutable context
    result = await hass.config_entries.flow.async_init("fansync", context={"source": "user"})
    assert result["type"] == data_entry_flow.FlowResultType.FORM

    # Test generic connection error
    with patch(
        "custom_components.fansync.config_flow.FanSyncClient.async_connect",
        side_effect=httpx2.ConnectError("Connection refused"),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"email": "e", "password": "p", "verify_ssl": True},
        )

    assert result2["type"] == data_entry_flow.FlowResultType.FORM
    assert result2["errors"].get("base") == "cannot_connect"


async def test_config_flow_ws_timeout_maps_ws_timeout(hass: HomeAssistant) -> None:
    # Start the config flow via Home Assistant to get a mutable context
    result = await hass.config_entries.flow.async_init("fansync", context={"source": "user"})
    assert result["type"] == data_entry_flow.FlowResultType.FORM

    with patch(
        "custom_components.fansync.config_flow.FanSyncClient.async_connect",
        side_effect=TimeoutError("Connection timed out"),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"email": "e", "password": "p", "verify_ssl": True},
        )

    assert result2["type"] == data_entry_flow.FlowResultType.FORM
    # Now returns ws_timeout with diagnostics instead of generic cannot_connect
    assert result2["errors"].get("base") == "ws_timeout"
    # Verify description_placeholders are included (may be N/A if no timing available)
    assert "description_placeholders" in result2


async def test_config_flow_invalid_auth(hass: HomeAssistant) -> None:
    # Start the config flow
    result = await hass.config_entries.flow.async_init("fansync", context={"source": "user"})
    assert result["type"] == data_entry_flow.FlowResultType.FORM

    # Test authentication error
    mock_response = Mock(status_code=401)
    mock_request = Mock(spec=httpx2.Request)
    with patch(
        "custom_components.fansync.config_flow.FanSyncClient.async_connect",
        side_effect=httpx2.HTTPStatusError(
            "Unauthorized", request=mock_request, response=mock_response
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"email": "bad@email.com", "password": "wrongpass", "verify_ssl": True},
        )

    assert result2["type"] == data_entry_flow.FlowResultType.FORM
    assert result2["errors"].get("base") == "invalid_auth"


async def test_config_flow_no_devices(hass: HomeAssistant) -> None:
    # Start the config flow
    result = await hass.config_entries.flow.async_init("fansync", context={"source": "user"})
    assert result["type"] == data_entry_flow.FlowResultType.FORM

    # Mock a client that connects successfully but has no devices
    class EmptyClient(FakeFanSyncClient):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__()
            # No id and no listed devices: device_ids is empty.
            self.device_id = ""

        async def async_connect(self) -> None:
            pass

    with patch(
        "custom_components.fansync.config_flow.FanSyncClient",
        EmptyClient,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"email": "e", "password": "p", "verify_ssl": True},
        )

    assert result2["type"] == data_entry_flow.FlowResultType.FORM
    assert result2["errors"].get("base") == "no_devices"
