"""Password hashing (argon2 via pwdlib), JWT access tokens (PyJWT), invitation tokens."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from pwdlib import PasswordHash

from app.core.config import get_settings
from app.domain.errors import AuthenticationFailed

_hasher = PasswordHash.recommended()
_ALGO = "HS256"


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash:
        # An invited user who has not set a password yet. Still run a hash so the response
        # time doesn't distinguish "no password set" from "wrong password".
        _hasher.hash(password)
        return False
    return _hasher.verify(password, password_hash)


@dataclass(frozen=True, slots=True)
class TokenClaims:
    """What the application is allowed to trust about a request.

    ``org_id`` is in here precisely so that tenant scoping never has to read it from a
    path, query string or body: it is signed, so a user cannot move themselves between
    organisations by editing a request (D-101).
    """

    user_id: int
    org_id: int
    role: str


def create_access_token(user_id: int, org_id: int, role: str) -> str:
    s = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "org": org_id,
        "role": role,
        "iat": now,
        "exp": now + timedelta(minutes=s.jwt_ttl_minutes),
    }
    return jwt.encode(payload, s.jwt_secret, algorithm=_ALGO)


def decode_access_token(token: str) -> TokenClaims:
    try:
        payload = jwt.decode(token, get_settings().jwt_secret, algorithms=[_ALGO])
        return TokenClaims(
            user_id=int(payload["sub"]), org_id=int(payload["org"]), role=str(payload["role"])
        )
    except jwt.ExpiredSignatureError as e:
        raise AuthenticationFailed("Your session has expired. Please sign in again.") from e
    except (jwt.InvalidTokenError, KeyError, ValueError, TypeError) as e:
        raise AuthenticationFailed("Please sign in to continue.") from e


# --------------------------------------------------------------- invitation tokens
def new_invitation_token(org_id: int) -> tuple[str, str]:
    """Return ``(token, token_hash)`` for an invitation into ``org_id``.

    Two properties:

    * Only the hash is stored, so a database dump cannot be turned into working sign-up
      links.
    * The organisation id is a *plaintext prefix* on the token. That is not a secret and
      is not relied on for authorisation - it exists so the server can bind the tenant
      *before* it looks the invitation up. Without it, accepting an invitation would need
      one query that searches every tenant's invitations, which is exactly the kind of
      un-scoped read the whole design is built to avoid.
    """
    token = f"o{org_id}.{secrets.token_urlsafe(32)}"
    return token, hash_token(token)


def parse_invitation_token(token: str) -> int:
    """The organisation an invitation token points at. Raises on anything malformed."""
    prefix, _, rest = token.partition(".")
    if not prefix.startswith("o") or not rest:
        raise AuthenticationFailed("That invitation link isn't valid.")
    try:
        return int(prefix[1:])
    except ValueError as e:
        raise AuthenticationFailed("That invitation link isn't valid.") from e


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
