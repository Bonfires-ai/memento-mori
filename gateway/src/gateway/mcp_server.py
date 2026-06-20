# gateway/src/gateway/mcp_server.py
"""Streamable-HTTP MCP server exposing the memento engine tools.

This module builds a ``FastMCP`` instance that bonfires-ai (and any other
MCP-aware client) can reach over HTTP. The resulting ASGI app is designed
to be mounted at ``/mcp`` on the gateway FastAPI app so it shares the same
process — and therefore the same ``ws_hub`` / ``bridge`` / ``narrator_registry``
references — as the existing HTTP routes.

Read/query tool handlers are registered via ``_register_read_tools``
(task 4). Mutation, combat, and design categories land in tasks 5-7
with their own ``_register_*`` helpers, each called from
``build_mcp_app`` to keep the factory small as the tool surface grows.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from fastapi import HTTPException
from mcp.server.fastmcp import FastMCP

from contextvars import ContextVar

from gateway.engine_auth import check_tool_access, identity_from_authorization
from gateway.engine_events import broadcast_tool_event
from gateway.log import get_logger
from gateway import activation_store
from memento.cxn.definitions import CONSTRUCTION_REGISTRY
from memento.cxn.card import unlock_index

_UNLOCK_INDEX = unlock_index(CONSTRUCTION_REGISTRY)          # construct_id -> {tools}
_CXN_GATED_TOOLS = {t for tools in _UNLOCK_INDEX.values() for t in tools}  # {mm_move,mm_attack,mm_take,mm_bolt}


# ── Identity context ────────────────────────────────────────────────────────

_current_identity: ContextVar[str | None] = ContextVar("entity_id", default=None)


# ── Shared tool-callable registry ───────────────────────────────────────────
#
# Maps tool name -> the underlying async handler callable that the MCP
# transport invokes. Populated by ``build_mcp_app`` after all ``_register_*``
# helpers run, by iterating the FastMCP tool manager. The REST facade
# (``gateway.routes.tools``) dispatches through this registry so HTTP and MCP
# call the SAME callable — no handler logic is duplicated across transports.
# The ``_check_tool_access`` gate lives inside each handler body, so it runs on
# either transport once ``_current_identity`` is set.

_TOOL_CALLABLES: dict[str, "object"] = {}


def get_tool_callable(name: str):
    """Return the registered async handler callable for ``name``, or ``None``.

    ``None`` for an unknown tool name lets the REST facade map the miss to a
    404 without reaching into FastMCP internals at the route layer.
    """
    return _TOOL_CALLABLES.get(name)

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Receive, Scope, Send

    from gateway.matrix_bridge import MatrixBridge
    from gateway.ws import WebSocketHub

logger = get_logger(__name__)


# ── Auth helper ─────────────────────────────────────────────────────────────

async def _check_tool_access(tool_name: str) -> str:
    """Resolve caller identity from the ``_current_identity`` ContextVar and
    run the KG-backed capability gate. Returns the resolved entity id so the
    handler can pass it to ``broadcast_tool_event`` / KG calls.

    The ContextVar is set by :class:`_BearerAuthMiddleware` after it decodes
    the Bearer JWT. Handlers never take an ``npc_id`` parameter anymore —
    identity comes from the token, not from the client.

    Stable error contract — capability failures raise ``RuntimeError`` with
    the ``capability_missing:`` prefix; missing identity raises
    ``RuntimeError`` with the ``identity_missing:`` prefix. Both markers are
    load-bearing for downstream consumers (tests, bonfires-ai) that detect
    the failure mode by string match.
    """
    entity_id = _current_identity.get()
    if not entity_id:
        raise RuntimeError(
            f"identity_missing: no JWT context available for tool={tool_name}"
        )
    try:
        await check_tool_access(entity_id, tool_name)
    except HTTPException as exc:
        raise RuntimeError(
            f"capability_missing: {exc.detail or exc.status_code} "
            f"(tool={tool_name}, entity_id={entity_id})"
        ) from exc
    if tool_name in _CXN_GATED_TOOLS:
        live = activation_store.active(entity_id)
        unlocked = {t for cid in live for t in _UNLOCK_INDEX.get(cid, set())}
        if tool_name not in unlocked:
            raise RuntimeError(
                f"activation_required: {tool_name} not unlocked for entity_id={entity_id}"
            )
    return entity_id


# ── Bearer auth ASGI middleware ─────────────────────────────────────────────

def _unauthorized_response_factory(message: str):
    """Build a minimal 401 Starlette ``Response`` without importing at module load."""
    from starlette.responses import JSONResponse

    return JSONResponse(
        {"error": "unauthorized", "detail": message},
        status_code=401,
        headers={"WWW-Authenticate": 'Bearer realm="memento-engine"'},
    )


class _BearerAuthMiddleware:
    """ASGI middleware that validates the Bearer JWT on every ``/mcp`` request.

    Both NPCs and players authenticate with a JWT whose ``sub`` claim is the
    caller's KG UUID. Valid JWTs set the ``_current_identity`` ContextVar so
    downstream tool handlers can read it via ``_check_tool_access``. Invalid
    or missing tokens return 401 with a ``WWW-Authenticate: Bearer`` header.

    There is no static-token fallback — this is the only auth path.
    """

    def __init__(self, app: "ASGIApp") -> None:
        self.app = app

    async def __call__(self, scope: "Scope", receive: "Receive", send: "Send") -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        # Pull Authorization header from raw ASGI scope.
        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers", [])}
        auth = headers.get("authorization", "")
        claims = identity_from_authorization(auth)
        if not claims:
            response = _unauthorized_response_factory("Invalid or missing JWT")
            await response(scope, receive, send)
            return

        token = _current_identity.set(claims["sub"])
        try:
            await self.app(scope, receive, send)
        finally:
            _current_identity.reset(token)


# ── Read-tool registrations ────────────────────────────────────────────────

def _register_read_tools(mcp: FastMCP) -> None:
    """Register the read/query tool handlers on ``mcp``.

    Read tools don't broadcast, don't touch the matrix bridge, and don't
    look anything up in the narrator registry, so this helper takes only
    the ``FastMCP`` instance — matching the YAGNI precedent set by
    ``_register_mutation_tools`` in task 5.

    These handlers were ported from the legacy ``gateway/routes/engine.py``
    HTTP routes (removed in phase 2 — MCP is now the only transport):
    they call the same underlying functions with the same arguments, return
    the same JSON-serialisable shapes, and do NOT broadcast tool_events
    (broadcasts belong to the mutation-tool tasks). Docstrings are copied
    verbatim from ``scripts/seed_engine_tools.py`` so the NPC-facing
    tool description stays identical across HTTP and MCP transports.

    NOTE: ``mm_skill_check`` is intentionally deferred to task 5 — the HTTP
    route broadcasts a ``tool_event`` on every call, which classifies it
    as a mutation-ish tool for the purposes of this migration.
    """

    @mcp.tool(name="mm_get_state")
    async def mm_get_state(entity_name: str) -> dict:
        """Get an entity's current state from the knowledge graph — HP, inventory, labels, edges, recent events. Call this before responding to check your current condition."""
        npc_id = await _check_tool_access("mm_get_state")
        from memento.tools.state import get_entity_state
        return await get_entity_state(entity_name)

    @mcp.tool(name="mm_get_world_time")
    async def mm_get_world_time() -> dict:
        """Get current in-game time — moon phase, date, time of day, season."""
        npc_id = await _check_tool_access("mm_get_world_time")
        from memento.tools.time import get_current_time
        t = get_current_time()
        return t.to_display()

    @mcp.tool(name="mm_search_world")
    async def mm_search_world(query: str) -> dict:
        """Search the game world's knowledge graph for entities, locations, NPCs, items, relationships, and lore."""
        npc_id = await _check_tool_access("mm_search_world")
        from memento.bonfires_client import get_client
        client = await asyncio.to_thread(get_client)
        result = await asyncio.to_thread(client.kg.search, query, 10)
        entities = result.get("entities", result.get("nodes", []))
        edges = result.get("edges", [])
        return {
            "entities": [
                {"uuid": e.get("uuid", ""), "name": e.get("name", ""), "labels": e.get("labels", []),
                 "summary": e.get("summary", "")}
                for e in entities
            ],
            "edges": [
                {"source": e.get("source_node_name", ""), "target": e.get("target_node_name", ""),
                 "relationship": e.get("name", ""), "fact": e.get("fact", "")}
                for e in edges
            ],
        }

    @mcp.tool(name="mm_get_entity")
    async def mm_get_entity(name: str) -> dict:
        """Get detailed information about a specific game entity by name."""
        npc_id = await _check_tool_access("mm_get_entity")
        from memento.bonfires_client import get_client
        from memento.tools.kg import _resolve_entity_uuid
        client = await asyncio.to_thread(get_client)
        uuid = await asyncio.to_thread(_resolve_entity_uuid, name)
        if not uuid:
            return {"error": "not_found", "name": name}
        entity = await asyncio.to_thread(client.kg.get_entity, uuid)
        if isinstance(entity, dict) and "entity" in entity:
            entity = entity["entity"]
        return {
            "uuid": uuid,
            "name": entity.get("name", name),
            "labels": entity.get("labels", []),
            "summary": entity.get("summary", ""),
        }

    @mcp.tool(name="mm_calculate_damage")
    async def mm_calculate_damage(
        weapon_damage: int,
        attacker_strength: int,
        defender_armor: int,
    ) -> dict:
        """Calculate final damage from weapon damage, strength, and armor."""
        npc_id = await _check_tool_access("mm_calculate_damage")
        from memento.tools.mechanics import calculate_damage as _calc
        calc = _calc.func
        result = calc(str(weapon_damage), str(attacker_strength), str(defender_armor))
        return {"result": result}

    @mcp.tool(name="mm_evaluate_disposition")
    async def mm_evaluate_disposition(
        current_friendship: float,
        current_trust: float,
        interaction_type: str,
    ) -> dict:
        """Calculate how an interaction shifts friendship and trust."""
        npc_id = await _check_tool_access("mm_evaluate_disposition")
        from memento.tools.mechanics import evaluate_disposition as _ed
        eval_disp = _ed.func
        result = eval_disp(str(current_friendship), str(current_trust), interaction_type)
        return {"result": result}

    @mcp.tool(name="mm_assess_combat")
    async def mm_assess_combat(
        action: str,
        attacker: str,
        target: str,
        location: str,
    ) -> dict:
        """Evaluate a combat situation without resolving it."""
        npc_id = await _check_tool_access("mm_assess_combat")

        def _run():
            from memento.crews.combat.assessment import make_combat_assessment_crew
            from gateway.engine_state import engine_lock
            with engine_lock:
                crew = make_combat_assessment_crew(
                    action=action, attacker=attacker,
                    target=target, location=location,
                )
                return crew.kickoff().raw

        result = await asyncio.to_thread(_run)
        return {"assessment": result}

    @mcp.tool(name="mm_check_plausibility")
    async def mm_check_plausibility(action: str, context: str) -> dict:
        """DRY RUN ONLY — verifies whether an action is physically valid WITHOUT performing it. DOES NOT mutate game state, DOES NOT move your NPC, DOES NOT resolve combat. This is optional validation before a mutation. After calling this and getting plausible=true, you MUST still call the action's specific mutation tool (mm_move_within, mm_move_to, mm_resolve_combat, etc.) to actually execute the action. Returns {plausible: bool, reason: string}."""
        npc_id = await _check_tool_access("mm_check_plausibility")

        def _run():
            from memento.config import load_config, get_model_for_crew
            from crewai import LLM
            from gateway.engine_state import engine_lock
            with engine_lock:
                model = get_model_for_crew("plausibility")
                llm = LLM(model=model, **load_config().get("llm", {}).get("params", {}))
                prompt = f"Is this action plausible given the context? Action: {action}\nContext: {context}\nRespond with PLAUSIBLE or IMPLAUSIBLE and a brief reason."
                response = llm.call([{"role": "user", "content": prompt}])
                plausible = "PLAUSIBLE" in response.upper() and "IMPLAUSIBLE" not in response.upper()
                return plausible, response

        plausible, reason = await asyncio.to_thread(_run)
        return {"plausible": plausible, "reason": reason}

    @mcp.tool(name="mm_inventory")
    async def mm_inventory(entity_id: str) -> dict:
        """Get the inventory of any entity (player or NPC). Use to inspect what someone is carrying before trading."""
        npc_id = await _check_tool_access("mm_inventory")
        from memento.inventory_manifest import get_inventory_manifest
        manifest = await asyncio.to_thread(get_inventory_manifest, entity_id)
        return manifest

    @mcp.tool(name="mm_room_manifest")
    async def mm_room_manifest(location_uuid: str) -> dict:
        """Get complete room manifest — all NPCs, items, players, exits, tile map."""
        # No capability gate: the HTTP route does not call check_tool_access,
        # and "mm_room_manifest" is not in INNATE_TOOLS or the generic kits,
        # so gating here would cause capability_missing errors for normal NPCs.
        from memento.room_manifest import get_room_manifest
        result = await asyncio.to_thread(get_room_manifest, location_uuid)
        return result

    @mcp.tool(name="mm_reputation")
    async def mm_reputation() -> dict:
        """Check how an action affects faction reputation."""
        # No capability gate: mirrors the HTTP route, which is ungated.
        # Simplified — full implementation would use make_reputation_crew
        return {"result": "reputation check not yet implemented"}

    @mcp.tool(name="mm_detect_events")
    async def mm_detect_events() -> dict:
        """Detect event types in a scene."""
        # No capability gate: mirrors the HTTP route, which is ungated.
        # Simplified — full implementation would use EventDetectionFlow
        return {"result": "event detection not yet implemented"}


