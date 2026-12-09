"""Pending (staged) configuration changes of the original WAX214. Pure parsing, no HA imports.

The AP stages every change and only applies it when asked, so one apply can cover several
changes. This module reads the AP's list of staged options, hides secrets, explains each
change in plain words with warnings, and works out which SSIDs must be live afterwards.
"""

import re
from html import unescape
from typing import NamedTuple

_CHANGE_LIST = re.compile(r'<div class="uci-change-list">(.*?)</div>', re.S)
_ENTRY = re.compile(r"<ins>\s*([A-Za-z0-9_.]+)\s*=\s*<strong>([^<]*)</strong>\s*<br\s*/?>\s*</ins>", re.S)
_SECTION_HEADER = re.compile(r"<var>[A-Za-z0-9_.]*<br\s*/?>")
_OTHER_MARKUP = re.compile(r"</var>|<br\s*/?>")
_PATH = re.compile(r"(wireless|dhcp|network)\.([A-Za-z0-9_]+)\.([A-Za-z0-9_]+)")
_SSID_SLOT = re.compile(r"wifi([01])_ssid_(\d+)")
# Anything that looks like a secret is never kept: only the fact that it changes is reported.
_SECRET_OPTION = re.compile(r"key|pass|psk|secret|pwd", re.I)
_BANDS = {"0": "2.4 GHz", "1": "5 GHz"}
_SCALE_NAMES = {"0": "Full", "1": "Half", "2": "Quarter"}

RESTART_WARNING = "Applying restarts the Wi-Fi and DHCP services on this access point: every client is disconnected."


class Change(NamedTuple):
    """One staged option. ``value`` is None for secrets."""

    config: str
    section: str
    option: str
    value: "str | None"

    @property
    def path(self):
        return f"{self.config}.{self.section}.{self.option}"

    @property
    def secret(self):
        return self.value is None


def parse_changes(document):
    """Parse the AP's pending-changes page into a list of Change, or None if it is not understood.

    Fails closed: any markup that is not exactly a list of changed options (for example a
    removed option or a section change) makes the whole page unsupported, so the caller never
    shows or applies a list that it does not fully understand.
    """
    if not isinstance(document, str):
        return None
    match = _CHANGE_LIST.search(document)
    if not match:
        return None
    inner = match[1]
    rest = _ENTRY.sub("", inner)
    rest = _SECTION_HEADER.sub("", rest)
    rest = _OTHER_MARKUP.sub("", rest)
    if rest.strip():
        return None
    changes = []
    for path, value in _ENTRY.findall(inner):
        parts = _PATH.fullmatch(path)
        if not parts:
            return None
        config, section, option = parts.groups()
        text = unescape(value).strip()
        changes.append(Change(config, section, option, None if _SECRET_OPTION.search(option) else text))
    return changes


def _slot(section):
    match = _SSID_SLOT.fullmatch(section)
    return (match[1], int(match[2])) if match else None


def _profile_name(number, names):
    """The name of an SSID profile (one name for both bands), or ``SSID <n>`` when it is not known."""
    names = names or {}
    return names.get(f"wifi1_ssid_{number}") or names.get(f"wifi0_ssid_{number}") or f"SSID {number}"


def _label(slot, names):
    band, number = slot
    return f"{_profile_name(number, names)} ({_BANDS[band]})"


