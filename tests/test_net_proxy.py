import asyncio

import pytest

from net_proxy import (
    ProxyConfigError,
    check_proxy_reachable,
    describe_proxy,
    make_connector,
    parse_proxy_url,
)


@pytest.mark.parametrize("raw", [None, "", "   ", "\n"])
def test_empty_means_no_proxy(raw):
    assert parse_proxy_url(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "socks5://127.0.0.1:10801",
        "socks4://127.0.0.1:1080",
        "http://127.0.0.1:8080",
        "SOCKS5://user:pass@127.0.0.1:10801",
    ],
)
def test_valid_urls(raw):
    assert parse_proxy_url(raw) == raw


def test_strips_spaces():
    assert parse_proxy_url("  socks5://127.0.0.1:10801 \n") == "socks5://127.0.0.1:10801"


@pytest.mark.parametrize(
    "raw",
    [
        "127.0.0.1:10801",
        "ftp://127.0.0.1:21",
        "socks5h://127.0.0.1:10801",
        "socks5://127.0.0.1",
        "socks5://:10801",
        "socks5://127.0.0.1:abc",
        "socks5://127.0.0.1:99999",
    ],
)
def test_invalid_urls(raw):
    with pytest.raises(ProxyConfigError):
        parse_proxy_url(raw)


def test_describe_hides_credentials():
    d = describe_proxy("socks5://user:secret@127.0.0.1:10801")
    assert d == "socks5://127.0.0.1:10801"
    assert "secret" not in d


def test_unreachable_proxy():
    async def run():
        server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        server.close()
        await server.wait_closed()
        await check_proxy_reachable(f"socks5://127.0.0.1:{port}", timeout=2)

    with pytest.raises(ProxyConfigError, match="недоступен"):
        asyncio.run(run())


def test_reachable_proxy():
    async def run():
        server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            await check_proxy_reachable(f"socks5://127.0.0.1:{port}")
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())


def test_make_connector():
    pytest.importorskip("aiohttp_socks")

    async def run():
        c = make_connector("socks5://127.0.0.1:10801")
        try:
            assert c.limit == 0
        finally:
            await c.close()

    asyncio.run(run())
