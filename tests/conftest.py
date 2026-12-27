"""Isolated Home Assistant and a local HTTPS Streamarr REST and WebSocket double."""

from __future__ import annotations

import asyncio
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from aiohttp import ThreadedResolver, web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from homeassistant import bootstrap, loader
from homeassistant.core import HomeAssistant
from homeassistant.helpers import aiohttp_client

KEY = f"sai_{uuid4().hex}"
SOURCE = str(uuid4())
TARGET = str(uuid4())
ITEM = str(uuid4())
LIST = str(uuid4())


def device(device_id: str, name: str) -> dict:
    return {
        "device_guid": device_id,
        "name": name,
        "platform": "desktop",
        "online": True,
        "controls": [
            "pause",
            "resume",
            "volume",
            "previous",
            "next",
            "seek",
            "stop",
            "receive_playback",
        ],
        "queue": True,
        "volume": True,
        "start_playback": True,
        "game_resolutions": ["auto", "1920x1080"],
    }


def certificate(tmp_path: Path) -> tuple[ssl.SSLContext, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    path = tmp_path / "test.pem"
    path.write_bytes(
        cert.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(path)
    return ctx, cert.fingerprint(hashes.SHA256()).hex()


class Server:
    """Respond to Streamarr requests and record only the allowed testing payloads."""

    def __init__(self) -> None:
        self.scopes = {"catalog", "activity", "control", "game_status"}
        self.owner = str(uuid4())
        self.refresh = uuid4().hex
        self.token = KEY
        self.approved = False
        self.user_code = "K9CJ-TWDF"
        self.device_code = uuid4().hex
        self.refreshed = 0
        self.revoked = False
        self.sockets = []
        self.ready = asyncio.Event()
        self.closed = asyncio.Event()
        self.snapshot_after_connect = asyncio.Event()
        self.writes = []
        self.redirect_ws = False
        self.ws_requests = 0
        self.unexpected = 0
        self.devices = [device(SOURCE, "Player one"), device(TARGET, "Player two")]
        self.calls = []
        self.games = [
            {"session_id": "private", "title": "Test game", "devices": 1},
            {"session_id": "private2", "title": "Other game", "devices": 0},
        ]
        self.playbacks = [
            {
                "title": "Pilot",
                "device_guid": SOURCE,
                "media_guid": ITEM,
                "show_title": "Test series",
                "state": "playing",
                "media_type": "EPISODES",
                "season": 1,
                "episode": 2,
                "position_seconds": 90,
                "duration_seconds": 2500,
            }
        ]
        self.rows = [
            {
                "guid": ITEM,
                "title": "Test movie",
                "media_type": "MOVIES",
                "availability_status": "available",
            }
        ]
        self.image = b"\xff\xd8\xfftest"
        self.image_type = "image/jpeg"
        self.extra = {}
        self.reject = set()
        self.status = 200
        self.commands = "sent"
        self.headers_seen = 0

    @property
    def settings(self):
        return {"url": self.url, "api_key": KEY, "certificate_sha256": self.pin}

    async def request(self, req):
        self.headers_seen += 1
        if req.path == "/unexpected":
            self.unexpected += 1
            return web.Response(status=400)
        if req.path.startswith("/api/oauth/"):
            return await self.oauth(req)
        if req.headers.get("Authorization") != "Bearer " + self.token:
            return web.Response(status=401)
        if self.status != 200:
            return web.Response(status=self.status, headers={"Location": "/unexpected"})
        path = req.path.removeprefix("/api")
        if path == "/auth/me":
            return web.json_response({"guid": self.owner, "scopes": sorted(self.scopes)})
        if path == "/ws":
            self.ws_requests += 1
            self.closed.clear()
            if self.redirect_ws:
                return web.Response(status=302, headers={"Location": "/unexpected"})
            socket = web.WebSocketResponse()
            await socket.prepare(req)
            self.sockets.append(socket)
            await socket.send_json({"event": "ready"})
            self.ready.set()
            async for _ in socket:
                pass
            self.closed.set()
            return socket
        if path == "/devices/me" and self.ws_requests:
            self.snapshot_after_connect.set()
        args = dict(req.query)
        for k in ("limit", "page", "page_size", "per_page"):
            if k in args:
                args[k] = int(args[k])
        if req.method == "POST":
            args = await req.json()
            self.writes.append((path, args))
        self.calls.append((path, args))
        if path in self.reject:
            return web.json_response({"detail": "sensitive test error"}, status=400)
        if req.method == "POST":
            return web.json_response(
                {
                    "status": "end_requested"
                    if path == "/coordinator/sessions/stop"
                    else self.commands
                }
            )
        if path.endswith("/images/poster/proxy"):
            return web.Response(body=self.image, content_type=self.image_type)
        if path.startswith("/music/queue/"):
            return web.json_response(self.extra.get(path))
        if path == "/coordinator/sessions":
            return web.json_response(self.games)
        if path == "/viewing-history/continue-watching":
            return web.json_response(
                self.extra.get(path, [{"media_item": row} for row in self.rows])
            )
        rows = self.extra.get(path, self.rows)
        if path == "/devices/me":
            rows = [self.player(d) for d in self.devices]
        elif path == "/lists":
            rows = [
                {
                    "guid": LIST,
                    "name": "Music",
                    "list_type": "personal",
                    "tags": "streamarr:playlist",
                }
            ]
        elif path == "/favorites":
            rows = [
                {"media_item_guid": r["guid"], **{k: v for k, v in r.items() if k != "guid"}}
                for r in rows
            ]
        elif path.endswith("/items"):
            rows = [{"item_data": r} for r in rows]
        limit, page = args.get("page_size", args.get("per_page", 25)), args.get("page", 1)
        return web.json_response(
            {"items": rows[(page - 1) * limit : page * limit], "total": len(rows)}
        )

    def player(self, device: dict) -> dict:
        info = {
            "capabilities": {
                "supported_commands": device["controls"],
                "supports_play_queue": device["queue"],
                "supports_volume_control": device["volume"],
                "supports_remote_play_media": device["start_playback"],
                "game_resolutions": device["game_resolutions"],
            }
        }
        row = {
            "name": device["name"],
            "guid": device["device_guid"],
            "platform": device["platform"],
            "is_active": True,
            "is_ws_connected": device["online"],
            "device_info": info,
        }
        current = next((p for p in self.playbacks if p["device_guid"] == row["guid"]), None)
        if current and device["online"]:
            row.update(
                current_media_guid=current["media_guid"],
                current_media_title=current["title"],
                current_media_type=current["media_type"],
                is_playing=current["state"] == "playing",
                current_playback_position=current.get("position_seconds"),
                current_playback_duration=current.get("duration_seconds"),
                playback_updated_at=current.get("playback_updated_at"),
                media_details={
                    key: current.get(key)
                    for key in (
                        "show_title",
                        "season",
                        "episode",
                        "track",
                        "artist",
                        "album",
                        "artwork_guid",
                        "artwork_updated_at",
                    )
                },
            )
            info.update(
                playback_volume=current.get("volume"), queue_state=current.get("queue_state")
            )
        return row

    async def oauth(self, req):
        params = await req.post()
        assert params["client_id"] == "streamarr-home-assistant"
        if req.path == "/api/oauth/device":
            return web.json_response(
                {
                    "user_code": self.user_code,
                    "device_code": self.device_code,
                    "verification_uri_complete": self.url
                    + "/integrations/authorize?request="
                    + self.user_code,
                }
            )
        if req.path == "/api/oauth/revoke":
            self.revoked = True
            return web.Response()
        if params["grant_type"] == "refresh_token":
            if self.refresh != params["refresh_token"]:
                return web.json_response({"error": "invalid_grant"}, status=400)
            self.refreshed += 1
        else:
            assert params["grant_type"] == "urn:ietf:params:oauth:grant-type:device_code"
            assert params["device_code"] == self.device_code
            if not self.approved:
                return web.json_response({"error": "authorization_pending"}, status=400)
        self.refresh = uuid4().hex
        self.token = "sai_" + uuid4().hex
        return web.json_response(
            {
                "token_type": "Bearer",
                "refresh_token": self.refresh,
                "access_token": self.token,
                "expires_in": 900,
            }
        )


@pytest.fixture
async def api(aiohttp_server, tmp_path):
    fake = Server()
    context, fake.pin = certificate(tmp_path)
    app = web.Application()
    app.router.add_route("*", "/api/{path:.*}", fake.request)
    app.router.add_route("*", "/unexpected", fake.request)
    server = await aiohttp_server(app, ssl=context)
    fake.url = str(server.make_url("/")).rstrip("/")
    yield fake
    for socket in fake.sockets:
        await socket.close()


@pytest.fixture
async def hass(tmp_path, unused_tcp_port, monkeypatch):
    # Start only what the integration requires, never discovery or unrelated services.
    monkeypatch.setattr(bootstrap, "DEFAULT_INTEGRATIONS", {"websocket_api", "network", "repairs"})
    monkeypatch.setattr(
        aiohttp_client, "_async_get_or_create_resolver", lambda _: ThreadedResolver()
    )
    instance = HomeAssistant(str(tmp_path))
    loader.async_setup(instance)
    instance.config.skip_pip = True
    config = {
        "homeassistant": {
            "name": "Test",
            "latitude": 0,
            "longitude": 0,
            "elevation": 1,
            "time_zone": "UTC",
            "unit_system": "metric",
            "country": "DE",
            "language": "en",
        },
        "http": {"server_host": "127.0.0.1", "server_port": unused_tcp_port},
    }
    try:
        assert await bootstrap.async_from_config_dict(config, instance) is instance
        await instance.async_start()
        yield instance
    finally:
        await instance.async_stop(force=True)