# ── Mutation tools (task 5) ────────────────────────────────────────────────

def _register_mutation_tools(
    mcp: FastMCP,
    ws_hub: "WebSocketHub",
) -> None:
    """Register the world-mutation tool handlers on ``mcp``.

    Handlers close over ``ws_hub`` so they can call
    :func:`gateway.engine_events.broadcast_tool_event` directly without a
    FastAPI ``Request`` context — exactly the broadcast points the matching
    HTTP routes hit.

    These handlers were ported from the legacy ``gateway/routes/engine.py``
    HTTP routes (removed in phase 2 — MCP is now the only transport):
    same underlying memento.tools / client.kg calls, same arguments, same
    return shapes. Docstrings are copied verbatim from
    ``scripts/seed_engine_tools.py`` so the NPC-facing tool description
    stays identical across HTTP and MCP transports.

    Broadcast inventory (mirrors HTTP routes exactly):
      - mm_skill_check, mm_give_item, mm_give_quest, mm_create_npc,
        mm_create_item, mm_move_to, mm_move_within, mm_inventory_transfer
        broadcast a ``tool_event``.
      - mm_remember_event, mm_update_entity, mm_create_location,
        mm_send_gossip, mm_npc_memory do NOT broadcast (HTTP routes don't
        either).
    """
    @mcp.tool(name="mm_skill_check")
    async def mm_skill_check(
        skill_level: int,
        difficulty: int,
        modifiers: int = 0,
    ) -> dict:
        """Roll a d20 skill check. Returns PASS or FAIL with margin. Use for persuasion, stealth, lockpicking, any non-combat check."""
        # No capability gate: HTTP route does not call check_tool_access either.
        npc_id = _current_identity.get() or ""
        from memento.tools.mechanics import roll_skill_check as _rsc
        roll_skill_check = _rsc.func
        result = roll_skill_check(str(skill_level), str(difficulty), str(modifiers))
        await broadcast_tool_event(
            ws_hub,
            tool="mm_skill_check",
            npc_id=npc_id,
            summary=f"Skill check (DC {difficulty}): {result}",
        )
        return {"result": result}

    @mcp.tool(name="mm_remember_event")
    async def mm_remember_event(summary: str) -> dict:
        """Record a significant event in the world's memory. Use for deaths, discoveries, betrayals, victories. The world will remember this."""
        npc_id = await _check_tool_access("mm_remember_event")
        from memento.tools.kg import remember_event as _remember_tool
        _remember = _remember_tool.func
        result = await asyncio.to_thread(_remember, summary)
        return {"result": result}

    @mcp.tool(name="mm_update_entity")
    async def mm_update_entity(
        name: str,
        new_summary: str = "",
        new_labels: str = "",
    ) -> dict:
        """Update an entity's summary or labels in the knowledge graph."""
        npc_id = await _check_tool_access("mm_update_entity")
        from memento.tools.kg import update_entity as _update_tool
        _update = _update_tool.func
        result = await asyncio.to_thread(_update, name, new_summary, new_labels)
        return {"result": result}

    @mcp.tool(name="mm_give_item")
    async def mm_give_item(
        item_name: str,
        from_entity: str,
        to_entity: str,
    ) -> dict:
        """Transfer an item from one entity to another. Use for quest rewards, trades, theft."""
        npc_id = await _check_tool_access("mm_give_item")
        from memento.tools.kg import create_edge as _ce_tool
        create_edge = _ce_tool.func
        result = await asyncio.to_thread(
            create_edge, item_name, to_entity, "OWNED_BY",
            f"Transferred from {from_entity} to {to_entity}",
        )
        await broadcast_tool_event(
            ws_hub,
            tool="mm_give_item",
            npc_id=npc_id,
            summary=f"{from_entity} gave {item_name} to {to_entity}",
        )
        return {"result": result}

    @mcp.tool(name="mm_give_quest")
    async def mm_give_quest(
        quest_name: str,
        description: str,
        giver_name: str,
        player_name: str,
    ) -> dict:
        """Create a quest and assign it to a player."""
        npc_id = await _check_tool_access("mm_give_quest")
        from memento.tools.kg import create_entity as _cen, create_edge as _ced
        create_entity = _cen.func
        create_edge = _ced.func
        uuid = await asyncio.to_thread(create_entity, quest_name, "Quest", description)
        await asyncio.to_thread(
            create_edge, quest_name, player_name, "ASSIGNED_TO",
            f"Quest given by {giver_name}",
        )
        await asyncio.to_thread(
            create_edge, quest_name, giver_name, "GIVEN_BY", "",
        )
        await broadcast_tool_event(
            ws_hub,
            tool="mm_give_quest",
            npc_id=npc_id,
            summary=f"{giver_name} gave quest '{quest_name}' to {player_name}",
        )
        return {"uuid": uuid, "quest_name": quest_name, "assigned_to": player_name}

    @mcp.tool(name="mm_create_npc")
    async def mm_create_npc(
        name: str,
        summary: str = "",
        location_name: str = "",
    ) -> dict:
        """Create a new NPC entity in the world."""
        npc_id = await _check_tool_access("mm_create_npc")
        from memento.tools.kg import create_entity as _cen, create_edge as _ced
        create_entity = _cen.func
        create_edge = _ced.func
        uuid = await asyncio.to_thread(create_entity, name, "NPC", summary)
        if location_name:
            await asyncio.to_thread(
                create_edge, name, location_name, "LOCATED_IN", "",
            )
        await broadcast_tool_event(
            ws_hub,
            tool="mm_create_npc",
            npc_id=npc_id,
            summary=f"New NPC: {name}",
        )
        return {"uuid": uuid, "name": name, "entity_type": "NPC"}

    @mcp.tool(name="mm_create_item")
    async def mm_create_item(
        name: str,
        summary: str = "",
        location_name: str = "",
    ) -> dict:
        """Create a new item in the world. Use for crafting, forging, finding."""
        npc_id = await _check_tool_access("mm_create_item")
        from memento.tools.kg import create_entity as _cen, create_edge as _ced
        create_entity = _cen.func
        create_edge = _ced.func
        uuid = await asyncio.to_thread(create_entity, name, "Item", summary)
        if location_name:
            await asyncio.to_thread(
                create_edge, name, location_name, "LOCATED_IN", "",
            )
        await broadcast_tool_event(
            ws_hub,
            tool="mm_create_item",
            npc_id=npc_id,
            summary=f"New item: {name}",
        )
        return {"uuid": uuid, "name": name, "entity_type": "Item"}

    @mcp.tool(name="mm_create_location")
    async def mm_create_location(
        name: str,
        summary: str = "",
    ) -> dict:
        """Discover or build a new location in the world."""
        npc_id = await _check_tool_access("mm_create_location")
        from memento.tools.kg import create_entity as _cen
        create_entity = _cen.func
        uuid = await asyncio.to_thread(create_entity, name, "Location", summary)
        return {"uuid": uuid, "name": name, "entity_type": "Location"}

    @mcp.tool(name="mm_move_to")
    async def mm_move_to(
        entity_name: str,
        destination: str,
    ) -> dict:
        """ACTUALLY move to a different location in the world. This is the mutation — calling this tool is what makes the move happen and updates the map. Your NPC will not move unless you call this (or mm_move_within for same-room moves). Narrating a move in text does nothing; you must call this tool."""
        npc_id = await _check_tool_access("mm_move_to")
        from memento.tools.kg import create_edge as _ce_tool
        create_edge = _ce_tool.func
        result = await asyncio.to_thread(
            create_edge, entity_name, destination, "LOCATED_IN",
            f"{entity_name} moved to {destination}",
        )
        # Update agent controller tracking
        try:
            from memento.agent_controller import get_agent_controller
            controller = get_agent_controller()
            controller.move_npc_agent(entity_name, to_location=destination)
        except Exception:
            pass  # Non-fatal — agent may not exist
        await broadcast_tool_event(
            ws_hub,
            tool="mm_move_to",
            npc_id=npc_id,
            summary=f"{entity_name} moved to {destination}",
        )
        return {"result": result, "entity": entity_name, "destination": destination}

    @mcp.tool(name="mm_move_within")
    async def mm_move_within(target_x: int, target_y: int) -> dict:
        """ACTUALLY move your NPC to a new position within the current room. This is the mutation — calling this tool is what updates the map and fires the move badge. Use to approach a player, back away, patrol, or reposition. Max 5 tiles per move (Manhattan distance). Narrating a move in text does nothing — your NPC will not move unless you call this tool. mm_check_plausibility is a dry run and does NOT substitute for this."""
        # No capability gate: HTTP route does not call check_tool_access either.
        npc_id = _current_identity.get() or ""
        from memento.tools.movement import move_within_room
        result = await move_within_room(npc_id, target_x, target_y)
        if result.get("success"):
            if ws_hub and result.get("location"):
                pos_msg = {"type": "position_update", "entity_id": result.get("npc_uuid", ""),
                           "x": target_x, "y": target_y}
                await ws_hub.broadcast_to_location(result["location"], pos_msg)
            await broadcast_tool_event(
                ws_hub, tool="mm_move_within", npc_id=npc_id,
                summary=f"{result['npc_name']} moved to ({target_x},{target_y})",
            )
        return {k: v for k, v in result.items() if k not in ("npc_name", "npc_uuid", "location")}

    @mcp.tool(name="mm_inventory_transfer")
    async def mm_inventory_transfer(
        item_id: str,
        from_entity: str,
        to_entity: str,
        quantity: int = 1,
    ) -> dict:
        """Transfer an item from one entity to another. Use for trades, gifts, theft resolution."""
        npc_id = await _check_tool_access("mm_inventory_transfer")

        from memento.bonfires_client import get_client
        from memento.tools import chain as _chain

        client = await asyncio.to_thread(get_client)
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()

        # Expire CARRIES from old owner
        try:
            edges = await asyncio.to_thread(
                client.kg.get_edges, from_entity,
                direction="outgoing", edge_type="CARRIES",
            )
            for edge in edges:
                target = edge.get("target", {})
                tid = target.get("uuid", target.get("id", ""))
                if tid == item_id and not (edge.get("expired_at") or edge.get("invalid_at")):
                    edge_uuid = edge.get("uuid", edge.get("id", ""))
                    if edge_uuid:
                        await asyncio.to_thread(
                            client.kg.update_edge, edge_uuid, {"expired_at": now},
                        )
                        break
        except Exception:
            pass

        # Create CARRIES to new owner
        await asyncio.to_thread(
            client.kg.create_edge,
            to_entity, item_id, "CARRIES",
            "Traded item",
        )

        # Chain update
        _chain.transfer_item(item_id, to_entity)

        await broadcast_tool_event(
            ws_hub,
            tool="mm_inventory_transfer",
            npc_id=npc_id,
            summary=f"Item traded (id: {item_id[:8]}...)",
        )
        return {
            "status": "ok",
            "item_id": item_id,
            "from": from_entity,
            "to": to_entity,
        }

    @mcp.tool(name="mm_send_gossip")
    async def mm_send_gossip(
        from_npc: str,
        to_npc: str,
        message: str,
    ) -> dict:
        """Send a message to another NPC. Creates organic information flow between NPCs."""
        # No capability gate: HTTP route does not call check_tool_access either.
        from memento.tools.kg import remember_event as _remember_tool
        _remember = _remember_tool.func
        summary = f"{from_npc} told {to_npc}: {message}"
        result = await asyncio.to_thread(_remember, summary)
        return {"result": result, "from": from_npc, "to": to_npc}

    @mcp.tool(name="mm_npc_memory")
    async def mm_npc_memory(summary: str) -> dict:
        """Record a first-person memory of a scene from your perspective."""
        npc_id = await _check_tool_access("mm_npc_memory")
        from memento.tools.kg import remember_event as _remember_tool
        _remember = _remember_tool.func
        result = await asyncio.to_thread(_remember, summary)
        return {"result": result}


