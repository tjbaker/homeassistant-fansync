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

import json
import logging
from http import HTTPStatus
from typing import Any, NamedTuple

import httpx
import probatio as vol
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .client import FanSyncClient
from .const import (
    CONF_EMAIL,
    CONF_HTTP_TIMEOUT,
    CONF_PASSWORD,
    CONF_VERIFY_SSL,
    CONF_WS_TIMEOUT,
    DEFAULT_FALLBACK_POLL_SECS,
    DEFAULT_HTTP_TIMEOUT_SECS,
    DEFAULT_WS_TIMEOUT_SECS,
    DOMAIN,
    MAX_FALLBACK_POLL_SECS,
    MAX_HTTP_TIMEOUT_SECS,
    MAX_WS_TIMEOUT_SECS,
    MIN_FALLBACK_POLL_SECS,
    MIN_HTTP_TIMEOUT_SECS,
    MIN_WS_TIMEOUT_SECS,
    OPTION_FALLBACK_POLL_SECS,
    OPTION_LIGHTLESS_DEVICES,
    resolve_lightless_devices,
)

DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(CONF_VERIFY_SSL, default=True): bool,
        vol.Optional(CONF_HTTP_TIMEOUT, default=DEFAULT_HTTP_TIMEOUT_SECS): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_HTTP_TIMEOUT_SECS, max=MAX_HTTP_TIMEOUT_SECS)
        ),
        vol.Optional(CONF_WS_TIMEOUT, default=DEFAULT_WS_TIMEOUT_SECS): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_WS_TIMEOUT_SECS, max=MAX_WS_TIMEOUT_SECS)
        ),
    }
)

_LOGGER = logging.getLogger(__name__)


class _ConnectAttempt(NamedTuple):
    """What one trial connection found. `error` is a key under config.error."""

    error: str | None
    placeholders: dict[str, str]
    device_ids: list[str]


def _format_ms(value: float | None) -> str:
    return f"{value:.0f}" if value is not None else "N/A"


def _timeout_placeholders(client: FanSyncClient) -> dict[str, str]:
    """Where a timed-out connection spent its time, for the ws_timeout message."""
    diag = client.get_diagnostics_data()
    _LOGGER.error("Connection diagnostics (structured): %s", json.dumps(diag, indent=2))
    timing = diag.get("connection_timing", {})
    return {
        "http_ms": _format_ms(timing.get("last_http_login_ms")),
        "ws_handshake_ms": _format_ms(timing.get("last_ws_connect_ms")),
        "login_wait_ms": _format_ms(timing.get("last_ws_login_wait_ms")),
    }


def _classify_connect_error(exc: Exception, client: FanSyncClient) -> tuple[str, dict[str, str]]:
    """Map a failed trial connection to an error key and its placeholders."""
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        _LOGGER.error("Login failed: HTTP %s", status)
        # Only a refusal means the credentials are wrong. A server error says
        # nothing about them, and telling the user to retype a good password
        # would send them the wrong way.
        if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            return "invalid_auth", {}
        return "cannot_connect", {}
    if isinstance(exc, TimeoutError):
        # httpx timeouts are not TimeoutError; this is the WebSocket side.
        _LOGGER.error("WebSocket connection timed out")
        try:
            return "ws_timeout", _timeout_placeholders(client)
        except Exception as diag_exc:
            # The timings are a courtesy; without them the plain message will do.
            _LOGGER.debug("Failed to capture diagnostics: %s", type(diag_exc).__name__)
            return "cannot_connect", {}
    if isinstance(exc, httpx.ConnectError | httpx.TimeoutException | OSError):
        _LOGGER.error("Network connection failed: %s", type(exc).__name__)
        return "cannot_connect", {}
    _LOGGER.error("Unexpected error while connecting: %s: %s", type(exc).__name__, exc)
    return "unknown", {}


