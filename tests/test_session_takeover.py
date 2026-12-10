"""Another administrator blocks the login: a Repairs issue offers to take the session over, and only on request."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest
import pytest_asyncio
from aiohttp.test_utils import TestServer
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import UpdateFailed

import custom_components.netgear_wax as integration
from custom_components.netgear_wax import repairs
from custom_components.netgear_wax.client_eax15 import NetgearEax15Client
from custom_components.netgear_wax.client_wax220 import NetgearSessionBusyError
from custom_components.netgear_wax.const import DATA_PENDING_SETUP, DOMAIN
from custom_components.netgear_wax.repairs import SessionBusyRepairFlow, async_create_fix_flow, session_issue_id
from tests.fake_eax15 import FakeEax15

pytestmark = pytest.mark.asyncio


# --- the client --------------------------------------------------------------------------------------------------

@pytest_asyncio.fixture
async def sim():
    fake = FakeEax15()
    server = TestServer(fake.app)
    await server.start_server()
    fake.server, fake.sessions = server, []
    yield fake
    for session in fake.sessions:
        await session.close()
    await server.close()


def client_for(sim):
    session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
    sim.sessions.append(session)
    return NetgearEax15Client("admin", sim.password, "127.0.0.1", sim.server.port, session)


async def test_a_normal_login_never_takes_the_session_over(sim):
    await client_for(sim).async_login()
    with pytest.raises(NetgearSessionBusyError):
        await client_for(sim).async_login()


async def test_taking_over_ends_the_other_session_and_the_old_one_is_then_refused(sim):
    first, second = client_for(sim), client_for(sim)
    await first.async_get_state()
    await second.async_take_over()
    assert (await second.async_get_state()).firmware_version == "V1.0.3.36"
    with pytest.raises(NetgearSessionBusyError):  # the first one lost its session and may not simply take it back
        await first.async_get_state()
    assert sim.logins == 2


async def test_the_take_over_flag_is_sent_only_when_asked_for(sim):
    seen = []
    original = sim._admin

    async def spy(request):
        text = await request.text()
        seen.append("multiLogin=1" in text)
        request._read_bytes = text.encode()
        return await original(request)

    sim._admin = spy
    await client_for(sim).async_login()
    sim.session = None
    await client_for(sim).async_take_over()
    assert seen == [False, True]


# --- the issue ---------------------------------------------------------------------------------------------------

def coordinator(takeover=True, title="EAX15"):
    entry = SimpleNamespace(title=title)
    return SimpleNamespace(
        client=SimpleNamespace(supports_session_takeover=takeover), _entry_id="entry", _update_lock=asyncio.Lock(),
        hass=SimpleNamespace(config_entries=SimpleNamespace(async_get_entry=lambda entry_id: entry)),
        _async_note_session_busy=lambda exception: integration.NetgearDataUpdateCoordinator._async_note_session_busy(fake, exception),
        _async_publish_presence=Mock(), _async_fetch_data=AsyncMock(),
    )


def busy_chain():
    try:
        try:
            raise NetgearSessionBusyError("busy")
        except NetgearSessionBusyError as error:
            raise UpdateFailed("Failed to read access point status") from error
    except UpdateFailed as wrapped:
        return wrapped


@pytest.fixture
def issues(monkeypatch):
    create, delete = Mock(), Mock()
    monkeypatch.setattr(integration.ir, "async_create_issue", create)
    monkeypatch.setattr(integration.ir, "async_delete_issue", delete)
    return SimpleNamespace(create=create, delete=delete)


async def test_a_busy_login_raises_a_fixable_issue_that_names_the_access_point(issues):
    global fake
    fake = coordinator()
    fake._async_note_session_busy(busy_chain())
    issues.create.assert_called_once()
    args, kwargs = issues.create.call_args
    assert args[1:3] == (DOMAIN, "session_busy_entry")
    assert kwargs["is_fixable"] is True and kwargs["severity"] == ir.IssueSeverity.WARNING
    assert kwargs["translation_key"] == "session_busy"
    assert kwargs["data"] == {"entry_id": "entry", "kind": "session"}
    assert kwargs["translation_placeholders"] == {"name": "EAX15"}


async def test_any_other_failure_or_a_success_clears_the_issue(issues):
    global fake
    fake = coordinator()
    fake._async_note_session_busy(UpdateFailed("unreachable"))
    fake._async_note_session_busy(None)
    issues.create.assert_not_called()
    assert issues.delete.call_count == 2


async def test_access_points_that_cannot_be_taken_over_never_get_the_issue(issues):
    global fake
    fake = coordinator(takeover=False)
    fake._async_note_session_busy(busy_chain())
    issues.create.assert_not_called()


async def test_a_refresh_raises_the_issue_while_blocked_and_removes_it_when_it_works_again(issues):
    global fake
    fake = coordinator()
    update = lambda: integration.NetgearDataUpdateCoordinator._async_update_data(fake)
    fake._async_fetch_data.side_effect = [busy_chain(), "state"]
    with pytest.raises(UpdateFailed):
        await update()
    issues.create.assert_called_once()
    assert await update() == "state"
    issues.delete.assert_called_once_with(fake.hass, DOMAIN, "session_busy_entry")


async def test_removing_the_entry_removes_its_issue(issues):
    hass = SimpleNamespace()
    await integration.async_remove_entry(hass, SimpleNamespace(entry_id="entry"))
    issues.delete.assert_called_once_with(hass, DOMAIN, "session_busy_entry")


# --- the confirmation --------------------------------------------------------------------------------------------

def make_flow(loaded=True, pending=False, takeover=True, take_error=None, refresh_ok=True):
    client = SimpleNamespace(supports_session_takeover=takeover, async_take_over=AsyncMock(side_effect=take_error))
    coord = SimpleNamespace(client=client, _update_lock=asyncio.Lock(), last_update_success=refresh_ok,
                            async_refresh=AsyncMock())
    data = {DOMAIN: {}}
    if loaded:
        data[DOMAIN]["entry"] = coord
    if pending:
        data[DOMAIN][DATA_PENDING_SETUP] = {"entry": (coord, None, None, None)}
    hass = SimpleNamespace(data=data, config_entries=SimpleNamespace(
        async_get_entry=lambda entry_id: SimpleNamespace(title="EAX15"), async_schedule_reload=Mock()))
    flow = SessionBusyRepairFlow("entry")
    flow.hass, flow.handler, flow.flow_id = hass, DOMAIN, "flow"
    return flow, client, coord, hass


async def test_the_fix_flow_is_created_for_session_issues():
    flow = await async_create_fix_flow(None, "x", {"entry_id": "abc", "kind": "session"})
    assert isinstance(flow, SessionBusyRepairFlow) and flow._entry_id == "abc"
    assert session_issue_id("abc") == "session_busy_abc"


async def test_opening_it_asks_first_and_takes_nothing_over():
    flow, client, *_ = make_flow()
    result = await flow.async_step_init()
    assert result["type"] == FlowResultType.FORM and result["step_id"] == "confirm"
    assert result["description_placeholders"] == {"name": "EAX15"}
    client.async_take_over.assert_not_awaited()  # closing the dialog here leaves the other session alone


async def test_confirming_takes_the_session_over_then_refreshes():
    flow, client, coord, hass = make_flow()
    result = await flow.async_step_confirm({})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    client.async_take_over.assert_awaited_once()
    coord.async_refresh.assert_awaited_once()
    hass.config_entries.async_schedule_reload.assert_not_called()  # it was already set up


async def test_an_access_point_still_waiting_for_its_first_refresh_is_set_up_right_away():
    flow, client, coord, hass = make_flow(loaded=False, pending=True)
    result = await flow.async_step_confirm({})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    hass.config_entries.async_schedule_reload.assert_called_once_with("entry")


async def test_a_failed_take_over_aborts_with_the_reason_and_changes_nothing_else():
    flow, client, coord, hass = make_flow(take_error=ValueError("EAX15 rejected credentials"))
    result = await flow.async_step_confirm({})
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "takeover_failed"
    assert "rejected credentials" in result["description_placeholders"]["error"]
    coord.async_refresh.assert_not_awaited()


async def test_a_take_over_followed_by_a_silent_access_point_is_reported():
    flow, *_ = make_flow(refresh_ok=False)
    result = await flow.async_step_confirm({})
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "takeover_failed"


@pytest.mark.parametrize("kwargs", [dict(loaded=False), dict(takeover=False)])
async def test_nothing_is_offered_for_an_access_point_that_is_not_there_or_cannot_be_taken_over(kwargs):
    flow, client, *_ = make_flow(**kwargs)
    result = await flow.async_step_init()
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "not_available"
    client.async_take_over.assert_not_awaited()