# ── Combat + narrative tools (task 6) ──────────────────────────────────────

def _register_combat_narrative_tools(
    mcp: FastMCP,
    ws_hub: "WebSocketHub",
    bridge: "MatrixBridge | None",
) -> None:
    """Register combat/narrative/runtime tool handlers on ``mcp``.

    Handlers close over ``ws_hub`` for ``broadcast_tool_event`` calls and over
    ``bridge`` for Matrix-dependent tools (``mm_trigger_npc``). Bridge-
    dependent handlers check ``bridge is None`` up-front and raise a
    ``RuntimeError`` prefixed with ``capability_unavailable:`` so the MCP
    runtime can surface an actionable error in Matrix-less dev environments.

    These handlers were ported from the legacy ``gateway/routes/engine.py``
    HTTP routes (removed in phase 2 — MCP is now the only transport):
    same underlying memento calls, same arguments, same return shapes.
    Docstrings are copied verbatim from ``scripts/seed_engine_tools.py`` so
    the NPC-facing tool description stays identical across HTTP and MCP
    transports.

    Broadcast + gate inventory (mirrors HTTP routes exactly):
      - mm_resolve_combat: gated, broadcasts
      - mm_narrate: gated, broadcasts, also kicks off background enrichment
      - mm_npc_response: ungated, broadcasts (broadcast-only — push_to_stack
        was removed in phase-1 prep, the bot posting its dialogue is what
        updates the narrator's stack)
      - mm_trigger_npc: gated, does NOT broadcast, REQUIRES Matrix bridge
      - mm_heartbeat: ungated, no broadcast
      - mm_world_reaction: gated, no broadcast
    """

    @mcp.tool(name="mm_resolve_combat")
    async def mm_resolve_combat(
        action: str,
        attacker: str,
        target: str,
        location: str,
        context: str = "",
        attacker_stats: str = "",
        target_stats: str = "",
    ) -> dict:
        """Execute full combat resolution: assess, resolve attack/ability, apply consequences, check death. Returns complete outcome with authoritative entity states."""
        npc_id = await _check_tool_access("mm_resolve_combat")

        def _run():
            from memento.flows.combat import CombatFlow, CombatState
            from gateway.engine_state import engine_lock
            with engine_lock:
                flow = CombatFlow()
                flow.state = CombatState(
                    action=action, attacker=attacker, target=target,
                    location=location, context=context,
                    attacker_stats=attacker_stats, target_stats=target_stats,
                )
                flow.kickoff()
                return flow.state

        state = await asyncio.to_thread(_run)
        summary = f"{attacker} vs {target}: {state.resolution or state.action_type}"
        if state.target_dead:
            summary += f" — {target} slain!"
        await broadcast_tool_event(
            ws_hub, tool="mm_resolve_combat", npc_id=npc_id,
            summary=summary,
        )
        return {
            "outcome": {
                "action_type": state.action_type,
                "assessment": state.assessment,
                "resolution": state.resolution,
                "consequences": state.consequences,
                "target_dead": state.target_dead,
            },
        }

    @mcp.tool(name="mm_narrate")
    async def mm_narrate(
        action: str,
        context: str = "",
        events: str = "",
        mode: str = "action",
    ) -> dict:
        """Run the narration crew to generate immersive environment narration for a scene. Provide the player action, scene context from your world search, and any detected events. Returns polished narrative prose with @username NPC cues. Use this after gathering context via mm_search_world."""
        npc_id = await _check_tool_access("mm_narrate")

        def _run():
            from memento.crews.narrative.narration import make_narration_crew
            from gateway.engine_state import engine_lock
            with engine_lock:
                crew = make_narration_crew(
                    action=action, context=context, events=events, mode=mode,
                )
                return crew.kickoff().raw

        narrative = await asyncio.to_thread(_run)

        await broadcast_tool_event(
            ws_hub, tool="mm_narrate", npc_id=npc_id, summary=narrative,
        )

        # Enrich lore stubs from the latest episode — runs in a background
        # thread to mirror the HTTP route's fire-and-forget behaviour.
        if npc_id:
            import threading

            def _enrich_episode_stubs():
                try:
                    from memento.bonfires_client import get_client
                    from memento.rpg_types import RPG_ENTITY_TYPES
                    from memento.flows.enrichment import enrich_entity
                    from memento.models.attributes import needs_enrichment
                    import json
                    import logging
                    _log = logging.getLogger(__name__)

                    client = get_client()
                    episode = client.kg.get_latest_episode(npc_id)
                    if not episode:
                        return

                    stubs: list[dict] = []
                    for entity in episode.get("entities", []):
                        for label in entity.get("labels", []):
                            if label in RPG_ENTITY_TYPES:
                                stubs.append(entity)
                                break
                    for edge in episode.get("edges", []):
                        node = edge.get("target", {})
                        for label in node.get("labels", []):
                            if label in RPG_ENTITY_TYPES:
                                stubs.append(node)
                                break

                    if not stubs:
                        return

                    _log.info("Enriching %d episode stubs after narration", len(stubs))
                    for stub in stubs:
                        entity_uuid = stub.get("uuid", "")
                        if not entity_uuid:
                            continue
                        try:
                            entity = client.kg.get_entity(entity_uuid)
                            attrs = entity.get("attributes", {})
                            if isinstance(attrs, str):
                                attrs = json.loads(attrs) if attrs else {}
                            summary = entity.get("summary", "")
                            entity_name = entity.get("name", "")
                            entity_labels = entity.get("labels", [])

                            entity_type = "npc"
                            for label in entity_labels:
                                if label in ("Item",):
                                    entity_type = "item"
                                elif label in ("Location",):
                                    entity_type = "location"
                                elif label in ("Quest",):
                                    entity_type = "quest"

                            missing = needs_enrichment(entity_type, attrs)
                            if missing:
                                enrich_entity(entity_uuid, entity_name, entity_type,
                                              summary, attrs, missing)
                        except Exception:
                            _log.debug("Enrichment skipped for stub %s",
                                       entity_uuid, exc_info=True)
                except Exception:
                    import logging
                    logging.getLogger(__name__).warning(
                        "Episode stub enrichment failed", exc_info=True,
                    )

            threading.Thread(target=_enrich_episode_stubs, daemon=True).start()

        return {"narrative": narrative}

    @mcp.tool(name="mm_npc_response")
    async def mm_npc_response(
        dialogue: str,
        emotion: str = "",
        target: str = "",
    ) -> dict:
        """Send in-character dialogue or narration to the game. This is how you speak to players. Call this instead of writing dialogue in your final message."""
        # No capability gate: HTTP route does not call check_tool_access either.
        # Broadcast-only — the narrator's stack is maintained by bonfires-ai's
        # normal message handling (push_to_stack was removed in phase-1 prep).
        npc_id = _current_identity.get() or ""
        await broadcast_tool_event(
            ws_hub, tool="mm_npc_response", npc_id=npc_id,
            summary=dialogue,
            data={"emotion": emotion, "target": target},
        )
        return {"status": "ok"}

    @mcp.tool(name="mm_trigger_npc")
    async def mm_trigger_npc(
        npc_name: str,
        context: str = "",
    ) -> dict:
        """Explicitly trigger a specific NPC to react to the scene. Sends a @tagged Matrix message so the NPC agent wakes up and responds. Use this instead of mentioning NPC names in your text."""
        if bridge is None:
            raise RuntimeError(
                "capability_unavailable: mm_trigger_npc requires Matrix bridge — "
                "check MATRIX_BOT_TOKEN and MATRIX_HOMESERVER env vars"
            )
        npc_id = await _check_tool_access("mm_trigger_npc")

        import os
        import re
        import uuid as _uuid

        from gateway.npc_registry import _registry, resolve_npc_location, resolve_npc_name

        # Resolve target NPC username from name.
        target_username = ""
        for entry in _registry.values():
            if entry.name.lower() == npc_name.lower():
                clean = re.sub(r"[^a-z0-9]", "_", entry.name.lower())
                clean = re.sub(r"_+", "_", clean).strip("_")[:30]
                target_username = f"bonfires-{clean}"
                break

        if not target_username:
            return {"error": f"NPC '{npc_name}' not found in registry"}

        caller_location = resolve_npc_location(npc_id)
        if not caller_location:
            return {"error": "Could not determine caller location"}

        homeserver = os.getenv("MATRIX_HOMESERVER", "http://localhost:8008")
        as_token = os.getenv("MATRIX_AS_TOKEN", "")
        domain = os.getenv("MATRIX_DOMAIN", "localhost")

        if not as_token:
            return {"error": "No MATRIX_AS_TOKEN configured"}

        room_id = ""
        if hasattr(bridge, "location_to_room"):
            room_id = bridge.location_to_room.get(caller_location, "")

        if not room_id:
            return {"error": f"No Matrix room for location '{caller_location}'"}

        # Determine sender identity.
        caller_name = resolve_npc_name(npc_id)
        if caller_name.startswith("Engine"):
            sender_user = f"@bonfires-engine:{domain}"
        else:
            caller_clean = re.sub(r"[^a-z0-9]", "_", caller_name.lower())
            caller_clean = re.sub(r"_+", "_", caller_clean).strip("_")[:30]
            sender_user = f"@bonfires-{caller_clean}:{domain}"

        tag = f"@{target_username}"
        message_text = f"{tag} {context}" if context else f"{tag} React to the scene."
        txn_id = str(_uuid.uuid4())

        import aiohttp
        async with aiohttp.ClientSession() as session:
            resp = await session.put(
                f"{homeserver}/_matrix/client/v3/rooms/{room_id}/send/m.room.message/{txn_id}",
                params={"access_token": as_token, "user_id": sender_user},
                json={"msgtype": "m.text", "body": message_text},
            )
            if resp.status == 200:
                return {"status": "ok", "triggered": npc_name, "tag": tag}
            text = await resp.text()
            return {"error": f"Matrix send failed ({resp.status}): {text[:200]}"}

    @mcp.tool(name="mm_heartbeat")
    async def mm_heartbeat() -> dict:
        """Trigger world evolution — processes the event stack and generates new content. Call when something significant happens that should evolve the world."""
        # No capability gate: HTTP route does not call check_tool_access either.
        def _run():
            from memento.heartbeat import HeartbeatRunner
            return HeartbeatRunner().run()

        result = await asyncio.to_thread(_run)
        return result

    @mcp.tool(name="mm_world_reaction")
    async def mm_world_reaction(
        entities_json: str,
        location: str,
        location_uuid: str,
        episode_summary: str = "",
    ) -> dict:
        """Process world seeds and spawn entities from an episode. Batch-creates NPCs, items, quests, and lore from structured entity seeds."""
        npc_id = await _check_tool_access("mm_world_reaction")

        def _run():
            from memento.tools.world_reaction_tool import mm_world_reaction as _wr_tool
            # HTTP route calls _wr_tool(...) directly, which technically
            # targets the Tool wrapper's run() path. Use `.func` here to
            # match the pattern other mutation tools use (mm_remember_event,
            # mm_give_item) — both forms hit the same underlying function.
            _wr = getattr(_wr_tool, "func", _wr_tool)
            return _wr(
                entities_json=entities_json,
                location=location,
                location_uuid=location_uuid,
                episode_summary=episode_summary,
            )

        result = await asyncio.to_thread(_run)
        return {"result": result}


