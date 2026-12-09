"""Original WAX214: the transmit power scale of each radio (Full / Half / Quarter), mocked AP."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.netgear_wax import client_wax214, select
from custom_components.netgear_wax.const import DOMAIN
from custom_components.netgear_wax.wax_pending import describe_changes, expected_scale, parse_changes
from custom_components.netgear_wax.wax_ssid import (
    POWER_SCALES, RADIOS, flag_form, parse_power_scale, parse_ssid_config, scale_delta_ok, scale_form,
)
from tests.test_wax214 import response
from tests.test_wax214_apply import BASE, paths
from tests.test_wax214_ssid_staging import AP, WIRELESS, logged_in
from tests.test_wax_pending import page

pytestmark = pytest.mark.asyncio


def scale_page(device="wifi0", selected="0", extra=""):
    """The part of network/wifi_device?device=... that holds the radio's transmit power scale."""
    options = "".join(f'<option value="{value}"{" selected" if value == selected else ""}>{label}</option>'
                      for value, label in POWER_SCALES.items())
    return f'<table><tr name="transmitpowerscale"><td><select name="cbid.wireless.{device}.tpscale">{options}</select></td></tr>{extra}</table>'


REAL_SLEEP = asyncio.sleep


@pytest.fixture(autouse=True)
def fast_sleep(monkeypatch):
    async def instant(delay=0, *args):
        await REAL_SLEEP(0)
    monkeypatch.setattr(client_wax214.asyncio, "sleep", instant)


# -- reading the current value -----------------------------------------------------------------

@pytest.mark.parametrize("selected,expected", [("0", "0"), ("1", "1"), ("2", "2")])
async def test_the_selected_option_is_the_current_scale(selected, expected):
    assert parse_power_scale(scale_page(selected=selected), "wifi0") == expected


async def test_a_page_without_a_marked_option_reads_as_the_first_option():
    assert parse_power_scale(scale_page(selected="none"), "wifi0") == "0"


@pytest.mark.parametrize("document,device", [
    (scale_page(), "wifi2"), (scale_page(device="wifi1"), "wifi0"), ("<html>nothing</html>", "wifi0"), (None, "wifi0"), (5, "wifi0"),
    (scale_page() + scale_page(), "wifi0"),                                    # two fields: not understood
    (scale_page().replace('<option value="2">', '<option value="7" selected>'), "wifi0"),   # a marked option with an unknown value
    ('<input name="cbid.wireless.wifi0.tpscale" value="1">', "wifi0"),         # not a select
])
async def test_a_page_that_is_not_understood_gives_none(document, device):
    assert parse_power_scale(document, device) is None


# -- the request body and the exact-change check ------------------------------------------------

async def test_the_body_is_the_complete_unchanged_flag_set_plus_the_scale():
    slots = parse_ssid_config(AP)
    form = scale_form(slots, "wifi1", "1")
    expected = flag_form(slots, min(slots), "0", slots[min(slots)].bands["0"])
    assert form == {**expected, "cbid.wireless.wifi1.tpscale": "1"}
    assert sum(1 for key in form if key.endswith(".tpscale")) == 1


@pytest.mark.parametrize("device,scale", [("wifi2", "1"), ("wifi0", "3"), ("wifi0", ""), ("", "0"), ("wifi0", 1)])
async def test_an_unknown_radio_or_scale_builds_nothing(device, scale):
    with pytest.raises(ValueError):
        scale_form(parse_ssid_config(AP), device, scale)


async def test_without_profiles_nothing_is_built():
    with pytest.raises(ValueError):
        scale_form({}, "wifi0", "1")


def changes(*entries):
    return parse_changes(page(*entries))


async def test_only_the_radios_own_option_may_appear():
    assert scale_delta_ok([], changes(("wireless.wifi0.tpscale", "1")), "wifi0", "1")


@pytest.mark.parametrize("after", [
    (("wireless.wifi0.tpscale", "2"),),                                                      # wrong value
    (("wireless.wifi0.tpscale", "1"), ("wireless.wifi1_ssid_1.disabled", "1")),              # collateral change
    (("wireless.wifi1.tpscale", "1"),),                                                      # the other radio
    (),                                                                                      # nothing staged at all
])
async def test_anything_else_is_refused(after):
    assert not scale_delta_ok([], changes(*after), "wifi0", "1")


