from memento.cxn.definitions import CONSTRUCTION_REGISTRY
from memento.cxn.card import normalize_card, unlock_index

def test_existing_verbs_have_construct_ids():
    reg = CONSTRUCTION_REGISTRY
    assert reg["MOVE"]["construct_id"] == "mm.move.v1"
    assert reg["ATTACK"]["construct_id"] == "mm.attack.v1"
    assert reg["TAKE"]["construct_id"] == "mm.take.v1"

def test_normalize_fills_defaults():
    card = normalize_card({"name": "X", "predicate": "x", "mcp_tool_name": "mm_x",
                           "description": "", "semantic_roles": [], "restrictions": [],
                           "guards": [], "chain_mirror": False, "effect_template": [],
                           "episode_template": ""})
    assert card["card_type"] == "action"
    assert card["trigger"] == "lexical"
    assert card["cost"] == []
    assert card["unlocks"] == ["mm_x"]      # defaults to own tool
    assert card["modifiers"] == []

def test_registry_has_six_cards_incl_modifiers():
    reg = CONSTRUCTION_REGISTRY
    assert set(reg) == {"MOVE", "ATTACK", "TAKE", "LIGHTNING_BOLT", "STRONG", "BLOODIED"}
    assert reg["LIGHTNING_BOLT"]["card_type"] == "instant"
    assert reg["LIGHTNING_BOLT"]["cost"] == [{"kind": "consume_item", "args": {"item_kind": "spark_reagent"}}]
    assert reg["STRONG"]["trigger"] == "identity"
    assert reg["BLOODIED"]["trigger"] == "state"
    assert reg["BLOODIED"]["state_condition"] == {"field": "hp", "cmp": "lte", "value": 3}
    # modifier cards are not action tools
    assert reg["STRONG"]["mcp_tool_name"] == ""
    assert reg["STRONG"]["modifiers"][0] == {"modifies": "damage", "op": "add", "value": 2, "applies_to": ["attack"]}

def test_unlock_index_maps_construct_to_tools():
    idx = unlock_index(CONSTRUCTION_REGISTRY)
    assert idx["mm.attack.v1"] == {"mm_attack"}
    assert idx["mm.lightning_bolt.v1"] == {"mm_bolt"}
    assert "mm.trait.strong.v1" not in idx or idx["mm.trait.strong.v1"] == set()
