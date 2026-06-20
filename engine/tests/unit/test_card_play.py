"""Unit tests for card-play mechanics: deal_damage op + Phase-0 cost.

Covers LIGHTNING_BOLT: consumes a spark_reagent (cost) and deals 3 damage
(deal_damage transactional op) — all inside the all-or-nothing transaction.

Helpers imported or mirrored from test_executor.py.
"""
from __future__ import annotations

import pytest

from tests.fixtures import ASH_MARKET, GOBLIN, IRON_SWORD, KAEL
from memento.cxn.definitions import CONSTRUCTION_REGISTRY
from memento.cxn.executor import EffectExecutor
from memento.cxn.types import ConstructionError
from memento.memory.capturing_client import CapturingMemoryClient
from memento.state.in_memory import InMemoryStateRepository
from memento.state.repository import EntityDoc, ItemDoc

# Spark reagent UUID — a consumable item kind
REAGENT = "6650000000000000000000d1"


# ---------------------------------------------------------------------------
# RecordingChainMirror double (mirrors test_executor.py)
# ---------------------------------------------------------------------------


class RecordingChainMirror:
    """Records every chain call so tests can assert death/transfer firing."""

    def __init__(self) -> None:
        self.deaths: list[dict] = []
        self.transfers: list[dict] = []

    def on_character_death(
        self, character_id: str, cause: str, location_id: str, tick: int
    ) -> None:
        self.deaths.append(
            {
                "character_id": character_id,
                "cause": cause,
                "location_id": location_id,
                "tick": tick,
            }
        )

    def on_item_transferred(self, item_id: str, new_owner_id: str) -> None:
        self.transfers.append({"item_id": item_id, "new_owner_id": new_owner_id})


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _make_kael(*, extra_inventory: list[str] | None = None) -> EntityDoc:
    inv = [IRON_SWORD] + (extra_inventory or [])
    return EntityDoc(
        uuid=KAEL,
        name="Kael",
        kind="character",
        labels=["Character", "Player"],
        location_uuid=ASH_MARKET,
        attrs={
            "hp": 20,
            "max_hp": 20,
            "strength": 3,
            "armor": 1,
            "inventory": inv,
            "equipped": {"main_hand": IRON_SWORD},
        },
        is_dead=False,
    )


def _make_goblin() -> EntityDoc:
    return EntityDoc(
        uuid=GOBLIN,
        name="Goblin Scout",
        kind="character",
        labels=["Character", "NPC"],
        location_uuid=ASH_MARKET,
        attrs={"hp": 9, "max_hp": 9, "strength": 1, "armor": 2, "inventory": [], "equipped": {}},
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
            "exits": [],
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


def _make_spark_reagent() -> ItemDoc:
    return ItemDoc(
        uuid=REAGENT,
        name="Spark Reagent",
        kind="item",
        labels=["Item"],
        owner_uuid=KAEL,
        location_uuid=None,
        attrs={"item_kind": "spark_reagent", "carryable": True, "onchain": False},
    )


def _world() -> InMemoryStateRepository:
    """Base world: KAEL has NO spark_reagent in inventory."""
    repo = InMemoryStateRepository()
    repo.seed_entity(_make_ash_market())
    repo.seed_entity(_make_kael())
    repo.seed_entity(_make_goblin())
    repo.seed_item(_make_iron_sword())
    return repo


def _world_with_reagent() -> InMemoryStateRepository:
    """World where KAEL has a spark_reagent in inventory."""
    repo = InMemoryStateRepository()
    repo.seed_entity(_make_ash_market())
    repo.seed_entity(_make_kael(extra_inventory=[REAGENT]))
    repo.seed_entity(_make_goblin())
    repo.seed_item(_make_iron_sword())
    repo.seed_item(_make_spark_reagent())
    return repo


def _executor(repo: InMemoryStateRepository, chain: RecordingChainMirror):
    mem = CapturingMemoryClient()
    return EffectExecutor(repo=repo, memory=mem, chain=chain), mem


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_bolt_deals_three_and_consumes_reagent():
    repo = _world_with_reagent()        # KAEL has REAGENT in attrs.inventory; GOBLIN hp=9
    ex, mem = _executor(repo, RecordingChainMirror())
    update = await ex.execute(CONSTRUCTION_REGISTRY["LIGHTNING_BOLT"],
                              caller_id=KAEL, bindings={"patient": GOBLIN})
    goblin = await repo.get_entity(GOBLIN)
    assert goblin["attrs"]["hp"] == 6                       # 9 - 3
    kael = await repo.get_entity(KAEL)
    assert REAGENT not in kael["attrs"]["inventory"]        # cost paid


async def test_bolt_without_reagent_is_cost_unpayable_no_state_change():
    repo = _world()                                          # KAEL has NO reagent
    ex, _ = _executor(repo, RecordingChainMirror())
    import pytest
    from memento.cxn.types import ConstructionError
    with pytest.raises(ConstructionError) as ei:
        await ex.execute(CONSTRUCTION_REGISTRY["LIGHTNING_BOLT"], caller_id=KAEL, bindings={"patient": GOBLIN})
    assert str(ei.value).startswith("cost_unpayable:")
    goblin = await repo.get_entity(GOBLIN)
    assert goblin["attrs"]["hp"] == 9                        # untouched
