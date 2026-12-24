import json
import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch, AsyncMock

from app.main import app

client = TestClient(app)

@pytest.fixture
def mock_agent_stream():
    with patch("app.controllers.ws_ctrl.process_agent_stream", new_callable=AsyncMock) as mock:
        # Mock returning a standard new state and some text
        mock.return_value = ({"messages": [{"type": "ai", "content": "Hello"}], "question_count": 1}, "Hello")
        yield mock

@pytest.fixture
def mock_graph_state():
    with patch("app.controllers.ws_ctrl.graph_app.aget_state", new_callable=AsyncMock) as mock_get:
        class StateResp:
            values = {"messages": []}
        mock_get.return_value = StateResp()
        yield mock_get

def test_websocket_barge_in(mock_agent_stream, mock_graph_state):
    """
    Test that sending an interrupt message returns an interrupt ack.
    Since active_session_tasks is hard to test directly without true async loops,
    we ensure the websocket accepts the interrupt message and doesn't crash.
    """
    with client.websocket_connect("/ws/test_session") as websocket:
        # Send interrupt
        websocket.send_text(json.dumps({"type": "interrupt"}))
        
        # Read messages until interrupt is confirmed
        found_interrupt = False
        for _ in range(5):
            data = websocket.receive_json()
            assert data.get("type") != "error", f"WebSocket error: {data.get('message')}"
            if data.get("type") == "interrupt":
                assert data["message"] == "Task cancelled"
                found_interrupt = True
                break
        assert found_interrupt, "Did not receive interrupt confirmation"

def test_websocket_message_triggers_llm(mock_agent_stream, mock_graph_state):
    """
    Test sending a standard message triggers the graph input handling.
    """
    with client.websocket_connect("/ws/test_session") as websocket:
        websocket.send_text(json.dumps({"type": "message", "content": "Hi"}))
        
        # We expect a message response from our mocked stream (it sends text first)
        found_message = False
        for _ in range(5):
            data = websocket.receive_json()
            assert data.get("type") != "error", f"WebSocket error: {data.get('message')}"
            if data.get("type") == "message":
                assert "content" in data
                found_message = True
                break
        assert found_message, "Did not receive message response"


def _ai(text):
    return {"type": "ai", "content": text}


def _human(text):
    return {"type": "human", "content": text}


def test_interview_finishes_after_the_last_answer():
    from app.controllers.ws_ctrl import interview_finished

    # Question 5 of 5 was asked and waits for an answer.
    assert not interview_finished({"messages": [_ai("Q5")], "question_count": 5, "max_questions": 5})
    # The answer arrived and the graph ran the evaluator, so no new question follows it.
    assert interview_finished({"messages": [_ai("Q5"), _human("A5")], "question_count": 5, "max_questions": 5})
    # The candidate ended the interview early.
    assert interview_finished({"messages": [_ai("Q2")], "question_count": 6, "max_questions": 5})


def test_last_answer_sends_the_scorecard(mock_agent_stream, mock_graph_state):
    scorecard = {"technical_depth": 70, "final_recommendation": "Hire"}
    mock_agent_stream.return_value = (
        {
            "messages": [_ai("Q5"), _human("A5")],
            "question_count": 5,
            "max_questions": 5,
            "evaluation_payload": scorecard,
        },
        "",
    )
    with client.websocket_connect("/ws/finish_session") as websocket:
        websocket.send_text(json.dumps({"type": "message", "content": "A5"}))
        received = []
        for _ in range(8):
            received.append(websocket.receive_json())
            if received[-1]["type"] == "evaluation_complete":
                break
    assert received[-1] == {"type": "evaluation_complete", "scorecard": scorecard}
    assert any(m.get("interview_over") for m in received)


def test_changing_language_does_not_use_up_a_question(mock_agent_stream, mock_graph_state):
    mock_graph_state.return_value.values = {"messages": [_ai("Q5")], "question_count": 5, "max_questions": 5}
    with patch("app.controllers.ws_ctrl.graph_app.aupdate_state", new_callable=AsyncMock):
        with client.websocket_connect("/ws/language_session") as websocket:
            websocket.receive_json()  # the last question, replayed on connect
            websocket.send_text(json.dumps({"type": "change_language", "content": "en"}))
            websocket.receive_json()
    graph_input = mock_agent_stream.call_args.args[1]
    assert graph_input["question_count"] == 4


def _until(websocket, kind):
    received = []
    while not received or received[-1]["type"] != kind:
        received.append(websocket.receive_json())
        assert len(received) < 30, received
    return received


def _speech(*chunks):
    async def stream(text, language):
        for chunk in chunks:
            yield chunk
    return patch("app.controllers.ws_ctrl.stream_speech", stream)


def test_a_reply_ends_with_audio_end_and_carries_its_turn(mock_agent_stream, mock_graph_state):
    from app.services.tts_service import SpeechChunk

    with _speech(SpeechChunk("one", "bXAz"), SpeechChunk("two", None)):
        with client.websocket_connect("/ws/voice_session") as websocket:
            _until(websocket, "audio_end")
            websocket.send_json({"type": "message", "content": "My answer", "turn_id": 7})
            events = _until(websocket, "audio_end")
    own = [e for e in events if e.get("turn_id") == 7]
    assert [e["type"] for e in own] == ["message", "audio_chunk", "audio_text", "audio_end"]
    assert own[2]["text"] == "two"


def test_a_failed_turn_tells_the_page(mock_agent_stream, mock_graph_state):
    mock_agent_stream.side_effect = RuntimeError("boom")
    with client.websocket_connect("/ws/error_session") as websocket:
        event = _until(websocket, "error")[-1]
    assert event["turn_id"] == 0 and "boom" not in event["message"]


def test_reconnect_answers_a_message_that_was_left_waiting(mock_agent_stream, mock_graph_state):
    mock_graph_state.return_value.values = {
        "messages": [_ai("Q1"), _human("A1")], "question_count": 1, "max_questions": 5, "language": "en",
    }
    with _speech():
        with client.websocket_connect("/ws/waiting_session?turn=3") as websocket:
            events = _until(websocket, "audio_end")
    assert events[0]["replay"] and events[0]["awaiting_reply"]
    assert events[-2]["content"] == "Hello" and events[-2]["turn_id"] == 3


def test_tab_switch_is_counted_with_the_next_answer(mock_agent_stream, mock_graph_state):
    mock_graph_state.return_value.values = {
        "messages": [_ai("Q1")], "question_count": 1, "max_questions": 5, "language": "en", "cheat_signals": 1,
    }
    with _speech():
        with client.websocket_connect("/ws/tab_session") as websocket:
            websocket.receive_json()
            websocket.send_json({"type": "tab_switch"})
            _until(websocket, "audio_end")
            websocket.send_json({"type": "message", "content": "A1", "turn_id": 1})
            _until(websocket, "audio_end")
    assert mock_agent_stream.call_args.args[1]["cheat_signals"] == 2
