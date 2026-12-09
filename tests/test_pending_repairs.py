"""The pending-changes Repairs flow and sensor (mocked coordinator, no Home Assistant instance)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from homeassistant.data_entry_flow import FlowResultType

from custom_components.netgear_wax import repairs, sensor
from custom_components.netgear_wax.const import DOMAIN
from custom_components.netgear_wax.repairs import PendingChangesRepairFlow, async_create_fix_flow, pending_issue_id
from custom_components.netgear_wax.wax_pending import RESTART_WARNING, parse_changes
from tests.test_wax_pending import GUEST_OFF, page

pytestmark = pytest.mark.asyncio

GUEST = parse_changes(page(*GUEST_OFF))
OTHER = parse_changes(page(*GUEST_OFF, ("wireless.wifi1_ssid_3.hidden", "1")))
PASSWORD = parse_changes(page(("wireless.wifi1_ssid_3.key", "hunter2-secret"), ("wireless.wifi1_ssid_3.sae_password", "hunter2-secret")))


def make_flow(reads, apply_error=None, discard_error=None, loaded=True):
    client = SimpleNamespace(
        metrics={"networks": {"wifi1_ssid_3": {"ssid": "Guest"}}},
        async_pending_changes=AsyncMock(side_effect=list(reads)),
        async_apply_changes=AsyncMock(side_effect=apply_error),
        async_discard_changes=AsyncMock(side_effect=discard_error),
    )
    coordinator = SimpleNamespace(client=client, _update_lock=asyncio.Lock(), async_request_refresh=AsyncMock())
    flow = PendingChangesRepairFlow("entry")
    flow.hass = SimpleNamespace(data={DOMAIN: {"entry": coordinator} if loaded else {}},
                                async_create_task=lambda coro: asyncio.ensure_future(coro))
    flow.handler, flow.flow_id = DOMAIN, "flow"
    return flow, client, coordinator


@pytest.fixture(autouse=True)
def issues(monkeypatch):
    mock = Mock()
    monkeypatch.setattr(repairs.ir, "async_delete_issue", mock)
    return mock


async def test_the_fix_flow_is_created_for_the_issues_access_point():
    flow = await async_create_fix_flow(None, "x", {"entry_id": "abc"})
    assert isinstance(flow, PendingChangesRepairFlow) and flow._entry_id == "abc"
    assert pending_issue_id("abc") == "pending_changes_abc"


async def test_opening_shows_the_count_the_list_and_the_warnings_with_four_choices():
    flow, *_ = make_flow([GUEST])
    result = await flow.async_step_init()
    assert result["type"] == FlowResultType.MENU
    assert result["step_id"] == "review"
    assert result["menu_options"] == ["apply", "discard", "refresh", "cancel"]
    placeholders = result["description_placeholders"]
    assert placeholders["count"] == "1"  # one thing was changed; the AP stores it as three options
    assert placeholders["changes"] == "- **Switch OFF: Guest (5 GHz)**"
    assert placeholders["extras_block"].startswith("\n\n**Done automatically by the access point**\n- ")
    assert "- Guest network addressing (DHCP) is switched off" in placeholders["extras_block"]
    assert RESTART_WARNING in placeholders["warnings"]
    assert placeholders["read_at"] and placeholders["note"] == ""


async def test_nothing_pending_closes_the_flow_and_clears_the_issue(issues):
    flow, *_ = make_flow([[]])
    result = await flow.async_step_init()
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "nothing_pending")
    issues.assert_called_once_with(flow.hass, DOMAIN, "pending_changes_entry")


@pytest.mark.parametrize("error", [aiohttp.ClientError("x"), ValueError("x"), TimeoutError()])
async def test_an_unreadable_access_point_is_reported(error):
    flow, *_ = make_flow([error])
    result = await flow.async_step_init()
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "read_failed")


async def test_an_access_point_that_is_not_loaded_is_reported():
    flow, *_ = make_flow([], loaded=False)
    result = await flow.async_step_init()
    assert result["reason"] == "read_failed"


async def test_a_password_change_never_shows_the_password():
    flow, *_ = make_flow([PASSWORD])
    result = await flow.async_step_init()
    assert "hunter2" not in repr(result)
    assert "- **Change the password of: Guest**" in result["description_placeholders"]["changes"]
    assert result["description_placeholders"]["extras_block"] == ""


async def test_refresh_reads_again_and_says_when_the_list_changed():
    flow, client, _ = make_flow([GUEST, GUEST, OTHER])
    await flow.async_step_init()
    unchanged = await flow.async_step_refresh()
    assert unchanged["description_placeholders"]["note"] == ""
    changed = await flow.async_step_refresh()
    assert "changed since" in changed["description_placeholders"]["note"]
    assert changed["description_placeholders"]["count"] == "2"
    assert client.async_pending_changes.await_count == 3


async def test_cancel_changes_nothing():
    flow, client, _ = make_flow([GUEST])
    await flow.async_step_init()
    result = await flow.async_step_cancel()
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "cancelled")
    client.async_apply_changes.assert_not_awaited()
    client.async_discard_changes.assert_not_awaited()


async def test_apply_first_asks_for_confirmation_and_applies_nothing():
    flow, client, _ = make_flow([GUEST, GUEST])
    await flow.async_step_init()
    result = await flow.async_step_apply()
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "apply")
    client.async_apply_changes.assert_not_awaited()


async def test_a_list_that_changed_since_it_was_shown_is_never_applied():
    flow, client, _ = make_flow([GUEST, OTHER])
    await flow.async_step_init()
    result = await flow.async_step_apply()
    assert result["type"] == FlowResultType.MENU
    assert "changed since" in result["description_placeholders"]["note"]
    client.async_apply_changes.assert_not_awaited()


async def test_a_list_that_changes_between_the_confirmation_form_and_the_confirmation_is_not_applied():
    flow, client, _ = make_flow([GUEST, GUEST, OTHER])
    await flow.async_step_init()
    await flow.async_step_apply()
    result = await flow.async_step_apply({})
    assert result["type"] == FlowResultType.MENU
    client.async_apply_changes.assert_not_awaited()


async def test_a_confirmed_apply_runs_in_the_background_and_finishes_with_success():
    flow, client, coordinator = make_flow([GUEST, GUEST, GUEST])
    await flow.async_step_init()
    await flow.async_step_apply()
    progress = await flow.async_step_apply({})
    assert (progress["type"], progress["progress_action"]) == (FlowResultType.SHOW_PROGRESS, "applying")
    await flow._operation.task
    done = await flow.async_step_applying()
    assert (done["type"], done["step_id"]) == (FlowResultType.SHOW_PROGRESS_DONE, "applied")
    result = await flow.async_step_applied()
    assert result["type"] == FlowResultType.CREATE_ENTRY
    client.async_apply_changes.assert_awaited_once()
    kwargs = client.async_apply_changes.await_args.kwargs
    assert kwargs["expected_count"] == 3 and len(kwargs["expected_changes"]) == 3  # the exact list that was shown
    coordinator.async_request_refresh.assert_awaited_once()


async def test_a_failed_apply_is_reported_with_the_reason_and_not_hidden():
    flow, client, _ = make_flow([GUEST, GUEST, GUEST], apply_error=ValueError("running state did not follow"))
    await flow.async_step_init()
    await flow.async_step_apply()
    await flow.async_step_apply({})
    await flow._operation.task
    await flow.async_step_applying()
    result = await flow.async_step_applied()
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "apply_failed")
    assert result["description_placeholders"]["error"] == "running state did not follow"


async def test_discard_asks_first_then_discards():
    flow, client, _ = make_flow([GUEST, GUEST, GUEST])
    await flow.async_step_init()
    form = await flow.async_step_discard()
    assert (form["type"], form["step_id"]) == (FlowResultType.FORM, "discard")
    client.async_discard_changes.assert_not_awaited()
    result = await flow.async_step_discard({})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    client.async_discard_changes.assert_awaited_once()


async def test_discard_of_a_list_that_changed_goes_back_to_the_review():
    flow, client, _ = make_flow([GUEST, OTHER])
    await flow.async_step_init()
    result = await flow.async_step_discard()
    assert result["type"] == FlowResultType.MENU
    client.async_discard_changes.assert_not_awaited()


async def test_a_failed_discard_is_reported():
    flow, *_ = make_flow([GUEST, GUEST, GUEST], discard_error=ValueError("still has pending changes"))
    await flow.async_step_init()
    await flow.async_step_discard()
    result = await flow.async_step_discard({})
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "discard_failed")
    assert "still has pending" in result["description_placeholders"]["error"]


# -- the sensor ---------------------------------------------------------------------------------


def make_sensor(pending):
    client = SimpleNamespace(pending=pending, metrics={"networks": {"wifi1_ssid_3": {"ssid": "Guest"}}},
                             track_pending=Mock(), untrack_pending=Mock())
    coordinator = SimpleNamespace(client=client, get_device_name=lambda: "Office", get_mac=lambda: "00:11:22:33:44:55",
                                  async_request_refresh=AsyncMock(), async_add_listener=Mock(return_value=Mock()))
    entity = sensor.NetgearPendingChangesSensor(coordinator, SimpleNamespace(entry_id="entry"))
    entity.async_write_ha_state = Mock()
    return entity, client


async def test_the_sensor_is_a_disabled_by_default_diagnostic_with_a_stable_identity():
    entity, _ = make_sensor(None)
    assert entity.entity_registry_enabled_default is False
    assert entity.unique_id == "00:11:22:33:44:55_pending_changes"
    assert entity.name == "Office Pending changes"


async def test_the_sensor_state_is_unknown_until_read_then_the_count():
    entity, client = make_sensor(None)
    assert entity.native_value is None
    client.pending = []
    assert entity.native_value == 0
    client.pending = GUEST
    assert entity.native_value == 1


async def test_the_sensor_attributes_are_plain_words_and_never_contain_a_secret():
    entity, client = make_sensor(PASSWORD)
    assert "hunter2" not in repr(entity.extra_state_attributes)
    assert entity.extra_state_attributes == {"changes": ["Change the password of: Guest"], "automatic": [], "saved_but_not_running": False}
    client.pending = GUEST
    assert entity.extra_state_attributes == {
        "changes": ["Switch OFF: Guest (5 GHz)"],
        "automatic": ["Guest network addressing (DHCP) is switched off", "The 5 GHz radio keeps 1 active network"],
        "saved_but_not_running": False}
    client.pending = []
    assert entity.extra_state_attributes == {"changes": [], "automatic": [], "saved_but_not_running": False}
    client.inactive_commit = {"services": "wireless", "expected": {}}
    assert entity.extra_state_attributes["saved_but_not_running"] is True


async def test_enabling_the_sensor_starts_reading_and_removing_it_stops():
    entity, client = make_sensor(None)
    await entity.async_added_to_hass()
    client.track_pending.assert_called_once()
    assert client.untrack_pending in entity._on_remove
    assert not hasattr(entity, "_remove_issue")  # the Repairs issues do not belong to this entity


async def test_the_sensor_does_not_raise_or_clear_any_issue_itself(monkeypatch):
    created, deleted = Mock(), Mock()
    monkeypatch.setattr(repairs.ir, "async_create_issue", created)
    monkeypatch.setattr(repairs.ir, "async_delete_issue", deleted)
    entity, client = make_sensor(GUEST)
    await entity.async_added_to_hass()
    entity._handle_coordinator_update()
    created.assert_not_called()
    deleted.assert_not_called()


async def test_the_menu_screen_can_be_shown_again_when_the_dialog_reloads():
    """Home Assistant asks for the current screen by its step id whenever the dialog reloads it."""
    flow, client, _ = make_flow([GUEST])
    first = await flow.async_step_init()
    again = await flow.async_step_review()
    assert again["type"] == FlowResultType.MENU and again["step_id"] == "review"
    assert again["menu_options"] == first["menu_options"]
    assert again["description_placeholders"] == first["description_placeholders"]
    assert client.async_pending_changes.await_count == 1  # showing it again reads nothing


async def test_every_screen_the_flow_shows_has_a_handler_and_every_menu_choice_leads_somewhere():
    """A screen without a handler fails on the first reload in a real Home Assistant."""
    flow, *_ = make_flow([GUEST] * 8)
    results = [await flow.async_step_init()]
    results.append(await flow.async_step_apply())
    results.append(await flow.async_step_discard())
    progress = await flow.async_step_apply({})
    results.append(progress)
    await flow._operation.task
    results.append(await flow.async_step_applying())
    for result in results:
        step_id = result.get("step_id")
        if step_id:
            assert hasattr(flow, f"async_step_{step_id}"), f"no handler for screen {step_id!r}"
        for option in result.get("menu_options", []):
            assert hasattr(flow, f"async_step_{option}"), f"no handler for menu choice {option!r}"
    # and each handler can be called again with nothing, as a reload does
    for step in ("review", "apply", "discard", "applying"):
        await getattr(flow, f"async_step_{step}")(None)


async def test_an_ssid_that_is_off_is_shown_by_its_configured_name_not_as_a_number():
    from custom_components.netgear_wax.wax_ssid import parse_ssid_config
    from tests.test_wax_ssid import AP
    guest_on = parse_changes(page(("dhcp.guest.ignore", "0"), ("wireless.wifi1.ath_count", "2"), ("wireless.wifi1_ssid_3.disabled", "0")))
    flow, client, _ = make_flow([guest_on])
    client.metrics = {"networks": {}}                      # the guest SSID is not running
    client.ssid_config = parse_ssid_config(AP)             # but its name is configured
    placeholders = (await flow.async_step_init())["description_placeholders"]
    assert placeholders["changes"] == "- **Switch ON: NETGEAR123456_3 (5 GHz)**"
    assert "SSID 3" not in repr(placeholders)


async def test_the_translations_have_real_line_breaks_and_only_placeholders_the_flow_provides():
    """A literal backslash-n shows up as the two characters in the dialog; an unknown placeholder breaks it."""
    import json
    import re
    from pathlib import Path
    path = Path(__file__).parents[1] / "custom_components" / "netgear_wax" / "translations" / "en.json"
    issue = json.loads(path.read_text(encoding="utf-8"))["issues"]["pending_changes"]
    texts = []

    def walk(node, where):
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{where}.{key}")
        elif isinstance(node, str):
            texts.append((where, node))

    walk(issue, "pending_changes")
    assert texts
    for where, text in texts:
        assert "\\n" not in text, f"literal backslash-n in {where}"
    flow, *_ = make_flow([GUEST])
    flow._changes = GUEST
    provided = set(flow._placeholders())
    allowed = {"fix_flow.step": provided, "fix_flow.abort": {"error"}, "title": {"name", "count"}, "description": {"name", "count"}}
    for where, text in texts:
        used = set(re.findall(r"\{(\w+)\}", text))
        scope = next((names for key, names in allowed.items() if key in where), set())
        assert used <= scope, f"{where} uses {used - scope}"


# -- the saved-but-not-running safeguard (sensor side) ---------------------------------------------

async def test_the_translations_of_the_reminder_issue_have_real_line_breaks_and_only_known_placeholders():
    import json
    import re
    from pathlib import Path
    path = Path(__file__).parents[1] / "custom_components" / "netgear_wax" / "translations" / "en.json"
    issue = json.loads(path.read_text(encoding="utf-8"))["issues"]["committed_not_active"]
    texts = []

    def walk(node, where):
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{where}.{key}")
        elif isinstance(node, str):
            texts.append((where, node))

    walk(issue, "committed_not_active")
    assert texts
    for where, text in texts:
        assert "\\n" not in text, f"literal backslash-n in {where}"
        used = set(re.findall(r"\{(\w+)\}", text))
        allowed = ({"error"} if ".abort." in where and where.endswith(("activate_failed", "apply_failed"))
                   else {"changes"} if where.endswith((".review.description", ".activate.description"))
                   else {"name"} if where.count(".") == 1 else set())
        assert used <= allowed, f"{where} uses {used - allowed}"
    # every screen and menu choice of the flow has a translation
    steps = issue["fix_flow"]["step"]
    assert set(steps) == {"review", "activate", "dismiss"}
    assert set(steps["review"]["menu_options"]) == {"activate", "dismiss", "cancel"}


# -- hard cases of the flow ---------------------------------------------------------------------------------


async def test_an_apply_without_a_list_that_was_shown_is_refused_and_never_applies_anything():
    flow, client, _ = make_flow([GUEST])
    assert flow._shown is None
    action = flow._action("applying")
    with pytest.raises(ValueError, match="not known any more"):
        await action(client)
    client.async_apply_changes.assert_not_awaited()


async def test_refresh_that_cannot_read_the_access_point_is_reported():
    flow, *_ = make_flow([GUEST, ValueError("x")])
    await flow.async_step_init()
    result = await flow.async_step_refresh()
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "read_failed")


async def test_reopening_the_menu_while_an_operation_runs_shows_its_progress_again():
    flow, client, coordinator = make_flow([GUEST, GUEST, GUEST])
    release = asyncio.Event()

    async def slow(**kwargs):
        await release.wait()
    client.async_apply_changes.side_effect = slow
    await flow.async_step_init()
    await flow.async_step_apply()
    await flow.async_step_apply({})
    flow2 = PendingChangesRepairFlow("entry")
    flow2.hass, flow2.handler, flow2.flow_id = flow.hass, DOMAIN, "second"
    for screen in (flow2.async_step_init, flow2.async_step_review):
        result = await screen()
        assert (result["type"], result["progress_action"]) == (FlowResultType.SHOW_PROGRESS, "applying")
    release.set()
    await flow._operation.task


async def test_an_unexpected_error_inside_an_operation_ends_with_a_result_and_not_with_an_unread_task():
    flow, client, _ = make_flow([GUEST, GUEST, GUEST], apply_error=RuntimeError("boom"))
    await flow.async_step_init()
    await flow.async_step_apply()
    await flow.async_step_apply({})
    await flow._operation.task                     # it finished normally: nothing is left unread
    result = await flow.async_step_applied()
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "apply_failed")
    assert "unexpected" in result["description_placeholders"]["error"] and "boom" not in repr(result)
