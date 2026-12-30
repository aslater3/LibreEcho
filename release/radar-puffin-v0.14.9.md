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

Candidate validation on Echo 2nd Gen and Echo Dot 2nd Gen is pending.
