"""The pending-changes Repairs flow driven through Home Assistant's real FlowManager.

Calling the flow's methods directly cannot catch mistakes in how Home Assistant resumes a
flow (it asks for the current screen again on every reload), so this drives it the way the
Repairs dialog does: open, reload, choose from the menu, submit forms, follow the progress.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.data_entry_flow import FlowManager, FlowResultType

from custom_components.netgear_wax.const import DOMAIN
from custom_components.netgear_wax.repairs import PendingChangesRepairFlow
from tests.test_pending_repairs import GUEST, issues  # noqa: F401  (the fixture hides the issue registry)

pytestmark = pytest.mark.asyncio


class Manager(FlowManager):
    """The same shape as Home Assistant's RepairsFlowManager."""

    def __init__(self, hass, entry_id="entry"):
        super().__init__(hass)
        self._entry_id = entry_id

    async def async_create_flow(self, handler_key, *, context=None, data=None):
        return PendingChangesRepairFlow(self._entry_id)

    async def async_finish_flow(self, flow, result):
        return result


def make_manager(reads, apply_error=None):
    client = SimpleNamespace(
        metrics={"networks": {"wifi1_ssid_3": {"ssid": "Guest"}}},
        async_pending_changes=AsyncMock(side_effect=list(reads)),
        async_apply_changes=AsyncMock(side_effect=apply_error),
        async_discard_changes=AsyncMock(),
    )
    coordinator = SimpleNamespace(client=client, _update_lock=asyncio.Lock(), async_request_refresh=AsyncMock())
    hass = SimpleNamespace(data={DOMAIN: {"entry": coordinator}}, async_create_task=lambda coro, *a, **k: asyncio.ensure_future(coro))
    return Manager(hass), client


async def test_the_whole_apply_path_works_through_the_real_flow_manager():
    manager, client = make_manager([GUEST] * 8)
    result = await manager.async_init(DOMAIN, data={"entry_id": "entry"})
    flow_id = result["flow_id"]
    assert (result["type"], result["step_id"]) == (FlowResultType.MENU, "review")

    # the dialog reloads: Home Assistant asks for the current screen again
    again = await manager.async_configure(flow_id)
    assert (again["type"], again["step_id"]) == (FlowResultType.MENU, "review")

    refreshed = await manager.async_configure(flow_id, {"next_step_id": "refresh"})
    assert (refreshed["type"], refreshed["step_id"]) == (FlowResultType.MENU, "review")

    form = await manager.async_configure(flow_id, {"next_step_id": "apply"})
    assert (form["type"], form["step_id"]) == (FlowResultType.FORM, "apply")
    assert (await manager.async_configure(flow_id))["step_id"] == "apply"  # reloaded form

    progress = await manager.async_configure(flow_id, {})
    assert (progress["type"], progress["step_id"]) == (FlowResultType.SHOW_PROGRESS, "applying")
    assert progress["progress_action"] == "applying"

    for _ in range(50):  # let the background apply finish
        await asyncio.sleep(0)
    final = await manager.async_configure(flow_id)
    assert final["type"] == FlowResultType.CREATE_ENTRY
    client.async_apply_changes.assert_awaited_once()
    kwargs = client.async_apply_changes.await_args.kwargs
    assert kwargs["expected_count"] == 3 and len(kwargs["expected_changes"]) == 3


async def test_cancel_discard_and_a_failed_apply_also_work_through_the_real_flow_manager():
    manager, client = make_manager([GUEST] * 8)
    flow_id = (await manager.async_init(DOMAIN, data={"entry_id": "entry"}))["flow_id"]
    cancelled = await manager.async_configure(flow_id, {"next_step_id": "cancel"})
    assert (cancelled["type"], cancelled["reason"]) == (FlowResultType.ABORT, "cancelled")
    client.async_apply_changes.assert_not_awaited()

    manager, client = make_manager([GUEST] * 8)
    flow_id = (await manager.async_init(DOMAIN, data={"entry_id": "entry"}))["flow_id"]
    form = await manager.async_configure(flow_id, {"next_step_id": "discard"})
    assert (form["type"], form["step_id"]) == (FlowResultType.FORM, "discard")
    done = await manager.async_configure(flow_id, {})
    assert done["type"] == FlowResultType.CREATE_ENTRY
    client.async_discard_changes.assert_awaited_once()

    manager, client = make_manager([GUEST] * 8, apply_error=ValueError("running state did not follow"))
    flow_id = (await manager.async_init(DOMAIN, data={"entry_id": "entry"}))["flow_id"]
    await manager.async_configure(flow_id, {"next_step_id": "apply"})
    await manager.async_configure(flow_id, {})
    for _ in range(50):
        await asyncio.sleep(0)
    failed = await manager.async_configure(flow_id)
    assert (failed["type"], failed["reason"]) == (FlowResultType.ABORT, "apply_failed")
    assert failed["description_placeholders"]["error"] == "running state did not follow"
