"""The two Repairs issues of an original WAX214, and the record behind the second one.

They belong to the access point, not to an entity. Whichever entities are enabled, changes that are waiting must be
offered for review, and changes that were saved but are not running must never be forgotten, so this is set up with
the integration and not with an optional entity.
"""

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store

from .client_wax214 import restore_inactive_commit
from .const import DOMAIN
from .repairs import committed_issue_id, pending_issue_id
from .wax_pending import describe_changes


class PendingChangeIssues:
    """Raises and clears the Repairs issues of one access point on every refresh of its coordinator.

    "Changes are waiting" follows ``client.pending``, which is only read while something asks for it (a staging
    entity or the pending-changes sensor is enabled). "Saved but not running" follows ``client.inactive_commit``,
    which is kept in storage so that a restart of Home Assistant does not forget it.
    """

    def __init__(self, hass, entry, coordinator):
        self._hass = hass
        self._entry = entry
        self._coordinator = coordinator
        self._store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.inactive_commit")
        self._saved = None
        self._unsubscribe = None

    async def async_start(self):
        """Bring back a reminder saved before a restart, then follow the coordinator."""
        client = self._coordinator.client
        restored = restore_inactive_commit(await self._store.async_load())
        if restored is not None and getattr(client, "inactive_commit", None) is None:
            client.inactive_commit = restored
        self._saved = getattr(client, "inactive_commit", None)
        # Save the record the moment it changes, not at the next refresh: Home Assistant may restart while an
        # apply is still waiting for the Wi-Fi restart, and refreshes are held back until the apply is over.
        client.inactive_commit_changed = self._persist
        self._unsubscribe = self._coordinator.async_add_listener(self._handle_update)
        self._handle_update()

    @callback
    def async_stop(self):
        """Stop following the coordinator and clear both issues (the entry is unloading)."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if getattr(self._coordinator.client, "inactive_commit_changed", None) == self._persist:
            self._coordinator.client.inactive_commit_changed = None
        ir.async_delete_issue(self._hass, DOMAIN, pending_issue_id(self._entry.entry_id))
        ir.async_delete_issue(self._hass, DOMAIN, committed_issue_id(self._entry.entry_id))

    def _display_name(self):
        """The name the user gave the access point in Home Assistant, following later renames."""
        device = dr.async_get(self._hass).async_get_device(identifiers={(DOMAIN, self._coordinator.get_mac())})
        return ((device and (device.name_by_user or device.name)) or getattr(self._entry, "title", None)
                or self._coordinator.get_device_name())

    @callback
    def _handle_update(self):
        self._sync_pending()
        self._sync_inactive()

    def _sync_pending(self):
        """Raise the Repairs issue as soon as changes are waiting; clear it when none are left or when nothing
        reads the list any more (an unknown list is not a reason to keep an issue that may be out of date)."""
        pending = getattr(self._coordinator.client, "pending", None)
        issue = pending_issue_id(self._entry.entry_id)
        if not pending:
            ir.async_delete_issue(self._hass, DOMAIN, issue)  # not the saved-but-not-running one: that has its own
            return
        ir.async_create_issue(
            self._hass, DOMAIN, issue, is_fixable=True, is_persistent=False, severity=ir.IssueSeverity.WARNING,
            translation_key="pending_changes", data={"entry_id": self._entry.entry_id},
            translation_placeholders={"name": self._display_name(), "count": str(describe_changes(pending)["count"])},
        )

    def _sync_inactive(self):
        """Keep the saved-but-not-running reminder: an issue while it is set, and a copy in storage."""
        waiting = getattr(self._coordinator.client, "inactive_commit", None)
        issue = committed_issue_id(self._entry.entry_id)
        if waiting:
            ir.async_create_issue(
                self._hass, DOMAIN, issue, is_fixable=True, is_persistent=False, severity=ir.IssueSeverity.WARNING,
                translation_key="committed_not_active", data={"entry_id": self._entry.entry_id, "kind": "activate"},
                translation_placeholders={"name": self._display_name()},
            )
        else:
            ir.async_delete_issue(self._hass, DOMAIN, issue)
        self._persist()

    @callback
    def _persist(self):
        """Keep a copy of the saved-but-not-running record in storage (written only when it changed)."""
        waiting = getattr(self._coordinator.client, "inactive_commit", None)
        if waiting != self._saved:
            self._saved = dict(waiting) if waiting else None
            self._hass.async_create_task(self._store.async_save(self._saved or {}))
