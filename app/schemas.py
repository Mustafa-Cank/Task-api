import enum
import unicodedata
from datetime import date, datetime
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    field_validator,
)
from pydantic.networks import validate_email

from app.models import TaskPriority, TaskStatus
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


# tasks


def is_control(char: str) -> bool:
    # NUL, escape and other non printing characters (postgres refuses NUL)
    return unicodedata.category(char) == "Cc"


def is_line_break(char: str) -> bool:
    # unicode line and paragraph separators, shown as a new line by many clients
    return unicodedata.category(char) in ("Zl", "Zp")


def check_title(value: str) -> str:
    if any(is_control(char) or is_line_break(char) for char in value):
        raise ValueError("title can not contain control characters or line breaks")
    # zero width characters alone would look like an empty title
    if all(char.isspace() or unicodedata.category(char) == "Cf" for char in value):
        raise ValueError("title can not be empty")
    return value


def check_description(value: str) -> str:
    # line breaks and tabs are fine in a longer text
    if any(is_control(char) and char not in "\n\r\t" for char in value):
        raise ValueError("description can not contain control characters")
    return value


# spaces are stripped first, then the length is checked
Title = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
    AfterValidator(check_title),
]
Description = Annotated[str, Field(max_length=5000), AfterValidator(check_description)]


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    description: Description | None = None
    status: TaskStatus = TaskStatus.TODO
    priority: TaskPriority = TaskPriority.MEDIUM
    due_date: date | None = None


class TaskUpdate(BaseModel):
    """Body for PATCH, only the fields that are sent get changed."""

    model_config = ConfigDict(extra="forbid")

    # these can be left out, but not set to null. pydantic does not check
    # defaults, so None here only means "not sent"
    title: Title = None  # type: ignore[assignment]
    status: TaskStatus = None  # type: ignore[assignment]
    priority: TaskPriority = None  # type: ignore[assignment]
    # null is allowed here, it clears the value
    description: Description | None = None
    due_date: date | None = None


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    description: str | None
    status: TaskStatus
    priority: TaskPriority
    due_date: date | None
    created_at: datetime
    updated_at: datetime


class TaskSort(enum.StrEnum):
    # a minus in front means newest / latest / highest first
    DUE_DATE = "due_date"
    DUE_DATE_DESC = "-due_date"
    PRIORITY = "priority"
    PRIORITY_DESC = "-priority"
    CREATED_AT = "created_at"
    CREATED_AT_DESC = "-created_at"


class TaskList(BaseModel):
    items: list[TaskOut]
    # number of tasks matching the filters, not just this page
    total: int
    limit: int
    offset: int
