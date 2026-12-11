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

"""Helpers shared by test modules."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import httpx2


def mock_http_client(token: str = "t") -> MagicMock:
    """Stand in for Home Assistant's shared httpx2.AsyncClient.

    Patch it in where the client module looks it up::

        patch("custom_components.fansync.client.get_async_client",
              return_value=mock_http_client())

    ``post`` is awaitable and answers with a login response carrying ``token``.
    Both mocks are built from the real classes, so a test that reaches for a
    method the real client does not have fails instead of passing vacuously.
    """
    response = MagicMock(spec=httpx2.Response)
    response.json.return_value = {"token": token}
    response.raise_for_status.return_value = None
    client = MagicMock(spec=httpx2.AsyncClient)
    client.post.return_value = response
    return client


def login_ok() -> str:
    """The cloud's answer to a WebSocket login."""
    return json.dumps({"status": "ok", "response": "login", "id": 1})


def lst_device_ok(device_id: str = "id") -> str:
    """The cloud's device list, with one device."""
    return json.dumps(
        {"status": "ok", "response": "lst_device", "data": [{"device": device_id}], "id": 2}
    )


def get_ok(status: dict[str, int] | None = None) -> str:
    """The cloud's answer to a get; a running fan at 42 unless a status is given."""
    if status is None:
        status = {"H00": 1, "H02": 42}
    return json.dumps({"status": "ok", "response": "get", "data": {"status": status}, "id": 3})
