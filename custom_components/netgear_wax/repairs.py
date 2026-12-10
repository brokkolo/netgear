"""Repairs flow: review, apply or discard the changes staged on an original WAX214.

Changes made through this integration are only staged on the access point. Applying them
restarts Wi-Fi for about a minute, so it is always a deliberate step: the flow shows what is
waiting in plain words with warnings, and offers Apply, Discard, Refresh and Cancel. Every
action first reads the access point again and never acts on a list the user has not seen.
"""

import asyncio
import logging
import time

import aiohttp
import voluptuous as vol
from aiohttp import DummyCookieJar
from homeassistant.components.repairs import RepairsFlow
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .client import NetgearAuthenticationError
from .client_eax15 import NetgearEax15Client
from .const import CONF_ADDRESS, CONF_DEVICE_TYPE, CONF_PASSWORD, CONF_PORT, CONF_USERNAME, DOMAIN
from .wax_pending import describe_changes, describe_commit
from .wax_ssid import names_for

READ_ERRORS = (aiohttp.ClientError, ValueError, TimeoutError)
# The take-over also reports a connection whose network session was closed under it ("Session is closed").
TAKEOVER_ERRORS = (*READ_ERRORS, RuntimeError)
_LOGGER = logging.getLogger(__package__)
OPERATIONS = f"{DOMAIN}_operations"
# The slow jobs: progress screen -> (screen that reports the result, abort reason on failure)
_JOBS = {"applying": ("applied", "apply_failed"), "activating": ("activated", "activate_failed")}


def pending_issue_id(entry_id):
    """The id of the Repairs issue that stands for one access point's waiting changes."""
    return f"pending_changes_{entry_id}"


def committed_issue_id(entry_id):
    """The id of the Repairs issue for changes that were saved but are not running."""
    return f"committed_not_active_{entry_id}"


def session_issue_id(entry_id):
    """The id of the Repairs issue that stands for another administrator blocking one access point."""
    return f"session_busy_{entry_id}"


async def async_create_fix_flow(hass, issue_id, data):
    """Create the fix flow for a pending-changes, a saved-but-not-running or a session-busy issue."""
    data = data or {}
    if data.get("kind") == "session":
        return SessionBusyRepairFlow(data.get("entry_id", ""))
    if data.get("kind") == "activate":
        return ActivateCommitRepairFlow(data.get("entry_id", ""))
    return PendingChangesRepairFlow(data.get("entry_id", ""))


class _Operation:
    """A slow job on one access point: applying the changes, or starting saved ones.

    It belongs to the access point, not to the dialog. Closing the dialog only stops the watching, so a
    job is never cut off half way, and opening any issue of that access point again shows its progress.
    """

    def __init__(self, step_id):
        self.step_id = step_id
        self.error = ""
        self.task = None


