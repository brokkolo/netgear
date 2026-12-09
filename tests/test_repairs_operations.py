"""Apply and activate keep running when their dialog is closed, and any issue shows their progress again."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.data_entry_flow import FlowManager, FlowResultType

from custom_components.netgear_wax import repairs
from custom_components.netgear_wax.const import DOMAIN
from custom_components.netgear_wax.repairs import async_create_fix_flow
from custom_components.netgear_wax.wax_pending import parse_changes
from tests.test_wax_pending import GUEST_OFF, page

pytestmark = pytest.mark.asyncio

GUEST = parse_changes(page(*GUEST_OFF))
PENDING = {"entry_id": "entry"}
ACTIVATE = {"entry_id": "entry", "kind": "activate"}


class Manager(FlowManager):
    async def async_create_flow(self, handler_key, *, context=None, data=None):
        return await async_create_fix_flow(self.hass, "issue", data)

    async def async_finish_flow(self, flow, result):
        return result


@pytest.fixture(autouse=True)
def issues(monkeypatch):
    monkeypatch.setattr(repairs.ir, "async_delete_issue", Mock())


async def settle():
    for _ in range(50):
        await asyncio.sleep(0)


def make_manager(error=None):
    """An access point whose apply and activation wait until the test lets them finish."""
    release = asyncio.Event()
    log = SimpleNamespace(started=0, finished=0, cancelled=0)

    def slow(kind):
        async def run(*args, **kwargs):
            log.started += 1
            try:
                await release.wait()
            except asyncio.CancelledError:
                log.cancelled += 1
                raise
            log.finished += 1
            if error:
                raise error
        return run

    client = SimpleNamespace(
        metrics={"networks": {}}, inactive_commit={"services": "wireless", "expected": {}},
        async_pending_changes=AsyncMock(return_value=GUEST),
        async_apply_changes=AsyncMock(side_effect=slow("apply")),
        async_activate_commit=AsyncMock(side_effect=slow("activate")),
    )
    coordinator = SimpleNamespace(client=client, _update_lock=asyncio.Lock(), async_request_refresh=AsyncMock())
    hass = SimpleNamespace(data={DOMAIN: {"entry": coordinator}}, async_create_task=lambda coro, *a, **k: asyncio.ensure_future(coro))
    return Manager(hass), release, log, client


async def start_apply(manager):
    flow_id = (await manager.async_init(DOMAIN, data=PENDING))["flow_id"]
    await manager.async_configure(flow_id, {"next_step_id": "apply"})
    progress = await manager.async_configure(flow_id, {})
    assert (progress["type"], progress["progress_action"]) == (FlowResultType.SHOW_PROGRESS, "applying")
    await settle()
    return flow_id


async def test_closing_the_dialog_does_not_interrupt_the_apply():
    manager, release, log, _ = make_manager()
    flow_id = await start_apply(manager)
    assert log.started == 1
    manager.async_abort(flow_id)  # what closing the dialog does
    await settle()
    assert log.cancelled == 0
    release.set()
    await settle()
    assert (log.finished, log.cancelled) == (1, 0)


@pytest.mark.parametrize("data,again_action", [(PENDING, "applying"), (ACTIVATE, "applying")])
async def test_opening_an_issue_again_shows_the_progress_and_then_the_result(data, again_action):
    manager, release, log, client = make_manager()
    flow_id = await start_apply(manager)
    manager.async_abort(flow_id)
    await settle()
    reopened = await manager.async_init(DOMAIN, data=data)  # either issue of that access point
    assert (reopened["type"], reopened["progress_action"]) == (FlowResultType.SHOW_PROGRESS, again_action)
    assert log.started == 1  # it is watched, not started again
    release.set()
    await settle()
    final = await manager.async_configure(reopened["flow_id"])
    assert final["type"] == FlowResultType.CREATE_ENTRY
    assert (log.started, log.finished) == (1, 1)


async def test_a_failure_while_nobody_was_watching_is_still_reported_when_the_issue_is_opened_during_the_job():
    manager, release, log, _ = make_manager(error=ValueError("running state did not follow"))
    flow_id = await start_apply(manager)
    manager.async_abort(flow_id)
    reopened = await manager.async_init(DOMAIN, data=ACTIVATE)
    release.set()
    await settle()
    final = await manager.async_configure(reopened["flow_id"])
    assert (final["type"], final["reason"]) == (FlowResultType.ABORT, "apply_failed")
    assert final["description_placeholders"]["error"] == "running state did not follow"


async def test_a_second_apply_while_one_runs_only_watches_it():
    manager, release, log, _ = make_manager()
    await start_apply(manager)
    second = (await manager.async_init(DOMAIN, data=PENDING))
    assert second["type"] == FlowResultType.SHOW_PROGRESS  # opening shows the running job instead of the menu
    third_id = (await manager.async_init(DOMAIN, data=PENDING))["flow_id"]
    await manager.async_configure(third_id)
    assert log.started == 1
    release.set()
    await settle()


async def test_once_the_job_is_finished_opening_the_issue_shows_the_normal_screen_again():
    manager, release, log, _ = make_manager()
    flow_id = await start_apply(manager)
    release.set()
    await settle()
    await manager.async_configure(flow_id)
    reopened = await manager.async_init(DOMAIN, data=ACTIVATE)
    assert (reopened["type"], reopened["step_id"]) == (FlowResultType.MENU, "review")
