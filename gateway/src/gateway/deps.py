"""FastAPI dependencies for gateway routes."""

from fastapi import Header, HTTPException
from gateway.engine_auth import identity_from_authorization


async def require_jwt(authorization: str = Header("", alias="Authorization")) -> dict:
    """Dependency that validates the Bearer JWT and returns the claims dict.

    Raises 401 if the header is missing, malformed, or the JWT is invalid.
    """
    claims = identity_from_authorization(authorization)
    if not claims:
        raise HTTPException(
            status_code=401,
            detail={"error": "unauthorized"},
            headers={"WWW-Authenticate": 'Bearer realm="memento-engine"'},
        )
    return claims