async def _try_connect(
    hass: HomeAssistant,
    email: str,
    password: str,
    *,
    verify_ssl: bool,
    http_timeout_s: float,
    ws_timeout_s: float,
) -> _ConnectAttempt:
    """Connect once with these credentials, report the outcome, and disconnect."""
    client = FanSyncClient(
        hass,
        email,
        password,
        verify_ssl,
        http_timeout_s=http_timeout_s,
        ws_timeout_s=ws_timeout_s,
    )
    try:
        await client.async_connect()
    except Exception as exc:
        # Every failure becomes a message on the form; none may escape the flow.
        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug("trial connection failed", exc_info=True)
        error, placeholders = _classify_connect_error(exc, client)
        return _ConnectAttempt(error, placeholders, [])
    else:
        return _ConnectAttempt(None, {}, client.device_ids)
    finally:
        try:
            await client.async_disconnect()
        except Exception as exc:
            # Cleanup of a throwaway client must not replace the real outcome.
            _LOGGER.debug("Exception during client disconnect: %s", type(exc).__name__)


class FanSyncConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(step_id="user", data_schema=DATA_SCHEMA)

        # Set unique ID early to avoid unnecessary network calls on duplicates.
        # Normalize the email so "User@x.com" and "user@x.com" collapse to one
        # entry instead of slipping past the duplicate guard.
        await self.async_set_unique_id(user_input[CONF_EMAIL].strip().lower())
        self._abort_if_unique_id_configured()

        attempt = await _try_connect(
            self.hass,
            user_input[CONF_EMAIL],
            user_input[CONF_PASSWORD],
            verify_ssl=user_input.get(CONF_VERIFY_SSL, True),
            http_timeout_s=user_input.get(CONF_HTTP_TIMEOUT, DEFAULT_HTTP_TIMEOUT_SECS),
            ws_timeout_s=user_input.get(CONF_WS_TIMEOUT, DEFAULT_WS_TIMEOUT_SECS),
        )
        error = attempt.error
        if error is None and not attempt.device_ids:
            _LOGGER.warning("Login successful but no devices found for %s", user_input[CONF_EMAIL])
            error = "no_devices"
        if error is not None:
            return self.async_show_form(
                step_id="user",
                data_schema=DATA_SCHEMA,
                errors={"base": error},
                description_placeholders=attempt.placeholders or None,
            )

        return self.async_create_entry(title="FanSync", data=user_input)

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> config_entries.ConfigFlowResult:
        """Handle reauth flow when credentials expire or become invalid."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle reauth confirmation step - prompt user for new password."""
        reauth_entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        placeholders = {"email": reauth_entry.data[CONF_EMAIL]}

        if user_input is not None:
            password = user_input[CONF_PASSWORD]
            # The email and the connection settings stay as the entry has them.
            attempt = await _try_connect(
                self.hass,
                reauth_entry.data[CONF_EMAIL],
                password,
                verify_ssl=reauth_entry.data.get(CONF_VERIFY_SSL, True),
                http_timeout_s=reauth_entry.data.get(CONF_HTTP_TIMEOUT, DEFAULT_HTTP_TIMEOUT_SECS),
                ws_timeout_s=reauth_entry.data.get(CONF_WS_TIMEOUT, DEFAULT_WS_TIMEOUT_SECS),
            )
            if attempt.error is None:
                return self.async_update_reload_and_abort(
                    reauth_entry, data_updates={CONF_PASSWORD: password}
                )
            errors["base"] = attempt.error
            placeholders.update(attempt.placeholders)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            errors=errors,
            description_placeholders=placeholders,
        )

    @staticmethod
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        return FanSyncOptionsFlowHandler(config_entry)


