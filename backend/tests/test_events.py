"""Customer events, the conversion funnel and reply feedback (UPGRADE_BLUEPRINT W1).

Real database + scripted model, same setup as test_api_chat.
"""

import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from sqlalchemy import select

from app.api.chat import _no_source_found
from app.api.deps import get_current_user
from app.db.models import CustomerEvent, Message, MessageFeedback
from app.db.session import get_engine
from app.main import app
from tests.fakes import tool_call
from tests.test_api_chat import (
    ALL_DOCS,
    CUSTOMER,
    HEADERS,
    _db_available,
    complete_assessment,
    use_models,
)

pytestmark = pytest.mark.skipif(not _db_available(), reason="数据库未启动")
OPS = {"X-Demo-User": "ops_oncall"}


@pytest.fixture
def client():
    c = TestClient(app, headers=HEADERS)
    c.post("/api/v1/demo/reset")
    # The dashboard aggregates every customer: start from empty tables (test database only)
    with get_engine().begin() as conn:
        conn.execute(MessageFeedback.__table__.delete())
        conn.execute(CustomerEvent.__table__.delete())
    yield c
    c.post("/api/v1/demo/reset")
    for dep in [d for d in app.dependency_overrides if d is not get_current_user]:
        app.dependency_overrides.pop(dep)


def events(event_type: str | None = None) -> list[CustomerEvent]:
    query = select(CustomerEvent).where(CustomerEvent.customer_id == CUSTOMER)
    if event_type:
        query = query.where(CustomerEvent.type == event_type)
    with get_engine().connect() as conn:
        return list(conn.execute(query.order_by(CustomerEvent.created_at)).all())


def recommend(client) -> dict:
    use_models(
        main=[
            tool_call("search_products", {"horizon_months": 12}),
            AIMessage("在您的风险等级范围内，这几款与您的期限比较匹配。"),
        ],
        router=["PRODUCT_OR_ADVICE"],
    )
    return client.post("/api/v1/chat", json={"message": "一年内不用，有什么产品？"}).json()


def funnel(client) -> list[int]:
    body = client.get("/api/v1/ops/overview?hours=1", headers=OPS).json()
    return [step["pairs"] for step in body["funnel"]]


def test_funnel_counts_pairs_after_an_ai_recommendation(client):
    complete_assessment(client)  # C2
    # Viewed before the assistant recommended it: not credited to the assistant
    client.get("/api/v1/products/ZA-F01")
    body = recommend(client)
    codes = [
        i["code"]
        for b in body["reply"]["ui_blocks"]
        if b["type"] == "product_list"
        for i in b["items"]
    ]
    assert "ZA-F01" in codes
    assert {e.product_code for e in events("PRODUCT_RECOMMENDED")} == set(codes)
    assert funnel(client) == [len(codes), 0, 0, 0]

    req = {"product_code": "ZA-F01", "amount": 10000}
    client.get("/api/v1/products/ZA-F01")
    client.get("/api/v1/products/ZA-F01")  # opened twice: still one pair
    client.post("/api/v1/purchases/preview", json=req)
    # A preview that fails the checks never reached the confirmation page
    client.post("/api/v1/purchases/preview", json={"product_code": "ZA-M01", "amount": 10000})
    client.post("/api/v1/purchases/confirm", json={**req, "acknowledged": ALL_DOCS})
    assert funnel(client) == [len(codes), 1, 1, 1]
    assert [e.payload["amount"] for e in events("PURCHASE_CONFIRMED")] == ["10000"]
    assert events("PURCHASE_PREVIEWED")[0].product_code == "ZA-F01"


def test_dashboard_has_counts_only(client):
    complete_assessment(client)
    recommend(client)
    body = client.get("/api/v1/ops/overview?hours=1", headers=OPS).json()
    assert body["events"]["PRODUCT_RECOMMENDED"] >= 1
    assert body["events"]["ASSESSMENT_COMPLETED"] == 1
    text = json.dumps(body, ensure_ascii=False)
    assert CUSTOMER not in text and "一年内不用" not in text


def test_assessment_reminder_and_handoff_events(client):
    complete_assessment(client)
    assert [e.payload for e in events("ASSESSMENT_COMPLETED")] == [{"rating": "C2"}]

    reminder = client.post("/api/v1/reminders", json={"product_code": "ZA-F06"}).json()
    client.post("/api/v1/reminders", json={"product_code": "ZA-F06"})  # already set: no new event
    client.delete(f"/api/v1/reminders/{reminder['id']}")
    assert [(e.type, e.payload) for e in events() if e.type.startswith("REMINDER")] == [
        ("REMINDER_SET", {"source": "BUTTON"}),
        ("REMINDER_CANCELLED", {}),
    ]

    use_models(
        main=[
            tool_call("request_handoff", {"reason": "USER_REQUEST", "open_questions": []}),
            AIMessage("已将您的咨询要点同步给李经理，您可以通过名片直接联系。"),
        ],
        router=["HANDOFF"],
    )
    body = client.post("/api/v1/chat", json={"message": "我想找理财经理"}).json()
    [handoff] = events("HANDOFF_REQUESTED")
    assert handoff.payload["reason"] == "USER_REQUEST"
    assert handoff.conversation_id == body["conversation_id"]


