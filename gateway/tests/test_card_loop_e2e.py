"""E2E: activation -> structured mm_attack applies STRONG modifier.

Step 1 (Task 8 brief): failing test that proves the activation->modifier loop
through the real handler (not a direct executor call).

World:
  Kael      -- Player character in The Ash Market, Iron Sword equipped
  Goblin    -- NPC in The Ash Market, hp=20, armor=2
  Iron Sword -- damage=8, in Kael's inventory

Base ATTACK dmg = max(0, 8+3-2) = 9.
With STRONG (+2 identity modifier): 11.  20 - 11 = 9  (goblin hp after).

Tests:
  T1 -- record activation [mm.attack.v1, mm.trait.strong.v1]
       -> mm_attack -> goblin.hp == 9  (STRONG applied)
  T2 -- clear activation (no active cards)
       -> mm_attack -> raises with "activation_required" in message
"""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, patch

from mcp.server.fastmcp import FastMCP

from gateway.cxn_tools import register_cxn_tools
from gateway import activation_store
from gateway.mcp_server import _current_identity

from memento.memory.capturing_client import CapturingMemoryClient
from memento.state.chain_mirror import NoopChainMirror
from memento.state.in_memory import InMemoryStateRepository
from memento.state.repository import EntityDoc, ItemDoc


# ---------------------------------------------------------------------------
# UUIDs -- valid 24-hex ObjectId shapes (mirrors engine/tests/fixtures.py)
# ---------------------------------------------------------------------------

KAEL = "6650000000000000000000a1"
GOBLIN = "6650000000000000000000a2"
IRON_SWORD = "6650000000000000000000b1"
ASH_MARKET = "6650000000000000000000c1"
RIVER_GATE = "6650000000000000000000c2"


# ---------------------------------------------------------------------------
# World builder -- mirrors _world_goblin_hp from engine/tests/unit/test_modifiers.py
# ---------------------------------------------------------------------------


def _make_kael() -> EntityDoc:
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
            "inventory": [IRON_SWORD],
            "equipped": {"main_hand": IRON_SWORD},
        },
        is_dead=False,
    )


def _make_goblin(*, hp: int = 20) -> EntityDoc:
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


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_activate_then_attack_applies_strong():
    """With STRONG in the active set, mm_attack deals base+2 damage."""
    repo = _world_goblin_hp(20)
    mcp = FastMCP("t")
    register_cxn_tools(mcp, None, repo, NoopChainMirror(), CapturingMemoryClient())
    activation_store.record(KAEL, ["mm.attack.v1", "mm.trait.strong.v1"])
    tok = _current_identity.set(KAEL)
    try:
        with patch("gateway.mcp_server.check_tool_access", new_callable=AsyncMock), \
             patch("gateway.engine_events.broadcast_tool_event", new_callable=AsyncMock):
            res = await mcp.call_tool("mm_attack", {"patient": GOBLIN, "instrument": IRON_SWORD})
    finally:
        _current_identity.reset(tok)
    goblin = await repo.get_entity(GOBLIN)
    assert goblin["attrs"]["hp"] == 9  # 20 - (9+2 STRONG)


@pytest.mark.asyncio
async def test_attack_without_activation_blocked():
    """Without an active activation set, mm_attack raises activation_required."""
    repo = _world_goblin_hp(20)
    mcp = FastMCP("t")
    register_cxn_tools(mcp, None, repo, NoopChainMirror(), CapturingMemoryClient())
    activation_store.clear(KAEL)
    tok = _current_identity.set(KAEL)
    try:
        with patch("gateway.mcp_server.check_tool_access", new_callable=AsyncMock), \
             patch("gateway.engine_events.broadcast_tool_event", new_callable=AsyncMock):
            with pytest.raises(Exception) as ei:  # FastMCP surfaces the RuntimeError
                await mcp.call_tool("mm_attack", {"patient": GOBLIN, "instrument": IRON_SWORD})
            assert "activation_required" in str(ei.value)
    finally:
        _current_identity.reset(tok)