async def test_staging_the_saved_value_again_removes_the_option_and_is_accepted_when_replacing_a_staged_one():
    assert scale_delta_ok(changes(("wireless.wifi0.tpscale", "1")), [], "wifi0", "0")


async def test_earlier_changes_must_stay_exactly_as_they_were():
    earlier = changes(("wireless.wifi1_ssid_2.hidden", "1"))
    assert scale_delta_ok(earlier, changes(("wireless.wifi1_ssid_2.hidden", "1"), ("wireless.wifi0.tpscale", "1")), "wifi0", "1")
    assert not scale_delta_ok(earlier, changes(("wireless.wifi1_ssid_2.hidden", "0"), ("wireless.wifi0.tpscale", "1")), "wifi0", "1")
    assert not scale_delta_ok(earlier, changes(("wireless.wifi0.tpscale", "1")), "wifi0", "1")


# -- plain words -------------------------------------------------------------------------------

async def test_the_change_is_described_per_band_with_a_range_warning_only_when_lowering():
    result = describe_changes(changes(("wireless.wifi0.tpscale", "1"), ("wireless.wifi1.tpscale", "2")))
    assert result["lines"] == ["Transmit power scale (2.4 GHz): Half", "Transmit power scale (5 GHz): Quarter"]
    assert result["count"] == 2
    assert any("shortens the Wi-Fi range" in warning for warning in result["warnings"])
    full = describe_changes(changes(("wireless.wifi0.tpscale", "0")))
    assert full["lines"] == ["Transmit power scale (2.4 GHz): Full"]
    assert not any("shortens" in warning for warning in full["warnings"])


async def test_an_unknown_scale_value_is_shown_as_an_other_change():
    result = describe_changes(changes(("wireless.wifi0.tpscale", "9")))
    assert result["lines"] == ["Other change: wireless.wifi0.tpscale = 9"]


async def test_the_expected_scales_come_from_the_staged_list():
    assert expected_scale(changes(("wireless.wifi0.tpscale", "1"), ("wireless.wifi1.tpscale", "0"),
                                  ("wireless.wifi0.tpscale_other", "2"), ("wireless.wifi1_ssid_1.disabled", "1"))) == {"wifi0": "1", "wifi1": "0"}
    assert expected_scale(changes(("wireless.wifi0.tpscale", "9"))) == {} and expected_scale([]) == {}


# -- staging through the client ------------------------------------------------------------------

HALF = page(("wireless.wifi0.tpscale", "1"))


async def test_staging_a_scale_posts_the_verified_body_and_checks_the_result():
    client = logged_in([response(AP), response(scale_page("wifi0", "0")), response("0"), response(""), response("1"), response(HALF), response(AP)],
                       [response("")])
    await client.async_stage_power_scale("wifi0", "1")
    assert client._session.post.call_args.kwargs["data"] == scale_form(parse_ssid_config(AP), "wifi0", "1")
    assert client._session.post.call_args.args[0].path == f"{BASE}/admin/network/wireless_device"
    assert paths(client)[1] == f"{BASE}/admin/network/wifi_device?device=wifi0"
    assert client.power_scale["wifi0"] == "1"
    assert ("wireless.wifi0.tpscale", "1") in client._our_changes


async def test_a_scale_the_configuration_already_has_is_not_sent_again():
    client = logged_in([response(AP), response(scale_page("wifi1", "2"))])
    await client.async_stage_power_scale("wifi1", "2")
    client._session.post.assert_not_called()
    assert client.power_scale["wifi1"] == "2"


@pytest.mark.parametrize("device,scale", [("wifi2", "1"), ("wifi0", "5")])
async def test_an_invalid_radio_or_scale_sends_nothing(device, scale):
    client = logged_in([response(AP)])
    with pytest.raises(ValueError):
        await client.async_stage_power_scale(device, scale)
    client._session.post.assert_not_called()


async def test_an_unreadable_current_scale_stops_before_anything_is_sent():
    client = logged_in([response(AP), response("<html>nothing</html>")])
    with pytest.raises(ValueError, match="could not be read"):
        await client.async_stage_power_scale("wifi0", "1")
    client._session.post.assert_not_called()


async def test_a_scale_never_mixes_with_changes_home_assistant_did_not_stage():
    client = logged_in([response(AP), response(scale_page()), response("1"), response(page(("wireless.wifi1_ssid_2.hidden", "1")))])
    with pytest.raises(ValueError, match="did not stage"):
        await client.async_stage_power_scale("wifi0", "1")
    client._session.post.assert_not_called()


