"""The two Repairs issues of an original WAX214 belong to the access point, not to an optional entity."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.exceptions import ConfigEntryNotReady

from custom_components.netgear_wax import async_setup_entry, pending_issues
from custom_components.netgear_wax.const import DOMAIN
from custom_components.netgear_wax.pending_issues import PendingChangeIssues
from custom_components.netgear_wax.wax_pending import parse_changes
from tests.test_api import FakeCoordinator, setup_env  # noqa: F401  (the fixture builds a bare hass and entry)
from tests.test_wax_pending import GUEST_OFF, page

pytestmark = pytest.mark.asyncio

GUEST = parse_changes(page(*GUEST_OFF))
INACTIVE = {"services": "wireless", "expected": {"wifi1_ssid_3": False}}


class FakeStore:
    """Home Assistant's storage, in memory: what it holds and everything saved to it."""

    loaded = None
    saved = []

    def __init__(self, hass, version, key):
        self.key = key

    async def async_load(self):
        return FakeStore.loaded

    async def async_save(self, data):
        FakeStore.saved.append(data)


@pytest.fixture
def env(monkeypatch):
    created, deleted = Mock(), Mock()
    monkeypatch.setattr(pending_issues.ir, "async_create_issue", created)
    monkeypatch.setattr(pending_issues.ir, "async_delete_issue", deleted)
    FakeStore.loaded, FakeStore.saved = None, []
    monkeypatch.setattr(pending_issues, "Store", FakeStore)
    registry = SimpleNamespace(async_get_device=Mock(return_value=None))
    monkeypatch.setattr(pending_issues.dr, "async_get", lambda hass: registry)
    return SimpleNamespace(created=created, deleted=deleted, store=FakeStore, registry=registry)


def make_issues(env, pending=None, inactive=None, title=None):
    client = SimpleNamespace(pending=pending, inactive_commit=inactive)
    unsubscribe = Mock()
    coordinator = SimpleNamespace(client=client, get_device_name=lambda: "Office", get_mac=lambda: "00:11:22:33:44:55",
                                  async_add_listener=Mock(return_value=unsubscribe))
    hass = SimpleNamespace(async_create_task=lambda coro: asyncio.ensure_future(coro))
    entry = SimpleNamespace(entry_id="entry", title=title)
    return PendingChangeIssues(hass, entry, coordinator), client, coordinator, unsubscribe


async def test_it_follows_the_coordinator_and_stops_cleanly(env):
    issues, client, coordinator, unsubscribe = make_issues(env)
    await issues.async_start()
    coordinator.async_add_listener.assert_called_once_with(issues._handle_update)
    issues.async_stop()
    unsubscribe.assert_called_once()
    assert {call.args[2] for call in env.deleted.call_args_list} >= {"pending_changes_entry", "committed_not_active_entry"}
    issues.async_stop()  # a second stop is harmless
    unsubscribe.assert_called_once()


async def test_the_issue_is_raised_as_soon_as_changes_are_waiting_without_any_entity(env):
    issues, client, *_ = make_issues(env, pending=GUEST)
    await issues.async_start()
    args, kwargs = env.created.call_args
    assert args[1:3] == (DOMAIN, "pending_changes_entry")
    assert kwargs["is_fixable"] is True and kwargs["data"] == {"entry_id": "entry"}
    assert kwargs["translation_key"] == "pending_changes"
    assert kwargs["translation_placeholders"] == {"name": "Office", "count": "1"}


async def test_the_issue_is_cleared_when_nothing_is_pending_or_when_nothing_reads_the_list_any_more(env):
    issues, client, *_ = make_issues(env, pending=GUEST)
    await issues.async_start()
    pending_deletes = lambda: [call for call in env.deleted.call_args_list if call.args[2] == "pending_changes_entry"]
    client.pending = []
    issues._handle_update()
    assert len(pending_deletes()) == 1
    env.created.reset_mock()
    client.pending = GUEST
    issues._handle_update()
    assert env.created.call_args.args[2] == "pending_changes_entry"
    client.pending = None  # the last staging entity went away: the list is unknown, so a possibly outdated issue goes
    issues._handle_update()
    assert len(pending_deletes()) == 2


async def test_clearing_the_pending_issue_leaves_the_saved_but_not_running_one_alone(env):
    issues, client, *_ = make_issues(env, pending=GUEST)
    await issues.async_start()
    env.deleted.reset_mock()
    client.pending = []
    client.inactive_commit = dict(INACTIVE)
    issues._handle_update()
    assert [call.args[2] for call in env.deleted.call_args_list] == ["pending_changes_entry"]
    assert env.created.call_args.args[2] == "committed_not_active_entry"


async def test_the_issue_uses_the_name_the_user_gave_the_access_point_then_the_fallbacks(env):
    issues, *_ = make_issues(env, pending=GUEST, title="Entry title")
    env.registry.async_get_device.return_value = SimpleNamespace(name_by_user="Upstairs AP", name="Upstairs")
    assert issues._display_name() == "Upstairs AP"
    env.registry.async_get_device.return_value = SimpleNamespace(name_by_user=None, name="Upstairs")
    assert issues._display_name() == "Upstairs"
    env.registry.async_get_device.return_value = None
    assert issues._display_name() == "Entry title"
    issues._entry.title = None
    assert issues._display_name() == "Office"
    env.registry.async_get_device.assert_called_with(identifiers={(DOMAIN, "00:11:22:33:44:55")})