def test_fallback_records_unanswered_with_the_question(client):
    use_models(
        main=[AIMessage("这类产品稳赚。"), AIMessage("保证收益，稳赚不赔。")],
        router=["FINANCE_KNOWLEDGE"],
    )
    client.post("/api/v1/chat", json={"message": "理财稳吗"})
    [event] = events("AI_UNANSWERED")
    assert event.payload["reason"] == "FALLBACK"
    with get_engine().connect() as conn:
        question = conn.execute(
            select(Message).where(Message.id == event.payload["message_id"])
        ).one()
    # The event points at the customer's question; it doesn't copy the text
    assert question.role == "user" and question.content == "理财稳吗"
    assert "理财稳吗" not in json.dumps(event.payload, ensure_ascii=False)


def test_answered_turn_records_no_unanswered_event(client):
    use_models(main=[AIMessage("理财产品不保本。")], router=["FINANCE_KNOWLEDGE"])
    client.post("/api/v1/chat", json={"message": "理财保本吗"})
    assert events("AI_UNANSWERED") == []


def _turn(confident: bool, decision: str) -> dict:
    sources = {"type": "sources", "confident": confident, "items": []}
    return {
        "messages": [
            HumanMessage("问题"),
            ToolMessage(
                content="",
                tool_call_id="c1",
                name="search_documents",
                artifact=[sources],
            ),
            AIMessage("一般性说明"),
        ],
        "policy_decisions": [{"checkpoint": "EVIDENCE", "decision": decision}],
    }


def test_no_source_found_needs_an_unconfident_search_and_a_general_reply():
    assert _no_source_found(_turn(confident=False, decision="GENERAL")) is True
    assert _no_source_found(_turn(confident=True, decision="CITED")) is False
    # No search at all (e.g. a calculation): not an unanswered question
    no_search = {"messages": [HumanMessage("问题"), AIMessage("答")], "policy_decisions": []}
    assert _no_source_found(no_search) is False


def test_feedback_latest_choice_wins_and_is_aggregated(client):
    use_models(main=[AIMessage("理财产品不保本。")], router=["FINANCE_KNOWLEDGE"])
    body = client.post("/api/v1/chat", json={"message": "理财保本吗"}).json()
    message_id = body["reply"]["message_id"]
    url = f"/api/v1/messages/{message_id}/feedback"

    up = client.post(url, json={"rating": "UP", "reason": "INACCURATE"})
    assert up.status_code == 200 and up.json()["reason"] is None  # a thumbs up has no reason
    down = client.post(url, json={"rating": "DOWN", "reason": "HARD_TO_UNDERSTAND"}).json()
    assert down == {"message_id": message_id, "rating": "DOWN", "reason": "HARD_TO_UNDERSTAND"}

    feedback = client.get("/api/v1/ops/overview?hours=1", headers=OPS).json()["feedback"]
    assert feedback == {
        "up": 0,
        "down": 1,
        "up_rate": 0.0,
        "down_reasons": {"HARD_TO_UNDERSTAND": 1},
    }
    # Restored conversations carry message IDs, so feedback works on past replies too
    restored = client.get(f"/api/v1/conversations/{body['conversation_id']}").json()
    assert [m["id"] for m in restored["messages"]][-1] == message_id


def test_feedback_only_on_own_assistant_replies(client):
    use_models(main=[AIMessage("理财产品不保本。")], router=["FINANCE_KNOWLEDGE"])
    body = client.post("/api/v1/chat", json={"message": "理财保本吗"}).json()
    restored = client.get(f"/api/v1/conversations/{body['conversation_id']}").json()
    user_message = next(m["id"] for m in restored["messages"] if m["role"] == "user")
    vote = {"rating": "UP"}

    assert client.post(f"/api/v1/messages/{user_message}/feedback", json=vote).status_code == 404
    assert client.post("/api/v1/messages/nope/feedback", json=vote).status_code == 404
    other = {"X-Demo-User": "demo_customer_1"}
    url = f"/api/v1/messages/{body['reply']['message_id']}/feedback"
    assert client.post(url, json=vote, headers=other).status_code == 404
    rm = {"X-Demo-User": "rm_li"}
    assert client.post(url, json=vote, headers=rm).status_code == 403
    bad = client.post(url, json={"rating": "MAYBE"})
    assert bad.status_code == 422


def test_reset_clears_events_and_feedback(client):
    complete_assessment(client)
    use_models(main=[AIMessage("理财产品不保本。")], router=["FINANCE_KNOWLEDGE"])
    body = client.post("/api/v1/chat", json={"message": "理财保本吗"}).json()
    client.post(f"/api/v1/messages/{body['reply']['message_id']}/feedback", json={"rating": "UP"})
    client.post("/api/v1/demo/reset")
    assert events() == []
    with get_engine().connect() as conn:
        assert conn.execute(select(MessageFeedback)).all() == []
