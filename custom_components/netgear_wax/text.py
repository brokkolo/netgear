"""Text platform for netgear_wax: the name of each SSID profile of an original WAX214."""
import logging

import aiohttp
from homeassistant.components.text import TextEntity, TextMode
from homeassistant.core import HomeAssistant

from custom_components.netgear_wax import NetgearDataUpdateCoordinator

from .const import DOMAIN
from .entity import NetgearBaseEntity, StagedSettingEntity

_LOGGER: logging.Logger = logging.getLogger(__package__)


async def async_setup_entry(hass: HomeAssistant, entry, async_add_devices):
    """Setup text platform."""
    coordinator: NetgearDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    client = coordinator.client
    if not getattr(client, "supports_ssid_staging", False):
        return
    slots = getattr(client, "ssid_config", None)
    if not slots:
        try:
            slots = await client.async_ssid_config()
        except (aiohttp.ClientError, ValueError, TimeoutError):
            # Optional entities must not break the setup; a reload retries the read.
            _LOGGER.debug("The SSID profiles could not be read, so no SSID name entities were created")
            return
    async_add_devices([entity for number in slots
                       for entity in (NetgearSsidNameText(coordinator, entry, number),
                                      NetgearSsidPasswordText(coordinator, entry, number))])


class NetgearSsidNameText(StagedSettingEntity, NetgearBaseEntity, TextEntity):
    """The name of one SSID profile. Changing it only STAGES the change on the access point.

    Nothing goes live until the pending changes are applied (see the Repairs issue). The name
    applies to both bands of the profile. Disabled by default.
    """

    _attr_icon = "mdi:rename-box"
    _attr_mode = TextMode.TEXT
    _stage_error = "The name could not be staged; check the access point and its pending changes before retrying"
    _attr_native_min = 1
    _attr_native_max = 32

    def __init__(self, coordinator: NetgearDataUpdateCoordinator, config_entry, number: int):
        NetgearBaseEntity.__init__(self, coordinator, config_entry)
        TextEntity.__init__(self)
        self._number = number
        self._attr_name = f"{coordinator.get_device_name()} SSID {number} name"

    @property
    def unique_id(self):
        """Return a unique ID for this profile's name on this access point."""
        return f"{self._coordinator.get_mac()}_ssid_name_{self._number}"

    @property
    def native_value(self):
        """The configured name (staged values included), None until the AP has been read."""
        slot = (getattr(self._coordinator.client, "ssid_config", None) or {}).get(self._number)
        return None if slot is None else slot.name

    async def async_set_value(self, value: str) -> None:
        """Stage the new name, serialized with refreshes; the client checks the access point's own list."""
        await self._stage(self._coordinator.client.async_stage_ssid_name, self._number, value)


class NetgearSsidPasswordText(StagedSettingEntity, NetgearBaseEntity, TextEntity):
    """The password of one SSID profile. Write-only: it never shows what is set, and changing it
    only STAGES the change on the access point (apply it from the Repairs issue).

    Only WPA2 networks are supported so far. The password applies to both bands of the profile and is
    never logged. Disabled by default.
    """

    _attr_icon = "mdi:form-textbox-password"
    _attr_mode = TextMode.PASSWORD
    _stage_error = (
        "The password could not be staged; check that it is a valid WPA2 password for a WPA2 network, "
        "then check the access point and its pending changes"
    )
    _attr_native_min = 8
    _attr_native_max = 64

    def __init__(self, coordinator: NetgearDataUpdateCoordinator, config_entry, number: int):
        NetgearBaseEntity.__init__(self, coordinator, config_entry)
        TextEntity.__init__(self)
        self._number = number
        self._attr_name = f"{coordinator.get_device_name()} SSID {number} password"

    @property
    def unique_id(self):
        """Return a unique ID for this profile's password on this access point."""
        return f"{self._coordinator.get_mac()}_ssid_password_{self._number}"

    @property
    def native_value(self):
        """Always unknown: the password is write-only."""
        return None

    async def async_set_value(self, value: str) -> None:
        """Stage the new password. The value is never logged and never part of an error."""
        await self._stage(self._coordinator.client.async_stage_ssid_password, self._number, value)
