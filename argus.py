import os
import discord
from discord.ext import commands
from dotenv import load_dotenv
import asyncio

import logging
from cogs.menu import describe_error
from db.connection import close_db, init_db
from net_proxy import check_proxy_reachable, describe_proxy, make_connector, parse_proxy_url

load_dotenv()


def _log_level_from_env(name: str, default: int) -> tuple[int, str | None]:
    """Уровень логов из переменной окружения (DEBUG, INFO, WARNING, ERROR).
    Не задана — default. Не распознана — default и текст предупреждения."""
    raw = os.getenv(name, "").strip().upper()
    if not raw:
        return default, None
    level = logging.getLevelNamesMapping().get(raw)
    if level is None:
        return default, f"{name}={raw!r} не распознан, использую {logging.getLevelName(default)}"
    return level, None


# LOG_LEVEL — общий уровень (включая discord.py), ARGUS_LOG_LEVEL — только код бота.
# На боевом сервере не заданы: всё работает на INFO.
root_level, root_warning = _log_level_from_env("LOG_LEVEL", logging.INFO)
argus_level, argus_warning = _log_level_from_env("ARGUS_LOG_LEVEL", root_level)

logging.basicConfig(
    level=root_level,
    format="%(asctime)s %(levelname)s:%(name)s:%(message)s"
)
logger = logging.getLogger("argus")
logger.setLevel(argus_level)
for warning in (root_warning, argus_warning):
    if warning:
        logger.warning(warning)
logger.info(
    "Уровень логов: общий %s, Аргус %s",
    logging.getLevelName(root_level), logging.getLevelName(argus_level),
)

TOKEN = os.getenv("DISCORD_TOKEN")

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.presences = True

# Если Discord просит подождать дольше 30 секунд (обычно — лимит на смену
# названия канала: 2 раза за 10 минут), бот не висит молча до 10 минут,
# а прерывает действие и сообщает, через сколько можно повторить
# (см. describe_error в cogs/menu.py).
MAX_RATELIMIT_WAIT_SECONDS = 30

bot = commands.Bot(command_prefix="!", intents=intents, max_ratelimit_timeout=MAX_RATELIMIT_WAIT_SECONDS)


_startup_announced = False


async def announce_startup():
    """Если в .env задан STARTUP_CHANNEL_ID — после запуска бот пишет в этот
    канал, что он поднялся и каким путём подключён. Не задан — молчит.
    on_ready срабатывает и при переподключениях, поэтому пишем один раз."""
    global _startup_announced
    if _startup_announced:
        return
    _startup_announced = True
    raw = os.getenv("STARTUP_CHANNEL_ID", "").strip()
    if not raw:
        return
    try:
        channel_id = int(raw)
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        proxy_url = parse_proxy_url(os.getenv("DISCORD_PROXY"))
        route = f"через прокси {describe_proxy(proxy_url)}" if proxy_url else "напрямую"
        await channel.send(f"Аргус запущен. Подключение к Discord: {route}.")
    except Exception as e:
        # Уведомление не должно ронять бота: например, нет прав писать в канал.
        logger.warning("Не удалось отправить сообщение о запуске: %r", e)


@bot.event
async def on_ready():
    logger.info("Бот запущен как %s (ID: %s)", bot.user, bot.user.id)
    try:
        synced = await bot.tree.sync()
        names = [c.name for c in synced]
        logger.info("Синхронизировано %d слэш-команд: %s", len(synced), names)
    except Exception:
        # logger.exception пишет ошибку вместе с traceback — видно, где именно упало.
        logger.exception("Ошибка синхронизации команд")
    await announce_startup()


@bot.tree.command(name="тык", description="Проверка, что бот жив")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("Не распускайте руки.")

@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: discord.app_commands.AppCommandError):
    # discord.py заворачивает "настоящее" исключение из команды в CommandInvokeError —
    # error.original содержит его; если обёртки нет, логируем error как есть.
    original = getattr(error, "original", error)
    logger.error(
        "Необработанная ошибка в команде /%s: %s",
        interaction.command.name if interaction.command else "?",
        repr(original),
    )

    message = f"Что-то пошло не так. {describe_error(original)}"
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        # Если и это не отправится (например, взаимодействие уже протухло
        # по таймауту) — тут уже ничего не поделать, просто не роняем бота.
        pass

async def setup_proxy():
    """Если в .env задан DISCORD_PROXY — бот ходит в Discord через него
    (см. net_proxy.py). Не задан — подключение напрямую, как раньше."""
    proxy_url = parse_proxy_url(os.getenv("DISCORD_PROXY"))
    if proxy_url is None:
        return
    await check_proxy_reachable(proxy_url)
    # discord.py создаёт своё подключение при входе, только если не задано
    # готовое; подменяем его до bot.start().
    bot.http.connector = make_connector(proxy_url)
    logger.info("Подключение к Discord через прокси %s", describe_proxy(proxy_url))


async def main():
    try:
        await setup_proxy()
        async with bot:
            await init_db()
            await bot.load_extension("cogs.cmpgn.campaigns")
            await bot.load_extension("cogs.events.events")
            await bot.load_extension("cogs.dice")
            await bot.load_extension("cogs.housekeeping")
            await bot.load_extension("cogs.campaign_devtool")
            await bot.load_extension("cogs.threads")
            await bot.start(TOKEN)
    finally:
        # Сначала бот отключается от Discord (выход из async with bot),
        # потом закрывается база — когда её уже никто не использует.
        await close_db()
        logger.info("Соединение с базой закрыто")

asyncio.run(main())