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

"""The HTTP login goes through an async client and never blocks the loop."""

from __future__ import annotations

import json
from collections.abc import Callable
from unittest.mock import AsyncMock, patch

import httpx2
import pytest
from homeassistant.core import HomeAssistant

from custom_components.fansync.client import FanSyncClient
from custom_components.fansync.const import API_SESSION_URL, DEFAULT_HTTP_TIMEOUT_SECS


def _transport_client(
    handler: Callable[[httpx2.Request], httpx2.Response],
) -> httpx2.AsyncClient:
    """A real httpx2.AsyncClient whose requests are answered by ``handler``."""
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


async def test_login_request_shape_and_token(hass: HomeAssistant) -> None:
    """The login posts the credentials as JSON to the session URL and returns the token."""
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"token": "tok-1"})

    client = FanSyncClient(hass, "user@example.com", "secret", http_timeout_s=7)
    client._http = _transport_client(handler)

    assert await client._fetch_token() == "tok-1"

    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == API_SESSION_URL
    assert json.loads(request.content) == {"email": "user@example.com", "password": "secret"}
    assert request.headers["content-type"] == "application/json"
    assert request.extensions["timeout"] == {"connect": 7.0, "read": 7.0, "write": 7.0, "pool": 7.0}


async def test_login_uses_default_timeout_when_none_configured(hass: HomeAssistant) -> None:
    """Without a configured timeout the documented default applies, not "wait forever"."""
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"token": "t"})

    client = FanSyncClient(hass, "e", "p")
    client._http = _transport_client(handler)

    await client._fetch_token()

    assert seen[0].extensions["timeout"]["read"] == float(DEFAULT_HTTP_TIMEOUT_SECS)


async def test_rejected_credentials_raise_http_status_error(hass: HomeAssistant) -> None:
    """A 401 surfaces as HTTPStatusError, which setup maps to reauthentication."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401, json={"error": "unauthorized"})

    client = FanSyncClient(hass, "e", "wrong")
    client._http = _transport_client(handler)

    with pytest.raises(httpx2.HTTPStatusError) as err:
        await client._fetch_token()

    assert err.value.response.status_code == 401


async def test_connect_takes_the_shared_client_and_records_http_failure(
    hass: HomeAssistant,
) -> None:
    """Connect uses Home Assistant's client and records a failed login for diagnostics."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route", request=request)

    shared = _transport_client(handler)
    client = FanSyncClient(hass, "e", "p", verify_ssl=False)

    with (
        patch(
            "custom_components.fansync.client.get_async_client", return_value=shared
        ) as get_client,
        patch(
            "custom_components.fansync.client.websockets.connect", new_callable=AsyncMock
        ) as ws_connect,
        pytest.raises(httpx2.ConnectError),
    ):
        await client.async_connect()

    get_client.assert_called_once_with(hass, verify_ssl=False)
    ws_connect.assert_not_called()
    failures = client.get_diagnostics_data()["connection_failures"]
    assert [f["stage"] for f in failures] == ["http_login"]
    assert failures[0]["error_type"] == "ConnectError"

    await client.async_disconnect()
    assert shared.is_closed is False
    await shared.aclose()


async def test_fetch_token_without_client_is_a_runtime_error(hass: HomeAssistant) -> None:
    """Asking for a token before connect fails clearly instead of with AttributeError."""
    client = FanSyncClient(hass, "e", "p")

    with pytest.raises(RuntimeError, match="HTTP client not initialized"):
        await client._fetch_token()