class FanSyncOptionsFlowHandler(config_entries.OptionsFlow):
    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        # Home Assistant sets the flow's own config_entry property after
        # construction, and assigning to it is deprecated, so the entry is kept
        # under a separate name.
        self._entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        if user_input is not None:
            # Clamp value into allowed range; 0 disables polling
            raw_secs = user_input.get(OPTION_FALLBACK_POLL_SECS, DEFAULT_FALLBACK_POLL_SECS)
            secs = int(raw_secs)
            if secs != 0:
                secs = max(MIN_FALLBACK_POLL_SECS, min(MAX_FALLBACK_POLL_SECS, secs))
            # Clamp timeouts with explicit type checks to satisfy static typing
            raw_data = getattr(self._entry, "data", {})
            data_defaults = raw_data if isinstance(raw_data, dict) else {}

            http_raw = user_input.get(
                CONF_HTTP_TIMEOUT,
                data_defaults.get(CONF_HTTP_TIMEOUT, DEFAULT_HTTP_TIMEOUT_SECS),
            )
            if isinstance(http_raw, int | float | str):
                http_t = int(http_raw)
            else:
                http_t = int(DEFAULT_HTTP_TIMEOUT_SECS)
            http_t = max(MIN_HTTP_TIMEOUT_SECS, min(MAX_HTTP_TIMEOUT_SECS, http_t))

            ws_raw = user_input.get(
                CONF_WS_TIMEOUT,
                data_defaults.get(CONF_WS_TIMEOUT, DEFAULT_WS_TIMEOUT_SECS),
            )
            if isinstance(ws_raw, int | float | str):
                ws_t = int(ws_raw)
            else:
                ws_t = int(DEFAULT_WS_TIMEOUT_SECS)
            ws_t = max(MIN_WS_TIMEOUT_SECS, min(MAX_WS_TIMEOUT_SECS, ws_t))
            if _LOGGER.isEnabledFor(logging.DEBUG):
                if raw_secs != secs:
                    _LOGGER.debug("options poll interval clamped: %s -> %s", raw_secs, secs)
                else:
                    _LOGGER.debug("options poll interval set: %s", secs)
                _LOGGER.debug("options timeouts set: http=%s ws=%s", http_t, ws_t)
            lightless = user_input.get(
                OPTION_LIGHTLESS_DEVICES,
                self._entry.options.get(OPTION_LIGHTLESS_DEVICES, []),
            )
            return self.async_create_entry(
                title="FanSync Options",
                data={
                    OPTION_FALLBACK_POLL_SECS: secs,
                    CONF_HTTP_TIMEOUT: http_t,
                    CONF_WS_TIMEOUT: ws_t,
                    OPTION_LIGHTLESS_DEVICES: list(lightless),
                },
            )

        current = self._entry.options.get(OPTION_FALLBACK_POLL_SECS, DEFAULT_FALLBACK_POLL_SECS)
        raw_data = getattr(self._entry, "data", {})
        data_defaults = raw_data if isinstance(raw_data, dict) else {}
        current_http = self._entry.options.get(
            CONF_HTTP_TIMEOUT,
            data_defaults.get(CONF_HTTP_TIMEOUT, DEFAULT_HTTP_TIMEOUT_SECS),
        )
        current_ws = self._entry.options.get(
            CONF_WS_TIMEOUT,
            data_defaults.get(CONF_WS_TIMEOUT, DEFAULT_WS_TIMEOUT_SECS),
        )
        # Map this account's devices to friendly names for a per-device
        # "no light" selection (the phantom-light option is per fan, not global).
        device_map = self._device_name_map()
        current_lightless = [
            d
            for d in resolve_lightless_devices(self._entry.options, list(device_map))
            if d in device_map
        ]

        schema_dict: dict[Any, Any] = {
            vol.Optional(
                OPTION_FALLBACK_POLL_SECS,
                default=current,
            ): vol.All(vol.Coerce(int), vol.Range(min=0, max=MAX_FALLBACK_POLL_SECS)),
        }
        # Only offer the per-device selector when we know this account's devices.
        if device_map:
            schema_dict[vol.Optional(OPTION_LIGHTLESS_DEVICES, default=current_lightless)] = (
                cv.multi_select(device_map)
            )
        schema_dict.update(
            {
                vol.Optional(
                    CONF_HTTP_TIMEOUT,
                    default=current_http,
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(min=MIN_HTTP_TIMEOUT_SECS, max=MAX_HTTP_TIMEOUT_SECS),
                ),
                vol.Optional(
                    CONF_WS_TIMEOUT,
                    default=current_ws,
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(min=MIN_WS_TIMEOUT_SECS, max=MAX_WS_TIMEOUT_SECS),
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema_dict))

    def _device_name_map(self) -> dict[str, str]:
        """Map this entry's fansync device_ids to "name — model (serial)" labels."""
        dev_reg = dr.async_get(self.hass)
        result: dict[str, str] = {}
        for device in dr.async_entries_for_config_entry(dev_reg, self._entry.entry_id):
            identifier = next(
                (ident for domain, ident in device.identifiers if domain == DOMAIN), None
            )
            if not identifier:
                continue
            name = device.name_by_user or device.name or "Fan"
            label = (
                f"{name} — {device.model} ({identifier})"
                if device.model
                else f"{name} ({identifier})"
            )
            result[identifier] = label
        return result
