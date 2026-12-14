"""
Необязательный прокси для подключения бота к Discord.

Включается настройкой DISCORD_PROXY в .env, например:
    DISCORD_PROXY=socks5://127.0.0.1:10801
Если настройка не задана или пустая — бот подключается к Discord напрямую,
как раньше. Через прокси идут и запросы к API, и постоянное соединение
(gateway): discord.py использует для них одно и то же подключение aiohttp.

Задаётся только там, где прокси реально запущен (на боевом сервере —
служба byedpi). В локальный .env эту строку не добавлять.
"""

import asyncio
from urllib.parse import urlsplit

import aiohttp

SUPPORTED_SCHEMES = ("socks5", "socks4", "http")


class ProxyConfigError(Exception):
    """Настройка прокси задана неверно или прокси недоступен."""


def parse_proxy_url(raw: str | None) -> str | None:
    """Проверяет значение DISCORD_PROXY.

    Пусто или не задано — None (прокси не используется).
    Иначе возвращает адрес без лишних пробелов или бросает ProxyConfigError
    с понятным текстом.
    """
    if raw is None or not raw.strip():
        return None
    url = raw.strip()
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in SUPPORTED_SCHEMES:
        raise ProxyConfigError(
            f"DISCORD_PROXY: неподдерживаемый тип прокси {parts.scheme or '(нет)'}; "
            f"ожидается одно из: {', '.join(s + '://' for s in SUPPORTED_SCHEMES)}"
        )
    try:
        port = parts.port
    except ValueError:
        port = None
    if not parts.hostname or port is None:
        raise ProxyConfigError(
            "DISCORD_PROXY: нужен адрес и порт, например socks5://127.0.0.1:10801"
        )
    return url


def describe_proxy(url: str) -> str:
    """Адрес прокси для лога — без логина и пароля, если они есть."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.hostname}:{parts.port}"


async def check_proxy_reachable(url: str, timeout: float = 5.0) -> None:
    """Проверяет, что на адресе прокси кто-то принимает соединения.

    Нужна, чтобы при выключенном прокси в логе было понятное сообщение,
    а не ошибка соединения с Discord, из которой не ясно, что виноват прокси.
    """
    parts = urlsplit(url)
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(parts.hostname, parts.port), timeout
        )
    except (OSError, asyncio.TimeoutError) as e:
        raise ProxyConfigError(
            f"Прокси {describe_proxy(url)} из DISCORD_PROXY недоступен "
            f"({type(e).__name__}: {e}). Запущен ли он? "
            f"Если прокси не нужен — уберите строку DISCORD_PROXY из .env."
        ) from e
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass


def make_connector(url: str) -> aiohttp.BaseConnector:
    """Подключение aiohttp, которое ходит через прокси.

    Создавать только внутри работающего цикла asyncio (из async-функции).
    limit=0 — как у подключения, которое discord.py создаёт по умолчанию.
    """
    # Импорт здесь, а не наверху файла: библиотека нужна только при
    # включённом прокси, без неё бот по-прежнему запускается напрямую.
    from aiohttp_socks import ProxyConnector, ProxyError as AiohttpSocksError
    from python_socks import ProxyError as PythonSocksError

    class RetryableProxyConnector(ProxyConnector):
        """Отказ прокси («Host unreachable» и т.п.) — обычная сетевая ошибка.

        discord.py при потере связи переподключается сам, но только если ошибка
        — OSError или aiohttp.ClientError. ProxyError — ни то ни другое, поэтому
        без этого пересчёта бот при обрыве связи завершался и ждал перезапуска.
        """

        async def connect(self, req, traces, timeout):
            try:
                return await super().connect(req, traces, timeout)
            except (AiohttpSocksError, PythonSocksError) as e:
                raise aiohttp.ClientConnectionError(f"Прокси не смог подключиться: {e}") from e

    return RetryableProxyConnector.from_url(url, limit=0)
