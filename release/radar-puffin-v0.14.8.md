# LibreEcho radar-puffin v0.14.8

LibreEcho 0.14.8 is a fix release for Echo 2nd Gen and Echo Dot 2nd Gen.
It replaces [0.14.7](https://github.com/aslater3/LibreEcho/releases/tag/radar-puffin-v0.14.7).

## Installation and updates

- The installer now fits filesystem metadata into the existing write budget
  on larger userdata partitions without losing the last blocks. Thanks to
  @DanieleBuccheri for the original fix (LibreEcho #463, #465).
- After an update rolls back, the device restores the previous features
  before the background service records the rollback. This prevents a race
  that could leave features unavailable on the first boot after rollback
  (LibreEcho-Platform #384).
- The update screen distinguishes a missing file from a failed verification.
  More update details and actions are translated into German (LibreEcho-UI
  #631, #639).

## Control centre

- The Overview separates hardware readings from their bars so memory and
  storage values no longer overlap. The header shows available updates.
  Find the News switch under **System**. About and Wake Word have revised
  layouts; selecting a model still uses the existing wake engine. Thanks to
  @Ares9323 for the original design (LibreEcho-UI #655).

- Restoring an exported configuration now works on the device. It keeps
  the hostname, MAC overrides and running service selections rather than
  copying another device’s identity or claiming to start services.
- When factory identity data lacks a MAC address, the ESPHome integration
  now looks for the Wi-Fi adapter’s permanent address first. Thanks to
  @TomGrozev for both fixes (LibreEcho-UI #591, #604).

## Voice and alarms

- Local recognition retains speech samples during short pauses in the
  recognizer and records timing even for empty transcripts (LibreEcho-UI
  #641, #643). This does not establish the cause of every failed voice turn.
- The local Zipformer recognizer now starts with corrected decoder history.
  This targets commands spoken immediately after the wake word. If a turn
  still times out, please report the model and whether pausing helped
  ([#456](https://github.com/aslater3/LibreEcho/issues/456)).
- Local Piper now prepares the next phrase while the current one plays
  to reduce gaps in longer replies. This is on by default on both models
  for in-process streaming. Piper also normalises each phrase by default
  to reduce changes in loudness between sentences. Remote Wyoming speech
  and media volume levelling are unchanged. Experimental phrase splitting
  remains off by default.
  On Echo 2nd Gen, local synthesis uses three workers by default (LibreEcho-UI #661).
- Direct English questions about the time and date can be answered locally
  using the speaker’s time zone and clock settings.
- Home Assistant turns can finish without spoken audio. Long announcements
  now wait up to 30 seconds rather than five for the next phrase to be
  synthesized (LibreEcho-UI #635, #638).
- A recognized stop request prioritizes a ringing remote timer over radio
  playback. Failed alarm dismissals are reported. During Do Not Disturb,
  local alarms flash the ring briefly and volume buttons show the level
  (LibreEcho-UI #636, #637, #647).

## Audio and connectivity

- Bluetooth reports when saved pairings cannot be restored and allows a
  retry (LibreEcho-UI #644).
- The audio driver reports a playback buffer setup failure instead of
  continuing with an invalid address (LibreEcho-Linux #41). The cause of
  reported playback hangs remains unconfirmed (LibreEcho #386, #387).
- Experimental GPT-Live remains off by default. The image includes the
  service, corrects input conversion to 24 kHz and accepts larger WebSocket
  handshake headers within a fixed limit. This does not establish end-to-end
  service compatibility (LibreEcho-Platform #379; LibreEcho-UI #640, #642).

## Known issue

- A Music Assistant user reported pops and a temporary Sendspin dropout on
  0.14.7. Playback resumed before a separate automation stopped it. This
  differs from the sustained silence addressed in 0.14.7. The cause is
  unconfirmed; this release does not claim a fix
  ([#392](https://github.com/aslater3/LibreEcho/issues/392#issuecomment-7855167227)).

## Upgrading

- **From 0.14.0 through 0.14.7:** in the web UI, open **System › System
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

**Echo 2nd Gen:** We installed the signed candidate from an earlier 0.14.8
Dev build using the device updater with locally supplied files. The same
update remained confirmed after a second boot. Wi-Fi and web settings were
preserved. Both local Piper voices completed queued speech, interruption and
replacement tests with normalisation enabled. Recorded speech, clock replies
and multi-sentence announcements passed controlled tests. GPT-Live stayed off.

Volume returned from 75% to 64% on both boots. Check the volume after
updating. One speech readiness check failed during a test voice switch;
subsequent checks passed. The full automated UI suite timed out.

**Not tested on the final candidate:** Echo Dot 2nd Gen hardware, fresh
installation, the web update from 0.14.7, rollback and recovery, repeat
installation, settings restore, dashboard interaction, translated update
messages, wake-word and listening quality, Home Assistant, alarms and ring
indicators, Bluetooth reconnection, sustained AirPlay and Sendspin playback,
and live provider sessions. The experimental Radar microphone profile was off.
The maintainer accepted these gaps for this release.
