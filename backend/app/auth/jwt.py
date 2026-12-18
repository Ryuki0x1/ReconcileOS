from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import jwt

from app.config import Settings, get_settings


def mint_token(
    *,
    sub: str,
    tenant_id: UUID | str,
    role: str,
    demo_session: bool,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> str:
    config = settings or get_settings()
    issued = now or datetime.now(UTC)
    if not sub or not isinstance(demo_session, bool):
        raise ValueError("invalid token identity")
    from app.auth.rbac import Role

    payload = {
        "iss": config.jwt_issuer,
        "aud": config.jwt_audience,
        "iat": issued,
        "exp": issued + timedelta(minutes=config.jwt_expire_minutes),
        "sub": sub,
        "tenant_id": str(UUID(str(tenant_id))),
        "role": Role(role).value,
        "demo_session": demo_session,
    }
    return str(jwt.encode(payload, config.jwt_secret_key, algorithm="HS256"))


def decode_token(token: str, *, settings: Settings | None = None) -> dict[str, Any]:
    config = settings or get_settings()
    claims: dict[str, Any] = jwt.decode(
        token,
        config.jwt_secret_key,
        algorithms=["HS256"],
        issuer=config.jwt_issuer,
        audience=config.jwt_audience,
        options={
            "require": [
                "iss",
                "aud",
                "exp",
                "iat",
                "sub",
                "tenant_id",
                "role",
                "demo_session",
            ]
        },
    )
    try:
        from app.auth.rbac import Role

        if (
            not isinstance(claims["sub"], str)
            or not claims["sub"]
            or not isinstance(claims["demo_session"], bool)
        ):
            raise ValueError("invalid identity claims")
        UUID(claims["tenant_id"])
        Role(claims["role"])
    except (ValueError, TypeError, AttributeError) as exc:
        raise jwt.InvalidTokenError("invalid identity claims") from exc
    return claims
