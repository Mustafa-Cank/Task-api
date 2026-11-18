from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.deps import CurrentUser, DbSession
from app.models import Task, User
from app.schemas import TaskCreate, TaskList, TaskOut, TaskUpdate

router = APIRouter(prefix="/tasks", tags=["tasks"])

# biggest id that fits in an INTEGER column on postgres
MAX_ID = 2**31 - 1


def get_task_or_404(db: Session, user: User, task_id: int) -> Task:
    # someone else's task gives the same 404 as a missing one,
    # so nobody can find out which ids exist
    task = None
    if 1 <= task_id <= MAX_ID:
        task = db.scalar(select(Task).where(Task.id == task_id, Task.user_id == user.id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return task


@router.post("", response_model=TaskOut, status_code=status.HTTP_201_CREATED)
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


@router.get("", response_model=TaskList)
def list_tasks(db: DbSession, user: CurrentUser) -> dict:
    query = select(Task).where(Task.user_id == user.id)
    items = db.scalars(query.order_by(Task.id)).all()
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    return {"items": items, "total": total}


@router.get("/{task_id}", response_model=TaskOut)
def get_task(task_id: int, db: DbSession, user: CurrentUser) -> Task:
    return get_task_or_404(db, user, task_id)


@router.patch("/{task_id}", response_model=TaskOut)
def update_task(task_id: int, data: TaskUpdate, db: DbSession, user: CurrentUser) -> Task:
    task = get_task_or_404(db, user, task_id)
    # only the fields that were in the request body
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(task, field, value)
    db.commit()
    db.refresh(task)
    return task


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(task_id: int, db: DbSession, user: CurrentUser) -> None:
    task = get_task_or_404(db, user, task_id)
    db.delete(task)
    db.commit()