async def test_a_surprising_result_on_a_clean_access_point_is_discarded():
    surprise = page(("wireless.wifi0.tpscale", "1"), ("wireless.wifi1_ssid_1.disabled", "1"))
    client = logged_in([response(AP), response(scale_page()), response("0"), response(""), response("2"), response(surprise), response(""), response("")],
                       [response("")])
    with pytest.raises(ValueError, match="it was discarded"):
        await client.async_stage_power_scale("wifi0", "1")
    assert paths(client)[-2:] == [f"{BASE}/admin/system/ajax_setCsrf", f"{BASE}/admin/uci/revert?redir="]
    assert client.pending == [] and not client._our_changes


async def test_the_cache_is_read_for_both_radios_and_a_failed_read_keeps_the_last_value():
    client = logged_in([response(scale_page("wifi0", "1")), response(scale_page("wifi1", "2"))])
    assert await client.async_power_scale() == {"wifi0": "1", "wifi1": "2"}
    failing = logged_in([response(status=500)])
    failing.power_scale = {"wifi0": "1"}
    await failing.async_power_scale()
    assert failing.power_scale == {"wifi0": "1"}


async def test_reading_only_happens_while_a_power_scale_entity_is_enabled():
    client = logged_in([])
    assert client._scale_trackers == 0
    client.track_power_scale()
    client.track_power_scale()
    client.untrack_power_scale()
    assert client._scale_trackers == 1
    client.untrack_power_scale()
    client.untrack_power_scale()
    assert client._scale_trackers == 0


# -- reading it back after an apply --------------------------------------------------------------

async def test_the_saved_scale_is_checked_after_an_apply_and_a_mismatch_keeps_the_reminder():
    from tests.test_wax214_apply import reply_for
    client = logged_in([response("1"), response(HALF), response(""), response(reply_for("wireless")), response("OK"), response("finish"),
                        response({"wifinets": []}), response(scale_page("wifi0", "0"))])
    with pytest.raises(ValueError, match="transmit power scale is not as requested"):
        await client.async_apply_changes()
    assert client.inactive_commit is not None and client.inactive_commit["scale"] == {"wifi0": "1"}


async def test_a_matching_scale_after_an_apply_finishes_cleanly():
    from tests.test_wax214_apply import reply_for
    client = logged_in([response("1"), response(HALF), response(""), response(reply_for("wireless")), response("OK"), response("finish"),
                        response({"wifinets": []}), response(scale_page("wifi0", "1"))])
    await client.async_apply_changes()
    assert client.inactive_commit is None and client.power_scale["wifi0"] == "1"


@pytest.mark.parametrize("gets", [[response(status=500)], [response("<html>nothing</html>")]])
async def test_a_scale_that_cannot_be_read_back_is_skipped_not_failed(gets):
    client = logged_in(gets)
    await client._verify_power_scale({"wifi0": "1"})
    assert client.power_scale == {}


async def test_nothing_is_read_when_no_scale_changed():
    client = logged_in([])
    await client._verify_power_scale({})
    await client._verify_power_scale(None)
    client._session.get.assert_not_called()


@pytest.mark.parametrize("extra,valid", [
    ({}, True), ({"scale": {"wifi0": "1", "wifi1": "0"}}, True),
    ({"scale": {"wifi2": "1"}}, False), ({"scale": {"wifi0": "9"}}, False), ({"scale": ["x"]}, False), ({"scale": {"wifi0": 1}}, False)])
async def test_the_stored_scales_are_validated(extra, valid):
    from custom_components.netgear_wax.client_wax214 import restore_inactive_commit
    result = restore_inactive_commit({"services": "wireless", "expected": {}, **extra})
    assert (result is not None) is valid
    if valid:
        assert result["scale"] == extra.get("scale", {})


# -- the entity and its setup -------------------------------------------------------------------------