class _AccessPointFlow(RepairsFlow):
    """What both flows share: the access point they work on, and slow jobs that survive a closed dialog."""

    def __init__(self, entry_id):
        self._entry_id = entry_id
        self._operation = None
        self._watcher = None

    def _coordinator(self):
        coordinator = self.hass.data.get(DOMAIN, {}).get(self._entry_id)
        if coordinator is None:
            raise ValueError("The access point is not loaded")
        return coordinator

    async def _call(self, action):
        """Run ``action(client)`` serialized with refreshes. Returns an error text, or "" when it worked."""
        try:
            coordinator = self._coordinator()
            async with coordinator._update_lock:
                await action(coordinator.client)
        except READ_ERRORS as error:
            return str(error) or "the access point did not answer in time"
        return ""

    def _running(self):
        """The job that is running on this access point right now, started from any dialog."""
        operation = self.hass.data.get(OPERATIONS, {}).get(self._entry_id)
        return operation if operation is not None and not operation.task.done() else None

    def _resume(self):
        """The progress screen again, when a job is running; otherwise None."""
        operation = self._running()
        return self._in_background(operation.step_id) if operation is not None else None

    def _action(self, step_id):
        if step_id == "activating":
            return lambda client: client.async_activate_commit()
        shown = getattr(self, "_shown", None)

        async def apply(client):
            if not shown:  # never apply a list the user was not shown
                raise ValueError("The changes that were shown are not known any more; open the issue again")
            await client.async_apply_changes(expected_count=len(shown), expected_changes=shown)
        return apply

    async def _run(self, operation, action):
        try:
            operation.error = await self._call(action)
        except Exception:  # pylint: disable=broad-except
            # Whatever goes wrong, the dialog must end with a result and not with a task nobody reads.
            _LOGGER.exception("A WAX214 operation failed unexpectedly")
            operation.error = "an unexpected error, see the Home Assistant log"

    def _in_background(self, step_id):
        """Show the progress of a job (it takes about a minute), starting it unless one is already running."""
        operation = self._operation or self._running()
        if operation is None:
            operation = _Operation(step_id)
            operation.task = self.hass.async_create_task(self._run(operation, self._action(step_id)))
            self.hass.data.setdefault(OPERATIONS, {})[self._entry_id] = operation
        self._operation = operation
        if self._watcher is None:
            # Watching is all that is cancelled when the dialog is closed; the job itself is shielded.
            self._watcher = self.hass.async_create_task(self._watch(operation))
        if not self._watcher.done():
            return self.async_show_progress(step_id=operation.step_id, progress_action=operation.step_id,
                                            progress_task=self._watcher)
        return self.async_show_progress_done(next_step_id=_JOBS[operation.step_id][0])

    @staticmethod
    async def _watch(operation):
        await asyncio.shield(operation.task)

    async def _result(self):
        """Report a failure, or refresh the integration and close."""
        error = self._operation.error
        if error:
            return self.async_abort(reason=_JOBS[self._operation.step_id][1], description_placeholders={"error": error})
        try:
            await self._coordinator().async_request_refresh()
        except ValueError:
            pass
        return self.async_create_entry(data={})

    async def async_step_applying(self, user_input=None):
        """Apply in the background and show progress: this takes about a minute."""
        return self._in_background("applying")

    async def async_step_activating(self, user_input=None):
        """Restart in the background and show progress."""
        return self._in_background("activating")

    async def async_step_applied(self, user_input=None):
        """Report the result of the apply."""
        return await self._result()

    async def async_step_activated(self, user_input=None):
        """Report the result of starting the saved changes."""
        return await self._result()


