"""The saved-but-not-running screens list what was saved, in the same words as the Apply screen."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.data_entry_flow import FlowResultType

from custom_components.netgear_wax import repairs
from custom_components.netgear_wax.const import DOMAIN
from custom_components.netgear_wax.repairs import ActivateCommitRepairFlow
from custom_components.netgear_wax.wax_pending import describe_commit

pytestmark = pytest.mark.asyncio

COMMIT = {"services": "dhcp,wireless", "expected": {"wifi1_ssid_3": False, "wifi0_ssid_3": False},
          "names": {"wifi0_ssid_3": "Visitors", "wifi1_ssid_3": "Visitors"}, "hidden": {"3": True, "10": False},
          "scale": {"wifi0": "2", "wifi1": "0"}}
NAMES = {"wifi0_ssid_3": "Guest", "wifi1_ssid_3": "Guest"}


async def test_each_saved_change_is_described_once_in_the_words_of_the_apply_screen():
    assert describe_commit(COMMIT, NAMES) == [
        "Switch OFF: Guest (2.4 GHz)", "Switch OFF: Guest (5 GHz)", "Rename: Guest to Visitors",
        "Hide the network name: Guest", "Show the network name: SSID 10",
        "Transmit power scale (2.4 GHz): Quarter", "Transmit power scale (5 GHz): Full",
    ]


async def test_a_name_that_already_shows_is_described_from_its_slot_and_unknown_things_are_skipped():
    commit = {"expected": {"wifi9": True, "wifi1_ssid_3": True}, "names": {"wifi1_ssid_3": "guest"},
              "hidden": {}, "scale": {"wifi7": "1", "wifi0": "9"}}
    assert describe_commit(commit, {"wifi1_ssid_3": "Guest"}) == ["Switch ON: Guest (5 GHz)", "Rename: SSID 3 to guest"]
    assert describe_commit(None) == [] and describe_commit({}) == []


def make_flow(commit=COMMIT):
    client = SimpleNamespace(inactive_commit=commit, metrics={"networks": {}}, ssid_config=None)
    coordinator = SimpleNamespace(client=client, _update_lock=asyncio.Lock(), async_request_refresh=AsyncMock())
    flow = ActivateCommitRepairFlow("entry")
    flow.hass = SimpleNamespace(data={DOMAIN: {"entry": coordinator}}, async_create_task=lambda coro: asyncio.ensure_future(coro))
    flow.handler, flow.flow_id = DOMAIN, "f"
    return flow, client


@pytest.fixture(autouse=True)
def issues(monkeypatch):
    monkeypatch.setattr(repairs.ir, "async_delete_issue", Mock())


async def test_the_menu_and_the_confirmation_both_list_what_will_start():
    flow, _ = make_flow()
    menu = await flow.async_step_init()
    assert menu["type"] == FlowResultType.MENU
    assert "- **Hide the network name: SSID 3**" in menu["description_placeholders"]["changes"]
    form = await flow.async_step_activate()
    assert form["type"] == FlowResultType.FORM and form["step_id"] == "activate"
    assert "- **Transmit power scale (2.4 GHz): Quarter**" in form["description_placeholders"]["changes"]


async def test_a_record_without_details_says_so_instead_of_showing_an_empty_list():
    flow, _ = make_flow({"services": "wireless", "expected": {}})
    assert (await flow.async_step_init())["description_placeholders"]["changes"] == "- (the list is not available)"


async def test_nothing_waiting_closes_both_screens():
    flow, _ = make_flow(None)
    assert (await flow.async_step_init())["reason"] == "nothing_to_activate"
    assert (await flow.async_step_activate())["reason"] == "nothing_to_activate"
