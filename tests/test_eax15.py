"""EAX15 adapter tests; responses mirror the stock V1.0.3.36 UI, with sanitized values."""
import json
from http.cookies import SimpleCookie
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest

from custom_components.netgear_wax.client import NetgearAuthenticationError
from custom_components.netgear_wax.client_eax15 import NetgearEax15Client
from custom_components.netgear_wax.client_wax220 import NetgearSessionBusyError

pytestmark = pytest.mark.asyncio
LOGIN_PAGE = (
    '<form id="loginForm" method="post" action="http://192.0.2.20/admin.cgi?/start.htm timestamp=123456">'
    '<input type="hidden" name="submit_flag"></form>'
)
EXPIRED = '<HTML><HEAD>\n<script>\nlocation.href="login.html";\n</script>\n</HEAD>\n<BODY></body>\n</html>\n'
STATUS = {
    "version": {"firmware_version": "V1.0.3.36", "hardware_version": "EAX15"},
    "wifi0": {"ap_info": {"ssid": "Office&#45;home"}, "guest_info": {"ssid": "GUEST&#95;EXT"}},
    "wifi1": {"ap_info": {"ssid": "Office"}, "guest_info": {"ssid": "GUEST&#95;5GEXT"}},
    "wifi2": {"ap_info": {"ssid": "Office"}, "guest_info": {"ssid": "GUEST&#95;5GEXT"}},
}
DEVICES = {
    "acl_on": "0", "acl_on_guest": "0",
    "extender": [
        {"ip": "192.0.2.20", "mac": "00:11:22:33:44:04", "name": "Office&#45;home", "vmac": ""},
        {"ip": "192.0.2.20", "mac": "00:11:22:33:44:05", "name": "Office", "vmac": ""},
    ],
    "extender_guest": [], "wired": [],
    "wifi": [
        {"channel": "11", "ifname": "wl0.1", "ip": "192.0.2.31", "mac": "AA:BB:CC:00:00:01", "name": "Phone&#45;1",
         "rate": "72Mbps", "signal": "-47dbm", "deviceModel": "unknown"},
        {"channel": "128", "ifname": "wl1.1", "ip": "unknown", "mac": "AA:BB:CC:00:00:02", "name": "unknown",
         "rate": "324Mbps", "signal": "-76dbm", "deviceModel": "Laptop"},
    ],
    "wifi_guest": [
        {"channel": "11", "ifname": "wl0.2", "ip": "0.0.0.0", "mac": "AA:BB:CC:00:00:03", "name": "unknown"},
    ],
}
UPDATE_OK = {"status": "1"}


def make_client(get_pages=(), post_pages=()):
    session = Mock()

    def response(value):
        status, body = value if isinstance(value, tuple) else (200, value)
        if isinstance(body, dict):
            body = json.dumps(body)
        result = Mock(status=status, headers={})
        result.cookies = SimpleCookie("SESSIONID=private-cookie")
        result.content.read = AsyncMock(side_effect=[body.encode(), b""])
        if status >= 400:
            result.raise_for_status.side_effect = aiohttp.ClientResponseError(Mock(), (), status=status)
        context = AsyncMock()
        context.__aenter__.return_value = result
        return context

    session.get.side_effect = [response(page) for page in get_pages]
    session.post.side_effect = [response(page) for page in post_pages]
    return NetgearEax15Client("admin", "private-password", "192.0.2.20", 80, session)


async def test_login_state_and_clients():
    client = make_client(
        [LOGIN_PAGE, STATUS, UPDATE_OK, DEVICES, UPDATE_OK, DEVICES],
        [{"status": "1", "url": "status.htm"}],
    )
    state = await client.async_get_state()
    assert state.model == "EAX15"
    assert state.mac_address == "00:11:22:33:44:04"
    assert state.firmware_version == "V1.0.3.36"
    assert state.total_number_of_devices is None
    clients = {c.mac_address: c for c in await client.async_get_wireless_clients([])}
    assert state.total_number_of_devices == 3
    phone = clients["aa:bb:cc:00:00:01"]
    assert (phone.hostname, phone.ip_address, phone.ssid, phone.radio) == ("Phone-1", "192.0.2.31", "Office-home", "wifi0")
    laptop = clients["aa:bb:cc:00:00:02"]
    assert (laptop.hostname, laptop.ip_address, laptop.ssid, laptop.radio) == ("", "", "Office", "wifi1")
    assert laptop.operating_system == "Laptop"
    guest = clients["aa:bb:cc:00:00:03"]
    assert (guest.ssid, guest.mode, guest.ip_address) == ("GUEST_EXT", "guest", "")


