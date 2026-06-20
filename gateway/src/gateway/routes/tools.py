"""REST facade over the shared MCP tool handler cores.

``POST /v1/tools/{tool_name}`` is a second transport over the exact same
``mm_*`` handler callables that the ``/mcp`` MCP surface registers. The agent
runtime (HTTP everywhere) calls tools through this facade; gating is identical
to ``/mcp`` because the ``_check_tool_access`` gate lives inside each handler
body and runs regardless of transport once ``_current_identity`` is set from
the JWT ``sub``.

No handler logic is duplicated here: dispatch resolves the registered callable
by name (``get_tool_callable``) and awaits it — the same object the MCP
transport invokes.

Error contract (stable markers from ``_check_tool_access``):
  - unknown tool                     → 404 ``{"error": "unknown_tool", ...}``
  - ``identity_missing:`` prefix     → 401
  - ``capability_missing:`` /
    ``activation_required:`` /
    ``capability_unavailable:``       → 403 ``{"error": <marker>, "message": <msg>}``
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from gateway.deps import require_jwt
from gateway.mcp_server import _current_identity

router = APIRouter()


async def _dispatch_tool(tool_name: str, args: dict) -> dict:
    """Invoke the registered MCP tool implementation by name (shared core).

    Raises ``HTTPException(404)`` if no tool is registered under that name.
    A ``KeyError`` propagating out of a real tool handler body is therefore NOT
    caught here — it surfaces as a 500, which is correct (server bug, not
    "unknown tool").
    """
    from gateway.mcp_server import get_tool_callable

    fn = get_tool_callable(tool_name)
    if fn is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "unknown_tool", "tool": tool_name},
        )
    return await fn(**args)


@router.post("/v1/tools/{tool_name}")
async def call_tool(
    tool_name: str,
    request: Request,
    claims: dict = Depends(require_jwt),
):
    """Dispatch a registered ``mm_*`` tool over HTTP, gated by JWT identity."""
    body = await request.body()
    args = await request.json() if body else {}
    token = _current_identity.set(claims["sub"])
    try:
        return await _dispatch_tool(tool_name, args)
    except RuntimeError as exc:
        msg = str(exc)
        marker = msg.split(":", 1)[0]
        code = 401 if marker == "identity_missing" else 403
        raise HTTPException(
            status_code=code,
            detail={"error": marker, "message": msg},
        )
    finally:
        _current_identity.reset(token)
