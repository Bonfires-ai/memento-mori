from __future__ import annotations

from memento.cxn.types import CxnDef


def _holds(cond: dict, agent_doc: dict) -> bool:
    """Evaluate a state_condition against the agent doc."""
    if cond.get("field") == "labels":
        val = agent_doc.get("labels", [])
    else:
        val = agent_doc.get("attrs", {}).get(cond["field"])
    c, t = cond["cmp"], cond["value"]
    if c == "lte":       return val is not None and val <= t
    if c == "lt":        return val is not None and val < t
    if c == "gte":       return val is not None and val >= t
    if c == "gt":        return val is not None and val > t
    if c == "eq":        return val == t
    if c == "has_label": return t in (agent_doc.get("labels", []) or [])
    return False


def resolve_modifiers(
    predicate: str,
    agent_doc: dict,
    active_construct_ids: list[str],
    registry: dict[str, CxnDef],
) -> dict[str, float]:
    """Return {modifies: net_delta} for all modifier cards that apply.

    Collects:
    - identity/lexical cards whose construct_id is in active_construct_ids
    - state cards whose state_condition holds against agent_doc

    For each collected modifier where predicate is in applies_to, accumulates
    the delta for op=="add". "set"/"mul" are deferred (spec §5 layer-ordering).
    """
    active_set = set(active_construct_ids or [])
    cards: list[CxnDef] = []
    for card in registry.values():
        cid = card.get("construct_id")
        if cid and cid in active_set:
            cards.append(card)
        elif card.get("trigger") == "state":
            cond = card.get("state_condition", {})
            if cond and _holds(cond, agent_doc):
                cards.append(card)

    deltas: dict[str, float] = {}
    for card in cards:
        for m in card.get("modifiers", []) or []:
            if predicate in m["applies_to"]:
                if m["op"] == "add":
                    deltas[m["modifies"]] = deltas.get(m["modifies"], 0.0) + m["value"]
                # "set"/"mul" deferred
    return deltas


def normalize_card(cxn: CxnDef) -> CxnDef:
    """Fill card-layer defaults; idempotent. Does not mutate the input."""
    c = dict(cxn)
    c.setdefault("card_type", "action")
    c.setdefault("trigger", "lexical")
    c.setdefault("cost", [])
    c.setdefault("modifiers", [])
    c.setdefault("unlocks", [c["mcp_tool_name"]] if c.get("mcp_tool_name") else [])
    return c  # type: ignore[return-value]


def unlock_index(registry: dict[str, CxnDef]) -> dict[str, set[str]]:
    """construct_id -> set of tool names it unlocks.

    Skips cards without construct_id. Modifier cards (with empty mcp_tool_name
    and unlocks) appear in the index with an empty set.
    """
    out: dict[str, set[str]] = {}
    for card in registry.values():
        cid = card.get("construct_id")
        if not cid:
            continue
        out[cid] = set(card.get("unlocks", []) or [])
    return out
