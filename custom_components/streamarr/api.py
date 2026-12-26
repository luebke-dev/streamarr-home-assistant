"""Narrow client for Streamarr's account-scoped, stateless JSON MCP endpoint."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping
from itertools import count
from typing import Any
from uuid import UUID

from aiohttp import (
    ClientConnectorCertificateError,
    ClientError,
    ClientSession,
    Fingerprint,
    ServerFingerprintMismatch,
)
from yarl import URL

from .const import PAGE_SIZE

# Do not expose a generic tool call to Home Assistant, even with a more powerful key.
READ_TOOLS = frozenset(
    {
        "my_devices",
        "active_playbacks",
        "my_game_sessions",
        "search_library",
        "local_titles",
        "continue_watching",
        "my_favorites",
        "my_lists",
        "list_entries",
        "browse_children",
    }
)
WRITE_TOOLS = frozenset({"play_on_device", "control_playback", "transfer_playback"})
REQUIRED = {"my_devices", "active_playbacks"}
_MAX_RESPONSE = 4 * 1024 * 1024
_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26")


class StreamarrError(Exception):
    """The request could not be completed. Never include remote text or credentials."""


class AuthenticationError(StreamarrError):
    """Invalid or revoked key, or insufficient access to the user's activity."""


class AccessError(AuthenticationError):
    """The key exists but cannot read the user's devices."""


class CertificateError(StreamarrError):
    """The configured server did not present a trusted certificate."""


class CommandError(StreamarrError):
    """Command rejected or player unavailable."""


def server_url(value: str) -> str:
    """Accept an HTTPS origin or the exact endpoint shown in Streamarr."""
    value = value.strip()
    if (
        not value
        or any(char.isspace() or ord(char) < 32 for char in value)
        or any(char in value for char in ("?", "#", "\\", "@"))
    ):
        raise ValueError("invalid_url")
    url = URL(value)
    if (
        url.scheme != "https"
        or not url.host
        or url.user is not None
        or url.password is not None
        or url.port is None
        or url.port < 1
        or url.raw_path.rstrip("/") not in ("", "/api/mcp")
    ):
        raise ValueError("invalid_url")
    return str(url.origin())


def fingerprint(value: str) -> str:
    """A private server may use one explicitly trusted SHA-256 leaf certificate."""
    digest = value.strip().replace(":", "").lower()
    if value.strip() and not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("bad_fingerprint")
    return digest


def guid(value: Any) -> str:
    """Streamarr IDs are UUIDs. Never accept URLs, template strings or local paths."""
    try:
        return str(UUID(str(value)))
    except ValueError:
        raise StreamarrError("Invalid media or device ID") from None


def records(data: dict[str, Any]) -> list[dict[str, Any]]:
    items = data.get("items")
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise StreamarrError("Unexpected list response")
    return items


