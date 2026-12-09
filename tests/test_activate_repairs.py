"""The saved-but-not-running Repairs flow, driven through Home Assistant's real FlowManager."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.data_entry_flow import FlowManager, FlowResultType

from custom_components.netgear_wax import repairs
from custom_components.netgear_wax.const import DOMAIN
from custom_components.netgear_wax.repairs import (
    ActivateCommitRepairFlow, PendingChangesRepairFlow, async_create_fix_flow, committed_issue_id,
)

pytestmark = pytest.mark.asyncio


class Manager(FlowManager):
    async def async_create_flow(self, handler_key, *, context=None, data=None):
        return await async_create_fix_flow(self.hass, "issue", data)

    async def async_finish_flow(self, flow, result):
        return result


def make_manager(waiting=True, error=None):
    client = SimpleNamespace(inactive_commit={"services": "wireless", "expected": {}} if waiting else None,
                             async_activate_commit=AsyncMock(side_effect=error), dismiss_inactive_commit=Mock())
    coordinator = SimpleNamespace(client=client, _update_lock=asyncio.Lock(), async_request_refresh=AsyncMock())
    hass = SimpleNamespace(data={DOMAIN: {"entry": coordinator}}, async_create_task=lambda coro, *a, **k: asyncio.ensure_future(coro))
    return Manager(hass), client, coordinator


DATA = {"entry_id": "entry", "kind": "activate"}


@pytest.fixture(autouse=True)
def issues(monkeypatch):
    mock = Mock()
    monkeypatch.setattr(repairs.ir, "async_delete_issue", mock)
    return mock


async def test_the_issue_kind_decides_which_flow_is_created():
    assert isinstance(await async_create_fix_flow(None, "x", DATA), ActivateCommitRepairFlow)
    assert isinstance(await async_create_fix_flow(None, "x", {"entry_id": "e"}), PendingChangesRepairFlow)
    assert isinstance(await async_create_fix_flow(None, "x", None), PendingChangesRepairFlow)
    assert committed_issue_id("abc") == "committed_not_active_abc"


async def test_opening_offers_activate_dismiss_and_cancel_and_a_reload_shows_the_same_menu():
    manager, *_ = make_manager()
    result = await manager.async_init(DOMAIN, data=DATA)
    assert (result["type"], result["step_id"]) == (FlowResultType.MENU, "review")
    assert result["menu_options"] == ["activate", "dismiss", "cancel"]
    again = await manager.async_configure(result["flow_id"])  # what the dialog does when it reloads
    assert (again["type"], again["step_id"], again["menu_options"]) == (FlowResultType.MENU, "review", result["menu_options"])


async def test_activating_asks_for_confirmation_then_runs_in_the_background_and_finishes():
    manager, client, coordinator = make_manager()
    flow_id = (await manager.async_init(DOMAIN, data=DATA))["flow_id"]
    form = await manager.async_configure(flow_id, {"next_step_id": "activate"})
    assert (form["type"], form["step_id"]) == (FlowResultType.FORM, "activate")
    client.async_activate_commit.assert_not_awaited()
    assert (await manager.async_configure(flow_id))["step_id"] == "activate"  # reloaded form
    progress = await manager.async_configure(flow_id, {})
    assert (progress["type"], progress["progress_action"]) == (FlowResultType.SHOW_PROGRESS, "activating")
    for _ in range(50):
        await asyncio.sleep(0)
    final = await manager.async_configure(flow_id)
    assert final["type"] == FlowResultType.CREATE_ENTRY
    client.async_activate_commit.assert_awaited_once()
    coordinator.async_request_refresh.assert_awaited_once()


async def test_a_failed_activation_is_reported_with_the_reason():
    manager, client, _ = make_manager(error=ValueError("running state did not follow"))
    flow_id = (await manager.async_init(DOMAIN, data=DATA))["flow_id"]
    await manager.async_configure(flow_id, {"next_step_id": "activate"})
    await manager.async_configure(flow_id, {})
    for _ in range(50):
        await asyncio.sleep(0)
    failed = await manager.async_configure(flow_id)
    assert (failed["type"], failed["reason"]) == (FlowResultType.ABORT, "activate_failed")
    assert failed["description_placeholders"]["error"] == "running state did not follow"


async def test_cancel_changes_nothing():
    manager, client, _ = make_manager()
    flow_id = (await manager.async_init(DOMAIN, data=DATA))["flow_id"]
    result = await manager.async_configure(flow_id, {"next_step_id": "cancel"})
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "cancelled")
    client.async_activate_commit.assert_not_awaited()
    client.dismiss_inactive_commit.assert_not_called()


async def test_dismissing_asks_first_then_clears_the_reminder_without_restarting_anything():
    manager, client, coordinator = make_manager()
    flow_id = (await manager.async_init(DOMAIN, data=DATA))["flow_id"]
    form = await manager.async_configure(flow_id, {"next_step_id": "dismiss"})
    assert (form["type"], form["step_id"]) == (FlowResultType.FORM, "dismiss")
    client.dismiss_inactive_commit.assert_not_called()
    done = await manager.async_configure(flow_id, {})
    assert done["type"] == FlowResultType.CREATE_ENTRY
    client.dismiss_inactive_commit.assert_called_once()
    client.async_activate_commit.assert_not_awaited()


async def test_nothing_waiting_closes_the_flow_and_clears_the_issue(issues):
    manager, *_ = make_manager(waiting=False)
    result = await manager.async_init(DOMAIN, data=DATA)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "nothing_to_activate")
    issues.assert_called_once_with(manager.hass, DOMAIN, "committed_not_active_entry")


async def test_every_screen_and_menu_choice_of_the_flow_has_a_handler_that_can_be_called_again():
    manager, *_ = make_manager()
    flow = ActivateCommitRepairFlow("entry")
    flow.hass, flow.handler, flow.flow_id = manager.hass, DOMAIN, "f"
    results = [await flow.async_step_init(), await flow.async_step_activate(), await flow.async_step_dismiss()]
    await flow.async_step_activate({})
    results.append(await flow.async_step_activating())
    for result in results:
        step_id = result.get("step_id")
        if step_id:
            assert hasattr(flow, f"async_step_{step_id}"), f"no handler for screen {step_id!r}"
        for option in result.get("menu_options", []):
            assert hasattr(flow, f"async_step_{option}"), f"no handler for menu choice {option!r}"
    for step in ("review", "activate", "dismiss", "activating"):
        await getattr(flow, f"async_step_{step}")(None)
    await flow._operation.task
