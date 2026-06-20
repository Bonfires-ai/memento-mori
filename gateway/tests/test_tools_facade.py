"""Tests for the REST facade over the shared MCP tool handler cores.

The facade exposes ``POST /v1/tools/{tool_name}`` so HTTP-only callers
(bonfires-ai agent runtime) can invoke the same ``mm_*`` handlers that the
``/mcp`` transport uses — gated identically via ``_check_tool_access`` (the
gate lives inside each handler body and runs regardless of transport once
``_current_identity`` is set from the JWT ``sub``).

Covers:
  - REST↔MCP parity: the route reaches the shared dispatch with a valid JWT
    and returns the tool's dict (read tool, no activation needed).
  - Unknown tool name → 404.
"""

from __future__ import annotations

import httpx
import pytest
from unittest.mock import AsyncMock, patch

from gateway.engine_auth import sign_jwt


@pytest.fixture(autouse=True)
def _jwt_env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "unit-test-secret")


@pytest.mark.asyncio
async def test_rest_facade_calls_gated_handler():
    from gateway.app import app

    tok = sign_jwt("agent-7", type="npc", ttl_seconds=3600)
    with patch("gateway.mcp_server.check_tool_access", new_callable=AsyncMock), \
         patch("gateway.routes.tools._dispatch_tool", new_callable=AsyncMock,
               return_value={"ok": True}) as disp:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as c:
            r = await c.post(
                "/v1/tools/mm_get_state",
                json={"entity_name": "x"},
                headers={"Authorization": f"Bearer {tok}"},
            )
    assert r.status_code == 200 and r.json() == {"ok": True}
    disp.assert_awaited_once()


@pytest.mark.asyncio
async def test_rest_facade_unknown_tool_404():
    from gateway.app import app

    tok = sign_jwt("agent-7", type="npc", ttl_seconds=3600)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as c:
        r = await c.post(
            "/v1/tools/not_a_tool",
            json={},
            headers={"Authorization": f"Bearer {tok}"},
        )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_rest_facade_real_dispatch():
    """Exercises the registry → callable → REST route path end-to-end (no lifespan)."""
    from gateway.app import app
    from gateway.mcp_server import _TOOL_CALLABLES

    async def _fake_read_tool() -> dict:
        return {"state": "ok"}

    _TOOL_CALLABLES["_test_fake"] = _fake_read_tool
    try:
        tok = sign_jwt("agent-7", type="npc", ttl_seconds=3600)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as c:
            r = await c.post(
                "/v1/tools/_test_fake",
                json={},
                headers={"Authorization": f"Bearer {tok}"},
            )
        assert r.status_code == 200
        assert r.json() == {"state": "ok"}
    finally:
        _TOOL_CALLABLES.pop("_test_fake", None)
