# Streamarr for Home Assistant

Browse your [Streamarr](https://github.com/luebke-dev/streamarr) library, control your own players and move playback between screens. See your active and parked games, start a game on a player or end one session after saving.

Home Assistant connects directly to your server over HTTPS using the same REST API (`/api`) and WebSocket (`/api/ws`) as the Streamarr apps. It works with MCP disabled and requires no Streamarr Link subscription.

## Install with HACS

Update your Streamarr server first. Version 0.2.0 of the integration needs **Settings → Integrations** in Streamarr. If you’re staying on Streamarr 2026.12.0-beta.4, use [version 0.1.0](https://github.com/luebke-dev/streamarr-home-assistant/tree/1787a966cff38fd13a26335b78e9970038d433e3) with a personal MCP key. To install that version manually, copy its `custom_components/streamarr` folder into Home Assistant’s `custom_components` directory and restart Home Assistant.

1. Open **HACS → ⋮ → Custom repositories**.
2. Add `https://github.com/luebke-dev/streamarr-home-assistant` with the type **Integration**.
3. Find **Streamarr** in HACS, download it and restart Home Assistant.
4. Open **Settings → Devices & services → Add integration → Streamarr**.

Use Home Assistant 2026.10 or newer. For a manual installation, copy only the `custom_components/streamarr` directory into your Home Assistant `custom_components` folder, then restart and follow step 4.

## Connect your account

1. Enter the HTTPS address configured as your Streamarr server address, such as `https://media.example.org`. Leave **Personal API key** empty. Home Assistant and the browser must both be able to reach this address.
2. Select **Open Streamarr**. Sign in with your local username or email and password, or use your server’s OIDC provider. Your password stays with Streamarr or your identity provider.
3. Check that the code in the browser matches the one in Home Assistant. If you use another device, open **Settings → Integrations → Enter Home Assistant code** in Streamarr. Codes expire after ten minutes.
4. Choose the permissions and allow access. Return to Home Assistant and submit the form to finish. You can connect one account per server.

| Permission | What it enables |
| --- | --- |
| **Catalog** and **Activity** (required) | Search your libraries and see your devices, current titles, progress, favorites and lists. |
| **Remote control** | Start local media, pause, resume, stop, seek, set volume, change tracks and hand off playback between supported players. |
| **Game status** | See your active and parked games, with the number of connected devices. |
| **Start games** | Start an installed game on your own player or resume an existing session. |
| **End games** | End a specific session on all attached devices. Unsaved progress can be lost. |

Starting or ending a game also enables **Game status**. You can grant each action separately, or keep only the sensor. These permissions grant no game screenshots, input control, downloads or administrator functions.

Home Assistant users who can access these entities may see titles and use the enabled actions. Home Assistant can store states in its history. Protect your configuration and backups.

Leave the certificate fingerprint empty for normal HTTPS verification. For a private certificate, enter the SHA-256 fingerprint of the exact server certificate from a trusted source. Use **Reconfigure** when the certificate changes.

## Use your devices

Each device becomes a `media_player`. An online player with no current media is idle. Disconnected devices appear as unavailable. Streamarr sends change notifications over a secure WebSocket. Home Assistant refreshes the affected account through the REST API and checks again every five minutes. If the socket disconnects, Home Assistant retries and checks every 30 seconds in the meantime.

- In the media browser, open **Continue**, **Favourites**, **My lists** or **On the server**. Browse seasons, albums and playlists. Use **Next page** for longer lists.
- Search the local catalogue with `media_player.search_media`. Pass a result's `media_content_id` and `media_content_type` to `media_player.play_media`. Streamarr resumes saved progress where available. Lists can contain unavailable titles. Playback never requests a download.
- Use normal Home Assistant player actions for transport controls. The available controls depend on the device. Home Assistant shows the volume reported by the player. Volume controls appear on devices that support them.
- Use `streamarr.transfer_playback` to continue a playing movie, episode, song or audiobook on another online player of the same account. You need control of both players. Streamarr waits for the destination to confirm playback before pausing the source. Update both apps to transfer the live audiobook chapter or music queue.
- For dashboards and state triggers, use the standard player states or the optional **Streamarr game sessions** sensor. The sensor value includes parked games. Its attributes are `active`, `parked` and `sessions`.

### Audiobooks

Use `media_content_type: audiobook` to trigger a bedtime routine without triggering it for songs. When you transfer a playing audiobook, Streamarr carries the current chapter and position to the destination. The source pauses once playback starts there.

### Cover art and music

Home Assistant fetches artwork from Streamarr and serves it through its own media player image proxy. If a song or episode has no cover, Streamarr looks for a visible parent cover. No Streamarr credential appears in an image URL.

During music playback, supported devices report the artist, album, track number, volume, shuffle, repeat and queue position. Open **Play queue** in that player's media browser to see its current order and jump to a track. The same song can appear more than once. If some entries are unavailable, the filtered list is read-only.

Use `media_player.shuffle_set` and `media_player.repeat_set` with a player that supports them. To add music, call `media_player.play_media` with a track, album or playlist from the browser and the appropriate `enqueue` value.

| Value | Result |
| --- | --- |
| `add` | Append to the end of the current queue. |
| `next` | Play after the current track. |
| `play` | Play now and keep the rest of the queue. |
| `replace` | Start a new queue. This is the default. |

To start from an idle player, choose a title normally. Queue editing becomes available when the player reports an active music queue.

### Example actions

Replace these entity IDs with your own in **Developer tools → Actions**.

```yaml
action: media_player.search_media
target:
  entity_id: media_player.living_room
data:
  search_query: "Example"
```

```yaml
action: streamarr.transfer_playback
target:
  entity_id: media_player.living_room
data:
  destination: media_player.bedroom
```

## Start or end a game

Choose an installed game in the media browser of an online player. You can also use **Streamarr → Start game** with the game's `media_content_id` from search. The default resolution is `auto`. For a new session you can supply a resolution supported by that device, such as `1920x1080`.

```yaml
action: streamarr.start_game
target:
  entity_id: media_player.living_room
data:
  game: "01234567-89ab-4cde-8012-3456789abcde"
  resolution: auto
```

If you already have one session for the game, Streamarr resumes it at its current resolution. If there are several, choose the session in Streamarr. Replacing a video requires **Remote control** and may prompt on the player. A sent command does not guarantee that the game has started. Check the game sensor for the result.

To close a game, open the game sensor in **Developer tools → States**. Find the intended entry in `sessions` and copy its current `session` value. Each session has a separate identifier, even when two games have the same title. Use the sensor as the target and confirm only after saving your progress.

```yaml
action: streamarr.end_game
target:
  entity_id: sensor.streamarr_game_sessions
data:
  session: "replace-with-the-current-session-value"
  confirmed: true
```

This ends that session on every connected device. The identifier is local to Home Assistant and can change when the integration reloads. Read it again if the selection expires.

## Change or remove access

Open **Settings → Integrations** in Streamarr to check the granted permissions and last use. Disconnect an installation to stop access. In Home Assistant, choose **Reconfigure** to reconnect the same account with new permissions. Removing the Home Assistant entry also asks Streamarr to revoke the connection. If the server was offline, check the list in Streamarr.

For a manual connection, create a personal **API** key with **Activity** under **Settings → Integrations → +**. Enter the key in Home Assistant instead of opening the browser flow. Revoke manual keys separately in Streamarr.

### Upgrading from an MCP key

Update Streamarr first. Reauthenticate the existing Home Assistant entry and leave the key field empty to use browser sign-in. Existing entities keep their IDs. After checking the new connection, revoke the old MCP key in Streamarr if it belonged only to Home Assistant. Other MCP clients can keep their own keys.

## Development

Use a virtual environment with Python 3.14. The tests start Home Assistant with a temporary configuration and a local HTTPS test server. No real media server, credentials or devices are required.

```sh
python -m pip install -r requirements-test.txt
python -m pytest -q
ruff check .
ruff format --check .
```

[MIT licence](LICENSE)
