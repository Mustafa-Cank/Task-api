from collections.abc import Iterator
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.errors import CREDENTIALS_ERROR, TOKEN_EXPIRED
from app.models import MAX_ID, User
from app.security import decode_access_token

# relative url so it still works behind a path prefix
# auto_error is off so every failure below gets the same 401 message
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/login", auto_error=False)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def credentials_error(detail: str = CREDENTIALS_ERROR) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    token: Annotated[str | None, Depends(oauth2_scheme)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    if not token:
        raise credentials_error()
    try:
        payload = decode_access_token(token)
    except jwt.ExpiredSignatureError:
        raise credentials_error(TOKEN_EXPIRED) from None
    except jwt.InvalidTokenError:
        raise credentials_error() from None

    try:
        user_id = int(payload["sub"])
    except (TypeError, ValueError):
        raise credentials_error() from None
    # a huge id would make the database driver raise instead of finding nobody
    if not 1 <= user_id <= MAX_ID:
        raise credentials_error()

    user = db.get(User, user_id)
    if user is None:
        # the user was deleted after the token was made
        raise credentials_error()
    return user


DbSession = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
