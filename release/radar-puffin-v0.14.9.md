# LibreEcho radar-puffin v0.14.9

LibreEcho 0.14.9 is a maintenance release for Echo 2nd Gen and Echo Dot 2nd Gen.
It replaces [0.14.8](https://github.com/aslater3/LibreEcho/releases/tag/radar-puffin-v0.14.8).

## Playback and updates

- Seeking in Sendspin no longer restarts the speaker output when a seek
  cancels audio already queued for playback. Thanks to @bdgraue for the
  fix and regression tests (LibreEcho-Platform #391, LibreEcho #492).
- Sendspin now waits two seconds instead of ten between clock checks to
  help paired speakers stay in sync. Thanks to @bdgraue for measuring the
  drift (#493). The disconnect timeout stays at 60 seconds.
- Internet radio follows up to three redirects for direct streams, so a
  station can move its stream without requiring a new saved address (#494).
- When a software update check fails, the control centre shows the reason
  if the updater has one for this attempt (LibreEcho-Platform #277).

## Control centre

- When Wi-Fi is connected but the gateway does not answer a ping, the
  Internet status now says **Not verified** rather than **Unavailable**.
  Update checks distinguish DNS failures, connection failures and timeouts.
  See the [firewall troubleshooting guide](https://github.com/aslater3/LibreEcho/blob/release/0.14.9/docs/install/README.md#updates-fail-or-internet-is-not-shown-as-reachable).
- The GitHub link stays inside the sidebar on narrower screens. A divider
  separates the scrolling menu from the footer.

Thanks to @f-fritz for these fixes and the guide (LibreEcho-UI #673, #674
and LibreEcho #499).

## Optional Bluetooth shortcut

The only new feature in this patch is experimental and off by default.
Choose **Start Bluetooth pairing** for a long press of the Action button
in button settings. Existing assignments do not change (#459).

## Known limitations

These changes do not address unrelated Sendspin dropouts. Manual OTA
upload still requires companion files. Use the online updater.

## Upgrading

- **From 0.14.0 through 0.14.8:** in the web UI, open **System › System
  update**, then choose **Check for updates**, **Install update** and
  **Reboot**. Use the online updater rather than manual file upload
  (LibreEcho-Platform #316).
- **From 0.13.x:** the old updater cannot install v3 packages. Follow the
  [installation guide](https://github.com/aslater3/LibreEcho/blob/main/docs/install/README.md).
  Reinstallation erases userdata, including settings, accounts, Wi-Fi
  credentials and pairings. On older Echo 2nd Gen installations, check the
  [boot-chain migration requirements](https://github.com/aslater3/LibreEcho/tree/main/tools/radar-kaeru-migration)
  before reinstalling.

## Validation

On Echo Dot 2nd Gen, the [Dev candidate](https://github.com/aslater3/LibreEcho/releases/tag/radar-puffin-build-e6103c0-787f939ed9853940-2adcfac3c18e36a3)
passed a signed OTA upgrade from 0.14.7 through the device updater. The
Dot booted, confirmed the update and mounted all five feature images.
The existing button assignment was preserved. After opting in, the tester
confirmed that holding the Action button started Bluetooth pairing.

Not yet tested on hardware: Echo 2nd Gen, the upgrade from 0.14.8, a
second reboot, Sendspin seeking and stereo sync, radio redirects, and the
network and update error displays. The playback and error-handling changes
were tested on the host, not with live streams on the Dot.
