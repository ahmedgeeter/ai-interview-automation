import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.graph.nodes import evaluator_node
from app.services.scorecard_parser import ScorecardParseError, parse_scorecard
from app.workers.assessor import _generate_scorecard_sync

CARD = {
    "technical_depth": 70, "problem_solving": 65, "architecture": 60,
    "communication": 75, "integrity": 100, "final_recommendation": "Hire",
}
RAW = json.dumps(CARD)


@pytest.mark.parametrize("reply", [
    RAW,
    f"```json\n{RAW}\n```",
    f"Here is the scorecard:\n{RAW}\nNote: {{scores}} are out of 100.",
    f"<think>Draft: {json.dumps({**CARD, 'technical_depth': 10})}</think>{RAW}",
    [{"type": "text", "text": RAW}],
])
def test_accepts_common_reply_shapes(reply):
    scorecard = parse_scorecard(reply)
    assert {key: scorecard[key] for key in CARD} == CARD


@pytest.mark.parametrize("reply, reason", [
    ("I cannot evaluate this.", "no JSON object"),
    (RAW[:-10], "no JSON object"),
    (json.dumps({**CARD, "technical_depth": 850}), "technical_depth"),
    (json.dumps({**CARD, "final_recommendation": "Maybe"}), "final_recommendation"),
    (json.dumps({k: v for k, v in CARD.items() if k != "communication"}), "communication"),
])
def test_rejects_unusable_replies(reply, reason):
    with pytest.raises(ScorecardParseError, match=reason):
        parse_scorecard(reply)


def test_assessor_fails_over_when_primary_reply_is_invalid(monkeypatch):
    monkeypatch.setenv("USE_GROQ_PRIMARY", "true")
    with patch("app.workers.assessor.ChatGroq") as groq, \
         patch("app.workers.assessor.ChatGoogleGenerativeAI") as gemini:
        groq.return_value.invoke.return_value = AIMessage(content='{"technical_depth": 850}')
        gemini.return_value.invoke.return_value = AIMessage(content=RAW)
        assert _generate_scorecard_sync("AI Engineer", "human: hi")["technical_depth"] == 70


@pytest.mark.asyncio
async def test_evaluator_node_fails_over_when_primary_reply_is_invalid():
    state = {"messages": [HumanMessage(content="word " * 20)], "job_title": "AI Engineer"}
    bad = AIMessage(content=json.dumps({**CARD, "architecture": -5}))
    with patch("app.graph.nodes.primary_evaluator_llm") as primary, \
         patch("app.graph.nodes.fallback_evaluator_llm") as fallback:
        structured = MagicMock(ainvoke=AsyncMock(return_value=None))
        primary.with_structured_output.return_value = structured
        primary.ainvoke = AsyncMock(return_value=bad)
        fallback.ainvoke = AsyncMock(return_value=AIMessage(content=RAW))
        payload = (await evaluator_node(state))["evaluation_payload"]
    assert payload["architecture"] == 60
    fallback.ainvoke.assert_awaited_once()
