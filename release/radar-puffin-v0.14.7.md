# LibreEcho radar-puffin v0.14.7

LibreEcho 0.14.7 replaces 0.14.6 and includes everything in it (see
[the 0.14.6 note](radar-puffin-v0.14.6.md)). It is a fix release with a few
small features. It fixes Sendspin going silent after a run of short sounds,
quiet alarms, clipped short sounds, Bluetooth video sync and Windows
pairing, AirPlay dropouts and several network and update problems. A number of
the fixes and features come from the community; thank you to everyone named
below.

Features marked **experimental** are off by default. [Validation](#validation)
says what was tested on which model.

## New features

- **Echo Wall Clock over Bluetooth.** An Amazon Echo Wall Clock can show the
  time and your LibreEcho timers, alarms and reminders on its ring, with no
  Echo and no Amazon account. Turn it on under **Bluetooth**; it is off by
  default (LibreEcho-UI #553, #601; based on work by @ressl).
- **Media duck level.** Choose how far music dips while the assistant listens
  and replies, under **Audio**. Off by default, which keeps the old fixed dip
  (LibreEcho-UI #599, LibreEcho-Platform #345; based on work by @cyberbeat).
- **Directional listening ring.** After the wake word the ring can show a
  brighter arc pointing towards whoever is speaking. Off by default, switched
  on the **LED** page (LibreEcho-UI #531, #598; based on work by @elsbrock).
- **Aurora idle light.** A new idle mode for the ring that drifts slowly
  through green, gold and amber. Off by default; choose it under **LED &
  Buttons › Idle behaviour** (LibreEcho-UI #576, #596; based on work by
  @TrueWLAN).
- **Device name in the control centre.** The menu and the browser tab title
  show the device name, so several devices can be told apart (LibreEcho-UI
  #595, Product #410).
- **German wording.** The German interface reads more naturally
  (LibreEcho-UI #552, thanks @legionGer).

## Fixes

- **Sendspin:**
  - playback no longer goes silent, while Music Assistant still shows it
    playing, after a run of short sounds such as wake chimes: old replies from
    the audio engine are now discarded instead of being mistaken for the
    answer to the next stream start (LibreEcho-UI #622, fixes Product #392);
  - playback no longer stalls when the audio engine gives no finish
    forecast (LibreEcho-UI #586);
  - Sendspin music now counts as media playback, so the ring music animation
    follows it (LibreEcho-Platform #333);
  - each stream start and end is now logged, to help diagnose problems
    (LibreEcho-UI #618).
- **Alarms and timers:**
  - alarms and timers ring about 11 dB louder than button tones; button tones
    are unchanged (LibreEcho-UI #623, Product #385);
  - the alarm time picker no longer closes by itself, and a snoozed repeating
    alarm keeps showing its set time (LibreEcho-UI #613, Product #385);
  - a Home Assistant timer ringing on the device can be stopped with the
    Action button, instead of starting a new listening turn (LibreEcho-UI
    #620, fixes Product #428).
- **Short sounds:** a short sound played when nothing else is playing is no
  longer clipped at the start or the end (LibreEcho-Platform #365, #333).
  This was a known issue in 0.14.6.
- **Bluetooth:**
  - video from a phone stays in step with the sound: the speaker now reports
    its playback delay (LibreEcho-UI #621, thanks @sergeytkachenko);
  - Windows can set up the speaker for audio; before, pairing worked but
    Windows showed an error and no output (LibreEcho-UI #554, thanks
    @dufenmiao);
  - turning Bluetooth discoverable on or off no longer fails with an error
    (LibreEcho-UI #585, based on work by @TomGrozev).
- **AirPlay:**
  - playback no longer drops after a burst of 100 % CPU use while track
    information is read (LibreEcho-UI #610, fixes Product #398);
  - a playing session now survives a restart of the discovery service, for
    example after the device is renamed (LibreEcho-UI #611).
- **Network:**
  - a Wi-Fi connection that comes up late now gets an address, a single lost
    check no longer counts as a failure, and a lost default route is restored
    (LibreEcho-UI #534, #597; based on work by @elsbrock);
  - after a rename the new host name is advertised straight away instead of
    after the next reboot (LibreEcho-UI #608, based on work by @TomGrozev);
  - if the serial number cannot be read, the device is named `libreecho`
    instead of having no name (LibreEcho-Platform #360, based on work by
    @TomGrozev).
- **Kernel:** the Echo 2nd Gen and Echo Dot now use high-resolution timers and
  tickless idle, and the microphone capture loop no longer inflates the load
  average or leaves a kernel worker running in real-time mode (LibreEcho-Linux
  #26, with #14, #15 and #16, by @elsbrock).
- **Home Assistant (ESPHome):**
  - announcements up to 900 characters are accepted instead of silently
    dropped, and refused text is logged (LibreEcho-UI #617, fixes
    LibreEcho-UI #542; see [Known issues](#known-issues) for multi-phrase
    on-device voices). This was a known issue in 0.14.6;
  - the saved ring colours are used during Home Assistant voice turns
    (LibreEcho-UI #555, thanks @dufenmiao);
  - voice requests now send the audio settings that newer Home Assistant
    versions expect, so reply volume is no longer silenced (LibreEcho-UI #558,
    thanks @TrueWLAN);
  - the red wake pulse no longer returns after a reply, replies with chunked
    transfer extensions are no longer cut short, and music dips for the whole
    voice turn (LibreEcho-UI #583, based on work by @TomGrozev).
- **Voice:**
  - the **Audio** page shows the voice engine that is really speaking, and
    where to change it, instead of always offering the on-device voices
    (LibreEcho-UI #343);
  - changing the voice mode can no longer stall the control centre
    (LibreEcho-UI #587, based on work by @TomGrozev);
  - a harmless "microphone stream stopped" message at every boot is gone
    (LibreEcho-UI #584, based on work by @TomGrozev);
  - an invalid microphone mixing value is rejected before any other setting
    in the same request is applied (LibreEcho-UI #613).
- **Time and web:**
  - the time zone set from Home Assistant is shown by its usual name, for
    example Berlin rather than Africa/Ceuta (LibreEcho-UI #612, fixes
    Product #384);
  - setting a time zone by its IANA name through the API is refused, as
    documented, instead of silently running on UTC (LibreEcho-UI #615).
- **Radio:** stations that put XML in the stream title now show Artist - Title
  instead of raw markup (LibreEcho-UI #614).
- **Setup:** if the Wi-Fi firmware import fails, setup now says why and offers
  **Check again** instead of retrying for ever (LibreEcho-UI #616,
  LibreEcho-Platform #363).
- **Simulation:** the **Simulation** page says it is not available on this
  image instead of getting stuck (LibreEcho-UI #609, fixes Product #411).
- **Updates and start-up:**
  - an update on its last permitted boot can now confirm itself, and the USB
    connection stays available (LibreEcho-Platform #334, based on work by
    @TomGrozev);
  - one voice service failing to start no longer stops the other features from
    starting or makes a healthy update roll back, and failed-start logs are
    kept for the next boot (LibreEcho-Platform #335, #361, LibreEcho-UI #588,
    Platform #336; based on work by @TomGrozev);
  - a manual update upload that cannot be installed now reports
    `generation_not_assembled` instead of a misleading manifest error
    (LibreEcho-Platform #364).
  - after a successful update, the update status no longer reports an
    earlier failed update as the current one (LibreEcho-Platform #366);
  - pinned-layout OTA updates now always target slot A with a two-phase backup
    bracket and bind the running boot image identity before confirming, fixing
    updates on slot-following pinned bootloaders (LibreEcho-Platform #370,
    fixes Product #441).

## Upgrading

- **From 0.14.0 – 0.14.6:** update over the air. In the web UI open
  **System › System update**, choose **Check for updates**, then
  **Install update**, then **Reboot**. Do not upload the update file by
  hand: see [Known issues](#known-issues).
- **From 0.13.x:** reinstall. The 0.13 updater cannot install OTA v3 packages,
  so a 0.13 device reports `downloaded_package_invalid` and stays on 0.13. Use
  the installer in the
  [installation guide](https://github.com/aslater3/LibreEcho/blob/main/docs/install/README.md).
  Reinstalling formats userdata: settings, Wi-Fi credentials, accounts and
  pairings are not kept.
- **Echo 2nd Gen (`radar_puffin`) on the old boot chain:** if
  `fastboot getvar product` reports `BISCUIT`, or the installer fails with
  `boot_a_x readback hash mismatch`, run the
  [Kaeru migration kit](https://github.com/aslater3/LibreEcho/tree/main/tools/radar-kaeru-migration)
  before reinstalling (`--dry-run` first; `--gpt-fix` if an older copy of the
  kit already converted the chain).

## Known issues

- **Manual update upload cannot install a new build.** Uploading an update
  file under **System › System update** still fails for a build the device has
  not already downloaded through **Check for updates**. The reason is now
  reported correctly (see Fixes). Install with **Check for updates** on the
  Stable or Dev channel instead.
- **900-character multi-phrase announcements on slow on-device voices:** while
  the announce buffer accepts up to 900 characters, a multi-phrase 900-character
  spoken request tested with on-device TTS (`southern-female` on Echo Dot) hit
  `ttsd`'s 5-second inter-phrase streaming gap timeout while synthesizing the
  second phrase (`announce-900` failed on build `build-87596ea-6223ab76`; a
  single-phrase 600-character announce completed).
- **Voice turn without a reply:** when Home Assistant ends a voice turn without
  replying, the ring stays on *thinking* for up to two minutes
  (LibreEcho-UI #541).
- **No volume level on the ring** while Do Not Disturb or the sunrise fade
  holds the ring (LibreEcho-UI #543).
- **Rare playback hang:** on a long-running device, playback can hang until
  the watchdog restarts the device (Product #386, #387). We have not been able
  to reproduce it yet; reports with the kernel log help.
- **Local voice commands** may work only once on some setups (Product #380);
  under investigation.
- **AirPlay from Music Assistant** still needs *AirPlay 2 - compatibility
  mode* or *AirPlay 1 (RAOP)*, or Sendspin; see
  [the 0.14.5 note](radar-puffin-v0.14.5.md#known-issues).

## Validation

Tested on Echo Dot 2nd Gen (`biscuit`) against `build-87596ea-6223ab76`
(`release/0.14.7`, 36 tracked items):

- **Echo Dot 2nd Gen (`biscuit`):** **27 passed**, **1 failed**, **3 n/a**,
  **5 pending**.
  - **Passed:** signed OTA from superseded `0.14.7` (`1fc37a04` `slot=a` → `slot=b`),
    Live `#441` / `Platform#370` `b → a` and steady-state `a → a` transitions with
    `boot_store_mode=fixed-a`, running `/etc/libreecho/boot-image-id` matching
    `boot.img`, second normal reboot persistence, smoke, boot-paths, kernel timers
    and non-RT capture workers, short-cue unclipped capture, 11 dB alarm cue gain,
    HA timer dismiss via Action button, AirPlay metadata CPU and mDNS restart
    deferral, runtime mDNS rename, serial-less fallback hostname host test,
    radio XML titles, media duck level, directional listening ring, Aurora idle
    cycle, German UI strings, OTA status history, manual-upload
    `generation_not_assembled`, WebUI voice-engine / alarm-picker + snooze /
    voice-mode / timezone / simulation (`501`) / wall-clock / device-name /
    setup-firmware checks.
  - **Failed:** `announce-900` (`UI#617` — `audiod` accepted 900 chars, `ttsd`
    hit the 5 s inter-phrase streaming gap timeout on phrase 2/2 with
    `southern-female`; see [Known issues](#known-issues)).
  - **N/A:** `bt-discoverable` (Bluetooth kept off by owner choice), plus
    `sendspin-media` and `sendspin-stale` on local Dot (verified separately by
    external testers).
  - **Pending on Dot:** `ha-ring-colours`, `ha-audio-settings` (require live HA
    voice turn), `network`, and human-assisted `bt-delay` / `bt-windows`.
- **Echo 2nd Gen (`radar_puffin`):** candidate OTA validation pending (`radar`
  test unit offline during this pass).
