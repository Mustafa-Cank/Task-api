from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.deps import CurrentUser, DbSession
from app.errors import (
    BAD_LOGIN,
    CONFLICT,
    EMAIL_TAKEN,
    LOGIN_FAILED,
    UNAUTHORIZED,
    invalid_input,
)
from app.models import User
from app.schemas import Token, UserCreate, UserOut, normalize_email
from app.security import create_access_token, dummy_hash, hash_password, verify_password

router = APIRouter(prefix="/auth", tags=["auth"])


def get_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email))


@router.post(
    "/register",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    responses=CONFLICT
    | invalid_input(
        password_too_short={
            "type": "string_too_short",
            "loc": ["body", "password"],
            "msg": "String should have at least 8 characters",
            "ctx": {"min_length": 8},
        }
    ),
)
def register(data: UserCreate, db: DbSession) -> User:
    if get_user_by_email(db, data.email) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=EMAIL_TAKEN)

    user = User(email=data.email, hashed_password=hash_password(data.password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        # two requests with the same email at the same time
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=EMAIL_TAKEN) from None
    db.refresh(user)
    return user


@router.post(
    "/login",
    response_model=Token,
    responses=BAD_LOGIN
    | invalid_input(
        missing_password={
            "type": "missing",
            "loc": ["body", "password"],
            "msg": "Field required",
        }
    ),
)
def login(form: Annotated[OAuth2PasswordRequestForm, Depends()], db: DbSession) -> Token:
    # the form field is called username, but we use the email there
    try:
        email = normalize_email(form.username)
    except ValueError:
        # not an email, so it can't match anyone, same 401 as below
        user = None
    else:
        user = get_user_by_email(db, email)

    if user is None:
        # still check a hash so unknown emails are not faster
        verify_password(form.password, dummy_hash())
        password_ok = False
    else:
        password_ok = verify_password(form.password, user.hashed_password)

    if not password_ok:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=LOGIN_FAILED,
            headers={"WWW-Authenticate": "Bearer"},
        )
    return Token(access_token=create_access_token(user.id))


@router.get("/me", response_model=UserOut, responses=UNAUTHORIZED)
def read_me(user: CurrentUser) -> User:
    return user
