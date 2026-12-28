"""Config flow for Popur."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

import voluptuous as vol
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.helpers import config_validation as cv

from pypopur.mobile import (
    MobileApiError,
    MobileAppProfile,
    MobileAuthenticationError,
    PopurAccount,
    ThingMobileApi,
)

from .const import (
    CONF_HOST,
    CONF_INSTALL_ID,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): cv.string,
        vol.Required(CONF_PASSWORD): cv.string,
        vol.Optional(CONF_HOST): cv.string,
        vol.Optional(CONF_INSTALL_ID): cv.string,
    }
)


def _login_error(
    err: MobileAuthenticationError | MobileApiError, password: str, placeholders: dict[str, str]
) -> str:
    """Use pypopur's parsed response, including errors wrapped by account.login."""
    api_error = err.__cause__ if isinstance(err, MobileAuthenticationError) else err
    if not isinstance(api_error, MobileApiError):
        return "invalid_auth"

    def redact(value: str) -> str:
        if "@" in value or (password and password in value):
            return "REDACTED"
        return value

    code = redact(api_error.code)
    message = redact(api_error.message)
    _LOGGER.warning(
        "Popur rejected %s (code %r): %r",
        api_error.action,
        code,
        message,
    )

    if code not in ("REDACTED", "UNKNOWN"):
        placeholders["code"] = code
    if message not in ("REDACTED", "Unknown mobile API error"):
        placeholders["message"] = message
        return "login_error_with_code" if "code" in placeholders else "login_error"
    if "code" in placeholders:
        return "login_code"
    return "invalid_auth" if isinstance(err, MobileAuthenticationError) else "cloud_error"


class PopurConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a Popur config flow."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered_host: str = ""

    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Handle a device matching the S7 MAC OUI appearing on DHCP."""
        # The OUI is not guaranteed Popur-exclusive, so confirm the Tuya LAN
        # port answers before surfacing the device as discovered.
        try:
            async with asyncio.timeout(2):
                reader, writer = await asyncio.open_connection(
                    discovery_info.ip, 6668
                )
                writer.close()
                await writer.wait_closed()
        except (OSError, TimeoutError):
            return self.async_abort(reason="not_popur_device")

        self._discovered_host = discovery_info.ip
        await self.async_set_unique_id(discovery_info.macaddress)
        self._abort_if_unique_id_configured()
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")
        return await self.async_step_user()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        placeholders: dict[str, str] = {}
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password = user_input[CONF_PASSWORD]
            install_id = user_input.get(CONF_INSTALL_ID) or uuid.uuid4().hex

            api = ThingMobileApi(
                MobileAppProfile.bundled_popur_app2(), install_id=install_id
            )
            account = PopurAccount(api)
            try:
                session = await account.login(email, password)
            except (MobileAuthenticationError, MobileApiError) as err:
                errors["base"] = _login_error(err, password, placeholders)
            except Exception:
                _LOGGER.exception("Popur login failed")
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(session.uid or email)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=email,
                    data={
                        CONF_EMAIL: email,
                        CONF_PASSWORD: password,
                        CONF_INSTALL_ID: install_id,
                        CONF_HOST: (user_input.get(CONF_HOST) or "").strip()
                        or self._discovered_host,
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_SCHEMA, {CONF_HOST: self._discovered_host}
            ),
            description_placeholders=placeholders,
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication when the stored credentials are rejected."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate a new password for the existing Popur account."""
        entry = self._get_reauth_entry()
        email = entry.data[CONF_EMAIL]
        placeholders = {"email": email}
        errors: dict[str, str] = {}
        if user_input is not None:
            password = user_input[CONF_PASSWORD]
            api = ThingMobileApi(
                MobileAppProfile.bundled_popur_app2(),
                install_id=entry.data[CONF_INSTALL_ID],
            )
            account = PopurAccount(api)
            try:
                session = await account.login(email, password)
            except (MobileAuthenticationError, MobileApiError) as err:
                errors["base"] = _login_error(err, password, placeholders)
            except Exception:
                _LOGGER.exception("Popur login failed")
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(session.uid or email)
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: password}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): cv.string}),
            description_placeholders=placeholders,
            errors=errors,
        )