class PendingChangesRepairFlow(_AccessPointFlow):
    """Review the staged changes, then apply, discard, refresh or cancel."""

    def __init__(self, entry_id):
        super().__init__(entry_id)
        self._changes = []
        self._shown = None  # what the user was last shown: (option path, value) pairs
        self._shown_at = ""

    # -- helpers ---------------------------------------------------------------------------

    @staticmethod
    def _fingerprint(changes):
        return tuple((change.path, change.value) for change in changes)

    async def _refresh(self):
        """Read the access point again. Returns a note when the list differs from the one shown."""
        coordinator = self._coordinator()
        async with coordinator._update_lock:
            changes = await coordinator.client.async_pending_changes()
        previous, previous_at = self._shown, self._shown_at
        self._changes = changes
        self._shown = self._fingerprint(changes)
        self._shown_at = time.strftime("%H:%M")
        if previous is not None and previous != self._shown:
            return f"The list changed since {previous_at}; please review it again."
        return ""

    def _placeholders(self, note=""):
        described = describe_changes(self._changes, names_for(self._coordinator().client))
        extras = "\n".join(f"- {line}" for line in described["extras"])
        return {
            "count": str(described["count"]),
            # What was asked for, bold and first; what the access point adds by itself comes after.
            "changes": "\n".join(f"- **{line}**" for line in described["lines"]) or "- (nothing beyond the automatic changes below)",
            "extras_block": f"\n\n**Done automatically by the access point**\n{extras}" if extras else "",
            "warnings": "\n".join(f"- {warning}" for warning in described["warnings"]),
            "read_at": self._shown_at,
            "note": note,
        }

    def _review(self, note=""):
        if not self._changes:
            ir.async_delete_issue(self.hass, DOMAIN, pending_issue_id(self._entry_id))
            return self.async_abort(reason="nothing_pending")
        return self.async_show_menu(
            step_id="review", menu_options=["apply", "discard", "refresh", "cancel"],
            description_placeholders=self._placeholders(note),
        )

    def _read_failed(self):
        return self.async_abort(reason="read_failed")

    # -- steps -----------------------------------------------------------------------------

    async def async_step_init(self, user_input=None):
        """Open the flow: read the access point and show what is waiting (or the job that is running)."""
        if (resumed := self._resume()) is not None:
            return resumed
        try:
            await self._refresh()
        except READ_ERRORS:
            return self._read_failed()
        return self._review()

    async def async_step_review(self, user_input=None):
        """The menu screen itself. Home Assistant asks for it again whenever the dialog reloads."""
        if (resumed := self._resume()) is not None:
            return resumed
        return self._review()

    async def async_step_refresh(self, user_input=None):
        """Read the access point again, because it may have been changed directly."""
        try:
            note = await self._refresh()
        except READ_ERRORS:
            return self._read_failed()
        return self._review(note)

    async def async_step_cancel(self, user_input=None):
        """Close without changing anything; the changes stay staged."""
        return self.async_abort(reason="cancelled")

    async def _confirm(self, step_id, user_input):
        """Read again and ask for confirmation. Returns the screen to show, or None once confirmed.

        Never goes on with a list that differs from the one the user was shown.
        """
        try:
            note = await self._refresh()
        except READ_ERRORS:
            return self._read_failed()
        if not self._changes or note:
            return self._review(note)
        if user_input is None:
            return self.async_show_form(step_id=step_id, data_schema=vol.Schema({}),
                                        description_placeholders=self._placeholders())
        return None

    async def async_step_discard(self, user_input=None):
        """Confirm and throw away the staged changes."""
        shown = await self._confirm("discard", user_input)
        if shown is not None:
            return shown
        error = await self._call(lambda client: client.async_discard_changes())
        if error:
            return self.async_abort(reason="discard_failed", description_placeholders={"error": error})
        return self.async_create_entry(data={})

    async def async_step_apply(self, user_input=None):
        """Confirm, then apply."""
        shown = await self._confirm("apply", user_input)
        return shown if shown is not None else await self.async_step_applying()


class ActivateCommitRepairFlow(_AccessPointFlow):
    """Changes were saved on the access point but the Wi-Fi restart that starts them did not complete.

    They are not running and would switch on silently at the next Wi-Fi restart or power cut. The flow
    explains that and offers to start them now (and confirms the result), to clear the reminder when the
    user knows they are already running, or to leave things as they are.
    """

    def _placeholders(self):
        """What is saved but not running, in plain words. Raises ValueError when nothing is waiting."""
        client = self._coordinator().client
        if not getattr(client, "inactive_commit", None):
            raise ValueError("Nothing is waiting to be started")
        lines = describe_commit(client.inactive_commit, names_for(client))
        return {"changes": "\n".join(f"- **{line}**" for line in lines) or "- (the list is not available)"}

    def _menu(self):
        try:
            placeholders = self._placeholders()
        except (ValueError, AttributeError):
            ir.async_delete_issue(self.hass, DOMAIN, committed_issue_id(self._entry_id))
            return self.async_abort(reason="nothing_to_activate")
        return self.async_show_menu(step_id="review", menu_options=["activate", "dismiss", "cancel"],
                                    description_placeholders=placeholders)

    async def async_step_init(self, user_input=None):
        """Open the flow (or show the job that is running)."""
        return self._resume() or self._menu()

    async def async_step_review(self, user_input=None):
        """The menu screen itself. Home Assistant asks for it again whenever the dialog reloads."""
        return self._resume() or self._menu()

    async def async_step_cancel(self, user_input=None):
        """Close without changing anything; the reminder stays."""
        return self.async_abort(reason="cancelled")

    async def async_step_dismiss(self, user_input=None):
        """Clear the reminder without sending anything, for changes the user knows are running."""
        if user_input is None:
            return self.async_show_form(step_id="dismiss", data_schema=vol.Schema({}))
        try:
            coordinator = self._coordinator()
            coordinator.client.dismiss_inactive_commit()
            await coordinator.async_request_refresh()
        except ValueError:
            return self.async_abort(reason="nothing_to_activate")
        return self.async_create_entry(data={})

    async def async_step_activate(self, user_input=None):
        """Confirm, then send the restart that was missed."""
        if user_input is None:
            try:
                placeholders = self._placeholders()
            except (ValueError, AttributeError):
                return self.async_abort(reason="nothing_to_activate")
            return self.async_show_form(step_id="activate", data_schema=vol.Schema({}), description_placeholders=placeholders)
        return await self.async_step_activating()


