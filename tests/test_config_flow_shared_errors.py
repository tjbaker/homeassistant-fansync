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

"""Setup and reauthentication report a failed connection the same way."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fansync.const import CONF_EMAIL, CONF_PASSWORD, DOMAIN

TIMING = {"last_http_login_ms": 120.4, "last_ws_connect_ms": 80.0}
TIMING_PLACEHOLDERS = {"http_ms": "120", "ws_handshake_ms": "80", "login_wait_ms": "N/A"}


def _http_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://example.invalid")
    return httpx.HTTPStatusError(
        f"HTTP {status}", request=request, response=httpx.Response(status, request=request)
    )


FAILURES = [
    pytest.param(_http_error(401), "invalid_auth", id="401"),
    pytest.param(_http_error(403), "invalid_auth", id="403"),
    pytest.param(_http_error(503), "cannot_connect", id="503"),
    pytest.param(httpx.ConnectError("refused"), "cannot_connect", id="connect-error"),
    pytest.param(httpx.ReadTimeout("slow"), "cannot_connect", id="http-timeout"),
    pytest.param(OSError("socket closed"), "cannot_connect", id="oserror"),
    pytest.param(TimeoutError("no login reply"), "ws_timeout", id="ws-timeout"),
    pytest.param(RuntimeError("boom"), "unknown", id="unexpected"),
]


def _failing_client(failure: Exception) -> MagicMock:
    client = MagicMock()
    client.async_connect = AsyncMock(side_effect=failure)
    client.async_disconnect = AsyncMock()
    client.get_diagnostics_data.return_value = {"connection_timing": TIMING}
    return client


async def _submit_user(hass: HomeAssistant, client: MagicMock) -> ConfigFlowResult:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch("custom_components.fansync.config_flow.FanSyncClient", return_value=client):
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "p"}
        )


async def _submit_reauth(hass: HomeAssistant, client: MagicMock) -> ConfigFlowResult:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_EMAIL: "user@example.com", CONF_PASSWORD: "old"},
        unique_id="user@example.com",
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    with patch("custom_components.fansync.config_flow.FanSyncClient", return_value=client):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new"}
        )
    assert entry.data[CONF_PASSWORD] == "old"
    return result


@pytest.mark.parametrize(("failure", "expected"), FAILURES)
async def test_user_step_classifies_a_failed_connection(
    hass: HomeAssistant, failure: Exception, expected: str
) -> None:
    client = _failing_client(failure)
    result = await _submit_user(hass, client)

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": expected}
    client.async_disconnect.assert_awaited_once()


@pytest.mark.parametrize(("failure", "expected"), FAILURES)
async def test_reauth_classifies_a_failed_connection_like_setup(
    hass: HomeAssistant, failure: Exception, expected: str
) -> None:
    """Reauth used to answer "unknown" to everything but an HTTP error."""
    client = _failing_client(failure)
    result = await _submit_reauth(hass, client)

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": expected}
    client.async_disconnect.assert_awaited_once()


async def test_ws_timeout_message_gets_its_timings_in_both_steps(hass: HomeAssistant) -> None:
    """The ws_timeout text has three placeholders; a form without them cannot render it."""
    user = await _submit_user(hass, _failing_client(TimeoutError()))
    reauth = await _submit_reauth(hass, _failing_client(TimeoutError()))

    assert user["description_placeholders"] == TIMING_PLACEHOLDERS
    # Home Assistant adds its own entries (the entry's name) to a reauth form.
    shown = reauth["description_placeholders"]
    assert shown is not None
    assert shown["email"] == "user@example.com"
    assert TIMING_PLACEHOLDERS.items() <= shown.items()


async def test_timeout_without_readable_timings_falls_back(hass: HomeAssistant) -> None:
    client = _failing_client(TimeoutError())
    client.get_diagnostics_data.side_effect = RuntimeError("no diagnostics")

    result = await _submit_user(hass, client)

    assert result["errors"] == {"base": "cannot_connect"}
