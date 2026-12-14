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


# --- Отказ прокси не должен завершать бота ---------------------------------

async def _fake_socks5_host_unreachable():
    """SOCKS5-сервер, который на любой запрос отвечает «Host unreachable» (код 4),
    как byedpi, когда не может разрешить имя."""

    async def handle(reader, writer):
        try:
            await reader.readexactly(3)          # приветствие: версия, число методов, метод
            writer.write(b"\x05\x00")            # без авторизации
            await writer.drain()
            head = await reader.readexactly(4)   # версия, команда, 0, тип адреса
            if head[3] == 3:                     # домен
                n = (await reader.readexactly(1))[0]
                await reader.readexactly(n + 2)
            elif head[3] == 1:
                await reader.readexactly(4 + 2)
            else:
                await reader.readexactly(16 + 2)
            writer.write(b"\x05\x04\x00\x01\x00\x00\x00\x00\x00\x00")  # Host unreachable
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


def test_proxy_error_becomes_client_error():
    """Отказ прокси превращается в aiohttp.ClientError: именно такие ошибки
    discord.py переживает при переподключении."""
    import aiohttp

    async def run():
        server, port = await _fake_socks5_host_unreachable()
        try:
            connector = make_connector(f"socks5://127.0.0.1:{port}")
            async with aiohttp.ClientSession(connector=connector) as session:
                with pytest.raises(aiohttp.ClientConnectionError) as info:
                    await session.get("https://discord.com", timeout=aiohttp.ClientTimeout(total=5))
                assert isinstance(info.value, aiohttp.ClientError)
                assert "Прокси не смог подключиться" in str(info.value)
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())


def test_plain_proxy_connector_would_have_crashed():
    """Контрольная проверка: без нашей обёртки та же ситуация даёт ProxyError,
    который не является ни OSError, ни ClientError (из-за него бот и падал)."""
    import aiohttp
    from aiohttp_socks import ProxyConnector, ProxyError

    async def run():
        server, port = await _fake_socks5_host_unreachable()
        try:
            connector = ProxyConnector.from_url(f"socks5://127.0.0.1:{port}", limit=0)
            async with aiohttp.ClientSession(connector=connector) as session:
                with pytest.raises(ProxyError) as info:
                    await session.get("https://discord.com", timeout=aiohttp.ClientTimeout(total=5))
                assert not isinstance(info.value, (OSError, aiohttp.ClientError))
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())