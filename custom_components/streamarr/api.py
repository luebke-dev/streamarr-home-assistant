"""Streamarr REST API, device authorization and authenticated change notifications."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from aiohttp import (
    ClientConnectorCertificateError,
    ClientError,
    ClientSession,
    Fingerprint,
    ServerFingerprintMismatch,
    WSMsgType,
)
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_API_KEY
from yarl import URL

from .const import (
    ACTIVITY,
    CONF_EXPIRES,
    CONF_REFRESH_TOKEN,
    CONTROL,
    GAME_END,
    GAME_START,
    GAME_STATUS,
    PAGE_SIZE,
)

_ROOT = "/api"
_CLIENT = "streamarr-home-assistant"
_DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
_MAX_RESPONSE = 4 * 1024 * 1024
_SHELVES = {
    "continue": "/viewing-history/continue-watching",
    "favorites": "/favorites",
    "lists": "/lists",
    "local": "/media",
}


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
    """Accept an HTTPS origin or the API endpoint."""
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
        or url.raw_path.rstrip("/") not in ("", _ROOT)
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


class DeviceError(StreamarrError):
    """The device authorization needs more time or was declined."""

    def __init__(self, reason: str) -> None:
        self.reason = reason


@dataclass(frozen=True)
class DeviceRequest:
    code: str
    url: str
    secret: str = field(repr=False)


class StreamarrClient:
    """Bearer tokens are sent only to this one pinned or system-trusted origin."""

    def __init__(
        self,
        session: ClientSession,
        url: str,
        api_key: str = "",
        certificate: str = "",
        *,
        refresh_token: str | None = None,
        expires_at: float = 0,
        on_tokens: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.url = server_url(url)
        self._session = session
        self._key = api_key.strip()
        pin = fingerprint(certificate)
        self._ssl = Fingerprint(bytes.fromhex(pin)) if pin else True
        self._refresh = refresh_token
        self._expires = expires_at
        self._lock = asyncio.Lock()
        self._on_tokens = on_tokens
        self.scopes: frozenset[str] = frozenset()
        self.owner = ""

    @property
    def credentials(self) -> dict[str, Any]:
        if not self._refresh:
            return {CONF_API_KEY: self._key}
        return {
            CONF_ACCESS_TOKEN: self._key,
            CONF_REFRESH_TOKEN: self._refresh,
            CONF_EXPIRES: self._expires,
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        token: str = "",
        data: dict | None = None,
        params: dict | None = None,
        body: dict | None = None,
        image: bool = False,
    ) -> dict[str, Any]:
        headers = {"Accept": "image/jpeg, image/png, image/webp" if image else "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        try:
            async with (
                asyncio.timeout(12),
                self._session.request(
                    method,
                    self.url + path,
                    params=params,
                    json=body,
                    data=data,
                    headers=headers,
                    allow_redirects=False,
                    ssl=self._ssl,
                ) as response,
            ):
                if response.status == 401:
                    raise AuthenticationError
                if image and (
                    response.status != 200
                    or response.content_type not in {"image/jpeg", "image/png", "image/webp"}
                ):
                    raise StreamarrError("Artwork unavailable")
                if response.status == 403:
                    if body is not None:
                        raise CommandError
                    raise AccessError
                if path == "/api/oauth/revoke" and response.status == 200:
                    return {}
                if not image and (
                    response.status not in (200, 400) or response.content_type != "application/json"
                ):
                    raise StreamarrError("Unexpected response from Streamarr")
                buf = bytearray()
                async for part in response.content.iter_chunked(65536):
                    if len(buf) + len(part) > _MAX_RESPONSE:
                        raise StreamarrError("Response too large")
                    buf.extend(part)
                if image:
                    mime = response.content_type
                    if not (
                        (mime == "image/jpeg" and buf.startswith(b"\xff\xd8\xff"))
                        or (mime == "image/png" and buf.startswith(b"\x89PNG\r\n\x1a\n"))
                        or (
                            mime == "image/webp"
                            and buf.startswith(b"RIFF")
                            and buf[8:12] == b"WEBP"
                        )
                    ):
                        raise StreamarrError("Invalid artwork")
                    return {"content": bytes(buf), "mime": mime}
                reply = json.loads(buf)
                if (
                    response.status == 200
                    and reply is None
                    and path.startswith(_ROOT + "/music/queue/")
                ):
                    return {"tracks": []}
                if (
                    response.status == 200
                    and isinstance(reply, list)
                    and path in (_ROOT + "/coordinator/sessions", _ROOT + _SHELVES["continue"])
                ):
                    return {"items": reply}
                if not isinstance(reply, dict):
                    raise StreamarrError("Unexpected response")
                if response.status == 400:
                    if data is not None:
                        error = reply.get("error")
                        if error in (
                            "authorization_pending",
                            "slow_down",
                            "expired_token",
                            "access_denied",
                        ):
                            raise DeviceError(error)
                        raise AuthenticationError
                    raise CommandError
                return reply
        except ServerFingerprintMismatch, ClientConnectorCertificateError:
            raise CertificateError from None
        except ClientError, TimeoutError, ValueError, RecursionError:
            raise StreamarrError("Streamarr unavailable") from None

    async def begin(self) -> DeviceRequest:
        reply = await self._request("POST", "/api/oauth/device", data={"client_id": _CLIENT})
        code = reply.get("user_code")
        secret = reply.get("device_code")
        if (
            not isinstance(code, str)
            or not re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", code)
            or not isinstance(secret, str)
            or not 20 <= len(secret) <= 128
        ):
            raise StreamarrError("Invalid pairing response")
        # A server response cannot send the browser to another host or another path.
        url = self.url + "/integrations/authorize?request=" + code
        if reply.get("verification_uri_complete") != url:
            raise DeviceError("server_mismatch")
        return DeviceRequest(code, url, secret)

    async def exchange(self, device: DeviceRequest) -> None:
        await self._exchange({"grant_type": _DEVICE_GRANT, "device_code": device.secret})

    async def _exchange(self, params: dict) -> None:
        params["client_id"] = _CLIENT
        reply = await self._request("POST", "/api/oauth/token", data=params)
        token = reply.get("access_token")
        refresh = reply.get("refresh_token")
        lifetime = reply.get("expires_in")
        if (
            not _valid_token(token)
            or not isinstance(refresh, str)
            or not refresh
            or type(lifetime) is not int
            or lifetime < 1
            or lifetime > 86400
            or reply.get("token_type") != "Bearer"
        ):
            raise AuthenticationError
        self._key = token
        self._refresh = refresh
        self._expires = time.time() + lifetime
        if self._on_tokens:
            self._on_tokens(self.credentials)

    async def revoke(self) -> None:
        if self._refresh:
            await self._request(
                "POST", "/api/oauth/revoke", data={"client_id": _CLIENT, "token": self._refresh}
            )

    async def _access(self, rejected: str | None = None) -> str:
        # Parallel REST reads and a socket reconnect must rotate a refresh token only once.
        async with self._lock:
            if self._refresh and (time.time() + 60 >= self._expires or self._key == rejected):
                try:
                    await self._exchange(
                        {"grant_type": "refresh_token", "refresh_token": self._refresh}
                    )
                except DeviceError:
                    raise AuthenticationError from None
            if not _valid_token(self._key):
                raise AuthenticationError
            return self._key

    async def _get(self, path: str, *, image: bool = False, **params: Any) -> dict[str, Any]:
        token = await self._access()
        try:
            return await self._request("GET", _ROOT + path, token=token, params=params, image=image)
        except AccessError:
            raise
        except AuthenticationError:
            if not self._refresh:
                raise
            return await self._request(
                "GET", _ROOT + path, token=await self._access(token), params=params, image=image
            )

    async def initialize(self) -> None:
        reply = await self._get("/auth/me")
        self.owner = guid(reply.get("guid"))
        scopes = reply.get("scopes")
        if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes):
            raise StreamarrError("Invalid permissions")
        self.scopes = frozenset(scopes)
        if not {"catalog", ACTIVITY} <= self.scopes:
            raise AccessError

    async def devices(self) -> dict[str, dict[str, Any]]:
        result = {}
        for page in range(1, 41):
            data = await self._get("/devices/me", page=page, page_size=PAGE_SIZE)
            batch = records(data)
            for item in batch:
                key = guid(item.get("guid"))
                result[key] = item
            if len(batch) < PAGE_SIZE or page * PAGE_SIZE >= data.get("total", 0):
                return result
        raise StreamarrError("Too many device pages")

    async def games(self) -> list[dict]:
        if GAME_STATUS not in self.scopes:
            raise AccessError
        return records(await self._get("/coordinator/sessions"))

    async def image(self, media: str) -> tuple[bytes, str]:
        result = await self._get(
            f"/media/{guid(media)}/images/poster/proxy",
            image=True,
            fallback="true",
            max_width=640,
            max_height=640,
            format="jpg",
        )
        return result["content"], result["mime"]

    async def browse(self, key: str, page: int) -> dict:
        if key == "continue":
            data = await self._get(_SHELVES[key], limit=PAGE_SIZE)
            return {
                "items": [
                    {**row, **row["media_item"]}
                    for row in records(data)
                    if isinstance(row.get("media_item"), dict)
                ]
            }
        params: dict[str, Any] = {"page": page, "per_page": PAGE_SIZE}
        if key in _SHELVES:
            path = _SHELVES[key]
            if key == "local":
                params["availability"] = "local"
            elif key == "lists":
                params["owner"] = "me"
        elif key.startswith(("list:", "playlist:")):
            path = "/lists/" + guid(key.split(":", 1)[1]) + "/items"
        else:
            path = _SHELVES["local"]
            params.update(
                parent_guid=guid(key),
                include_children="true",
                order_by="sequence_number",
                order_desc="false",
            )
        data = await self._get(path, **params)
        if key == "favorites":
            data["items"] = [{**row, "guid": row.get("media_item_guid")} for row in records(data)]
        elif key.startswith(("list:", "playlist:")):
            data["items"] = [
                row["item_data"] for row in records(data) if isinstance(row.get("item_data"), dict)
            ]
        return data

    async def queue(self, device: str, current: str) -> dict:
        return await self._get(f"/music/queue/{guid(current)}", device_guid=guid(device))

    async def search(self, query: str) -> dict:
        return await self._get(
            _SHELVES["local"],
            search_term=query,
            availability="local",
            include_children="true",
            page=1,
            per_page=PAGE_SIZE,
        )

    async def _send(self, scope: str, path: str, body: dict) -> None:
        if scope not in self.scopes:
            raise CommandError("Feature unavailable")
        # Never retry a write when delivery is uncertain.
        result = await self._request("POST", _ROOT + path, body=body, token=await self._access())
        if result.get("status") != ("end_requested" if scope == GAME_END else "sent"):
            raise CommandError("Command not delivered")

    async def _command(self, device: str, command: str, payload: dict) -> None:
        await self._send(
            GAME_START if command == "play_game" else CONTROL,
            f"/devices/{guid(device)}/commands",
            {"command": command, "payload": payload},
        )

    async def control(self, device: str, action: str, **args: Any) -> None:
        if action not in {
            "pause",
            "resume",
            "stop",
            "seek",
            "volume",
            "previous",
            "next",
            "playback_options",
        }:
            raise CommandError
        await self._command(device, action, args)

    async def play(
        self,
        device: str,
        media: str,
        *,
        playlist: bool = False,
        mode: str = "play_now",
        keep_queue: bool = False,
        slot: int | None = None,
    ) -> None:
        selection = {"playlist_guid": guid(media)} if playlist else {"item_ids": [guid(media)]}
        await self._command(
            device,
            "play_command",
            {
                **selection,
                "play_command": mode,
                **({"keep_queue": True} if keep_queue else {}),
                **({"start_index": slot} if slot is not None else {}),
            },
        )

    async def transfer(self, source: str, destination: str, media: str) -> None:
        await self._command(
            destination,
            "receive_playback",
            {"source_device_guid": guid(source), "media_guid": guid(media)},
        )

    async def start_game(self, device: str, game: str, resolution: str = "auto") -> None:
        await self._command(
            device, "play_game", {"media_guid": guid(game), "resolution": resolution}
        )

    async def end_game(self, session_id: str) -> None:
        await self._send(
            GAME_END, "/coordinator/sessions/stop", {"session_id": session_id, "confirmed": True}
        )

    async def events(self, session: ClientSession) -> AsyncIterator[str]:
        token = await self._access()
        try:
            async with session.ws_connect(
                self.url.replace("https://", "wss://", 1) + _ROOT + "/ws",
                headers={"Authorization": "Bearer " + token},
                heartbeat=25,
                max_msg_size=1024,
                ssl=self._ssl,
            ) as socket:
                async for msg in socket:
                    if msg.type == WSMsgType.TEXT:
                        reply = msg.json()
                        if isinstance(reply, dict) and reply.get("event") in ("ready", "changed"):
                            yield reply["event"]
        except ServerFingerprintMismatch, ClientConnectorCertificateError:
            raise CertificateError from None
        except ClientError, TimeoutError, ValueError, RecursionError:
            raise StreamarrError("Streamarr notifications unavailable") from None


def _valid_token(token: Any) -> bool:
    return isinstance(token, str) and bool(re.fullmatch(r"sai_[a-zA-Z0-9_-]{20,128}", token))
