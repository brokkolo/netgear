# Original WAX214: changing Wi-Fi settings

This page describes the optional Wi-Fi controls of the original WAX214. The rest
of the integration is described in the [README](README.md).

Saving in the AP's web UI only *stages* a change. It goes live when the pending
changes are committed and the Wi-Fi services are restarted, which takes about a
minute and disconnects every client. The integration follows the same two
steps, so several changes cost one restart, and applying is always a
deliberate step that you confirm.

These entities are all **disabled by default**, and the AP is only asked for
what an enabled entity shows. Changing one only **stages** the change.

## Entities

| Entity | What it does |
| --- | --- |
| Switch "SSID n 2.4 GHz" / "SSID n 5 GHz" | Switches one profile on or off on a band. The `running` attribute shows what the radios do now. |
| Switch "SSID n hidden" | Hides the network name (both bands). |
| Text "SSID n name" | Renames a profile (both bands). |
| Text "SSID n password" | Sets a new password (WPA2 networks only). Write-only: the value is never shown, logged or part of an error. |
| Select "2.4 GHz / 5 GHz transmit power" | Full, Half or Quarter power. A lower power shortens the range. |
| Sensor "Pending changes" | The number of changes waiting; its attributes list them in plain words. |

Entities are named like the existing ones, the device name first (for example
"WAX214-2nd SSID 3 hidden"), and use the profile number, which never changes.
The current network name is in their `ssid_name` attribute.

## Applying

While changes are waiting, a Repairs issue lists each one in plain words with
the warnings that apply, and offers Apply, Discard, Refresh and Cancel. It does
not depend on the Pending changes sensor: enabling any of the entities above is
enough for the integration to read the waiting changes and raise it. Every
action reads the AP again first and never acts on a list that you have not seen.
Applying runs on its own: you can close the dialog and open the issue again to
see its progress.

## Safety

- Every staging request posts the complete form, because the firmware treats a
  missing per-SSID flag as "disabled", and is accepted only if the AP's own
  pending list shows exactly the requested change. Pending changes on the AP
  that this integration did not stage (for example from the web UI) block
  staging until they are applied or discarded.
- Apply never replays a command that may have been accepted. The restart is sent
  once and the result is confirmed from the running state (networks on or off,
  new names). Hidden flags and power scales are read back from the saved
  configuration. A password cannot be read back, so it is not checked.
- If the reply to the commit is lost, the integration asks the AP whether its
  pending list is empty, and keeps the reminder below when it is (or when it
  cannot tell). A session that ends while waiting for the restart is renewed
  once; the restart is never sent twice.
- If the commit succeeded but the restart did not, or the running state did not
  follow, a second Repairs issue, "saved changes are not running", stays (also
  across a restart of Home Assistant, and whatever entities are enabled) until
  the changes are running. It lists what was saved and offers **Activate now**.

## Limits

Only WPA2 passwords can be changed. A password sent from an automation or script
is stored in that automation or script and in its traces, so prefer typing it
into the entity yourself. Changes staged before a restart of Home Assistant
count as changes made elsewhere: apply or discard them from the Repairs issue
before staging more. Security modes, channels and blocking clients are not
exposed, and there is no Home Assistant action to apply from an automation yet:
applying is the Repairs flow.

## Tested

Tested on original WAX214 hardware 1.0 / V2.1.1.3, on one AP: staging,
apply and read-back for a rename, hiding and a new password, all on its guest
network; the 2.4 GHz transmit power set to Quarter and back to Full (this
applies to the whole radio, not only the guest network); and an apply that was
interrupted and recovered with **Activate now**. Other firmware can differ.
