from __future__ import annotations

from memento.cxn.types import CxnDef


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
    """construct_id -> set of tool names it unlocks (empty for modifier cards)."""
    out: dict[str, set[str]] = {}
    for card in registry.values():
        cid = card.get("construct_id")
        if not cid:
            continue
        out[cid] = set(card.get("unlocks", []) or [])
    return out
