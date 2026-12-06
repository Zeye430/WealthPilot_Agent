"""Customer events and reply feedback: the conversion funnel and, later, behavior signals for the
advisor workspace (UPGRADE_BLUEPRINT §3.5).

Business module: no LLM. Events store references (product codes, message IDs, amounts the customer
entered), never chat text. Each event is written in the caller's transaction, so it exists exactly
when the action it records was committed.
"""

from collections import Counter
from datetime import datetime
from enum import StrEnum

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

from app.db.models import CustomerEvent, MessageFeedback


class EventType(StrEnum):
    PRODUCT_RECOMMENDED = "PRODUCT_RECOMMENDED"  # the assistant showed it in a product list
    PRODUCT_VIEWED = "PRODUCT_VIEWED"  # the customer opened its detail page
    PURCHASE_PREVIEWED = "PURCHASE_PREVIEWED"  # reached the confirmation page (checks passed)
    PURCHASE_CONFIRMED = "PURCHASE_CONFIRMED"  # confirmed (demo: no order placed)
    REMINDER_SET = "REMINDER_SET"
    REMINDER_CANCELLED = "REMINDER_CANCELLED"
    ASSESSMENT_COMPLETED = "ASSESSMENT_COMPLETED"
    HANDOFF_REQUESTED = "HANDOFF_REQUESTED"
    AI_UNANSWERED = "AI_UNANSWERED"  # fallback, tool limit, timeout, or no source found


# Why the assistant couldn't answer (AI_UNANSWERED payload.reason)
UNANSWERED_REASONS = ("FALLBACK", "TOOL_LIMIT", "TIMEOUT", "NO_SOURCE")

FUNNEL_STEPS = (
    EventType.PRODUCT_RECOMMENDED,
    EventType.PRODUCT_VIEWED,
    EventType.PURCHASE_PREVIEWED,
    EventType.PURCHASE_CONFIRMED,
)


class FeedbackRating(StrEnum):
    UP = "UP"
    DOWN = "DOWN"


class FeedbackReason(StrEnum):
    INACCURATE = "INACCURATE"
    NOT_HELPFUL = "NOT_HELPFUL"
    HARD_TO_UNDERSTAND = "HARD_TO_UNDERSTAND"
    OTHER = "OTHER"


def record_event(
    db: Session,
    customer_id: str,
    event_type: EventType,
    now: datetime,
    *,
    product_code: str | None = None,
    conversation_id: str | None = None,
    payload: dict | None = None,
) -> CustomerEvent:
    event = CustomerEvent(
        customer_id=customer_id,
        type=event_type.value,
        product_code=product_code,
        conversation_id=conversation_id,
        payload=payload or {},
        created_at=now,
    )
    db.add(event)
    return event


def recommended_codes(blocks: list[dict]) -> list[str]:
    """Products the assistant put in front of the customer this turn: the product lists from
    search_products (comparison tables and allocations respond to products already named)."""
    codes = [item["code"] for b in blocks if b.get("type") == "product_list" for item in b["items"]]
    return list(dict.fromkeys(codes))


def set_feedback(
    db: Session,
    message_id: str,
    customer_id: str,
    rating: FeedbackRating,
    reason: FeedbackReason | None,
    now: datetime,
) -> MessageFeedback:
    """One row per message; a later choice replaces the earlier one. A thumbs up has no reason."""
    row = db.get(MessageFeedback, message_id)
    if row is None:
        row = MessageFeedback(message_id=message_id, customer_id=customer_id, created_at=now)
        db.add(row)
    row.rating = rating.value
    row.reason = reason.value if reason and rating is FeedbackRating.DOWN else None
    row.updated_at = now
    return row


# ---------- Dashboard aggregates (counts only: no customer IDs leave this module) ----------


def funnel(db: Session, since: datetime) -> list[dict]:
    """Conversion from AI recommendations, counted in (customer, product) pairs.

    Step 1 is every pair the assistant recommended in the window; each later step counts the pairs
    that reached it after their first recommendation, so the funnel measures what the assistant
    contributed rather than all purchases.
    """
    first = (
        select(
            CustomerEvent.customer_id,
            CustomerEvent.product_code,
            func.min(CustomerEvent.created_at).label("first_at"),
        )
        .where(
            CustomerEvent.type == EventType.PRODUCT_RECOMMENDED.value,
            CustomerEvent.created_at >= since,
        )
        .group_by(CustomerEvent.customer_id, CustomerEvent.product_code)
        .subquery()
    )
    pair = func.concat(CustomerEvent.customer_id, ":", CustomerEvent.product_code)
    counts = dict(
        db.execute(
            select(CustomerEvent.type, func.count(distinct(pair)))
            .join(
                first,
                (first.c.customer_id == CustomerEvent.customer_id)
                & (first.c.product_code == CustomerEvent.product_code),
            )
            .where(
                CustomerEvent.type.in_([s.value for s in FUNNEL_STEPS]),
                CustomerEvent.created_at >= first.c.first_at,
            )
            .group_by(CustomerEvent.type)
        ).all()
    )
    return [{"step": s.value, "pairs": counts.get(s.value, 0)} for s in FUNNEL_STEPS]


def event_counts(db: Session, since: datetime) -> dict[str, int]:
    return dict(
        db.execute(
            select(CustomerEvent.type, func.count())
            .where(CustomerEvent.created_at >= since)
            .group_by(CustomerEvent.type)
        ).all()
    )


def unanswered_reasons(db: Session, since: datetime) -> dict[str, int]:
    reason = CustomerEvent.payload["reason"].astext
    return dict(
        db.execute(
            select(reason, func.count())
            .where(
                CustomerEvent.type == EventType.AI_UNANSWERED.value,
                CustomerEvent.created_at >= since,
            )
            .group_by(reason)
        ).all()
    )


def feedback_summary(db: Session, since: datetime) -> dict:
    rows = db.execute(
        select(MessageFeedback.rating, MessageFeedback.reason, func.count())
        .where(MessageFeedback.updated_at >= since)
        .group_by(MessageFeedback.rating, MessageFeedback.reason)
    ).all()
    ratings: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    for rating, reason, n in rows:
        ratings[rating] += n
        if rating == FeedbackRating.DOWN.value:
            reasons[reason or "UNSPECIFIED"] += n
    up, down = ratings[FeedbackRating.UP.value], ratings[FeedbackRating.DOWN.value]
    return {
        "up": up,
        "down": down,
        "up_rate": round(up / (up + down), 4) if up + down else None,
        "down_reasons": dict(reasons.most_common()),
    }
