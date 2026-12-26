"""Test the account boundary, TLS and allowed tools over a real local socket."""

from uuid import uuid4

import aiohttp
import pytest

from custom_components.streamarr.api import (
    AccessError,
    AuthenticationError,
    CertificateError,
    CommandError,
    StreamarrClient,
    StreamarrError,
    fingerprint,
    server_url,
)

from .conftest import KEY, SOURCE, device


@pytest.mark.parametrize(
    "value",
    [
        "http://example.org",
        "https://example.org/other",
        "https://user@example.org",
        "https://example.org?q=1",
        "https://example.org/#token",
        "https://example.org:0",
        "https://exa mple.org",
        "https://",
        "ftp://example.org",
    ],
)
def test_bad_urls(value):
    with pytest.raises(ValueError):
        server_url(value)


def test_normalization():
    assert server_url(" https://EXAMPLE.org:443/api/mcp/ ") == "https://example.org"
    assert server_url("https://example.org:8123/") == "https://example.org:8123"
    assert fingerprint("AA:" * 31 + "AB") == "aa" * 31 + "ab"
    with pytest.raises(ValueError):
        fingerprint("ab:cd")


async def test_tls_and_auth(api):
    async with aiohttp.ClientSession() as session:
        for pin in ("", "00" * 32):
            with pytest.raises(CertificateError):
                await StreamarrClient(session, api.url, KEY, pin).initialize()
        assert api.headers_seen == 0
        with pytest.raises(AuthenticationError):
            await StreamarrClient(session, api.url, KEY + "bad", api.pin).initialize()
        assert api.headers_seen == 1
        api.status = 302
        with pytest.raises(StreamarrError):
            await StreamarrClient(session, api.url, KEY, api.pin).initialize()
        assert api.headers_seen == 2
        api.status = 403
        with pytest.raises(AccessError):
            await StreamarrClient(session, api.url, KEY, api.pin).initialize()
        api.status = 200
        api.tools.remove("active_playbacks")
        with pytest.raises(AccessError):
            await StreamarrClient(session, api.url, KEY, api.pin).initialize()


async def test_narrow_scope_and_redaction(api):
    async with aiohttp.ClientSession() as session:
        client = StreamarrClient(session, api.url, KEY, api.pin)
        await client.initialize()
        assert "game_snapshot" not in client.tools
        assert "control_game" not in client.tools
        assert "start_game" not in client.tools
        for name in ("play_on_device", "game_snapshot", "start_game", "control_game", "anything"):
            with pytest.raises(CommandError):
                await client.read(name)
        with pytest.raises(CommandError):
            await client.control(SOURCE, "power_off")
        assert not api.calls
        api.reject.add("control_playback")
        with pytest.raises(CommandError) as error:
            await client.control(SOURCE, "pause")
        assert KEY not in str(error.value)
        assert "sensitive test error" not in str(error.value)


async def test_devices_are_paged(api):
    async with aiohttp.ClientSession() as session:
        client = StreamarrClient(session, api.url, KEY, api.pin)
        await client.initialize()
        api.devices += [device(str(uuid4()), "Player") for _ in range(24)]
        assert len(await client.devices()) == 26
        assert api.calls[-1] == ("my_devices", {"limit": 25, "page": 2})
