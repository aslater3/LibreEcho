# Sendspin: multiroom audio with Music Assistant

> New in 0.14.5. Tested on an Echo (2nd generation) and an Echo Dot with
> Music Assistant 2.10.8: discovery, token pairing, grouping, play, pause,
> seek, leave/rejoin, volume and mute.

LibreEcho can join [Music Assistant](https://music-assistant.io/) as a
Sendspin speaker. Music Assistant then plays to it on its own or in a group
with other Sendspin speakers, kept in time with each other.

## What you need

- LibreEcho 0.14.5 or later on an Echo (2nd generation) or Echo Dot. The
  player ships in the audio feature; the integration card says *Not
  installed in this image* when it is missing.
- Music Assistant 2.10.7 or later (see *Music Assistant versions*) on the
  same local network as the speaker. Discovery uses mDNS (`_sendspin._tcp`),
  so multicast must pass between them; Wi-Fi "client isolation" or separate
  VLANs without an mDNS reflector stop it.
- The speaker accepts Sendspin connections on TCP port 8928.

### Music Assistant versions

The player of LibreEcho 0.15.0 was checked on a PC with the Sendspin server
library (aiosendspin) that each version uses, not with Music Assistant itself:

| Music Assistant | aiosendspin | Result |
|---|---|---|
| 2.10.0 to 2.10.6 | 9.1.1 | Does not pair, nor does it with LibreEcho 0.14.7 |
| 2.10.7 | 10.2.0 | Works |
| 2.10.8 to 2.10.13 | 10.2.1 | Works |
| 2.10.14 to 2.10.16 | 11.0.0 | Works |
| 2.11.0 to 2.11.3 | 14.0.0 | Works |

aiosendspin 14.0.2 works too. *Works* means that the player pairs with a
token, keeps a pairing made with LibreEcho 0.14.7, plays in time in a group of
two, seeks, pauses and resumes, follows volume and mute, and can leave the
group and rejoin it.

## Turn it on

1. Open the speaker's web page and go to **Integrations**.
2. Tick **Sendspin (Music Assistant)** and press **Save**. It is off by
   default.
3. The card shows the player state:

   | Card says | Meaning |
   |---|---|
   | Starting the player… | Enabled, the player is starting. |
   | Waiting for Music Assistant. This speaker is discoverable on your network. | Ready and advertised; no server connected yet. |
   | Connected to *server* (not paired yet) | A server connected but has no stored pairing. |
   | Connected to *server* | Paired and connected. |
   | Playing from *server* | Audio is playing. |
   | Not configured | The integration is off. |

   ![The Sendspin card on the Integrations page, connected to Music Assistant](../images/sendspin/sendspin-card.png)

## Pair it with Music Assistant

The speaker only plays for a server it is paired with, unless you turn on
**Play without pairing** on the Sendspin card. Any Music Assistant server on
your network can then play to it. The switch is off by default, and paired
servers work either way.

1. On the Sendspin card press **Show pairing token**, then **Copy**. The
   token starts with `SP:`. Anyone who has it can pair a server with this
   speaker, so keep it private; press **Hide** when you are done. The token
   is never shown in status, logs or a configuration export.

   ![The pairing token shown on the Sendspin card, with Copy and Hide](../images/sendspin/sendspin-pairing-token.png)
2. In Music Assistant the speaker appears under its host name, marked as
   needing setup. Open it, start the setup, and paste the token when Music
   Assistant asks for the pairing token.
3. The card changes to *Connected to …*. Pairing is stored on the speaker
   and survives restarts.

## Using it

- **Groups.** Create a group of Sendspin players in Music Assistant. Each
  LibreEcho speaker corrects for its own output delay (including its speaker
  processing), so grouped speakers play together: an Echo (2nd generation)
  and an Echo Dot side by side measured within 0.05 ms of each other.
- **Playback sync.** This setting on the Sendspin card decides how the speaker
  closes small timing errors. It is there while the player runs, and a change
  applies once playback stops and starts again.
  - *Continuous (recommended)* stretches or shortens the music by a few
    millionths, which closes even the smallest error.
  - *Low CPU* leaves out or inserts single samples. It needs less computing
    time, but leaves errors of up to about 0.03 ms.
- **Stereo pair.** Update both speakers to the same LibreEcho version and choose
  the same *Playback sync* on both.
- **Starting.** Playback starts about 1.5 seconds after you press play,
  mostly while the speaker's amplifier powers up. A seek, or a resume within
  a few seconds of pausing, is quicker (about half a second) because the
  speaker keeps its output running briefly after the music stops.
- **Volume.** Sendspin volume *is* the speaker volume. A change in Music
  Assistant moves the speaker volume like the volume buttons, and the
  buttons, web page or AirPlay volume are reported back to Music Assistant.
- **Mute.** Muting the speaker in Music Assistant silences Sendspin music
  only. Alarms, timers and voice replies still play.
- **Alarms.** An alarm takes over the speaker while it sounds; Sendspin
  audio is silenced for that time.

## Limits

- Audio format: FLAC (preferred, lossless at about half the Wi-Fi bit rate)
  or uncompressed PCM, both 48 kHz 16-bit stereo; Music Assistant resamples
  other sources. Opus is not supported.
- One server at a time.

## AirPlay from Music Assistant

Music Assistant also finds LibreEcho as an **AirPlay** speaker (Shairport Sync
on the device). Its AirPlay **streaming mode** setting decides whether that
plays:

| Music Assistant streaming mode | On LibreEcho |
| --- | --- |
| Automatic (recommended) | **Silent**: it picks *AirPlay 2 - PTP timing* |
| AirPlay 2 - PTP timing | **Silent** |
| AirPlay 2 - NTP timing | **Silent** |
| AirPlay 2 - compatibility mode | Plays |
| AirPlay 1 (RAOP) | Plays |

In the silent modes Music Assistant connects and shows the track as playing,
but no sound comes out, and Music Assistant logs that the speaker "has not
answered the server's PTP clock". Music Assistant documents Shairport Sync and
AirPlay 2 as incompatible.

- **Use Sendspin** (this guide) for Music Assistant. It is the supported way,
  and grouped speakers stay in time.
- For AirPlay from Music Assistant instead, open the speaker's AirPlay player
  in Music Assistant and set **Streaming mode** to **AirPlay 2 - compatibility
  mode** or **AirPlay 1 (RAOP)**.

AirPlay from an iPhone, iPad or Mac is a different sender and is not affected
by this setting.

## Forget paired servers

On the Sendspin card press **Forget paired servers** and confirm. The
speaker forgets every server it was paired with and gets a new pairing
token; each server has to pair again with the new token. Use it when you
replace your Music Assistant server or if the token may have leaked. It
also works while the integration is off.

## Turn it off

After **Forget paired servers**, Music Assistant still lists the speaker but
can no longer connect; set it up again with the new token, or remove it in
Music Assistant.

Untick **Sendspin (Music Assistant)** on the Integrations page and press
**Save**. The player stops and is no longer advertised on the network.
Its pairing is kept; use **Forget paired servers** to remove it.

## Troubleshooting

- **Music Assistant does not find the speaker.** Check that the card says
  *Waiting for Music Assistant*, that both are on the same network, and
  that multicast/mDNS is allowed between them (see *What you need*).
- **The card stays on *Starting the player…*.** The audio feature may still
  be starting after boot; wait a minute. If it stays, download a diagnostic
  bundle from the System page and include it in a bug report.
- **Connected but no sound.** Check the speaker volume and that it is not
  muted in Music Assistant, and that no alarm is sounding.
- **Music Assistant shows it playing over AirPlay but there is no sound.**
  Its AirPlay streaming mode is *Automatic* or an *AirPlay 2 - PTP/NTP
  timing* mode, which LibreEcho does not support. Play to its Sendspin player,
  or set the AirPlay streaming mode to *AirPlay 2 - compatibility mode* or
  *AirPlay 1 (RAOP)* (see *AirPlay from Music Assistant*).

For developers: the REST endpoints are `GET /api/v1/sendspin`,
`POST /api/v1/sendspin/pairing`, `POST /api/v1/sendspin/unpair`,
`PUT /api/v1/sendspin/unpaired-access`, `PUT /api/v1/sendspin/soft-sync` and
`PUT /api/v1/integrations/sendspin`
(see the UI repository's `docs/API.md`); the design is in
[`docs/architecture/sendspin.md`](../architecture/sendspin.md).
