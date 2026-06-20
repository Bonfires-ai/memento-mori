"""POST /v1/agents/{agent_id}/activation — per-turn construction push endpoint."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from gateway.deps import require_jwt
from gateway import activation_store
from gateway.mcp_server import _UNLOCK_INDEX

router = APIRouter()


class ActivationBody(BaseModel):
    cxn_ids: list[str]
    ttl_seconds: int | None = None


@router.post("/v1/agents/{agent_id}/activation")
async def activate(agent_id: str, body: ActivationBody, claims: dict = Depends(require_jwt)):
    """Record activated construction card IDs for an agent and return unlocked tools."""
    if claims["sub"] != agent_id:
        raise HTTPException(status_code=403, detail={"error": "identity_mismatch"})
    activation_store.record(agent_id, body.cxn_ids, body.ttl_seconds or 120)
    unlocked = sorted({t for cid in body.cxn_ids for t in _UNLOCK_INDEX.get(cid, set())})
    return {"unlocked": unlocked}
