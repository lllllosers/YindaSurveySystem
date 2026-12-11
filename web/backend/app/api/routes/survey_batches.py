from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_permission
from app.db.session import get_db
from app.models.auth import User
from app.schemas.project import SurveyBatchRead, SurveyBatchUpdate
from app.models.project import Project
from app.services import business, project_service


router = APIRouter(prefix="/survey-batches", tags=["Survey Batches"])
DbSession = Annotated[Session, Depends(get_db)]
BatchWriter = Annotated[User, Depends(require_permission("batches.write"))]


def require_batch(db: Session, survey_batch_uid: str):
    batch = project_service.get_batch(db, survey_batch_uid)
    if batch is None:
        raise HTTPException(status_code=404, detail="Survey batch not found.")
    return batch


@router.patch("/{survey_batch_uid}", response_model=SurveyBatchRead)
def patch_batch(
    survey_batch_uid: str,
    payload: SurveyBatchUpdate,
    user: BatchWriter,
    db: DbSession,
):
    batch = require_batch(db, survey_batch_uid)
    business.require_project_write(user, db.get(Project, batch.project_id))
    try:
        return project_service.update_batch(db, batch, payload)
    except (project_service.DuplicateBatchCodeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/{survey_batch_uid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_batch(
    survey_batch_uid: str,
    user: BatchWriter,
    db: DbSession,
):
    batch = require_batch(db, survey_batch_uid)
    business.require_project_write(user, db.get(Project, batch.project_id))
    try:
        project_service.delete_batch(db, batch)
    except project_service.BatchInUseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