async def test_login_posts_base64_credentials_without_taking_over_a_session():
    client = make_client([LOGIN_PAGE], [{"status": "1"}])
    await client.async_login()
    (call,) = client._session.post.call_args_list
    assert str(call.args[0]) == "http://192.0.2.20/admin.cgi?/start.htm%20timestamp=123456"
    body = call.kwargs["data"]
    assert "submit_flag=login" in body and "multiLogin" not in body
    assert "hid_remember_me=off" in body  # the stock page never sends it empty
    assert "email=YWRtaW4%3D" in body  # base64("admin")
    assert "private-password" not in body
    assert call.kwargs["allow_redirects"] is False


async def test_second_login_is_reported_not_forced():
    client = make_client([LOGIN_PAGE], [{"status": "0", "confirm": "Another user is logged in"}])
    with pytest.raises(NetgearSessionBusyError):
        await client.async_login()
    client._session.post.assert_called_once()
    assert not client._logged_in


async def test_wrong_password_is_an_auth_failure():
    client = make_client([LOGIN_PAGE], [{"status": "0", "msg": "Wrong password"}])
    with pytest.raises(NetgearAuthenticationError):
        await client.async_login()
    assert not client._logged_in


async def test_login_page_without_form_never_sends_password():
    client = make_client(["<html>nothing</html>"])
    with pytest.raises(ValueError, match="login page"):
        await client.async_login()
    client._session.post.assert_not_called()


async def test_login_form_pointing_to_another_host_is_refused():
    page = '<form id="loginForm" action="http://203.0.113.9/admin.cgi?/start.htm timestamp=1"></form>'
    client = make_client([page])
    with pytest.raises(ValueError, match="outside"):
        await client.async_login()
    client._session.post.assert_not_called()


async def test_wrong_model_is_rejected():
    other = {**STATUS, "version": {"firmware_version": "V1", "hardware_version": "EAX20"}}
    client = make_client([LOGIN_PAGE, other], [{"status": "1"}])
    with pytest.raises(ValueError, match="not an EAX15"):
        await client.async_get_state()


async def test_session_cookie_is_sent_and_expiry_triggers_one_relogin():
    client = make_client(
        [LOGIN_PAGE, EXPIRED, LOGIN_PAGE, STATUS, UPDATE_OK, DEVICES],
        [{"status": "1"}, {"status": "1"}],
    )
    state = await client.async_get_state()
    assert state.mac_address == "00:11:22:33:44:04"
    assert client._session.post.call_count == 2
    first_read = client._session.get.call_args_list[1]
    assert first_read.kwargs["headers"]["Cookie"] == "SESSIONID=private-cookie"


async def test_second_expiry_gives_up_without_looping():
    client = make_client([LOGIN_PAGE, EXPIRED, LOGIN_PAGE, EXPIRED], [{"status": "1"}, {"status": "1"}])
    with pytest.raises(ValueError, match="session could not be established"):
        await client.async_get_state()
    assert client._session.post.call_count == 2
    assert not client._logged_in


async def test_refused_device_list_refresh_is_an_error():
    client = make_client([LOGIN_PAGE, STATUS, {"status": "0"}], [{"status": "1"}])
    with pytest.raises(ValueError, match="refresh its device list"):
        await client.async_get_state()


@pytest.mark.parametrize("devices", [{**DEVICES, "wifi": None}, {**DEVICES, "wifi_guest": "x"},
                                     {**DEVICES, "wifi": [{"channel": "11", "mac": "bad"}]}])
