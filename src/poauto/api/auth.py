"""Who is calling and what they may do. Only an approver can create orders; an admin alone cannot."""
import time
from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, Request

GRANTS = {"viewer": {"view"}, "reviewer": {"view", "review"}, "approver": {"view", "review", "approve"}, "admin": {"view", "admin"}}


@dataclass
class User:
    name: str
    roles: list[str]

    @property
    def grants(self) -> set[str]:
        return set().union(*(GRANTS.get(r, set()) for r in self.roles))


class EntraAuth:
    def __init__(self, tenant: str, audience: str):
        self.issuer, self.audience = f"https://login.microsoftonline.com/{tenant}/v2.0", audience
        self.keys = jwt.PyJWKClient(f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys", cache_keys=True, lifespan=3600)

    def user(self, token: str) -> User:
        key = self.keys.get_signing_key_from_jwt(token).key
        c = jwt.decode(token, key, algorithms=["RS256"], audience=self.audience, issuer=self.issuer,
                       options={"require": ["exp", "iat", "aud", "iss"]})
        return User(c.get("preferred_username") or c["oid"], [r for r in c.get("roles", []) if r in GRANTS])


class DevAuth:
    """Local only: the settings refuse it in staging and production."""

    def __init__(self, secret: str):
        self.secret = secret

    def issue(self, name: str, roles: list[str]) -> str:
        t = int(time.time())
        return jwt.encode({"sub": name, "roles": roles, "iat": t, "exp": t + 8 * 3600, "aud": "poauto-dev"}, self.secret, "HS256")

    def user(self, token: str) -> User:
        c = jwt.decode(token, self.secret, algorithms=["HS256"], audience="poauto-dev", options={"require": ["exp", "aud"]})
        return User(c["sub"], [r for r in c["roles"] if r in GRANTS])


def current_user(request: Request) -> User:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Sign in first")
    try:
        return request.app.state.auth.user(token)
    except jwt.PyJWKClientConnectionError as e:
        raise HTTPException(503, "Sign-in service cannot be reached") from e
    except (jwt.PyJWTError, KeyError) as e:
        raise HTTPException(401, "Sign in again") from e


def needs(grant: str):
    def check(user: User = Depends(current_user)) -> User:
        if grant not in user.grants:
            raise HTTPException(403, "Your role does not allow this")
        return user
    return check
