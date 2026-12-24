from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.graph.nodes import evaluator_node, generate_autonomous_scenario, interviewer_node
from app.services.egyptian import EGYPTIAN_HR, EGYPTIAN_TECHNICAL, apply_safe_swaps, dialect_issues
from app.services.speech_text import SPOKEN_TERMS, speech_text, split_sentences

FUSHA = "كيف تقوم بالتعامل مع هذه المشكلة، وما هي الاستراتيجية التي تتبعها؟"
EGYPTIAN = "لو الـ cache وقع فجأة، هتعمل إيه ساعتها؟"


def llm(*replies):
    model = MagicMock()
    model.ainvoke = AsyncMock(side_effect=[r if isinstance(r, Exception) else AIMessage(content=r) for r in replies])
    return model


def state(**extra):
    return {"messages": [HumanMessage(content="عملت كده بـ Redis")], "job_title": "Backend Engineer",
            "question_count": 1, "max_questions": 5, "language": "ar-eg", **extra}


async def ask(primary, rewrite=None, fallback=None, gemini=None, **extra):
    failing = llm(Exception("down"))
    with patch("app.graph.nodes.primary_llm", primary), \
         patch("app.graph.nodes.fallback_llm", fallback or failing), \
         patch("app.graph.nodes.gemini_llm", gemini or failing), \
         patch("app.graph.nodes.rewrite_llm", rewrite or llm(Exception("down"))):
        return await interviewer_node(state(**extra))


def test_dialect_check():
    assert dialect_issues(EGYPTIAN) == []
    assert {"كيف", "تقوم", "هذه", "التي"} <= set(dialect_issues(FUSHA))
    assert dialect_issues("explain caching") == ["no Egyptian words"]
    # Whole words only: "كيفية" and "سهلة" contain "كيف" and "هل".
    assert "كيف" not in dialect_issues("كيفية الشغل ده سهلة")
    assert "هل" not in dialect_issues("كيفية الشغل ده سهلة")


def test_safe_swaps_keep_a_joined_conjunction():
    assert apply_safe_swaps("وكيف حليتها، ولماذا؟") == "وإزاي حليتها، وليه؟"


@pytest.mark.parametrize("question", EGYPTIAN_TECHNICAL + EGYPTIAN_HR)
def test_prepared_questions_are_egyptian(question):
    assert dialect_issues(question) == []


def test_prepared_questions_do_not_repeat_the_last_one():
    asked = [generate_autonomous_scenario(i, "ar-eg").content for i in range(15)]
    assert all(a != b for a, b in zip(asked, asked[1:]))
    assert asked.count(EGYPTIAN_TECHNICAL[0]) == 1


@pytest.mark.asyncio
async def test_egyptian_question_is_kept_as_it_is():
    rewrite = llm("x")
    result = await ask(llm(EGYPTIAN), rewrite)
    assert result["messages"][0].content == EGYPTIAN
    rewrite.ainvoke.assert_not_called()


@pytest.mark.asyncio
async def test_fusha_question_is_rewritten():
    better = "طيب، المشكلة دي بتحلها إزاي؟"
    assert (await ask(llm(FUSHA), llm(better)))["messages"][0].content == better


@pytest.mark.asyncio
async def test_fusha_question_is_still_asked_when_the_rewrite_fails():
    content = (await ask(llm(FUSHA)))["messages"][0].content
    assert "إزاي" in content and "كيف" not in content


@pytest.mark.asyncio
async def test_empty_reply_moves_on_to_the_next_model():
    result = await ask(llm(""), fallback=llm(EGYPTIAN))
    assert result["messages"][0].content == EGYPTIAN
    assert "(fallback)" in result["telemetry"]["model_name"]


@pytest.mark.asyncio
async def test_gemini_block_list_becomes_plain_text():
    blocks = [{"type": "text", "text": EGYPTIAN, "extras": {"signature": "x"}}]
    result = await ask(llm(Exception("down")), gemini=llm(blocks))
    assert result["messages"][0].content == EGYPTIAN


@pytest.mark.asyncio
async def test_a_silent_candidate_is_not_scored_on_server_messages():
    scorecard = (await evaluator_node({
        "messages": [HumanMessage(content="Start the interview. Ask the first question now."), HumanMessage(content="مش عارف")],
        "question_count": 5, "language": "ar-eg",
    }))["evaluation_payload"]
    assert scorecard["final_recommendation"] == "No Hire" and scorecard["technical_depth"] == 0


def test_speech_text_joins_the_article_to_its_word():
    assert speech_text("رأيك في الـ cache والـ API؟", "ar-eg") == "رأيك في الكاش والإيه بي آي؟"
    # A term with no spoken form stays readable, and ElevenLabs gets English terms.
    assert speech_text("الـ Zookeeper وقع", "ar-eg") == "ال Zookeeper وقع"
    assert speech_text("الـ cache وقع", "ar-eg", latin_terms=True) == "ال cache وقع"


def test_speech_text_matches_whole_terms_and_leaves_english_alone():
    assert "نو إس كيو إل" in speech_text("بين NoSQL و SQL", "ar-eg")
    assert speech_text("The API uses a *cache*.", "en") == "The API uses a cache."
    assert all(t == t.strip() for t in SPOKEN_TERMS)


def test_sentences_are_not_cut_at_commas():
    text = "أهلاً بيك، نورتنا في المقابلة النهاردة. احكيلي عن مشروعك، وعملت إيه فيه؟"
    assert split_sentences(text) == ["أهلاً بيك، نورتنا في المقابلة النهاردة.", "احكيلي عن مشروعك، وعملت إيه فيه؟"]
    assert split_sentences("حلو. وبعدين عملت إيه؟") == ["حلو. وبعدين عملت إيه؟"]
    assert split_sentences("") == []
    long = "، ".join(["كلمة"] * 120)
    assert all(len(c) <= 230 for c in split_sentences(long))
