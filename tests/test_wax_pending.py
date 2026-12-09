"""Pending changes of the original WAX214: parsing the AP's page, secrets, descriptions."""

import pytest

from custom_components.netgear_wax.wax_pending import (
    RESTART_WARNING, Change, describe_changes, expected_runtime, parse_changes,
)

LEGEND = (
    '<div class="uci-change-legend"><div class="uci-change-legend-label"><ins>&#160;</ins> Section added</div>'
    '<div class="uci-change-legend-label"><del>&#160;</del> Section removed</div>'
    '<div class="uci-change-legend-label"><var><ins>&#160;</ins></var> Option changed</div>'
    '<div class="uci-change-legend-label"><var><del>&#160;</del></var> Option removed</div>'
    '<br style="clear:both" /></div><br />'
)


def page(*entries):
    """Build the page the AP serves: sections of changed options, as captured from a real AP."""
    sections = {}
    for path, value in entries:
        config, section, _ = path.split(".")
        sections.setdefault(f"{config}.{section}", []).append((path, value))
    body = "".join(
        f"<var>{name}<br />" + "".join(f"<ins>{path} = <strong>{value}</strong><br /></ins>" for path, value in items) + "</var><br />"
        for name, items in sections.items()
    )
    return f"<html><body>{LEGEND}<div class=\"uci-change-list\">{body}</div></body></html>"


GUEST_OFF = (("dhcp.guest.ignore", "1"), ("wireless.wifi1.ath_count", "1"), ("wireless.wifi1_ssid_3.disabled", "1"))


def test_a_real_looking_page_is_parsed_into_changes():
    changes = parse_changes(page(*GUEST_OFF))
    assert changes == [
        Change("dhcp", "guest", "ignore", "1"),
        Change("wireless", "wifi1", "ath_count", "1"),
        Change("wireless", "wifi1_ssid_3", "disabled", "1"),
    ]
    assert [change.path for change in changes] == ["dhcp.guest.ignore", "wireless.wifi1.ath_count", "wireless.wifi1_ssid_3.disabled"]


def test_an_empty_list_is_an_empty_result_and_a_missing_list_is_not_understood():
    assert parse_changes('<div class="uci-change-list"></div>') == []
    assert parse_changes("<html>There are no pending changes!</html>") is None


@pytest.mark.parametrize("document", [None, 5, "", "<html></html>"])
def test_other_documents_are_never_mistaken_for_a_list(document):
    assert parse_changes(document) is None


@pytest.mark.parametrize("markup", [
    # a removed option, a removed section or an added section is not understood
    '<var>wireless.wifi1_ssid_3<br /><del>wireless.wifi1_ssid_3.hidden</del></var>',
    '<var>wireless.wifi1_ssid_3<br /><ins>wireless.wifi1_ssid_3.hidden = <strong>1</strong><br /></ins></var><del>x</del>',
    # a path outside the supported configs
    '<var>system.main<br /><ins>system.main.hostname = <strong>x</strong><br /></ins></var>',
    # markup inside a value
    '<var>wireless.wifi1_ssid_3<br /><ins>wireless.wifi1_ssid_3.ssid = <strong><b>x</b></strong><br /></ins></var>',
    # stray text
    '<var>wireless.wifi1_ssid_3<br /><ins>wireless.wifi1_ssid_3.hidden = <strong>1</strong><br /></ins></var>surprise',
])
def test_anything_unexpected_makes_the_whole_page_unsupported(markup):
    assert parse_changes(f'<div class="uci-change-list">{markup}</div>') is None


@pytest.mark.parametrize("option", ["key", "key1", "sae_password", "password", "auth_secret", "psk", "mgmtKey", "Key"])
def test_secret_values_are_dropped_at_parse_time(option):
    changes = parse_changes(page((f"wireless.wifi1_ssid_3.{option}", "hunter2-secret")))
    assert changes[0].secret and changes[0].value is None
    assert "hunter2" not in repr(changes)


def test_a_password_change_is_reported_once_and_never_shows_the_value():
    changes = parse_changes(page(
        ("wireless.wifi0_ssid_3.key", "hunter2-secret"), ("wireless.wifi0_ssid_3.sae_password", "hunter2-secret"),
        ("wireless.wifi1_ssid_3.key", "hunter2-secret"), ("wireless.wifi1_ssid_3.sae_password", "hunter2-secret"),
    ))
    result = describe_changes(changes, {"wifi0_ssid_3": "Guest", "wifi1_ssid_3": "Guest"})
    assert "hunter2" not in repr(result)
    assert result["lines"] == ["Change the password of: Guest"]  # one line, although the AP stores it four times
    assert result["count"] == 1
    assert "Every device must reconnect with the new password." in result["warnings"]


def test_guest_off_is_explained_with_warnings_and_the_restart_notice_last():
    result = describe_changes(parse_changes(page(*GUEST_OFF)), {"wifi1_ssid_3": "Guest"})
    assert result["lines"] == ["Switch OFF: Guest (5 GHz)"]
    assert result["extras"] == ["Guest network addressing (DHCP) is switched off", "The 5 GHz radio keeps 1 active network"]
    assert result["warnings"][0] == "Devices on a switched-off network lose Wi-Fi."
    assert result["warnings"][-1] == RESTART_WARNING


