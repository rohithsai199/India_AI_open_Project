from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user
from app.models import User
from app.schemas import SupportAskRequest, SupportAskResponse
from app.services.support_agent import answer_support_question
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/api/support", tags=["AI Support"])


@router.post("/ask", response_model=SupportAskResponse)
@limiter.limit("60/minute")
def ask_support(
    request: Request,
    payload: SupportAskRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = answer_support_question(
        db=db,
        current_user=current_user,
        question=payload.question,
        order_id=payload.order_id,
    )
    return SupportAskResponse(**result)
