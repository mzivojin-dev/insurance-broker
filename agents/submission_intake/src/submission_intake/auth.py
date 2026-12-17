"""Who is approving: a CSR, from a verified Cognito ID token in the csr group."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

import jwt
from fastapi import Header, HTTPException

CSR_GROUP = "csr"


@dataclass(frozen=True)
class CSR:
    email: str


def _issuer(pool_id: str) -> str:
    return f"https://cognito-idp.{pool_id.split('_', 1)[0]}.amazonaws.com/{pool_id}"


@lru_cache
def _jwks(pool_id: str) -> jwt.PyJWKClient:   # one per process; it caches Cognito's keys
    return jwt.PyJWKClient(f"{_issuer(pool_id)}/.well-known/jwks.json")


def csr_user(authorization: str = Header(default="")) -> CSR:
    """FastAPI dependency: the signed-in CSR, or 401/403/503."""
    pool_id = os.environ.get("COGNITO_USER_POOL_ID")
    app_client_id = os.environ.get("COGNITO_CLIENT_ID")
    if not (pool_id and app_client_id):
        raise HTTPException(503, "sign-in is not configured on this service")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "sign in first")
    try:
        key = _jwks(pool_id).get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=app_client_id,
                            issuer=_issuer(pool_id), options={"require": ["exp", "iss", "aud"]})
    except jwt.PyJWTError as exc:
        raise HTTPException(401, f"invalid token: {exc}") from exc
    if claims.get("token_use") != "id":
        raise HTTPException(401, "not an ID token")
    if CSR_GROUP not in claims.get("cognito:groups", []):
        raise HTTPException(403, "CSRs only")
    return CSR(email=claims["email"])