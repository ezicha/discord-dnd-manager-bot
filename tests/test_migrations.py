"""
Автотесты миграций схемы БД (db/connection.py): версия хранится в самой базе,
недостающие шаги применяются по порядку, повторный запуск ничего не меняет,
а сбой миграции не роняет бота и не оставляет базу наполовину изменённой.
"""

import asyncio
import logging
import sqlite3

import aiosqlite

import db.connection as connection
from conftest import close_test_db

INDEX_NAME = "idx_campaign_channels_discord_channel_id"
LAST_VERSION = max(version for version, _, _ in connection.MIGRATIONS)


async def open_raw_db() -> aiosqlite.Connection:
    """Пустая БД в памяти БЕЗ init_db() — чтобы подготовить «старую» базу вручную."""
    conn = await aiosqlite.connect(":memory:")
    conn.row_factory = aiosqlite.Row
    connection._connection = conn
    return conn


def run(scenario):
    async def wrapper():
        conn = await open_raw_db()
        try:
            return await scenario(conn)
        finally:
            await close_test_db()
    return asyncio.run(wrapper())


async def user_version(conn) -> int:
    cur = await conn.execute("PRAGMA user_version")
    return (await cur.fetchone())[0]


async def index_exists(conn) -> bool:
    cur = await conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (INDEX_NAME,)
    )
    return await cur.fetchone() is not None


async def create_old_schema(conn, *, duplicate_channels=False) -> None:
    """Схема «как на проде до миграций»: версия 0, индекса нет."""
    await connection.init_db()
    await conn.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
    await conn.execute("PRAGMA user_version = 0")
    await conn.execute(
        "INSERT INTO campaigns (guild_id, name, gm_role_id, player_role_id, category_id, created_at) "
        "VALUES (1, 'Тест', 2, 3, 4, '2026-01-01')"
    )
    channels = [(1, 100, "text"), (1, 101, "voice")]
    if duplicate_channels:
        channels.append((1, 100, "text"))
    for campaign_id, channel_id, channel_type in channels:
        await conn.execute(
            "INSERT INTO campaign_channels (campaign_id, discord_channel_id, channel_type) VALUES (?, ?, ?)",
            (campaign_id, channel_id, channel_type),
        )
    await conn.commit()


def test_fresh_db_gets_latest_version_and_index():
    async def scenario(conn):
        await connection.init_db()
        return await user_version(conn), await index_exists(conn)

    version, has_index = run(scenario)
    assert version == LAST_VERSION
    assert has_index is True


def test_old_db_is_upgraded_and_data_is_kept():
    async def scenario(conn):
        await create_old_schema(conn)
        assert await user_version(conn) == 0
        assert await index_exists(conn) is False

        await connection.init_db()

        cur = await conn.execute("SELECT COUNT(*) FROM campaign_channels")
        return await user_version(conn), await index_exists(conn), (await cur.fetchone())[0]

    version, has_index, channels = run(scenario)
    assert version == LAST_VERSION
    assert has_index is True
    assert channels == 2  # данные не потеряны


def test_second_run_changes_nothing():
    async def scenario(conn):
        await connection.init_db()
        await connection.init_db()
        return await user_version(conn), await index_exists(conn)

    assert run(scenario) == (LAST_VERSION, True)


def test_index_really_forbids_duplicate_channel():
    async def scenario(conn):
        await connection.init_db()
        await conn.execute(
            "INSERT INTO campaigns (guild_id, name, gm_role_id, player_role_id, category_id, created_at) "
            "VALUES (1, 'Тест', 2, 3, 4, '2026-01-01')"
        )
        await conn.execute(
            "INSERT INTO campaign_channels (campaign_id, discord_channel_id, channel_type) VALUES (1, 100, 'text')"
        )
        try:
            await conn.execute(
                "INSERT INTO campaign_channels (campaign_id, discord_channel_id, channel_type) VALUES (1, 100, 'text')"
            )
        except sqlite3.IntegrityError:
            return True
        return False

    assert run(scenario) is True


def test_duplicates_do_not_crash_and_are_logged(caplog):
    async def scenario(conn):
        await create_old_schema(conn, duplicate_channels=True)
        await connection.init_db()  # не должно бросить исключение
        cur = await conn.execute("SELECT COUNT(*) FROM campaign_channels")
        return await user_version(conn), await index_exists(conn), (await cur.fetchone())[0]

    with caplog.at_level(logging.ERROR, logger="argus"):
        version, has_index, channels = run(scenario)

    assert version == 0          # версия не повышена — повтор при следующем запуске
    assert has_index is False
    assert channels == 3         # данные не тронуты
    assert any("Миграция БД №1" in record.getMessage() for record in caplog.records)


def test_failure_midway_rolls_back_whole_migration(monkeypatch):
    """Шаг из двух команд: вторая падает — первая (создание таблицы) тоже отменяется."""
    async def scenario(conn):
        await connection.init_db()
        monkeypatch.setattr(
            connection,
            "MIGRATIONS",
            list(connection.MIGRATIONS) + [
                (
                    LAST_VERSION + 1,
                    "тестовый шаг со сбоем",
                    [
                        "CREATE TABLE migration_probe (id INTEGER)",
                        "CREATE TABLE migration_probe (id INTEGER)",  # повтор — ошибка
                    ],
                )
            ],
        )
        await connection.run_migrations()  # не должно бросить исключение
        cur = await conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'migration_probe'"
        )
        return await user_version(conn), await cur.fetchone()

    version, probe_table = run(scenario)
    assert version == LAST_VERSION   # версия осталась прежней
    assert probe_table is None       # первая команда шага откатилась


def test_connection_usable_after_failed_migration(monkeypatch):
    """После сбоя миграции обычные записи работают (замок отпущен, транзакция закрыта)."""
    async def scenario(conn):
        await create_old_schema(conn, duplicate_channels=True)
        await connection.init_db()
        async with connection.transaction() as db:
            await db.execute(
                "INSERT INTO campaign_channels (campaign_id, discord_channel_id, channel_type) VALUES (1, 200, 'text')"
            )
        cur = await conn.execute("SELECT COUNT(*) FROM campaign_channels")
        return (await cur.fetchone())[0], conn.in_transaction

    channels, open_tx = run(scenario)
    assert channels == 4
    assert open_tx is False
