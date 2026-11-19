from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from sqlalchemy import Select, case, func, select
from sqlalchemy.orm import Session

from app.deps import CurrentUser, DbSession
from app.errors import NOT_FOUND, TASK_NOT_FOUND, UNAUTHORIZED, invalid_input
from app.models import MAX_ID, Task, TaskPriority, TaskStatus, User
from app.schemas import TaskCreate, TaskList, TaskOut, TaskSort, TaskUpdate

router = APIRouter(prefix="/tasks", tags=["tasks"])

MAX_LIMIT = 100
# sqlite and postgres both fail above 64 bits. 32 bits is far more than
# anyone can page through and keeps the limit the same as the ids
MAX_OFFSET = 2**31 - 1
# query parameters that only make sense once, "?status=todo&status=done" is an error
SINGLE_VALUE_PARAMS = ("status", "priority", "sort", "limit", "offset")

# sort by rank, not by the text ("high" < "low" < "medium" alphabetically)
# comparing with the column makes the values go through the column's enum type
PRIORITY_RANK = case(
    (Task.priority == TaskPriority.LOW, 1),
    (Task.priority == TaskPriority.MEDIUM, 2),
    (Task.priority == TaskPriority.HIGH, 3),
)


def no_repeated_params(request: Request, _user: CurrentUser) -> None:
    # fastapi would quietly keep only the last value, so refuse it instead.
    # _user makes the login check run first, so a bad token still gives 401.
    # fastapi caches dependencies per request, so the user is only loaded once
    errors = [
        {
            "type": "repeated_value",
            "loc": ("query", name),
            "msg": f"{name} can only be given once",
        }
        for name in SINGLE_VALUE_PARAMS
        if len(request.query_params.getlist(name)) > 1
    ]
    if errors:
        raise RequestValidationError(errors)


def get_task_or_404(db: Session, user: User, task_id: int) -> Task:
    # someone else's task gives the same 404 as a missing one,
    # so nobody can find out which ids exist
    task = None
    if 1 <= task_id <= MAX_ID:
        task = db.scalar(select(Task).where(Task.id == task_id, Task.user_id == user.id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=TASK_NOT_FOUND)
    return task


def order_by_for(sort: TaskSort) -> list:
    name = sort.value.lstrip("-")
    main_key = {
        "due_date": Task.due_date,
        "priority": PRIORITY_RANK,
        "created_at": Task.created_at,
    }[name]
    # id breaks ties in the same direction, so pages always come in the same order
    keys = [main_key, Task.id]
    if sort.value.startswith("-"):
        keys = [key.desc() for key in keys]
    if name == "due_date":
        # tasks without a due date go last in both directions. this key is always
        # ascending (false before true). NULLS LAST is not the same on every database
        keys.insert(0, Task.due_date.is_(None))
    return keys


def build_list_queries(
    user_id: int,
    task_status: TaskStatus | None,
    priority: TaskPriority | None,
    sort: TaskSort,
    limit: int,
    offset: int,
) -> tuple[Select, Select]:
    """Return the query for one page and the query for the total count."""
    filters = [Task.user_id == user_id]
    if task_status is not None:
        filters.append(Task.status == task_status)
    if priority is not None:
        filters.append(Task.priority == priority)

    items = select(Task).where(*filters).order_by(*order_by_for(sort)).limit(limit).offset(offset)
    total = select(func.count()).select_from(Task).where(*filters)
    return items, total


# 422 examples for the docs, copied from real responses
ID_NOT_A_NUMBER = {
    "type": "int_parsing",
    "loc": ["path", "task_id"],
    "msg": "Input should be a valid integer, unable to parse string as an integer",
}
BAD_STATUS = {
    "type": "enum",
    "loc": ["body", "status"],
    "msg": "Input should be 'todo', 'doing' or 'done'",
    "ctx": {"expected": "'todo', 'doing' or 'done'"},
}
BAD_TASK_ID = invalid_input(id_not_a_number=ID_NOT_A_NUMBER)


@router.post(
    "",
    response_model=TaskOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        201: {
            "description": "Task created",
            "headers": {
                "Location": {
                    "description": "Path of the new task, e.g. /tasks/1",
                    "schema": {"type": "string"},
                }
            },
        }
    }
    | UNAUTHORIZED
    | invalid_input(
        missing_title={"type": "missing", "loc": ["body", "title"], "msg": "Field required"}
    ),
)
def create_task(
    data: TaskCreate, db: DbSession, user: CurrentUser, request: Request, response: Response
) -> Task:
    task = Task(**data.model_dump(), user_id=user.id)
    db.add(task)
    db.commit()
    db.refresh(task)
    # a relative path, not built from the Host header the client sent
    response.headers["Location"] = request.app.url_path_for("get_task", task_id=task.id)
    return task


@router.get(
    "",
    response_model=TaskList,
    dependencies=[Depends(no_repeated_params)],
    responses=UNAUTHORIZED
    | invalid_input(
        limit_too_big={
            "type": "less_than_equal",
            "loc": ["query", "limit"],
            "msg": "Input should be less than or equal to 100",
            "ctx": {"le": 100},
        },
        repeated_parameter={
            "type": "repeated_value",
            "loc": ["query", "status"],
            "msg": "status can only be given once",
        },
    ),
)
def list_tasks(
    db: DbSession,
    user: CurrentUser,
    # named task_status here so it does not hide fastapi's status module
    task_status: Annotated[TaskStatus | None, Query(alias="status")] = None,
    priority: TaskPriority | None = None,
    sort: TaskSort = TaskSort.CREATED_AT_DESC,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 20,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
) -> dict:
    items_query, total_query = build_list_queries(
        user.id, task_status, priority, sort, limit, offset
    )
    return {
        "items": db.scalars(items_query).all(),
        "total": db.scalar(total_query),
        "limit": limit,
        "offset": offset,
    }


@router.get("/{task_id}", response_model=TaskOut, responses=UNAUTHORIZED | NOT_FOUND | BAD_TASK_ID)
def get_task(task_id: int, db: DbSession, user: CurrentUser) -> Task:
    return get_task_or_404(db, user, task_id)


@router.patch(
    "/{task_id}",
    response_model=TaskOut,
    responses=UNAUTHORIZED
    | NOT_FOUND
    | invalid_input(id_not_a_number=ID_NOT_A_NUMBER, bad_status=BAD_STATUS),
)
def update_task(task_id: int, data: TaskUpdate, db: DbSession, user: CurrentUser) -> Task:
    task = get_task_or_404(db, user, task_id)
    # only the fields that were in the request body
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(task, field, value)
    db.commit()
    db.refresh(task)
    return task


@router.delete(
    "/{task_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={204: {"description": "Task deleted"}} | UNAUTHORIZED | NOT_FOUND | BAD_TASK_ID,
)
def delete_task(task_id: int, db: DbSession, user: CurrentUser) -> None:
    task = get_task_or_404(db, user, task_id)
    db.delete(task)
    db.commit()
