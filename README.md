# Streamarr for Home Assistant

Browse your [Streamarr](https://github.com/luebke-dev/streamarr) library, control your own players and move playback between screens. An optional sensor shows your active and parked games.

This custom integration connects Home Assistant directly to your Streamarr server over HTTPS. It uses a personal MCP key. No AI service, separate gateway or administrator key is needed.

## Install with HACS

1. Open **HACS → ⋮ → Custom repositories**.
2. Add `https://github.com/luebke-dev/streamarr-home-assistant` with the type **Integration**.
3. Find **Streamarr** in HACS, download it and restart Home Assistant.
4. Open **Settings → Devices & services → Add integration → Streamarr**.

Use Home Assistant 2026.10 or newer. For a manual installation, copy only the `custom_components/streamarr` directory into your Home Assistant `custom_components` folder, then restart and follow step 4.

## Connect your account

In Streamarr, open **Settings → MCP access** and create a separate key for Home Assistant. The server must allow [personal MCP access](https://github.com/luebke-dev/streamarr/blob/main/docs/docs/administration/mcp.md) for your account.

| Streamarr permission | Home Assistant features |
| --- | --- |
| Catalogue and **Activity** (required) | Own devices, playback state, title, season, episode, position, duration, search, favourites and lists |
| **Remote control** (optional) | Start local media, resume, pause, stop, seek, set volume, change tracks and transfer playback on supported devices |
| **Game sessions** (optional) | A count of your game sessions with titles, connection status and number of connected devices |

The game permission also lets the key start and stop games in Streamarr. This integration only reads the status. Leave this permission off if you do not need the sensor. It never needs screenshots, controller input, downloads or administrator access.

Enter the server address (for example `https://media.example.org`) or its full `/api/mcp` endpoint, then paste the key. Use the same host as the server address configured in Streamarr. You can connect one account per server.

Home Assistant verifies HTTPS by default. For a private certificate, you can instead pin the exact server certificate with its SHA-256 fingerprint. Obtain that fingerprint from a trusted copy of the certificate. Use **Reconfigure** to update the fingerprint after a certificate renewal or to replace a key.

**Privacy:** Home Assistant users with access to the entities may see your titles and use the enabled controls. Home Assistant can record those states in its history. Protect your configuration and backups, and revoke the key in Streamarr when you disconnect the integration.

## Use your devices

Each device becomes a `media_player`. An online player with no current media is idle. Disconnected devices appear as unavailable. One shared poll refreshes your account every 15 seconds. The integration reports the last state confirmed by Streamarr.

- In the media browser, open **Continue**, **Favourites**, **My lists** or **On the server**. Browse seasons, albums and playlists. Use **Next page** for longer lists.
- Search the local catalogue with `media_player.search_media`. Pass a result's `media_content_id` and `media_content_type` to `media_player.play_media`. Streamarr resumes saved progress where available. Lists can contain unavailable titles. Playback never requests a download.
- Use normal Home Assistant player actions for transport controls. The available controls depend on the device. Setting volume requires a player that supports it. Streamarr does not currently report its volume level.
- Use `streamarr.transfer_playback` to continue a playing movie, episode or song on another online player of the same account. You need control of both players. Streamarr waits for the destination to confirm playback before pausing the source.
- For dashboards and state triggers, use the standard player states or the optional **Streamarr game sessions** sensor. The sensor value includes parked games. Its attributes are `active`, `parked` and `sessions`.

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

## Development

Use a virtual environment with Python 3.14. The tests start Home Assistant with a temporary configuration and a local HTTPS test server. No real media server, credentials or devices are required.

```sh
python -m pip install -r requirements-test.txt
python -m pytest -q
ruff check .
ruff format --check .
```

[MIT licence](LICENSE)
