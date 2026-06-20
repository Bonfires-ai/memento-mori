"""Unit tests for identity-trait and state-status modifier resolution (Task 3).

Imports helpers from test_executor to avoid duplication.
"""
from __future__ import annotations

import pytest

from tests.fixtures import GOBLIN, IRON_SWORD, KAEL, ASH_MARKET, RIVER_GATE
from memento.cxn.definitions import CONSTRUCTION_REGISTRY
from memento.memory.capturing_client import CapturingMemoryClient
from memento.state.in_memory import InMemoryStateRepository
from memento.state.repository import EntityDoc, ItemDoc

STRONG = "mm.trait.strong.v1"


# ---------------------------------------------------------------------------
# RecordingChainMirror double (local copy to keep this file self-contained)
# ---------------------------------------------------------------------------


class RecordingChainMirror:
    def __init__(self) -> None:
        self.deaths: list[dict] = []
        self.transfers: list[dict] = []

    def on_character_death(self, character_id: str, cause: str, location_id: str, tick: int) -> None:
        self.deaths.append({"character_id": character_id, "cause": cause, "location_id": location_id, "tick": tick})

    def on_item_transferred(self, item_id: str, new_owner_id: str) -> None:
        self.transfers.append({"item_id": item_id, "new_owner_id": new_owner_id})


# ---------------------------------------------------------------------------
# World builders
# ---------------------------------------------------------------------------

TATTERED_SCROLL = "6650000000000000000000b2"


def _make_kael(*, hp: int = 20) -> EntityDoc:
    return EntityDoc(
        uuid=KAEL,
        name="Kael",
        kind="character",
        labels=["Character", "Player"],
        location_uuid=ASH_MARKET,
        attrs={
            "hp": hp,
            "max_hp": 20,
            "strength": 3,
            "armor": 1,
            "inventory": [IRON_SWORD],
            "equipped": {"main_hand": IRON_SWORD},
        },
        is_dead=False,
    )


def _make_goblin(*, hp: int = 9) -> EntityDoc:
    return EntityDoc(
        uuid=GOBLIN,
        name="Goblin Scout",
        kind="character",
        labels=["Character", "NPC"],
        location_uuid=ASH_MARKET,
        attrs={"hp": hp, "max_hp": hp, "strength": 1, "armor": 2, "inventory": [], "equipped": {}},
        is_dead=False,
    )


def _make_ash_market() -> EntityDoc:
    return EntityDoc(
        uuid=ASH_MARKET,
        name="The Ash Market",
        kind="location",
        labels=["Location"],
        location_uuid=None,
        attrs={
            "description": "A smoky bazaar.",
            "item_ids": [],
            "exits": [{"direction": "north", "target_uuid": RIVER_GATE, "locked": False}],
        },
        is_dead=False,
    )


def _make_iron_sword() -> ItemDoc:
    return ItemDoc(
        uuid=IRON_SWORD,
        name="Iron Sword",
        kind="item",
        labels=["Item", "Weapon"],
        owner_uuid=KAEL,
        location_uuid=None,
        attrs={"damage": 8, "slot_type": "main_hand", "carryable": True, "onchain": True},
    )


def _world_goblin_hp(hp: int) -> InMemoryStateRepository:
    """Seed a world with GOBLIN at the given hp. Base ATTACK dmg = 9."""
    repo = InMemoryStateRepository()
    repo.seed_entity(_make_ash_market())
    repo.seed_entity(_make_kael())
    repo.seed_entity(_make_goblin(hp=hp))
    repo.seed_item(_make_iron_sword())
    return repo


def _executor(repo: InMemoryStateRepository, chain: RecordingChainMirror):
    from memento.cxn.executor import EffectExecutor
    mem = CapturingMemoryClient()
    return EffectExecutor(repo=repo, memory=mem, chain=chain), mem


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_strong_identity_adds_two_to_attack() -> None:
    """STRONG trait adds +2 dmg when passed in active_construct_ids."""
    # Base ATTACK dmg = max(0, 8+3-2) = 9.  With STRONG: 9+2=11.  20-11=9.
    repo = _world_goblin_hp(20)
    ex, _ = _executor(repo, RecordingChainMirror())
    await ex.execute(
        CONSTRUCTION_REGISTRY["ATTACK"],
        caller_id=KAEL,
        bindings={"patient": GOBLIN, "instrument": IRON_SWORD},
        active_construct_ids=[STRONG],
    )
    goblin = await repo.get_entity(GOBLIN)
    assert goblin["attrs"]["hp"] == 9  # 20 - (9+2)


@pytest.mark.asyncio
async def test_no_modifier_without_strong() -> None:
    """Without active_construct_ids, no modifier applies."""
    repo = _world_goblin_hp(20)
    ex, _ = _executor(repo, RecordingChainMirror())
    await ex.execute(
        CONSTRUCTION_REGISTRY["ATTACK"],
        caller_id=KAEL,
        bindings={"patient": GOBLIN, "instrument": IRON_SWORD},
    )  # no active ids
    goblin = await repo.get_entity(GOBLIN)
    assert goblin["attrs"]["hp"] == 11  # 20 - 9


@pytest.mark.asyncio
async def test_bloodied_state_applies_only_at_low_hp() -> None:
    """BLOODIED fires when the AGENT (Kael) hp<=3, auto-applied from state."""
    repo = _world_goblin_hp(20)
    await repo.set_attr(KAEL, "hp", 3)
    ex, _ = _executor(repo, RecordingChainMirror())
    await ex.execute(
        CONSTRUCTION_REGISTRY["ATTACK"],
        caller_id=KAEL,
        bindings={"patient": GOBLIN, "instrument": IRON_SWORD},
    )
    goblin = await repo.get_entity(GOBLIN)
    assert goblin["attrs"]["hp"] == 9  # 20 - (9+2): BLOODIED auto-applies from state
