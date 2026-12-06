"""Reply feedback: the customer rates an assistant reply thumbs up or down.

Customer role only, and only replies in the customer's own conversations. No rate limit: a rating
is one upserted row per message and calls no model.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_customer_id, get_now
from app.core.i18n import L
from app.db.models import Conversation, Message
from app.db.session import get_session
from app.events.service import FeedbackRating, FeedbackReason, set_feedback

router = APIRouter(prefix="/api/v1", tags=["feedback"])


class FeedbackRequest(BaseModel):
    rating: FeedbackRating
    reason: FeedbackReason | None = None


class FeedbackOut(BaseModel):
    message_id: str
    rating: FeedbackRating
    reason: FeedbackReason | None


@router.post("/messages/{message_id}/feedback", response_model=FeedbackOut)
def give_feedback(
    message_id: str,
    req: FeedbackRequest,
    db: Session = Depends(get_session),
    customer_id: str = Depends(get_customer_id),
    now: datetime = Depends(get_now),
):
    message = db.get(Message, message_id)
    conversation = db.get(Conversation, message.conversation_id) if message else None
    # Someone else's message and a missing one look the same: don't reveal which IDs exist
    if (
        message is None
        or message.role != "assistant"
        or conversation is None
        or conversation.customer_id != customer_id
    ):
        raise HTTPException(status_code=404, detail=L("回答不存在", "Reply not found"))
    row = set_feedback(db, message_id, customer_id, req.rating, req.reason, now)
    db.commit()
    return FeedbackOut(message_id=message_id, rating=row.rating, reason=row.reason)