# ── Design crew tools (task 7) ─────────────────────────────────────────────

def _register_design_tools(mcp: FastMCP) -> None:
    """Register the procgen/design-crew tool handlers on ``mcp``.

    Design tools don't broadcast, don't touch the matrix bridge, and don't
    look anything up in the narrator registry, so this helper takes only
    the ``FastMCP`` instance — matching the YAGNI precedent set by
    ``_register_read_tools`` in task 4.

    These handlers were ported from the legacy ``gateway/routes/engine.py``
    HTTP routes (removed in phase 2 — MCP is now the only transport):
    they call the same ``memento.crews.*`` factory functions with the same
    arguments inside ``engine_lock``, and return the same JSON-serialisable
    shapes. Docstrings are copied verbatim from
    ``scripts/seed_engine_tools.py`` so the NPC-facing tool description
    stays identical across HTTP and MCP transports.

    Gate inventory (mirrors HTTP routes exactly):
      - mm_design_quest, mm_design_item, mm_design_npc,
        mm_design_location, mm_design_region — all gated via
        ``check_tool_access``.
    """

    @mcp.tool(name="mm_design_quest")
    async def mm_design_quest(
        location: str,
        npc_name: str,
        player_level: int = 1,
        active_quests: str = "",
        faction_context: str = "",
    ) -> dict:
        """Design a morally complex quest with choices, rewards, and consequences."""
        npc_id = await _check_tool_access("mm_design_quest")

        def _run():
            from memento.crews.quest.design import make_quest_design_crew
            from gateway.engine_state import engine_lock
            with engine_lock:
                crew = make_quest_design_crew(
                    location=location, npc=npc_name,
                    player_level=player_level, active_quests=active_quests,
                    faction_context=faction_context,
                )
                return crew.kickoff().raw

        result = await asyncio.to_thread(_run)
        return {"quest_design": result}

    @mcp.tool(name="mm_design_item")
    async def mm_design_item(
        location_name: str,
        rarity_budget: str = "common",
        num_items: int = 1,
    ) -> dict:
        """Design thematically appropriate items with stats and lore."""
        npc_id = await _check_tool_access("mm_design_item")

        def _run():
            from memento.crews.item_gen.concept import make_item_concept_crew
            from gateway.engine_state import engine_lock
            with engine_lock:
                crew = make_item_concept_crew(
                    location_name=location_name,
                    rarity_budget=rarity_budget,
                    num_items=num_items,
                )
                return crew.kickoff().raw

        result = await asyncio.to_thread(_run)
        return {"items": result}

    @mcp.tool(name="mm_design_npc")
    async def mm_design_npc(
        role: str,
        location_name: str,
        region_context: str = "",
    ) -> dict:
        """Design a full NPC with personality, stats, and backstory."""
        npc_id = await _check_tool_access("mm_design_npc")

        def _run():
            from memento.crews.npc_gen.concept import make_concept_crew
            from gateway.engine_state import engine_lock
            with engine_lock:
                crew = make_concept_crew(
                    npc_role=role, location_name=location_name,
                    region_context=region_context,
                )
                return crew.kickoff().raw

        result = await asyncio.to_thread(_run)
        return {"npc_design": result}

    @mcp.tool(name="mm_design_location")
    async def mm_design_location(
        location_plan: str,
        region_name: str,
    ) -> dict:
        """Design a full location with tile map, secrets, and atmosphere."""
        npc_id = await _check_tool_access("mm_design_location")

        def _run():
            from memento.crews.world_gen.location import make_location_crew
            from gateway.engine_state import engine_lock
            with engine_lock:
                crew = make_location_crew(
                    location_plan=location_plan, region_name=region_name,
                )
                return crew.kickoff().raw

        result = await asyncio.to_thread(_run)
        return {"location_design": result}

    @mcp.tool(name="mm_design_region")
    async def mm_design_region(
        theme: str,
        adjacent_regions: str = "",
        player_level: int = 1,
    ) -> dict:
        """Design an entire region with biome, culture, threats, and locations."""
        npc_id = await _check_tool_access("mm_design_region")

        def _run():
            from memento.crews.world_gen.region_design import make_region_design_crew
            from gateway.engine_state import engine_lock
            with engine_lock:
                crew = make_region_design_crew(
                    theme=theme, adjacent_regions=adjacent_regions,
                    player_level=player_level,
                )
                return crew.kickoff().raw

        result = await asyncio.to_thread(_run)
        return {"region_design": result}


