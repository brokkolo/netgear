"""Original WAX214: staging an SSID on or off, the switch entity and its setup (mocked AP)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.netgear_wax import client_wax214, switch
from custom_components.netgear_wax.const import DOMAIN
from custom_components.netgear_wax.wax_ssid import flag_form, parse_ssid_config
from tests.test_wax214 import STATUS, STOK, login_response, make_client, response
from tests.test_wax214_apply import BASE, paths
from custom_components.netgear_wax.wax_pending import parse_changes
from tests.test_wax_pending import GUEST_OFF, page
from tests.test_wax_ssid import AP, ssid_page

pytestmark = pytest.mark.asyncio

AP_GUEST_OFF = ssid_page(("HomeNet-1", False, False, True), ("HomeNet-2", False, True, False),
                         ("NETGEAR123456_3", True, False, False), ("NETGEAR123456_4", False, False, False))
CHANGES = page(*GUEST_OFF)
WIRELESS = f"{BASE}/admin/network/wireless_device"


def logged_in(gets, posts=()):
    client = make_client(gets, posts)
    client._logged_in, client._stok = True, STOK
    return client


async def test_switching_the_guest_ssid_off_posts_the_verified_body_and_checks_the_result():
    client = logged_in([response(AP), response("0"), response(""), response("3"), response(CHANGES), response(AP_GUEST_OFF)],
                       [response("")])
    await client.async_stage_ssid(3, "1", False)
    post = client._session.post.call_args
    assert post.args[0].path == f"{BASE}/admin/network/wireless_device"
    assert post.kwargs["data"] == flag_form(parse_ssid_config(AP), 3, "1", False)
    assert paths(client) == [WIRELESS, f"{BASE}/admin/uci/changes_amount", f"{BASE}/admin/system/ajax_setCsrf",
                             f"{BASE}/admin/uci/changes_amount", f"{BASE}/admin/uci/changes", f"{BASE}/admin/network/wireless_device"]
    assert [change.path for change in client.pending] == ["dhcp.guest.ignore", "wireless.wifi1.ath_count", "wireless.wifi1_ssid_3.disabled"]
    assert ("wireless.wifi1_ssid_3.disabled", "1") in client._our_changes
    assert client.ssid_config[3].bands["1"] is False  # re-read after staging


async def test_a_change_the_configuration_already_has_is_not_sent_again():
    client = logged_in([response(AP)])
    await client.async_stage_ssid(3, "1", True)
    client._session.post.assert_not_called()
    assert paths(client) == [f"{BASE}/admin/network/wireless_device"]


@pytest.mark.parametrize("number,band", [(0, "1"), (5, "1"), (3, "2")])
async def test_an_unknown_profile_or_band_sends_nothing(number, band):
    client = logged_in([response(AP)])
    with pytest.raises(ValueError, match="Unknown"):
        await client.async_stage_ssid(number, band, False)
    client._session.post.assert_not_called()


async def test_changes_that_home_assistant_did_not_stage_are_never_mixed_with_new_ones():
    other = page(("wireless.wifi1_ssid_2.hidden", "1"))
    client = logged_in([response(AP), response("1"), response(other)])
    with pytest.raises(ValueError, match="did not stage"):
        await client.async_stage_ssid(3, "1", False)
    client._session.post.assert_not_called()


async def test_changes_that_this_integration_staged_earlier_may_be_stacked():
    earlier = page(("wireless.wifi1_ssid_2.hidden", "1"))
    both = page(("wireless.wifi1_ssid_2.hidden", "1"), *GUEST_OFF)
    client = logged_in([response(AP), response("1"), response(earlier), response(""), response("4"), response(both), response(AP_GUEST_OFF)],
                       [response("")])
    client._our_changes = {("wireless.wifi1_ssid_2.hidden", "1")}
    await client.async_stage_ssid(3, "1", False)
    assert len(client.pending) == 4
    assert ("wireless.wifi1_ssid_2.hidden", "1") in client._our_changes and ("dhcp.guest.ignore", "1") in client._our_changes


async def test_a_surprising_result_on_a_clean_access_point_is_discarded_completely():
    """The partial request that once also switched the main networks off must be taken back."""
    surprise = page(*GUEST_OFF, ("wireless.wifi1_ssid_1.disabled", "1"))
    client = logged_in([response(AP), response("0"), response(""), response("4"), response(surprise), response(""), response("")],
                       [response("")])
    with pytest.raises(ValueError, match="it was discarded"):
        await client.async_stage_ssid(3, "1", False)
    assert paths(client)[-2:] == [f"{BASE}/admin/system/ajax_setCsrf", f"{BASE}/admin/uci/revert?redir="]
    assert client.pending == [] and not client._our_changes


async def test_a_surprising_result_on_top_of_earlier_changes_is_reported_but_not_reverted():
    earlier = page(("wireless.wifi1_ssid_2.hidden", "1"))
    surprise = page(("wireless.wifi1_ssid_2.hidden", "1"), *GUEST_OFF, ("wireless.wifi1_ssid_1.disabled", "1"))
    client = logged_in([response(AP), response("1"), response(earlier), response(""), response("5"), response(surprise)], [response("")])
    client._our_changes = {("wireless.wifi1_ssid_2.hidden", "1")}
    with pytest.raises(ValueError, match="exactly the requested change") as caught:
        await client.async_stage_ssid(3, "1", False)
    assert "discarded" not in str(caught.value)
    assert not any("revert" in path for path in paths(client))


async def test_an_unreadable_wireless_page_is_an_error_and_nothing_is_sent():
    client = logged_in([response("<html>unexpected</html>")])
    with pytest.raises(ValueError, match="could not be read"):
        await client.async_stage_ssid(3, "1", False)
    client._session.post.assert_not_called()


async def test_the_ssid_configuration_is_only_read_every_few_minutes_and_a_failure_keeps_the_last(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(client_wax214.time, "monotonic", lambda: now[0])
    client = logged_in([response(AP), aiohttp.ClientConnectionError(), response(AP_GUEST_OFF)])
    await client._refresh_ssid_config()
    assert client.ssid_config[3].bands["1"] is True and client._session.get.call_count == 1
    now[0] += client_wax214.SSID_REFRESH_INTERVAL - 1
    await client._refresh_ssid_config()
    assert client._session.get.call_count == 1
    now[0] += 2
    await client._refresh_ssid_config()  # due again, but the read fails: what was known is kept
    assert client._session.get.call_count == 2
    assert client.ssid_config[3].bands["1"] is True
    await client._refresh_ssid_config()  # a failed read does not restart the interval, so it is retried at once
    assert client._session.get.call_count == 3
    assert client.ssid_config[3].bands["1"] is False


async def test_the_status_read_includes_the_ssid_configuration_only_while_a_switch_tracks_it():
    client = make_client([response(STATUS), response("[[1, 3, 3, 3]]"), response("[]"), response({"uptime": 123})], [login_response()])
    await client.async_get_state()
    assert client.ssid_config is None
    client = make_client([response(STATUS), response("[[1, 3, 3, 3]]"), response("[]"), response(AP), response({"uptime": 123})], [login_response()])
    client.track_ssids()
    await client.async_get_state()
    assert client.ssid_config[3].name == "NETGEAR123456_3"
    client.untrack_ssids()
    client.untrack_ssids()
    assert client._ssid_trackers == 0


async def test_discarding_or_applying_clears_what_was_ours_and_marks_the_configuration_for_a_re_read():
    client = logged_in([response(""), response(""), response("0")])
    client._our_changes = {("a.b.c", "1")}
    client._ssid_read_at = 123.0
    await client.async_discard_changes()
    assert client._our_changes == set() and client._ssid_read_at is None


# -- the switch entity --------------------------------------------------------------------------


def make_switch(config=None, networks=None, error=None):
    client = SimpleNamespace(ssid_config=config if config is not None else parse_ssid_config(AP),
                             metrics={"networks": networks if networks is not None else {"wifi1_ssid_3": {"ssid": "x"}}},
                             async_stage_ssid=AsyncMock(side_effect=error), track_ssids=Mock(), untrack_ssids=Mock(), track_pending=Mock(), untrack_pending=Mock())
    coordinator = SimpleNamespace(client=client, _update_lock=asyncio.Lock(), async_request_refresh=AsyncMock(),
                                  get_device_name=lambda: "Office", get_mac=lambda: "00:11:22:33:44:55",
                                  async_add_listener=Mock(return_value=Mock()))
    entity = switch.NetgearSsidStagingSwitch(coordinator, SimpleNamespace(entry_id="ap"), 3, "1")
    entity.async_write_ha_state = Mock()
    return entity, client, coordinator


async def test_the_switch_is_a_disabled_by_default_config_entity_with_a_stable_identity():
    entity, *_ = make_switch()
    assert entity.entity_registry_enabled_default is False
    assert entity.unique_id == "00:11:22:33:44:55_ssid_1_3"
    assert entity.name == "Office SSID 3 5 GHz"  # the number never changes; the live name is an attribute


async def test_the_state_is_the_configured_one_and_the_running_state_is_an_attribute():
    entity, client, _ = make_switch()
    assert entity.is_on is True
    assert entity.extra_state_attributes == {"ssid_name": "NETGEAR123456_3", "running": True}
    # a change is waiting: configured off, still running
    client.ssid_config = parse_ssid_config(AP_GUEST_OFF)
    assert entity.is_on is False and entity.extra_state_attributes == {"ssid_name": "NETGEAR123456_3", "running": True}
    client.metrics = {"networks": {}}
    assert entity.extra_state_attributes == {"ssid_name": "NETGEAR123456_3", "running": False}
    client.ssid_config = None
    assert entity.is_on is None and entity.extra_state_attributes == {"running": False}


async def test_turning_the_switch_on_and_off_stages_and_never_applies():
    entity, client, coordinator = make_switch()
    await entity.async_turn_off()
    await entity.async_turn_on()
    assert [call.args for call in client.async_stage_ssid.await_args_list] == [(3, "1", False), (3, "1", True)]
    assert entity.async_write_ha_state.call_count == 2
    assert coordinator.async_request_refresh.await_count == 2
    assert not hasattr(client, "async_apply_changes")


@pytest.mark.parametrize("error", [ValueError("x"), TimeoutError(), aiohttp.ClientConnectionError()])
async def test_a_failed_staging_is_reported_to_the_user_and_the_lock_is_released(error):
    entity, _, coordinator = make_switch(error=error)
    with pytest.raises(HomeAssistantError, match="could not be staged"):
        await entity.async_turn_off()
    assert not coordinator._update_lock.locked()
    entity.async_write_ha_state.assert_not_called()


async def test_enabling_the_switch_starts_reading_and_removing_it_stops():
    entity, client, coordinator = make_switch()
    await entity.async_added_to_hass()
    client.track_ssids.assert_called_once()
    client.track_pending.assert_called_once()  # the Repairs issue that applies the change needs the pending list
    assert client.untrack_ssids in entity._on_remove and client.untrack_pending in entity._on_remove
    coordinator.async_request_refresh.assert_awaited_once()


# -- the platform setup -------------------------------------------------------------------------


def make_setup(config=None, error=None, led=False):
    client = SimpleNamespace(supports_ssid_control=False, supports_led_control=led, supports_ssid_staging=True,
                             async_ssid_config=AsyncMock(return_value=config, side_effect=error), ssid_config=config, metrics={})
    coordinator = SimpleNamespace(client=client, get_device_name=lambda: "Office", get_mac=lambda: "00:11:22:33:44:55")
    hass = SimpleNamespace(data={DOMAIN: {"ap": coordinator}})
    added = []
    return hass, SimpleNamespace(entry_id="ap"), added, (lambda entities: added.extend(entities))


async def test_setup_creates_one_switch_per_profile_and_band_and_one_hide_switch_per_profile():
    hass, entry, added, add = make_setup(config=parse_ssid_config(AP))
    await switch.async_setup_entry(hass, entry, add)
    assert sorted(entity.unique_id for entity in added) == sorted(
        [f"00:11:22:33:44:55_ssid_{band}_{n}" for n in range(1, 5) for band in "01"]
        + [f"00:11:22:33:44:55_ssid_hidden_{n}" for n in range(1, 5)])


async def test_setup_survives_an_unreadable_wireless_page_and_still_creates_the_other_switches():
    hass, entry, added, add = make_setup(error=ValueError("could not be read"), led=True)
    await switch.async_setup_entry(hass, entry, add)
    assert len(added) == 4 and all(isinstance(entity, switch.NetgearLedSwitch) for entity in added)


# -- renaming through the client ---------------------------------------------------------------

RENAMED = ssid_page(("HomeNet-1", False, False, True), ("HomeNet-2", False, True, False),
                    ("NewName", True, False, True), ("NETGEAR123456_4", False, False, False))
RENAME_CHANGES = page(("wireless.wifi0_ssid_3.ssid", "newname"), ("wireless.wifi1_ssid_3.ssid", "newname"))


async def test_renaming_posts_the_verified_body_and_checks_the_result():
    from custom_components.netgear_wax.wax_ssid import rename_form
    client = logged_in([response(AP), response("0"), response(""), response("2"), response(RENAME_CHANGES), response(RENAMED)],
                       [response("")])
    await client.async_stage_ssid_name(3, "NewName")
    assert client._session.post.call_args.kwargs["data"] == rename_form(parse_ssid_config(AP), 3, "NewName")
    assert paths(client) == [WIRELESS, f"{BASE}/admin/uci/changes_amount", f"{BASE}/admin/system/ajax_setCsrf",
                             f"{BASE}/admin/uci/changes_amount", f"{BASE}/admin/uci/changes", WIRELESS]
    assert client.ssid_config[3].name == "NewName"  # re-read after staging
    assert ("wireless.wifi1_ssid_3.ssid", "newname") in client._our_changes


async def test_a_name_the_configuration_already_has_is_not_sent_again():
    client = logged_in([response(AP)])
    await client.async_stage_ssid_name(3, "NETGEAR123456_3")
    client._session.post.assert_not_called()
    assert paths(client) == [WIRELESS]


@pytest.mark.parametrize("number,name", [(3, ""), (3, " x"), (3, "x" * 33), (9, "ok")])
async def test_an_invalid_name_or_profile_sends_nothing(number, name):
    client = logged_in([response(AP)])
    with pytest.raises(ValueError):
        await client.async_stage_ssid_name(number, name)
    client._session.post.assert_not_called()


async def test_a_rename_never_mixes_with_changes_home_assistant_did_not_stage():
    client = logged_in([response(AP), response("1"), response(page(("wireless.wifi1_ssid_2.hidden", "1")))])
    with pytest.raises(ValueError, match="did not stage"):
        await client.async_stage_ssid_name(3, "NewName")
    client._session.post.assert_not_called()


async def test_a_surprising_result_of_a_rename_on_a_clean_access_point_is_discarded():
    surprise = page(("wireless.wifi0_ssid_3.ssid", "newname"), ("wireless.wifi1_ssid_3.ssid", "newname"),
                    ("wireless.wifi1_ssid_1.disabled", "1"))
    client = logged_in([response(AP), response("0"), response(""), response("3"), response(surprise), response(""), response("")],
                       [response("")])
    with pytest.raises(ValueError, match="it was discarded"):
        await client.async_stage_ssid_name(3, "NewName")
    assert paths(client)[-2:] == [f"{BASE}/admin/system/ajax_setCsrf", f"{BASE}/admin/uci/revert?redir="]
    assert client.pending == [] and not client._our_changes


# -- the name entity ----------------------------------------------------------------------------


def make_name_entity(config=None, error=None):
    client = SimpleNamespace(ssid_config=config if config is not None else parse_ssid_config(AP), metrics={},
                             async_stage_ssid_name=AsyncMock(side_effect=error), track_ssids=Mock(), untrack_ssids=Mock(), track_pending=Mock(), untrack_pending=Mock())
    coordinator = SimpleNamespace(client=client, _update_lock=asyncio.Lock(), async_request_refresh=AsyncMock(),
                                  get_device_name=lambda: "Office", get_mac=lambda: "00:11:22:33:44:55",
                                  async_add_listener=Mock(return_value=Mock()))
    from custom_components.netgear_wax import text
    entity = text.NetgearSsidNameText(coordinator, SimpleNamespace(entry_id="ap"), 3)
    entity.async_write_ha_state = Mock()
    return entity, client, coordinator


async def test_the_name_entity_is_a_disabled_by_default_config_text_with_a_stable_identity():
    entity, *_ = make_name_entity()
    assert entity.entity_registry_enabled_default is False
    assert entity.unique_id == "00:11:22:33:44:55_ssid_name_3"
    assert entity.name == "Office SSID 3 name"
    assert (entity.native_min, entity.native_max) == (1, 32)


async def test_the_name_entity_shows_the_configured_name_and_is_unknown_until_read():
    entity, client, _ = make_name_entity()
    assert entity.native_value == "NETGEAR123456_3"
    client.ssid_config = parse_ssid_config(RENAMED)
    assert entity.native_value == "NewName"
    client.ssid_config = None
    assert entity.native_value is None


async def test_setting_the_name_stages_it_and_never_applies():
    entity, client, coordinator = make_name_entity()
    await entity.async_set_value("NewName")
    client.async_stage_ssid_name.assert_awaited_once_with(3, "NewName")
    entity.async_write_ha_state.assert_called_once()
    coordinator.async_request_refresh.assert_awaited_once()
    assert not hasattr(client, "async_apply_changes")


@pytest.mark.parametrize("error", [ValueError("x"), TimeoutError(), aiohttp.ClientConnectionError()])
async def test_a_failed_rename_is_reported_and_the_lock_is_released(error):
    entity, _, coordinator = make_name_entity(error=error)
    with pytest.raises(HomeAssistantError, match="could not be staged"):
        await entity.async_set_value("NewName")
    assert not coordinator._update_lock.locked()
    entity.async_write_ha_state.assert_not_called()


async def test_enabling_the_name_entity_starts_reading_and_removing_it_stops():
    entity, client, coordinator = make_name_entity()
    await entity.async_added_to_hass()
    client.track_ssids.assert_called_once()
    client.track_pending.assert_called_once()  # the Repairs issue that applies the change needs the pending list
    assert client.untrack_ssids in entity._on_remove and client.untrack_pending in entity._on_remove
    coordinator.async_request_refresh.assert_awaited_once()


async def test_the_text_platform_creates_one_entity_per_profile_and_survives_an_unreadable_page():
    from custom_components.netgear_wax import text

    def setup(client):
        coordinator = SimpleNamespace(client=client, get_device_name=lambda: "Office", get_mac=lambda: "00:11:22:33:44:55")
        added = []
        return SimpleNamespace(data={DOMAIN: {"ap": coordinator}}), SimpleNamespace(entry_id="ap"), added

    slots = parse_ssid_config(AP)
    # the profiles are already cached by the switch platform: no second read
    client = SimpleNamespace(supports_ssid_staging=True, ssid_config=slots, async_ssid_config=AsyncMock())
    hass, entry, added = setup(client)
    await text.async_setup_entry(hass, entry, added.extend)
    assert sorted(entity.unique_id for entity in added) == sorted(
        [f"00:11:22:33:44:55_ssid_name_{n}" for n in range(1, 5)] + [f"00:11:22:33:44:55_ssid_password_{n}" for n in range(1, 5)])
    client.async_ssid_config.assert_not_awaited()
    # not cached yet: it is read once
    client = SimpleNamespace(supports_ssid_staging=True, ssid_config=None, async_ssid_config=AsyncMock(return_value=slots))
    hass, entry, added = setup(client)
    await text.async_setup_entry(hass, entry, added.extend)
    assert len(added) == 8
    # unreadable: nothing is created and nothing breaks
    client = SimpleNamespace(supports_ssid_staging=True, ssid_config=None, async_ssid_config=AsyncMock(side_effect=ValueError("x")))
    hass, entry, added = setup(client)
    await text.async_setup_entry(hass, entry, added.extend)
    assert added == []
    # a model without staging support gets nothing
    hass, entry, added = setup(SimpleNamespace())
    await text.async_setup_entry(hass, entry, added.extend)
    assert added == []


# -- hide the name through the client -------------------------------------------------------------

from tests.test_wax_ssid import dialog_page  # noqa: E402

DIALOG = f"{BASE}/admin/network/wifi_Encryption_Combined?netId=wifi0.network3"
HIDDEN_CHANGES = page(("wireless.wifi0_ssid_3.hidden", "1"), ("wireless.wifi1_ssid_3.hidden", "1"))


async def test_hiding_posts_the_verified_body_and_checks_the_result():
    from custom_components.netgear_wax.wax_ssid import hide_form
    client = logged_in([response(AP), response(dialog_page(hidden="0")), response("0"), response(""), response("2"),
                        response(HIDDEN_CHANGES), response(AP)], [response("")])
    await client.async_stage_ssid_hidden(3, True)
    assert client._session.post.call_args.kwargs["data"] == hide_form(parse_ssid_config(AP), 3, True)
    assert paths(client) == [WIRELESS, DIALOG, f"{BASE}/admin/uci/changes_amount", f"{BASE}/admin/system/ajax_setCsrf",
                             f"{BASE}/admin/uci/changes_amount", f"{BASE}/admin/uci/changes", WIRELESS]
    assert client.hidden[3] is True


async def test_a_hidden_state_that_is_already_set_is_not_sent_again():
    client = logged_in([response(AP), response(dialog_page(hidden="1"))])
    await client.async_stage_ssid_hidden(3, True)
    client._session.post.assert_not_called()
    assert client.hidden[3] is True


async def test_an_unreadable_dialog_sends_nothing_when_hiding():
    client = logged_in([response(AP), response("<html>unexpected</html>")])
    with pytest.raises(ValueError, match="could not be read"):
        await client.async_stage_ssid_hidden(3, True)
    client._session.post.assert_not_called()


async def test_hiding_never_mixes_with_changes_home_assistant_did_not_stage():
    other = page(("wireless.wifi1_ssid_2.hidden", "1"))
    client = logged_in([response(AP), response(dialog_page()), response("1"), response(other)])
    with pytest.raises(ValueError, match="did not stage"):
        await client.async_stage_ssid_hidden(3, True)
    client._session.post.assert_not_called()


async def test_a_surprising_result_of_hiding_on_a_clean_access_point_is_discarded():
    surprise = page(("wireless.wifi0_ssid_3.hidden", "1"), ("wireless.wifi1_ssid_3.hidden", "1"), ("wireless.wifi1_ssid_1.disabled", "1"))
    client = logged_in([response(AP), response(dialog_page()), response("0"), response(""), response("3"), response(surprise),
                        response(""), response("")], [response("")])
    with pytest.raises(ValueError, match="it was discarded"):
        await client.async_stage_ssid_hidden(3, True)
    assert paths(client)[-2:] == [f"{BASE}/admin/system/ajax_setCsrf", f"{BASE}/admin/uci/revert?redir="]
    assert 3 not in client.hidden


async def test_the_hidden_states_are_read_only_for_the_profiles_that_are_asked_for_and_a_failure_keeps_the_last(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(client_wax214.time, "monotonic", lambda: now[0])
    client = logged_in([])
    client.ssid_config = parse_ssid_config(AP)
    answers = {n: response(dialog_page(number=n, hidden="1" if n == 2 else "0")) for n in (1, 2, 3, 4)}
    client._session.get.side_effect = [answers[1], answers[2], answers[3], answers[4]]
    await client._refresh_hidden()  # nothing asks for a hidden state: nothing is read
    assert client._session.get.call_count == 0 and client.hidden == {}
    client.track_hidden(3)
    client.track_hidden(2)
    client._session.get.side_effect = [answers[2], answers[3]]
    await client._refresh_hidden()
    assert client.hidden == {2: True, 3: False}  # only profiles 2 and 3 were read, in order
    assert [call.args[0].query["netId"] for call in client._session.get.call_args_list] == ["wifi0.network2", "wifi0.network3"]
    calls = client._session.get.call_count
    await client._refresh_hidden()  # inside the interval: nothing is read
    assert client._session.get.call_count == calls
    now[0] += client_wax214.SSID_REFRESH_INTERVAL + 1
    client._session.get.side_effect = [aiohttp.ClientConnectionError()]
    await client._refresh_hidden()
    assert client.hidden == {2: True, 3: False}  # kept


async def test_asking_for_one_more_profile_reads_it_at_the_next_refresh_and_stopping_removes_it():
    client = logged_in([])
    client.ssid_config = parse_ssid_config(AP)
    client.track_hidden(3)
    client._session.get.side_effect = [response(dialog_page(number=3, hidden="0"))]
    await client._refresh_hidden()
    client._session.get.side_effect = [response(dialog_page(number=3, hidden="0")), response(dialog_page(number=4, hidden="1"))]
    client.track_hidden(4)  # inside the interval, but a new profile is asked for
    await client._refresh_hidden()
    assert client.hidden == {3: False, 4: True}
    client.track_hidden(3)  # a second switch for the same profile
    client.untrack_hidden(3)
    assert client._hidden_wanted() == [3, 4]
    client.untrack_hidden(3)
    client.untrack_hidden(4)
    client.untrack_hidden(4)  # more stops than starts is harmless
    assert client._hidden_trackers == {} and client._hidden_wanted() == []


async def test_a_profile_the_access_point_does_not_offer_is_never_read():
    client = logged_in([])
    client.ssid_config = parse_ssid_config(AP)
    client.track_hidden(9)
    await client._refresh_hidden()
    assert client._session.get.call_count == 0


# -- the password through the client --------------------------------------------------------------

SECRET = "hunter2-secret"
KEY_CHANGES = page(*[(f"wireless.wifi{b}_ssid_3.{o}", SECRET) for b in "01" for o in ("key", "sae_password")])


async def test_changing_the_password_posts_the_verified_body_and_never_leaks_it():
    from custom_components.netgear_wax.wax_ssid import password_form
    client = logged_in([response(AP), response(dialog_page(mode="psk2")), response("0"), response(""), response("4"),
                        response(KEY_CHANGES), response(AP)], [response("")])
    await client.async_stage_ssid_password(3, "Passw0rd!x")
    data = client._session.post.call_args.kwargs["data"]
    assert data == password_form(parse_ssid_config(AP), 3, "psk2", "Passw0rd!x")
    assert data["cbid.wireless.wifi0_ssid_3.encryption"] == "psk2+ccmp"
    # the staged list never keeps the value: it is dropped at parse time
    assert all(change.value is None for change in client.pending)
    assert SECRET not in repr(client.pending) and SECRET not in repr(client._our_changes)


@pytest.mark.parametrize("mode", ["sae-mixed", "psk-mixed", "none"])
async def test_a_network_that_is_not_wpa2_is_refused_before_anything_is_sent(mode):
    client = logged_in([response(AP), response(dialog_page(mode=mode))])
    with pytest.raises(ValueError, match="WPA2") as caught:
        await client.async_stage_ssid_password(3, "Passw0rd!x")
    client._session.post.assert_not_called()
    assert "Passw0rd" not in str(caught.value)


@pytest.mark.parametrize("password", ["short", "", "tab\tpass1"])
async def test_an_invalid_password_is_refused_before_anything_is_sent_and_is_not_echoed(password):
    client = logged_in([response(AP), response(dialog_page())])
    with pytest.raises(ValueError) as caught:
        await client.async_stage_ssid_password(3, password)
    client._session.post.assert_not_called()
    assert password == "" or password not in str(caught.value)


async def test_the_six_collateral_changes_seen_with_an_un_normalised_body_are_refused_and_discarded():
    collateral = page(*[(f"wireless.wifi{b}_ssid_3.{o}", v) for b in "01"
                        for o, v in (("encryption", "psk2"), ("ieee80211w", "0"), ("security", "psk2"))])
    client = logged_in([response(AP), response(dialog_page()), response("0"), response(""), response("6"), response(collateral),
                        response(""), response("")], [response("")])
    with pytest.raises(ValueError, match="it was discarded"):
        await client.async_stage_ssid_password(3, "Passw0rd!x")
    assert paths(client)[-1] == f"{BASE}/admin/uci/revert?redir="


async def test_the_password_never_appears_in_the_request_path_or_in_an_error_chain():
    client = logged_in([response(AP), response(dialog_page()), response("0"), response(""), response("0"), response("0"),
                        response(""), response("")], [response("")])
    with pytest.raises(ValueError) as caught:
        await client.async_stage_ssid_password(3, "Passw0rd!x")  # nothing staged: the AP did not take it
    chain, error = [], caught.value
    while error is not None:
        chain.append(str(error))
        error = error.__cause__ or error.__context__
    assert not any("Passw0rd" in text for text in chain)
    assert not any("Passw0rd" in path for path in paths(client))


# -- the hide switch and the password entity ----------------------------------------------------


def make_hide_switch(hidden=None, error=None):
    client = SimpleNamespace(ssid_config=parse_ssid_config(AP), hidden=hidden if hidden is not None else {3: False}, metrics={},
                             async_stage_ssid_hidden=AsyncMock(side_effect=error), track_ssids=Mock(), untrack_ssids=Mock(), track_pending=Mock(), untrack_pending=Mock(),
                             track_hidden=Mock(), untrack_hidden=Mock())
    coordinator = SimpleNamespace(client=client, _update_lock=asyncio.Lock(), async_request_refresh=AsyncMock(),
                                  get_device_name=lambda: "Office", get_mac=lambda: "00:11:22:33:44:55",
                                  async_add_listener=Mock(return_value=Mock()))
    entity = switch.NetgearSsidHiddenSwitch(coordinator, SimpleNamespace(entry_id="ap"), 3)
    entity.async_write_ha_state = Mock()
    return entity, client, coordinator


async def test_the_hide_switch_is_a_disabled_by_default_config_entity_with_a_stable_identity():
    entity, *_ = make_hide_switch()
    assert entity.entity_registry_enabled_default is False
    assert entity.unique_id == "00:11:22:33:44:55_ssid_hidden_3"
    assert entity.name == "Office SSID 3 hidden"
    assert entity.extra_state_attributes == {"ssid_name": "NETGEAR123456_3"}


async def test_the_hide_switch_state_is_the_hidden_flag_and_unknown_until_read():
    entity, client, _ = make_hide_switch()
    assert entity.is_on is False
    client.hidden = {3: True}
    assert entity.is_on is True
    client.hidden = {}
    assert entity.is_on is None


async def test_turning_the_hide_switch_stages_and_never_applies():
    entity, client, coordinator = make_hide_switch()
    await entity.async_turn_on()
    await entity.async_turn_off()
    assert [call.args for call in client.async_stage_ssid_hidden.await_args_list] == [(3, True), (3, False)]
    assert entity.async_write_ha_state.call_count == 2 and coordinator.async_request_refresh.await_count == 2
    assert not hasattr(client, "async_apply_changes")


@pytest.mark.parametrize("error", [ValueError("x"), TimeoutError(), aiohttp.ClientConnectionError()])
async def test_a_failed_hide_is_reported_and_the_lock_is_released(error):
    entity, _, coordinator = make_hide_switch(error=error)
    with pytest.raises(HomeAssistantError, match="could not be staged"):
        await entity.async_turn_on()
    assert not coordinator._update_lock.locked()


async def test_enabling_the_hide_switch_tracks_both_the_profiles_and_the_hidden_states():
    entity, client, _ = make_hide_switch()
    await entity.async_added_to_hass()
    client.track_ssids.assert_called_once()
    client.track_pending.assert_called_once()
    client.track_hidden.assert_called_once_with(3)  # only this profile's hidden state
    assert client.untrack_ssids in entity._on_remove
    for callback in entity._on_remove:
        callback()
    client.untrack_hidden.assert_called_once_with(3)


def make_password_entity(error=None):
    client = SimpleNamespace(ssid_config=parse_ssid_config(AP), metrics={}, async_stage_ssid_password=AsyncMock(side_effect=error),
                             track_ssids=Mock(), untrack_ssids=Mock(), track_pending=Mock(), untrack_pending=Mock())
    coordinator = SimpleNamespace(client=client, _update_lock=asyncio.Lock(), async_request_refresh=AsyncMock(),
                                  get_device_name=lambda: "Office", get_mac=lambda: "00:11:22:33:44:55",
                                  async_add_listener=Mock(return_value=Mock()))
    from custom_components.netgear_wax import text
    entity = text.NetgearSsidPasswordText(coordinator, SimpleNamespace(entry_id="ap"), 3)
    entity.async_write_ha_state = Mock()
    return entity, client, coordinator


async def test_the_password_entity_is_write_only_disabled_by_default_and_a_password_box():
    from homeassistant.components.text import TextMode
    entity, *_ = make_password_entity()
    assert entity.entity_registry_enabled_default is False
    assert entity.mode == TextMode.PASSWORD
    assert entity.unique_id == "00:11:22:33:44:55_ssid_password_3"
    assert entity.native_value is None  # it never shows what is set
    assert (entity.native_min, entity.native_max) == (8, 64)


async def test_setting_the_password_stages_it_and_never_stores_or_shows_it():
    entity, client, coordinator = make_password_entity()
    await entity.async_set_value("Passw0rd!x")
    client.async_stage_ssid_password.assert_awaited_once_with(3, "Passw0rd!x")
    assert entity.native_value is None and "Passw0rd" not in repr(entity.__dict__)
    coordinator.async_request_refresh.assert_awaited_once()


@pytest.mark.parametrize("error", [ValueError("only WPA2"), TimeoutError(), aiohttp.ClientConnectionError()])
async def test_a_failed_password_change_is_reported_without_the_password_and_the_lock_is_released(error):
    entity, _, coordinator = make_password_entity(error=error)
    with pytest.raises(HomeAssistantError, match="could not be staged") as caught:
        await entity.async_set_value("Passw0rd!x")
    assert "Passw0rd" not in str(caught.value) and not coordinator._update_lock.locked()


async def test_the_platforms_create_the_hide_and_password_entities_for_every_profile():
    from custom_components.netgear_wax import text
    slots = parse_ssid_config(AP)

    def setup(client):
        coordinator = SimpleNamespace(client=client, get_device_name=lambda: "Office", get_mac=lambda: "00:11:22:33:44:55")
        return SimpleNamespace(data={DOMAIN: {"ap": coordinator}}), SimpleNamespace(entry_id="ap"), []

    client = SimpleNamespace(supports_ssid_staging=True, ssid_config=slots, async_ssid_config=AsyncMock())
    hass, entry, added = setup(client)
    await text.async_setup_entry(hass, entry, added.extend)
    ids = sorted(entity.unique_id for entity in added)
    assert ids == sorted([f"00:11:22:33:44:55_ssid_name_{n}" for n in range(1, 5)] + [f"00:11:22:33:44:55_ssid_password_{n}" for n in range(1, 5)])
    hass, entry, added = make_setup(config=slots)[:3]
    await switch.async_setup_entry(hass, entry, added_add := (lambda entities, bag=added: bag.extend(entities)))
    assert sum(isinstance(entity, switch.NetgearSsidHiddenSwitch) for entity in added) == 4


# -- names: the profile number never changes, the live network name is an attribute ----------------


async def test_every_ssid_entity_is_named_by_the_profile_number_and_shows_the_live_name_as_an_attribute():
    from custom_components.netgear_wax import text
    switch_entity, client, coordinator = make_switch()
    entry = SimpleNamespace(entry_id="ap")
    entities = {
        "switch": switch_entity,
        "hidden": switch.NetgearSsidHiddenSwitch(coordinator, entry, 3),
        "name": text.NetgearSsidNameText(coordinator, entry, 3),
        "password": text.NetgearSsidPasswordText(coordinator, entry, 3),
    }
    assert [entity.name for entity in entities.values()] == ["Office SSID 3 5 GHz", "Office SSID 3 hidden", "Office SSID 3 name",
                                                              "Office SSID 3 password"]
    assert all(entity.extra_state_attributes["ssid_name"] == "NETGEAR123456_3" for entity in entities.values())
    # the profile is renamed: the names stay, the attribute follows, and nothing secret is added
    client.ssid_config = parse_ssid_config(AP.replace("NETGEAR123456_3", "Visitors"))
    assert [entity.name for entity in entities.values()] == ["Office SSID 3 5 GHz", "Office SSID 3 hidden", "Office SSID 3 name",
                                                              "Office SSID 3 password"]
    assert all(entity.extra_state_attributes["ssid_name"] == "Visitors" for entity in entities.values())
    assert set(entities["password"].extra_state_attributes) == {"ssid_name"}


async def test_the_last_saved_name_is_remembered_unless_a_rename_is_waiting():
    client = logged_in([response(AP)])
    await client._read_ssid_config()
    assert client.known_names[3] == "NETGEAR123456_3"
    renamed = AP.replace("NETGEAR123456_3", "Visitors")
    client.pending = parse_changes(page(("wireless.wifi0_ssid_3.ssid", "visitors"), ("wireless.wifi1_ssid_3.ssid", "visitors")))
    client._session.get.side_effect = [response(renamed)]
    await client._read_ssid_config()
    assert client.ssid_config[3].name == "Visitors" and client.known_names[3] == "NETGEAR123456_3"  # the old name is kept
    client.pending = []  # applied: the new name is now the saved one
    client._session.get.side_effect = [response(renamed)]
    await client._read_ssid_config()
    assert client.known_names[3] == "Visitors"