async def test_the_reminder_issue_is_raised_while_changes_are_saved_but_not_running_and_cleared_after(env):
    issues, client, *_ = make_issues(env, pending=[], inactive=dict(INACTIVE))
    await issues.async_start()
    call = next(c for c in env.created.call_args_list if c.args[2] == "committed_not_active_entry")
    assert call.kwargs["is_fixable"] is True and call.kwargs["translation_key"] == "committed_not_active"
    assert call.kwargs["data"] == {"entry_id": "entry", "kind": "activate"}
    assert call.kwargs["translation_placeholders"] == {"name": "Office"}
    client.inactive_commit = None
    env.deleted.reset_mock()
    issues._handle_update()
    assert any(c.args[2] == "committed_not_active_entry" for c in env.deleted.call_args_list)


async def test_the_reminder_is_saved_when_it_appears_and_when_it_goes_away(env):
    issues, client, *_ = make_issues(env, pending=[])
    await issues.async_start()
    assert env.store.saved == []                           # nothing waiting: nothing written
    client.inactive_commit = dict(INACTIVE)
    issues._handle_update()
    await asyncio.sleep(0)
    assert env.store.saved == [INACTIVE]
    issues._handle_update()                                # unchanged: not written again
    await asyncio.sleep(0)
    assert env.store.saved == [INACTIVE]
    client.inactive_commit = None
    issues._handle_update()
    await asyncio.sleep(0)
    assert env.store.saved == [INACTIVE, {}]


async def test_a_reminder_saved_before_a_restart_of_home_assistant_comes_back_at_once(env):
    env.store.loaded = dict(INACTIVE)
    issues, client, *_ = make_issues(env, pending=[])
    await issues.async_start()
    assert client.inactive_commit == {**INACTIVE, "names": {}, "hidden": {}, "scale": {}}
    assert any(c.args[2] == "committed_not_active_entry" for c in env.created.call_args_list)
    await asyncio.sleep(0)
    assert env.store.saved == []                           # what was just loaded is not saved again


@pytest.mark.parametrize("stored", [{}, None, "x", {"services": "firewall", "expected": {}}, {"services": "wireless", "expected": {"a": "yes"}},
                                    {"services": "", "expected": {}}, {"services": "wireless"}, {"expected": {}}])
async def test_a_stored_reminder_that_is_not_valid_is_ignored(env, stored):
    env.store.loaded = stored
    issues, client, *_ = make_issues(env, pending=[])
    await issues.async_start()
    assert client.inactive_commit is None


async def test_a_reminder_already_known_is_not_replaced_by_an_older_stored_one(env):
    env.store.loaded = {"services": "network", "expected": {}}
    issues, client, *_ = make_issues(env, pending=[], inactive=dict(INACTIVE))
    await issues.async_start()
    assert client.inactive_commit == INACTIVE


# -- set up with the integration, only for access points that can stage ------------------------------


async def test_the_issues_are_set_up_with_the_integration_for_access_points_that_can_stage(setup_env):  # noqa: F811
    hass, entry = setup_env
    with pytest.raises(ConfigEntryNotReady):
        await async_setup_entry(hass, entry)
    coordinator = FakeCoordinator.instances[0]
    coordinator.client = SimpleNamespace(supports_pending_changes=True)
    coordinator.release.set()
    issues = Mock(async_start=AsyncMock(), async_stop=Mock())
    with patch("custom_components.netgear_wax.PendingChangeIssues", return_value=issues) as created:
        assert await async_setup_entry(hass, entry)
    created.assert_called_once_with(hass, entry, coordinator)
    issues.async_start.assert_awaited_once()
    entry.async_on_unload.assert_any_call(issues.async_stop)


@pytest.mark.parametrize("client", [None, SimpleNamespace(), SimpleNamespace(supports_pending_changes=False), Mock()])
async def test_other_access_points_get_no_issues(setup_env, client):  # noqa: F811
    hass, entry = setup_env
    with pytest.raises(ConfigEntryNotReady):
        await async_setup_entry(hass, entry)
    coordinator = FakeCoordinator.instances[0]
    if client is not None:
        coordinator.client = client
    coordinator.release.set()
    with patch("custom_components.netgear_wax.PendingChangeIssues") as created:
        assert await async_setup_entry(hass, entry)
    created.assert_not_called()


# -- the record is saved the moment it changes ------------------------------------------------------------


async def test_the_record_is_saved_at_once_when_the_client_announces_a_change_and_the_callback_is_removed_on_stop(env):
    issues, client, *_ = make_issues(env, pending=[])
    await issues.async_start()
    assert client.inactive_commit_changed == issues._persist
    client.inactive_commit = dict(INACTIVE)       # an apply has just committed: no refresh will run until it is over
    client.inactive_commit_changed()
    await asyncio.sleep(0)
    assert env.store.saved == [INACTIVE]
    client.inactive_commit_changed()               # nothing changed: nothing is written again
    await asyncio.sleep(0)
    assert env.store.saved == [INACTIVE]
    issues.async_stop()
    assert client.inactive_commit_changed is None


async def test_with_the_real_client_a_committed_apply_is_stored_before_the_restart_has_even_finished(env):
    from tests.test_wax214 import make_client
    real = make_client()
    coordinator = SimpleNamespace(client=real, get_device_name=lambda: "Office", get_mac=lambda: "00:11:22:33:44:55",
                                  async_add_listener=Mock(return_value=Mock()))
    issues = PendingChangeIssues(SimpleNamespace(async_create_task=lambda coro: asyncio.ensure_future(coro)),
                                 SimpleNamespace(entry_id="entry", title=None), coordinator)
    await issues.async_start()
    real.inactive_commit = dict(INACTIVE)           # what _run_apply does right after the commit
    await asyncio.sleep(0)
    assert env.store.saved == [INACTIVE]
    real.inactive_commit = None
    await asyncio.sleep(0)
    assert env.store.saved == [INACTIVE, {}]
