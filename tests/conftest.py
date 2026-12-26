"""Isolated Home Assistant and a local HTTPS Streamarr MCP double."""

from __future__ import annotations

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

from custom_components.streamarr.api import READ_TOOLS, WRITE_TOOLS

KEY = f"pmcp_{uuid4().hex}"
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
        self.tools = set(READ_TOOLS | WRITE_TOOLS) | {"game_snapshot", "start_game", "control_game"}
        self.devices = [device(SOURCE, "Player one"), device(TARGET, "Player two")]
        self.calls = []
        self.games = [
            {"session_id": "private", "title": "Test game", "connected_devices": 1},
            {"session_id": "private", "title": "Other game", "connected_devices": 0},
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
                "availability": "available",
            }
        ]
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
        if req.headers.get("Authorization") != "Bearer " + KEY:
            return web.Response(status=401)
        if self.status != 200:
            return web.Response(status=self.status, headers={"Location": "/unexpected"})
        payload = await req.json()
        method, params = payload["method"], payload["params"]
        if method == "initialize":
            result = {"protocolVersion": params["protocolVersion"]}
        elif method == "notifications/initialized":
            return web.Response(status=202)
        elif method == "tools/list":
            result = {"tools": [{"name": item} for item in self.tools]}
        else:
            assert method == "tools/call"
            name, args = params["name"], params["arguments"]
            self.calls.append((name, args))
            if name in self.reject:
                result = {
                    "isError": True,
                    "content": [{"type": "text", "text": "sensitive test error"}],
                }
            elif name in WRITE_TOOLS:
                result = {"structuredContent": {"status": self.commands}}
            else:
                rows = {
                    "my_devices": self.devices,
                    "active_playbacks": self.playbacks,
                    "my_game_sessions": self.games,
                    "my_lists": [{"guid": LIST, "name": "Music", "type": "playlist"}],
                    **self.extra,
                }.get(name, self.rows)
                limit, page = args.get("limit", 25), args.get("page", 1)
                result = {
                    "structuredContent": {
                        "items": rows[(page - 1) * limit : page * limit],
                        "total": len(rows),
                    }
                }
        return web.json_response({"jsonrpc": "2.0", "id": payload["id"], "result": result})


@pytest.fixture
async def api(aiohttp_server, tmp_path):
    fake = Server()
    context, fake.pin = certificate(tmp_path)
    app = web.Application()
    app.router.add_post("/api/mcp", fake.request)
    app.router.add_route("*", "/unexpected", fake.request)
    server = await aiohttp_server(app, ssl=context)
    fake.url = str(server.make_url("/")).rstrip("/")
    yield fake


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
