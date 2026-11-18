from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from pydantic.networks import validate_email

from app.security import MAX_PASSWORD_BYTES

MAX_EMAIL_LENGTH = 255


def normalize_email(value: str) -> str:
    """Check an email and return it in the form we save it in.

    Used by register and login, so both always agree.
    Raises ValueError if the email is not valid.
    """
    value = value.strip()
    # only a bare address, not "Name <addr>"
    if "<" in value or ">" in value:
        raise ValueError("value is not a valid email address: use only the address")
    if len(value) > MAX_EMAIL_LENGTH:
        raise ValueError(f"email must be at most {MAX_EMAIL_LENGTH} characters")
    # this also turns unicode into its NFC form
    _, email = validate_email(value)
    return email.lower()


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)

    @field_validator("email", mode="before")
    @classmethod
    def normalise_email(cls, value):
        # emails are saved lowercased so the unique check ignores case
        if isinstance(value, str):
            return normalize_email(value)
        return value

    @field_validator("password")
    @classmethod
    def check_password_bytes(cls, value: str) -> str:
        # the limit is in bytes, so letters like "ğ" count twice
        if len(value.encode("utf-8")) > MAX_PASSWORD_BYTES:
            raise ValueError(f"password must be at most {MAX_PASSWORD_BYTES} bytes")
        return value


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    created_at: datetime


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
