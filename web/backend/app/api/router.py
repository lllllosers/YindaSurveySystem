from fastapi import APIRouter

from app.api.routes.audit import router as audit_router
from app.api.routes.business import router as business_router
from app.api.routes.collaboration import router as collaboration_router
from app.api.routes.handover import router as handover_router
from app.api.routes.delivery import router as delivery_router
from app.api.routes.delivery_exports import router as delivery_exports_router
from app.api.routes.central_records import router as central_records_router
from app.api.routes.auth import router as auth_router
from app.api.routes.master_data import router as master_data_router
from app.api.routes.online_entries import router as online_entries_router
from app.api.routes.projects import router as projects_router
from app.api.routes.result_submissions import (
    router as result_submissions_router,
)
from app.api.routes.survey_batches import (
    router as survey_batches_router,
)
from app.api.routes.system import router as system_router
from app.api.routes.survey_tasks import router as survey_tasks_router
from app.api.routes.users import router as users_router


api_router = APIRouter()

api_router.include_router(system_router)
api_router.include_router(auth_router)
api_router.include_router(users_router)
api_router.include_router(business_router)
api_router.include_router(collaboration_router)
api_router.include_router(handover_router)
api_router.include_router(delivery_router)
api_router.include_router(delivery_exports_router)
api_router.include_router(projects_router)
api_router.include_router(survey_batches_router)
api_router.include_router(master_data_router)
api_router.include_router(survey_tasks_router)
api_router.include_router(online_entries_router)
api_router.include_router(result_submissions_router)
api_router.include_router(central_records_router)
api_router.include_router(audit_router)
