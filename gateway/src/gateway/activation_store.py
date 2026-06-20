"""In-process per-agent per-turn activation set with TTL.

Holds the set of active construction card IDs for each agent, with expiry times.
Mirrored after npc_registry module pattern: module-level dict + named functions.
"""

from __future__ import annotations

import time


_store: dict[str, dict[str, float]] = {}  # agent_id -> {construct_id: expiry_epoch}


def record(agent_id: str, cxn_ids: list[str], ttl_seconds: int = 120) -> None:
    """Record or REPLACE the activation set for an agent.

    Args:
        agent_id: The agent identifier.
        cxn_ids: List of construction card IDs to activate (replaces any existing set).
        ttl_seconds: Time-to-live in seconds (default 120).
    """
    exp = time.time() + ttl_seconds
    _store[agent_id] = {cid: exp for cid in cxn_ids}


def active(agent_id: str) -> set[str]:
    """Return the set of currently active construction IDs for an agent.

    Expired entries are filtered out (dropped).

    Args:
        agent_id: The agent identifier.

    Returns:
        Set of construction IDs that have not yet expired.
    """
    now = time.time()
    live = {cid for cid, e in _store.get(agent_id, {}).items() if e > now}
    return live


def clear(agent_id: str) -> None:
    """Clear all activation records for an agent.

    Args:
        agent_id: The agent identifier.
    """
    _store.pop(agent_id, None)
