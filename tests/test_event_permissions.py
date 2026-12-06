"""
Автотесты определения кампании и прав в командах событий: всё идёт по ID
из БД (категория, gm_role_id, player_role_id), а не по названиям — ручное
переименование категории или роли ничего не ломает, а одноимённая чужая роль
прав не даёт.
"""

import asyncio
from types import SimpleNamespace

from conftest import close_test_db, open_test_db
from cogs.events.event_common import (
    CAMPAIGN_NOT_FOUND_MESSAGE,
    can_manage_event,
    get_campaign_for_channel,
    get_campaign_role,
    resolve_campaign,
    user_role_in_campaign,
)
from db.campaigns_db import archive_campaign, create_campaign

GM_ROLE_ID = 11
PLAYER_ROLE_ID = 22
CATEGORY_ID = 33


def run(scenario):
    async def wrapper():
        conn = await open_test_db()
        try:
            return await scenario(conn)
        finally:
            await close_test_db()
    return asyncio.run(wrapper())


def member(*role_ids, member_id=1):
    return SimpleNamespace(
        id=member_id,
        roles=[SimpleNamespace(id=role_id, name=f"роль {role_id}") for role_id in role_ids],
    )


def channel(category_id=CATEGORY_ID):
    category = SimpleNamespace(id=category_id, name="Любое название") if category_id else None
    return SimpleNamespace(category=category, category_id=category_id)


def interaction_for(user, chan):
    sent = []

    async def send_message(text, ephemeral=False):
        sent.append(text)

    return SimpleNamespace(
        channel=chan,
        channel_id=999,
        user=user,
        response=SimpleNamespace(send_message=send_message),
    ), sent


CAMPAIGN = {"id": 1, "gm_role_id": GM_ROLE_ID, "player_role_id": PLAYER_ROLE_ID}


def test_roles_are_matched_by_id():
    assert user_role_in_campaign(member(GM_ROLE_ID), CAMPAIGN) == "gm"
    assert user_role_in_campaign(member(PLAYER_ROLE_ID), CAMPAIGN) == "player"
    assert user_role_in_campaign(member(GM_ROLE_ID, PLAYER_ROLE_ID), CAMPAIGN) == "gm"
    assert user_role_in_campaign(member(), CAMPAIGN) is None


def test_same_name_foreign_role_gives_no_rights():
    """Роль с тем же названием, но другим ID (создана вручную) прав не даёт."""
    impostor = SimpleNamespace(
        id=1, roles=[SimpleNamespace(id=777, name="ГМ: Кампания"), SimpleNamespace(id=778, name="Кампания")]
    )
    assert user_role_in_campaign(impostor, CAMPAIGN) is None


def test_renamed_role_still_works():
    renamed = SimpleNamespace(id=1, roles=[SimpleNamespace(id=GM_ROLE_ID, name="совсем другое имя")])
    assert user_role_in_campaign(renamed, CAMPAIGN) == "gm"


def test_can_manage_event_gm_creator_and_stranger():
    assert can_manage_event(member(GM_ROLE_ID), CAMPAIGN, creator_id=555) is True
    assert can_manage_event(member(PLAYER_ROLE_ID, member_id=7), CAMPAIGN, creator_id=7) is True
    assert can_manage_event(member(PLAYER_ROLE_ID, member_id=8), CAMPAIGN, creator_id=7) is False
    assert can_manage_event(member(PLAYER_ROLE_ID, member_id=8), CAMPAIGN, creator_id=None) is False


def test_get_campaign_role_by_id():
    role = SimpleNamespace(id=PLAYER_ROLE_ID)
    guild = SimpleNamespace(get_role=lambda role_id: role if role_id == PLAYER_ROLE_ID else None)
    assert get_campaign_role(guild, CAMPAIGN) is role
    assert get_campaign_role(SimpleNamespace(get_role=lambda role_id: None), CAMPAIGN) is None


def test_campaign_found_by_category_id_not_name():
    async def scenario(conn):
        campaign_id = await create_campaign(1, "Название в БД", GM_ROLE_ID, PLAYER_ROLE_ID, CATEGORY_ID, actor_id=5)
        found = await get_campaign_for_channel(channel())  # у категории совсем другое имя
        return campaign_id, found

    campaign_id, found = run(scenario)
    assert found["id"] == campaign_id
    assert found["gm_role_id"] == GM_ROLE_ID
    assert found["player_role_id"] == PLAYER_ROLE_ID


def test_campaign_not_found_without_category_or_in_db():
    async def scenario(conn):
        await create_campaign(1, "Кампания", GM_ROLE_ID, PLAYER_ROLE_ID, CATEGORY_ID, actor_id=5)
        return (
            await get_campaign_for_channel(channel(category_id=None)),
            await get_campaign_for_channel(channel(category_id=404)),
        )

    assert run(scenario) == (None, None)


def test_archived_campaign_is_not_found():
    async def scenario(conn):
        campaign_id = await create_campaign(1, "Кампания", GM_ROLE_ID, PLAYER_ROLE_ID, CATEGORY_ID, actor_id=5)
        await archive_campaign(campaign_id, actor_id=5)
        return await get_campaign_for_channel(channel())

    assert run(scenario) is None


def test_resolve_campaign_for_member_returns_campaign():
    async def scenario(conn):
        await create_campaign(1, "Кампания", GM_ROLE_ID, PLAYER_ROLE_ID, CATEGORY_ID, actor_id=5)
        interaction, sent = interaction_for(member(PLAYER_ROLE_ID), channel())
        return await resolve_campaign(interaction), sent

    campaign, sent = run(scenario)
    assert campaign["gm_role_id"] == GM_ROLE_ID
    assert sent == []  # пользователю ничего не отправляли


def test_resolve_campaign_not_in_db_answers_and_returns_none():
    async def scenario(conn):
        interaction, sent = interaction_for(member(PLAYER_ROLE_ID), channel(category_id=404))
        return await resolve_campaign(interaction), sent

    campaign, sent = run(scenario)
    assert campaign is None
    assert sent == [CAMPAIGN_NOT_FOUND_MESSAGE]


def test_resolve_campaign_non_member_is_refused():
    async def scenario(conn):
        await create_campaign(1, "Кампания", GM_ROLE_ID, PLAYER_ROLE_ID, CATEGORY_ID, actor_id=5)
        interaction, sent = interaction_for(member(999), channel())
        return await resolve_campaign(interaction), sent

    campaign, sent = run(scenario)
    assert campaign is None
    assert sent == ["Ты не состоишь в этой кампании."]
