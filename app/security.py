from datetime import UTC, datetime, timedelta
from functools import lru_cache

import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.bcrypt import BcryptHasher

from app.config import get_settings

# bcrypt only looks at the first 72 bytes, bcrypt 5 raises an error above that
MAX_PASSWORD_BYTES = 72

password_hash = PasswordHash((BcryptHasher(),))


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    # too long can never match, and bcrypt would raise instead of returning False
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return False
    return password_hash.verify(password, hashed)


@lru_cache
def dummy_hash() -> str:
    # used when the email is unknown, so login takes about the same time
    return hash_password("not-a-real-password")


def create_access_token(user_id: int) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_expire_minutes),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict:
    # raises jwt.InvalidTokenError (or a subclass) if anything is wrong
    settings = get_settings()
    return jwt.decode(
        token,
        settings.secret_key,
        algorithms=[settings.jwt_algorithm],
        options={"require": ["exp", "sub"]},
    )