class StreamarrClient:
    """An HTTPS client for a fixed subset of Streamarr tools. No LLM is involved."""

    def __init__(
        self, session: ClientSession, url: str, api_key: str, certificate: str = ""
    ) -> None:
        self.url = server_url(url)
        self._session = session
        self._key = api_key.strip()
        if not re.fullmatch(r"pmcp_[a-zA-Z0-9_-]{20,128}", self._key):
            raise AuthenticationError
        pin = fingerprint(certificate)
        self._ssl = Fingerprint(bytes.fromhex(pin)) if pin else True
        self._ids = count(1)
        self._version = ""
        self.tools: frozenset[str] = frozenset()

    async def _rpc(
        self, method: str, params: Mapping[str, Any], *, notification: bool = False
    ) -> dict[str, Any]:
        request: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            request["id"] = next(self._ids)
        headers = {
            "Authorization": "Bearer " + self._key,
            "Accept": "application/json, text/event-stream",
        }
        if self._version:
            headers["MCP-Protocol-Version"] = self._version
        try:
            async with (
                asyncio.timeout(12),
                self._session.post(
                    self.url + "/api/mcp",
                    json=request,
                    headers=headers,
                    allow_redirects=False,
                    ssl=self._ssl,
                ) as response,
            ):
                if response.status == 401:
                    raise AuthenticationError
                if response.status == 403:
                    raise AccessError
                if notification and response.status in (200, 202, 204):
                    return {}
                if response.status != 200 or response.content_type != "application/json":
                    raise StreamarrError("Unexpected MCP response")
                body = bytearray()
                async for part in response.content.iter_chunked(65536):
                    if len(body) + len(part) > _MAX_RESPONSE:
                        raise StreamarrError("Response too large")
                    body.extend(part)
                reply = json.loads(body)
        except ServerFingerprintMismatch, ClientConnectorCertificateError:
            raise CertificateError from None
        except ClientError, TimeoutError, ValueError, RecursionError:
            raise StreamarrError("Streamarr unavailable") from None
        if (
            not isinstance(reply, dict)
            or reply.get("jsonrpc") != "2.0"
            or (reply.get("id") != request.get("id") or not isinstance(reply.get("result"), dict))
        ):
            raise StreamarrError("Invalid MCP response")
        return reply["result"]

    async def initialize(self) -> None:
        """Negotiate once. Streamarr keeps no remote sessions and returns JSON only."""
        self._version = ""
        result = await self._rpc(
            "initialize",
            {
                "protocolVersion": _PROTOCOLS[0],
                "capabilities": {},
                "clientInfo": {"name": "streamarr-home-assistant", "version": "0.1.0"},
            },
        )
        if result.get("protocolVersion") not in _PROTOCOLS:
            raise StreamarrError("Incompatible MCP server")
        self._version = result["protocolVersion"]
        await self._rpc("notifications/initialized", {}, notification=True)
        await self.refresh_permissions()

    async def refresh_permissions(self) -> None:
        available = (await self._rpc("tools/list", {})).get("tools")
        if not isinstance(available, list):
            raise StreamarrError("Invalid capabilities")
        self.tools = frozenset(
            tool["name"]
            for tool in available
            if isinstance(tool, dict)
            and isinstance(tool.get("name"), str)
            and tool["name"] in READ_TOOLS | WRITE_TOOLS
        )
        if not REQUIRED.issubset(self.tools):
            raise AccessError

    async def _call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in self.tools:
            raise CommandError("Feature unavailable")
        result = await self._rpc("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            raise CommandError("Streamarr rejected the request")
        data = result.get("structuredContent")
        if not isinstance(data, dict):
            raise StreamarrError("Invalid tool result")
        return data

    async def read(self, name: str, **arguments: Any) -> dict[str, Any]:
        if name not in READ_TOOLS:
            raise CommandError
        return await self._call(name, arguments)

    async def devices(self) -> dict[str, dict[str, Any]]:
        result = {}
        for page in range(1, 41):
            data = await self.read("my_devices", page=page, limit=PAGE_SIZE)
            batch = records(data)
            for item in batch:
                key = guid(item.get("device_guid"))
                result[key] = item
            if len(batch) < PAGE_SIZE or page * PAGE_SIZE >= data.get("total", 0):
                return result
        raise StreamarrError("Too many device pages")

    async def _send(self, name: str, **arguments: Any) -> None:
        if name not in WRITE_TOOLS:
            raise CommandError
        result = await self._call(name, arguments)
        if result.get("status") != "sent":
            raise CommandError("Command not delivered")

    async def play(self, device: str, media: str, *, playlist: bool = False) -> None:
        key = "playlist_guid" if playlist else "guid"
        await self._send("play_on_device", device_guid=guid(device), **{key: guid(media)})

    async def control(self, device: str, action: str, **options: float) -> None:
        if action not in {"pause", "resume", "stop", "next", "previous", "seek", "volume"}:
            raise CommandError
        await self._send("control_playback", device_guid=guid(device), action=action, **options)

    async def transfer(self, source: str, destination: str) -> None:
        await self._send(
            "transfer_playback", source_guid=guid(source), target_guid=guid(destination)
        )