class SessionBusyRepairFlow(RepairsFlow):
    """Another administrator is logged in to the access point's web page, so Home Assistant cannot log in.

    Taking the session over ends theirs at once, so it is only ever done after a deliberate confirmation.
    Closing the dialog changes nothing, and the issue goes away by itself once the other session is gone.
    """

    def __init__(self, entry_id):
        self._entry_id = entry_id

    def _coordinator(self):
        """The connection of an entry that is set up. An entry that waits to be set up again has none that can be trusted:
        whatever a failed attempt left behind may be closed, so such an entry is handled with a one-off connection."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            return None
        return self.hass.data.get(DOMAIN, {}).get(self._entry_id)

    def _name(self):
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        return getattr(entry, "title", None) or "the access point"

    async def async_step_init(self, user_input=None):
        return await self.async_step_confirm()

    def _entry(self):
        """The config entry, when it is an EAX15 (the only family with a session to take over)."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None or entry.data.get(CONF_DEVICE_TYPE) != "eax15":
            return None
        return entry

    async def async_step_confirm(self, user_input=None):
        coordinator = self._coordinator()
        if coordinator is None:
            # The entry waits for its next set-up attempt, so no connection exists: use the saved settings.
            if self._entry() is None:
                return self.async_abort(reason="not_available")
        elif not getattr(coordinator.client, "supports_session_takeover", False):
            return self.async_abort(reason="not_available")
        if user_input is None:
            return self.async_show_form(step_id="confirm", data_schema=vol.Schema({}),
                                        description_placeholders={"name": self._name()})
        if coordinator is None:
            return await self._take_over_waiting_entry(self._entry())
        try:
            async with coordinator._update_lock:
                await coordinator.client.async_take_over()
        except TAKEOVER_ERRORS as error:
            return self.async_abort(reason="takeover_failed", description_placeholders={"error": str(error) or "no answer"})
        await coordinator.async_refresh()  # clears the issue by itself when it works
        if not coordinator.last_update_success:
            return self.async_abort(reason="takeover_failed",
                                    description_placeholders={"error": "the access point did not answer after the take-over"})
        return self.async_create_entry(data={})

    async def _take_over_waiting_entry(self, entry):
        """Take the session over for an entry that is not set up: end the other session, release ours, set the entry up.

        The extender has one administrator session, so the session taken here is given up at once; the entry then
        logs in by itself like any other start.
        """
        session = async_create_clientsession(self.hass, verify_ssl=False, auto_cleanup=False, cookie_jar=DummyCookieJar())
        client = NetgearEax15Client(entry.data.get(CONF_USERNAME), entry.data.get(CONF_PASSWORD),
                                    entry.data.get(CONF_ADDRESS), int(entry.data.get(CONF_PORT)), session)
        try:
            async with asyncio.timeout(60):
                await client.async_take_over()
                await client.async_logout()
        except (*TAKEOVER_ERRORS, NetgearAuthenticationError) as error:
            return self.async_abort(reason="takeover_failed", description_placeholders={"error": str(error) or "no answer"})
        finally:
            session.detach()
        self.hass.config_entries.async_schedule_reload(self._entry_id)
        return self.async_create_entry(data={})