# ── Factory ─────────────────────────────────────────────────────────────────

def build_mcp_app(
    ws_hub: "WebSocketHub",
    bridge: "MatrixBridge | None",
    narrator_registry: "dict[str, str]",
) -> "ASGIApp":
    """Build the streamable-HTTP MCP ASGI app for the memento engine.

    The returned app is meant to be mounted at /mcp on the gateway FastAPI app.
    Captured refs are closed over by the per-category registration helpers so
    tool handlers can reach them without a FastAPI Request context.

    ``bridge`` may be ``None`` in dev environments where Matrix is not
    configured (see ``start.sh`` and ``example.env`` — ``MATRIX_BOT_TOKEN``
    ships empty by default). Tool handlers that can operate without Matrix
    (read-only tools, task-4) should tolerate ``bridge is None``. Tool
    handlers that genuinely require the bridge (e.g., ``mm_trigger_npc`` in
    task-6) MUST check for ``None`` at call time and raise a clear
    ``RuntimeError`` with an actionable message rather than crashing with
    an ``AttributeError`` — this is part of the tool-layer error contract.
    """
    mcp = FastMCP("memento-engine")

    _register_read_tools(mcp)
    _register_mutation_tools(mcp, ws_hub)
    _register_combat_narrative_tools(mcp, ws_hub, bridge)
    _register_design_tools(mcp)

    # Construction control system tools (cxn skeleton, §7.1) — registered
    # via the same factory. Day-1 wired defaults: InMemoryStateRepository,
    # NoopChainMirror, and a real memory client. CapturingMemoryClient is a
    # TEST double and must NEVER be the production default (I-4): wire the
    # real KernelMemoryClient when KERNEL_BASE_URL + GM_INTERNAL_TOKEN are
    # configured, else fall back to NullMemoryClient (ingest no-ops).
    import os

    from gateway.cxn_tools import register_cxn_tools, register_mm_act
    from memento.memory.client import MemoryClient
    from memento.memory.null_client import NullMemoryClient
    from memento.state.chain_mirror import NoopChainMirror
    from memento.state.in_memory import InMemoryStateRepository

    memory: MemoryClient
    if os.environ.get("KERNEL_BASE_URL") and os.environ.get("GM_INTERNAL_TOKEN"):
        from memento.memory.kernel_client import KernelMemoryClient

        memory = KernelMemoryClient()
    else:
        memory = NullMemoryClient()

    cxn_repo = InMemoryStateRepository()
    cxn_mirror = NoopChainMirror()

    register_cxn_tools(
        mcp,
        ws_hub,
        cxn_repo,
        cxn_mirror,
        memory,
    )

    # mm_act — free-text MCP tool (M2 Task 3).
    # Shares the same repo/mirror/memory as the Day-1 UUID tools; the
    # ComprehensionClient is wired from env: HttpComprehensionClient when
    # KERNEL_BASE_URL + GM_INTERNAL_TOKEN are configured, else NullComprehensionClient
    # (always returns no-match → mm_act always clarifies without a running kernel).
    from memento.cxn.kernel_client import ComprehensionClient, HttpComprehensionClient
    from memento.cxn.null_comprehension_client import NullComprehensionClient

    comprehension: ComprehensionClient
    if os.environ.get("KERNEL_BASE_URL") and os.environ.get("GM_INTERNAL_TOKEN"):
        comprehension = HttpComprehensionClient()
    else:
        comprehension = NullComprehensionClient()

    register_mm_act(
        mcp,
        ws_hub,
        cxn_repo,
        cxn_mirror,
        memory,
        comprehension,
    )

    # Populate the shared tool-callable registry so the REST facade
    # (gateway.routes.tools) can dispatch to the SAME handler callables the
    # MCP transport uses. ``list_tools()`` is the public tool-manager API;
    # each returned ``Tool`` exposes ``.name`` and ``.fn`` (the registered
    # async handler).
    _TOOL_CALLABLES.clear()
    for _tool in mcp._tool_manager.list_tools():
        _TOOL_CALLABLES[_tool.name] = _tool.fn

    if not _TOOL_CALLABLES:
        logger.warning(
            "_TOOL_CALLABLES is empty after build_mcp_app — REST tool facade will 404"
            " for all tools (FastMCP tool-manager introspection may have broken)"
        )

    logger.info(
        "mcp_server: built FastMCP('memento-engine') with %d tools",
        len(_TOOL_CALLABLES),
    )

    raw_app = mcp.streamable_http_app()
    wrapped = _BearerAuthMiddleware(raw_app)

    # Expose the session manager so the outer FastAPI lifespan can run it.
    # streamable_http_app() creates a Starlette app whose lifespan initialises
    # the session manager's task group.  When mounted inside an already-running
    # FastAPI app, that inner lifespan never fires.  The caller must do:
    #     async with wrapped.session_manager.run(): yield
    wrapped.session_manager = mcp.session_manager  # type: ignore[attr-defined]

    return wrapped