async def test_incomplete_client_data_is_rejected(devices):
    client = make_client([LOGIN_PAGE, STATUS, UPDATE_OK, devices], [{"status": "1"}])
    with pytest.raises(ValueError):
        await client.async_get_wireless_clients([])


async def test_non_json_data_is_rejected():
    client = make_client([LOGIN_PAGE, "<html>oops</html>"], [{"status": "1"}])
    with pytest.raises(ValueError, match="not JSON"):
        await client.async_get_state()


async def test_logout_posts_the_page_timestamp_and_clears_the_session():
    client = make_client([LOGIN_PAGE, '<script>$.TS = "987654321";</script>'], [{"status": "1"}, {"status": "1"}])
    await client.async_login()
    await client.async_logout()
    logout = client._session.post.call_args_list[1]
    assert str(logout.args[0]) == "http://192.0.2.20/admin.cgi?/logout.html%20timestamp=987654321"
    assert "submit_flag=logout" in logout.kwargs["data"]
    assert not client._logged_in and not client._cookies


async def test_writes_are_not_supported():
    client = make_client()
    assert not (client.supports_ssid_control or client.supports_reboot or client.supports_firmware)
    with pytest.raises(NotImplementedError):
        await client.async_enable_ssid([], True)


async def test_no_uptime_sensor_for_a_device_that_reports_none():
    from types import SimpleNamespace

    from custom_components.netgear_wax import sensor as sensor_platform
    from custom_components.netgear_wax.const import DOMAIN

    async def setup(client):
        coordinator = Mock(client=client)
        coordinator.get_stats.return_value = None
        hass = SimpleNamespace(data={DOMAIN: {"entry": coordinator}})
        added = []
        await sensor_platform.async_setup_entry(hass, SimpleNamespace(entry_id="entry"), added.extend)
        return {type(entity).__name__ for entity in added}

    assert "NetgearUptimeSensor" not in (names := await setup(make_client()))
    assert "NetgearTotalDevicesSensor" in names
    other = Mock(spec_set=["supports_firmware", "interface_statistic_interfaces"],
                 supports_firmware=False, interface_statistic_interfaces=())
    assert "NetgearUptimeSensor" in await setup(other)


async def test_uplink_and_client_metrics_per_band():
    status = {**STATUS, "wifi0": {**STATUS["wifi0"], "sta_info": {"leaf_rate": "34.4", "leaf_channel": "11"}},
              "wifi1": {**STATUS["wifi1"], "sta_info": {"signal_strength": "204", "leaf_channel": "128"}}}
    client = make_client([LOGIN_PAGE, status, UPDATE_OK, DEVICES, UPDATE_OK, DEVICES], [{"status": "1"}])
    await client.async_get_state()
    await client.async_get_wireless_clients([])
    assert client.metrics["radios"] == {
        "2.4GHz": {"uplink_rate": 34.4, "uplink_channel": 11, "clients": 2},
        "5GHz": {"uplink_rate": 204, "uplink_channel": 128, "clients": 1},
    }


async def test_extender_sensors_exist_and_are_off_by_default():
    from types import SimpleNamespace

    from custom_components.netgear_wax import sensor as sensor_platform
    from custom_components.netgear_wax.const import DOMAIN

    client = make_client()
    client.metrics["radios"]["5GHz"] = {"uplink_rate": 204, "uplink_channel": 128, "clients": 1}
    coordinator = Mock(client=client)
    coordinator.get_stats.return_value = None
    hass = SimpleNamespace(data={DOMAIN: {"entry": coordinator}})
    added = []
    await sensor_platform.async_setup_entry(hass, SimpleNamespace(entry_id="entry"), added.extend)
    extra = [entity for entity in added if isinstance(entity, sensor_platform.NetgearExtenderSensor)]
    assert len(extra) == 6
    assert not any(entity.entity_registry_enabled_default for entity in extra)
    value = lambda suffix: next(entity.native_value for entity in extra if entity._name.endswith(suffix))
    assert value(" 5GHz uplink rate") == 204 and value(" 5GHz clients") == 1 and value(" 2.4GHz uplink rate") is None
