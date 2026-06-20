"""T-route — POST /v1/agents/{id}/activation push endpoint."""

import pytest
import httpx
from gateway.engine_auth import sign_jwt


@pytest.fixture(autouse=True)
def _jwt_env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "unit-test-secret")


@pytest.mark.asyncio
async def test_activation_records_and_returns_unlocked():
    from gateway.app import app
    tok = sign_jwt("agent-7", type="npc", ttl_seconds=3600)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/v1/agents/agent-7/activation",
                         json={"cxn_ids": ["mm.attack.v1", "mm.trait.strong.v1"]},
                         headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200
    assert set(r.json()["unlocked"]) == {"mm_attack"}        # strong unlocks nothing
    from gateway import activation_store
    assert "mm.attack.v1" in activation_store.active("agent-7")


@pytest.mark.asyncio
async def test_sub_mismatch_403():
    from gateway.app import app
    tok = sign_jwt("agent-7", type="npc", ttl_seconds=3600)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/v1/agents/OTHER/activation", json={"cxn_ids": []},
                         headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403 and r.json()["detail"]["error"] == "identity_mismatch"
