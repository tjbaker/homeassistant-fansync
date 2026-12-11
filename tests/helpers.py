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

from unittest.mock import MagicMock

import httpx


def mock_http_client(token: str = "t") -> MagicMock:
    """Stand in for Home Assistant's shared httpx.AsyncClient.

    Patch it in where the client module looks it up::

        patch("custom_components.fansync.client.get_async_client",
              return_value=mock_http_client())

    ``post`` is awaitable and answers with a login response carrying ``token``.
    Both mocks are built from the real classes, so a test that reaches for a
    method the real client does not have fails instead of passing vacuously.
    """
    response = MagicMock(spec=httpx.Response)
    response.json.return_value = {"token": token}
    response.raise_for_status.return_value = None
    client = MagicMock(spec=httpx.AsyncClient)
    client.post.return_value = response
    return client