def make_entity(device="wifi0", scale=None, error=None):
    client = SimpleNamespace(supports_power_scale=True, power_scale=scale if scale is not None else {"wifi0": "0", "wifi1": "2"},
                             track_power_scale=Mock(), untrack_power_scale=Mock(), track_pending=Mock(), untrack_pending=Mock(), async_stage_power_scale=AsyncMock(side_effect=error))
    coordinator = SimpleNamespace(client=client, _update_lock=asyncio.Lock(), async_request_refresh=AsyncMock(),
                                  get_device_name=lambda: "Office", get_mac=lambda: "00:11:22:33:44:55", async_add_listener=Mock(return_value=Mock()))
    entity = select.NetgearPowerScaleSelect(coordinator, SimpleNamespace(entry_id="ap"), device)
    entity.async_write_ha_state = Mock()
    return entity, client, coordinator


async def test_the_entity_is_a_disabled_by_default_config_select_with_a_stable_identity():
    entity, *_ = make_entity()
    assert entity.entity_registry_enabled_default is False
    assert entity.unique_id == "00:11:22:33:44:55_power_scale_wifi0"
    assert make_entity("wifi1")[0].unique_id == "00:11:22:33:44:55_power_scale_wifi1"
    assert entity.name == "Office 2.4 GHz transmit power" and make_entity("wifi1")[0].name == "Office 5 GHz transmit power"
    assert entity.options == ["Full", "Half", "Quarter"]


async def test_the_entity_shows_the_configured_scale_and_is_unknown_until_read():
    entity, client, _ = make_entity()
    assert entity.current_option == "Full"
    assert make_entity("wifi1")[0].current_option == "Quarter"
    client.power_scale = {}
    assert entity.current_option is None
    client.power_scale = {"wifi0": "7"}
    assert entity.current_option is None


async def test_enabling_the_entity_starts_reading_and_removing_it_stops():
    entity, client, coordinator = make_entity()
    entity.hass = SimpleNamespace()
    await entity.async_added_to_hass()
    client.track_power_scale.assert_called_once()
    client.track_pending.assert_called_once()  # the Repairs issue that applies the change needs the pending list
    assert client.untrack_power_scale in entity._on_remove and client.untrack_pending in entity._on_remove
    coordinator.async_request_refresh.assert_awaited()


@pytest.mark.parametrize("option,value", [("Full", "0"), ("Half", "1"), ("Quarter", "2")])
async def test_selecting_an_option_stages_the_scale_and_never_applies(option, value):
    entity, client, coordinator = make_entity()
    await entity.async_select_option(option)
    client.async_stage_power_scale.assert_awaited_once_with("wifi0", value)
    entity.async_write_ha_state.assert_called_once()
    coordinator.async_request_refresh.assert_awaited_once()
    assert not hasattr(client, "async_apply_changes")


async def test_an_unknown_option_sends_nothing():
    entity, client, _ = make_entity()
    with pytest.raises(HomeAssistantError):
        await entity.async_select_option("Eighth")
    client.async_stage_power_scale.assert_not_awaited()


@pytest.mark.parametrize("error", [ValueError("x"), TimeoutError(), aiohttp.ClientConnectionError()])
async def test_a_failure_while_staging_is_reported_without_details_of_the_access_point(error):
    entity, _, _ = make_entity(error=error)
    with pytest.raises(HomeAssistantError, match="could not be staged"):
        await entity.async_select_option("Half")
    entity.async_write_ha_state.assert_not_called()


async def test_the_platform_creates_one_entity_per_radio_only_for_supporting_clients():
    def setup(client):
        coordinator = SimpleNamespace(client=client, get_device_name=lambda: "Office", get_mac=lambda: "00:11:22:33:44:55")
        return SimpleNamespace(data={DOMAIN: {"ap": coordinator}}), SimpleNamespace(entry_id="ap"), []

    client = SimpleNamespace(supports_power_scale=True, async_power_scale=AsyncMock(return_value={"wifi0": "0", "wifi1": "0"}))
    hass, entry, added = setup(client)
    await select.async_setup_entry(hass, entry, added.extend)
    assert sorted(entity.unique_id for entity in added) == [f"00:11:22:33:44:55_power_scale_{device}" for device in RADIOS]

    hass, entry, added = setup(SimpleNamespace(supports_power_scale=False, async_power_scale=AsyncMock()))
    await select.async_setup_entry(hass, entry, added.extend)
    assert added == []

    for error in (aiohttp.ClientConnectionError(), ValueError("x"), TimeoutError()):
        hass, entry, added = setup(SimpleNamespace(supports_power_scale=True, async_power_scale=AsyncMock(side_effect=error)))
        await select.async_setup_entry(hass, entry, added.extend)
        assert added == []