def describe_changes(changes, names=None):
    """Explain the staged changes in plain words.

    Returns ``{"count": n, "lines": [...], "extras": [...], "warnings": [...]}``. ``lines`` is what was
    asked for, each starting with its action and one line per setting (the AP stores a name, a password,
    a hidden flag or a block once per band; they are shown once per profile). ``extras`` is what the access
    point adds by itself. ``count`` is the number of things the user changed, not the AP's option count.
    ``names`` maps slots such as ``wifi1_ssid_3`` to SSID names. Secret values never appear.
    """
    lines, extras, warnings, seen = [], [], [], set()

    def warn(text):
        if text not in warnings:
            warnings.append(text)

    def once(*key):
        if key in seen:
            return False
        seen.add(key)
        return True

    for change in changes:
        slot = _slot(change.section)
        value = change.value
        number = slot[1] if slot else None
        profile = _profile_name(number, names) if slot else None
        if slot and change.option == "disabled" and not change.secret:
            if value == "1":
                lines.append(f"Switch OFF: {_label(slot, names)}")
                warn("Devices on a switched-off network lose Wi-Fi.")
            else:
                lines.append(f"Switch ON: {_label(slot, names)}")
        elif change.config == "wireless" and re.fullmatch(r"wifi[01]", change.section) and change.option == "ath_count":
            band = _BANDS[change.section[-1]]
            if value == "0":
                lines.append(f"Turn OFF the {band} radio (no active network left)")
                warn("Every network on that band goes off.")
            else:
                extras.append(f"The {band} radio keeps {value} active network{'' if value == '1' else 's'}")
        elif (change.config == "wireless" and change.section in ("wifi0", "wifi1") and change.option == "tpscale"
              and value in ("0", "1", "2")):
            band = _BANDS[change.section[-1]]
            lines.append(f"Transmit power scale ({band}): {_SCALE_NAMES[value]}")
            if value != "0":
                warn("A lower transmit power shortens the Wi-Fi range; far devices may lose the connection.")
        elif slot and change.option == "hidden":
            if once("hidden", number):
                hidden = value == "1"
                lines.append(f"{'Hide' if hidden else 'Show'} the network name: {profile}")
                if hidden:
                    warn("Devices must join a hidden network by typing its exact name.")
        elif slot and change.option == "ssid":
            if once("ssid", number):
                old = f"SSID {number}" if profile.lower() == str(value).lower() else profile
                lines.append(f"Rename: {old} to {value}")
                warn("Devices saved under the old name will not reconnect until they join the new name.")
        elif slot and change.option == "denymaclist":
            if once("block", number, value):
                lines.append(f"Block client {value} on {profile}")
                warn("A block is persistent: it stays until it is removed.")
        elif slot and change.option == "macfilter":
            if once("macfilter", number, value):
                extras.append(f"MAC filter mode on {profile}: {value}")
        elif slot and change.secret:
            if once("password", number):
                lines.append(f"Change the password of: {profile}")
                warn("Every device must reconnect with the new password.")
        elif change.config == "dhcp" and change.section == "guest" and change.option == "ignore":
            extras.append("Guest network addressing (DHCP) is switched " + ("off" if value == "1" else "on"))
        else:
            shown = f"{change.path} (value hidden)" if change.secret else f"{change.path} = {value}"
            lines.append(f"Other change: {shown}")
            warn("Some changes were not made by Home Assistant; check them before applying.")
    warn(RESTART_WARNING)
    return {"count": len(lines) or len(extras), "lines": lines, "extras": extras, "warnings": warnings}


def describe_commit(commit, names=None):
    """The changes that were saved but are not running yet, in the same plain words as the Apply screen.

    ``commit`` is the record kept after a commit (see ``expected_*`` below). A password change is not part of
    it, because its value is never kept, so it cannot be listed.
    """
    commit = commit or {}
    lines, renamed = [], set()
    for slot, live in sorted((commit.get("expected") or {}).items()):
        if match := _SSID_SLOT.fullmatch(slot):
            lines.append(f"Switch {'ON' if live else 'OFF'}: {_label((match[1], int(match[2])), names)}")
    for slot, name in sorted((commit.get("names") or {}).items()):
        if (match := _SSID_SLOT.fullmatch(slot)) and match[2] not in renamed:
            renamed.add(match[2])
            profile = _profile_name(int(match[2]), names)
            lines.append(f"Rename: {f'SSID {match[2]}' if profile.lower() == str(name).lower() else profile} to {name}")
    for number, hidden in sorted((commit.get("hidden") or {}).items(), key=lambda item: int(item[0])):
        lines.append(f"{'Hide' if hidden else 'Show'} the network name: {_profile_name(int(number), names)}")
    for radio, scale in sorted((commit.get("scale") or {}).items()):
        if radio in ("wifi0", "wifi1") and scale in _SCALE_NAMES:
            lines.append(f"Transmit power scale ({_BANDS[radio[-1]]}): {_SCALE_NAMES[scale]}")
    return lines


def _plain_options(changes, option):
    """The changes of one wireless option whose value is shown (a secret never is)."""
    return (change for change in changes if change.config == "wireless" and change.option == option and not change.secret)


def expected_names(changes):
    """The running name each renamed slot must show once applied: ``{slot: name}``.

    The AP's Changes page shows values in lowercase, so the name is only ever compared case-insensitively.
    """
    return {change.section: change.value for change in _plain_options(changes, "ssid")
            if change.value and _SSID_SLOT.fullmatch(change.section)}


def expected_scale(changes):
    """``{radio: scale}`` ("0" full, "1" half, "2" quarter) for radios whose transmit power scale was changed.

    There is no running value to read back for this, so it is checked against the configuration read back.
    """
    return {change.section: change.value for change in _plain_options(changes, "tpscale")
            if change.section in ("wifi0", "wifi1") and change.value in ("0", "1", "2")}


def expected_hidden(changes):
    """``{profile number as text: hidden}`` for profiles whose hidden flag was changed.

    There is no running state to read for this, so it is checked against the configuration read back.
    """
    return {_SSID_SLOT.fullmatch(change.section)[2]: change.value == "1" for change in _plain_options(changes, "hidden")
            if change.value in ("0", "1") and _SSID_SLOT.fullmatch(change.section)}


def expected_runtime(changes):
    """Which SSID slots must be live (True) or off (False) once the changes are applied."""
    return {change.section: change.value != "1" for change in _plain_options(changes, "disabled")
            if _SSID_SLOT.fullmatch(change.section)}
