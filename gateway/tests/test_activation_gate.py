"""T10–T12 — Activation gate in _check_tool_access.

Tests verify that:
  T10  labeled and activated agent passes the gate
  T11  labeled but unactivated agent raises activation_required:
  T12  read tool (mm_get_state) is exempt from the gate entirely
"""

import pytest
from unittest.mock import AsyncMock, patch
from gateway import activation_store as store
from gateway.mcp_server import _check_tool_access, _current_identity

CXN_GATED = "mm_attack"; AGENT = "agent-1"

@pytest.fixture(autouse=True)
def _jwt_env(monkeypatch):
    """Every test runs with a known JWT_SECRET so sign/validate work."""
    monkeypatch.setenv("JWT_SECRET", "unit-test-secret-do-not-reuse")


@pytest.mark.asyncio
async def test_labeled_and_activated_passes():
    store.record(AGENT, ["mm.attack.v1"])
    tok = _current_identity.set(AGENT)
    try:
        with patch("gateway.mcp_server.check_tool_access", new_callable=AsyncMock):
            assert await _check_tool_access(CXN_GATED) == AGENT
    finally: _current_identity.reset(tok)

@pytest.mark.asyncio
async def test_labeled_but_unactivated_raises_activation_required():
    store.clear(AGENT)
    tok = _current_identity.set(AGENT)
    try:
        with patch("gateway.mcp_server.check_tool_access", new_callable=AsyncMock):
            with pytest.raises(RuntimeError) as ei:
                await _check_tool_access(CXN_GATED)
            assert str(ei.value).startswith("activation_required:")
    finally: _current_identity.reset(tok)

@pytest.mark.asyncio
async def test_read_tool_is_exempt():
    store.clear(AGENT)
    tok = _current_identity.set(AGENT)
    try:
        with patch("gateway.mcp_server.check_tool_access", new_callable=AsyncMock):
            assert await _check_tool_access("mm_get_state") == AGENT   # not cxn-gated
    finally: _current_identity.reset(tok)