def test_a_band_with_no_active_network_is_flagged_as_the_whole_radio_going_off():
    result = describe_changes(parse_changes(page(("wireless.wifi1.ath_count", "0"))))
    assert result["lines"] == ["Turn OFF the 5 GHz radio (no active network left)"]
    assert result["extras"] == []
    assert "Every network on that band goes off." in result["warnings"]


def test_other_changes_are_described_hide_rename_block_and_unknown_ones():
    changes = parse_changes(page(
        ("wireless.wifi1_ssid_3.hidden", "1"), ("wireless.wifi1_ssid_3.ssid", "newname"),
        ("wireless.wifi1_ssid_3.denymaclist", "02:aa:bb:cc:dd:ee"), ("wireless.wifi1_ssid_3.macfilter", "deny"),
        ("network.lan.ipaddr", "192.0.2.9"),
    ))
    described = describe_changes(changes)
    assert described["lines"] == [
        "Hide the network name: SSID 3",
        "Rename: SSID 3 to newname",
        "Block client 02:aa:bb:cc:dd:ee on SSID 3",
        "Other change: network.lan.ipaddr = 192.0.2.9",
    ]
    assert described["extras"] == ["MAC filter mode on SSID 3: deny"]
    assert described["count"] == 4
    warnings = describe_changes(changes)["warnings"]
    assert "Some changes were not made by Home Assistant; check them before applying." in warnings


def test_a_secret_in_an_unrecognised_place_still_hides_its_value():
    changes = parse_changes(page(("network.lan.password", "topsecret")))
    result = describe_changes(changes)
    assert "topsecret" not in repr(result)
    assert result["lines"] == ["Other change: network.lan.password (value hidden)"]


def test_switching_a_network_on_and_showing_its_name_are_described_as_actions():
    result = describe_changes(parse_changes(page(("wireless.wifi0_ssid_2.disabled", "0"), ("wireless.wifi0_ssid_2.hidden", "0"))),
                              {"wifi0_ssid_2": "Home"})
    assert result["lines"] == ["Switch ON: Home (2.4 GHz)", "Show the network name: Home"]  # a name is not per band
    assert result["extras"] == []


def test_the_expected_runtime_follows_the_disabled_flags_only():
    changes = parse_changes(page(("wireless.wifi1_ssid_3.disabled", "1"), ("wireless.wifi0_ssid_2.disabled", "0"),
                                 ("wireless.wifi1.ath_count", "1"), ("wireless.wifi1_ssid_3.hidden", "1")))
    assert expected_runtime(changes) == {"wifi1_ssid_3": False, "wifi0_ssid_2": True}
    assert expected_runtime([]) == {}


def test_a_setting_the_ap_records_once_per_band_is_shown_once_per_profile():
    both = parse_changes(page(
        ("wireless.wifi0_ssid_3.hidden", "1"), ("wireless.wifi1_ssid_3.hidden", "1"),
        ("wireless.wifi0_ssid_3.ssid", "test"), ("wireless.wifi1_ssid_3.ssid", "test"),
        ("wireless.wifi0_ssid_3.denymaclist", "02:aa:bb:cc:dd:ee"), ("wireless.wifi1_ssid_3.denymaclist", "02:aa:bb:cc:dd:ee"),
        ("wireless.wifi0_ssid_3.macfilter", "deny"), ("wireless.wifi1_ssid_3.macfilter", "deny"),
        *[(f"wireless.wifi{b}_ssid_3.{o}", "secret-value") for b in "01" for o in ("key", "sae_password")]))
    result = describe_changes(both, {"wifi0_ssid_3": "Guest", "wifi1_ssid_3": "Guest"})
    assert result["lines"] == ["Hide the network name: Guest", "Rename: Guest to test",
                               "Block client 02:aa:bb:cc:dd:ee on Guest", "Change the password of: Guest"]
    assert result["extras"] == ["MAC filter mode on Guest: deny"]
    assert result["count"] == 4 and "secret-value" not in repr(result)


def test_a_rename_names_the_profile_as_it_is_called_now_and_never_says_rename_x_to_x():
    changes = parse_changes(page(("wireless.wifi1_ssid_3.ssid", "newname"), ("wireless.wifi0_ssid_3.ssid", "newname")))
    assert describe_changes(changes, {"wifi1_ssid_3": "Guest"})["lines"] == ["Rename: Guest to newname"]
    # when the only name known is the staged one, the profile is named by its number instead
    assert describe_changes(changes, {"wifi1_ssid_3": "NewName"})["lines"] == ["Rename: SSID 3 to newname"]


def test_the_count_is_what_the_user_changed_not_the_access_points_option_count():
    guest_off = parse_changes(page(*GUEST_OFF))  # three options on the AP
    result = describe_changes(guest_off)
    assert result["count"] == 1 and len(guest_off) == 3
    only_automatic = parse_changes(page(("dhcp.guest.ignore", "1")))
    assert describe_changes(only_automatic)["count"] == 1  # never reported as zero while something waits
    assert describe_changes([])["count"] == 0
