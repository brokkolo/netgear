"""Select platform for netgear_wax: the transmit power scale of each radio of an original WAX214."""
import logging

import aiohttp
from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from custom_components.netgear_wax import NetgearDataUpdateCoordinator

from .const import DOMAIN
from .entity import NetgearBaseEntity, StagedSettingEntity
from .wax_ssid import POWER_SCALES, RADIOS

_LOGGER: logging.Logger = logging.getLogger(__package__)

OPTIONS = list(POWER_SCALES.values())  # Full, Half, Quarter
_VALUE_OF = {label: value for value, label in POWER_SCALES.items()}


async def async_setup_entry(hass: HomeAssistant, entry, async_add_devices):
    """Setup select platform."""
    coordinator: NetgearDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    client = coordinator.client
    if not getattr(client, "supports_power_scale", False):
        return
    try:
        await client.async_power_scale()
    except (aiohttp.ClientError, ValueError, TimeoutError):
        # Optional entities must not break the setup; a reload retries the read.
        _LOGGER.debug("The transmit power scale could not be read, so no power scale entities were created")
        return
    async_add_devices([NetgearPowerScaleSelect(coordinator, entry, device) for device in RADIOS])


class NetgearPowerScaleSelect(StagedSettingEntity, NetgearBaseEntity, SelectEntity):
    """The transmit power scale of one radio: full, half or quarter power.

    Changing it only STAGES the change on the access point; nothing goes live until the pending changes
    are applied (see the Repairs issue). A lower power shortens the range. Disabled by default.
    """

    _attr_icon = "mdi:signal-variant"
    _attr_options = OPTIONS
    _tracks = ("power_scale", "pending")

    def __init__(self, coordinator: NetgearDataUpdateCoordinator, config_entry, device: str):
        NetgearBaseEntity.__init__(self, coordinator, config_entry)
        SelectEntity.__init__(self)
        self._device = device
        self._attr_name = f"{coordinator.get_device_name()} {RADIOS[device]} transmit power"

    @property
    def unique_id(self):
        """Return a unique ID for this radio's power scale on this access point."""
        return f"{self._coordinator.get_mac()}_power_scale_{self._device}"

    @property
    def current_option(self):
        """The configured scale (staged values included), None until the AP has been read."""
        value = (getattr(self._coordinator.client, "power_scale", None) or {}).get(self._device)
        return POWER_SCALES.get(value)

    async def async_select_option(self, option: str) -> None:
        """Stage the new scale, serialized with refreshes; the client checks the access point's own list."""
        if option not in _VALUE_OF:
            raise HomeAssistantError("Unknown transmit power scale")
        await self._stage(self._coordinator.client.async_stage_power_scale, self._device, _VALUE_OF[option])
