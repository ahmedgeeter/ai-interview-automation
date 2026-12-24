import json
import asyncio
import time
from contextlib import aclosing
import redis.asyncio as aioredis
import os
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.database import get_db
from app.models.models import TokenUsage
from app.models import state
from app.services.agent_service import process_agent_stream, generate_live_scores
from app.services.llm_text import content_to_text
from app.services.tts_service import stream_speech
from app.workers.assessor import evaluate_candidate
from app.graph.workflow import graph_app

router = APIRouter()

REDIS_URL = os.getenv("CELERY_BROKER_URL", "redis://redis:6379/0")

# Registry for active generation tasks per session
active_session_tasks = {}
session_last_msg_time = {}

async def send_live_eval(websocket: WebSocket, messages: list, job_title: str, session_totals: dict):
    scores, eval_tokens = await generate_live_scores(messages, job_title)
    if scores:
        try:
            await websocket.send_json({"type": "live_scores", "scores": scores})
        except Exception:
            pass
    if eval_tokens:
        session_totals["prompt"] += eval_tokens.get("prompt_tokens", 0)
        session_totals["completion"] += eval_tokens.get("completion_tokens", 0)
        state.global_stats["total_prompt_tokens"] += eval_tokens.get("prompt_tokens", 0)
        state.global_stats["total_completion_tokens"] += eval_tokens.get("completion_tokens", 0)
        try:
            await websocket.send_json({
                "type": "telemetry",
                "prompt_tokens": eval_tokens.get("prompt_tokens", 0),
                "completion_tokens": eval_tokens.get("completion_tokens", 0),
                "latency_ms": 0,
                "voice_tokens": 0
            })
        except Exception:
            pass

async def keep_alive(websocket: WebSocket):
    """Sends a ping every 25 seconds to keep connection alive behind proxies."""
    try:
        while True:
            await asyncio.sleep(25)
            await websocket.send_json({"type": "ping"})
    except asyncio.CancelledError:
        pass
    except Exception:
        pass

async def redis_listener(websocket: WebSocket, session_id: str):
    """Listens for the final scorecard from Celery."""
    redis = pubsub = None
    try:
        redis = aioredis.from_url(REDIS_URL)
        pubsub = redis.pubsub()
        channel_name = f"autohire_eval_{session_id}"
        await pubsub.subscribe(channel_name)
        async for message in pubsub.listen():
            if message["type"] == "message":
                data = json.loads(message["data"])
                await websocket.send_json({
                    "type": "evaluation_complete",
                    "scorecard": data
                })
                break
    except asyncio.CancelledError:
        pass
    except Exception:
        # In standalone or development mode without Redis container, Redis pubsub is omitted.
        pass
    finally:
        try:
            if pubsub:
                await pubsub.unsubscribe()
            if redis:
                await redis.close()
        except Exception:
            pass

@router.websocket("/dashboard")
async def dashboard_endpoint(websocket: WebSocket):
    await websocket.accept()
    state.dashboard_connections.append(websocket)
    try:
        await websocket.send_json({"type": "dashboard_init", "stats": state.global_stats})
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        state.dashboard_connections.remove(websocket)
    except Exception:
        if websocket in state.dashboard_connections:
            state.dashboard_connections.remove(websocket)

async def broadcast_dashboard_update():
    for d_ws in list(state.dashboard_connections):
        try:
            await d_ws.send_json({"type": "dashboard_update", "stats": state.global_stats})
        except Exception:
            pass

def interview_finished(values: dict) -> bool:
    """True when the graph ran the evaluator instead of asking another question."""
    if not values.get("messages"):
        return False
    last = values["messages"][-1]
    last_type = last.get("type") if isinstance(last, dict) else getattr(last, "type", "")
    reached_limit = values.get("question_count", 0) >= values.get("max_questions", 5)
    return values.get("question_count", 0) > values.get("max_questions", 5) or (reached_limit and last_type == "human")

END_MESSAGES = {
    "ar-eg": "كده خلصنا المقابلة، شكراً ليك. ثواني وتقييمك يكون جاهز.",
    "ar": "انتهت المقابلة، شكراً لك. جارٍ إعداد تقييمك.",
    "en": "The interview is over. Your scorecard is being prepared.",
}
WARNING_MESSAGES = {
    "ar-eg": "خد بالك، إنت سبت صفحة المقابلة. ياريت تفضل مركز معانا هنا.",
    "ar": "يرجى الانتباه، غادرت نافذة المقابلة. نرجو الحفاظ على التركيز.",
    "en": "Please stay on the interview window. Leaving it was recorded.",
}
ERROR_MESSAGES = {
    "ar-eg": "حصلت مشكلة عندنا. ابعت إجابتك تاني من فضلك.",
    "ar": "حدث خطأ لدينا. يرجى إرسال إجابتك مرة أخرى.",
    "en": "Something went wrong on our side. Please send your answer again.",
}

def localized(messages: dict, language: str) -> str:
    return messages.get(language, messages["en"])

def message_parts(message) -> tuple:
    """Type and plain text of a message in the graph state."""
    if isinstance(message, dict):
        return message.get("type", ""), content_to_text(message.get("content"))
    return getattr(message, "type", ""), content_to_text(getattr(message, "content", ""))

async def safe_send(websocket: WebSocket, payload: dict) -> bool:
    """Send, or return False if the candidate has gone."""
    try:
        await websocket.send_json(payload)
        return True
    except Exception:
        return False

async def speak(websocket: WebSocket, text: str, language: str, session_totals: dict, turn_id=None):
    """
    Send the voice for a text, then audio_end.

    audio_end always arrives, so the page never waits for a voice that is not
    coming. A sentence with no audio is sent as text for the browser to read.
    """
    turn = {} if turn_id is None else {"turn_id": turn_id}
    try:
        async with aclosing(stream_speech(text, language)) as chunks:
            async for chunk in chunks:
                if chunk.audio_base64:
                    event = {"type": "audio_chunk", "audio_base64": chunk.audio_base64}
                    session_totals["voice"] += len(chunk.text)
                else:
                    event = {"type": "audio_text", "text": chunk.text, "language": language}
                if not await safe_send(websocket, {**event, **turn}):
                    return
                await safe_send(websocket, {
                    "type": "telemetry",
                    "prompt_tokens": 0, "completion_tokens": 0, "latency_ms": 0,
                    "voice_tokens": len(chunk.text),
                })
    except Exception as e:
        print(f"[TTS] Speech stream failed: {type(e).__name__} {e}")
    await safe_send(websocket, {"type": "audio_end", **turn})

async def cancel_and_wait(task):
    """Stop a turn and let it unwind, so two turns never write the graph state at once."""
    if task and not task.done():
        task.cancel()
        await asyncio.wait({task}, timeout=3)

async def handle_agent_response(websocket: WebSocket, session_id: str, graph_input: dict, session_totals: dict, turn_id: int = 0, language: str = "en"):
    """Background task to process LLM and TTS stream."""
    try:
        async def send_delta(delta: str):
            await safe_send(websocket, {"type": "text_delta", "delta": delta, "turn_id": turn_id})

        new_state, final_text = await process_agent_stream(session_id, graph_input, send_delta)
        # The graph moves to the evaluator once question_count reaches max_questions.
        is_over = interview_finished(new_state)

        if is_over:
            try:
                await websocket.send_json({
                    "type": "message",
                    "content": localized(END_MESSAGES, new_state.get("language", language)),
                    "interview_over": True,
                    "question_count": new_state.get("question_count", 0)
                })
            except Exception:
                pass

            scorecard = new_state.get("evaluation_payload")
            messages = new_state.get("messages", [])
            job_title = new_state.get("job_title", "Senior AI Engineer")

            if not scorecard:
                print(f"[WS] Generating evaluation for session {session_id}...")
                try:
                    scorecard = await evaluate_candidate(
                        session_id, 
                        job_title, 
                        [m.dict() if hasattr(m, 'dict') else m for m in messages]
                    )
                except Exception as eval_err:
                    print(f"[WS] Evaluation candidate error: {eval_err}")

            if scorecard and isinstance(scorecard, dict) and not scorecard.get("error"):
                # Save to database
                try:
                    from app.models.database import async_session_maker
                    from app.models.models import Evaluation, Session as DbSession
                    from sqlalchemy import select
                    if async_session_maker:
                        async with async_session_maker() as db_ctx:
                            db_s = (await db_ctx.execute(select(DbSession).filter(DbSession.id == session_id))).scalars().first()
                            if db_s:
                                db_s.status = "completed"
                            eval_record = Evaluation(session_id=session_id, scorecard=scorecard)
                            db_ctx.add(eval_record)
                            await db_ctx.commit()
                            print(f"[WS] Saved evaluation record to DB for session {session_id}")
                except Exception as save_err:
                    print(f"[WS] DB save error for evaluation: {save_err}")

                # Send evaluation_complete DIRECTLY over the WebSocket so frontend navigates
                try:
                    await websocket.send_json({
                        "type": "evaluation_complete",
                        "scorecard": scorecard
                    })
                    print(f"[WS] Sent evaluation_complete to WebSocket for session {session_id}")
                except Exception as ws_err:
                    print(f"[WS] Error sending evaluation_complete to websocket: {ws_err}")
            return

        telemetry = new_state.get("telemetry", {})
        if telemetry:
            session_totals["prompt"] += telemetry.get("prompt_tokens", 0)
            session_totals["completion"] += telemetry.get("completion_tokens", 0)
            session_totals["latency_sum"] += telemetry.get("latency_ms", 0)
            session_totals["turns"] += 1
            
            state.global_stats["total_prompt_tokens"] += telemetry.get("prompt_tokens", 0)
            state.global_stats["total_completion_tokens"] += telemetry.get("completion_tokens", 0)
            
            prompt_cost = (telemetry.get("prompt_tokens", 0) / 1_000_000) * 0.59
            completion_cost = (telemetry.get("completion_tokens", 0) / 1_000_000) * 0.79
            state.global_stats["total_cost"] += (prompt_cost + completion_cost)
            
            asyncio.create_task(broadcast_dashboard_update())
            
            try:
                await websocket.send_json({
                    "type": "telemetry",
                    "prompt_tokens": telemetry.get("prompt_tokens", 0),
                    "completion_tokens": telemetry.get("completion_tokens", 0),
                    "latency_ms": telemetry.get("latency_ms", 0),
                    "voice_tokens": 0
                })
            except Exception:
                pass

        messages = new_state.get("messages", [])
        if messages and new_state.get("question_count", 0) > 1:
            asyncio.create_task(send_live_eval(websocket, messages, new_state.get("job_title", ""), session_totals))

        if final_text:
            # The text goes first, so the screen does not wait for the voice.
            await safe_send(websocket, {
                "type": "message",
                "content": final_text,
                "question_count": new_state.get("question_count", 0),
                "is_warning": False,
                "turn_id": turn_id,
            })
            await speak(websocket, final_text, new_state.get("language", language), session_totals, turn_id)

    except asyncio.CancelledError:
        print(f"Task cancelled for session {session_id} due to interrupt.")
    except Exception as e:
        print(f"Error in handle_agent_response: {type(e).__name__} {e}")
        await safe_send(websocket, {"type": "error", "message": localized(ERROR_MESSAGES, language), "turn_id": turn_id})
    finally:
        state.evaluating_sessions.discard(session_id)

@router.websocket("/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str, db: AsyncSession = Depends(get_db)):
    await websocket.accept()
    state.global_stats["active_sessions"] += 1
    asyncio.create_task(broadcast_dashboard_update())
        
    session_totals = {"prompt": 0, "completion": 0, "latency_sum": 0, "turns": 0, "voice": 0}
    own_task = None
    side_tasks = set()

    repeat_task = None
    new_cheat_signals = 0

    def run_aside(coro):
        task = asyncio.create_task(coro)
        side_tasks.add(task)
        task.add_done_callback(side_tasks.discard)
        return task

    async def start_turn(graph_input: dict, turn_id: int, language: str, ending: bool = False):
        nonlocal own_task
        await cancel_and_wait(repeat_task)
        await cancel_and_wait(active_session_tasks.get(session_id))
        if ending:
            state.evaluating_sessions.add(session_id)
        own_task = asyncio.create_task(
            handle_agent_response(websocket, session_id, graph_input, session_totals, turn_id, language)
        )
        active_session_tasks[session_id] = own_task

    # A page that reconnects says which turn it is on. Replies carry the turn they
    # belong to, so the page can drop the ones it no longer wants.
    try:
        connect_turn = int(websocket.query_params.get("turn", 0))
    except ValueError:
        connect_turn = 0

    keep_alive_task = asyncio.create_task(keep_alive(websocket))
    redis_task = asyncio.create_task(redis_listener(websocket, session_id))
        
    try:
        try:
            state_resp = await graph_app.aget_state({"configurable": {"thread_id": session_id}})
        except Exception:
            await websocket.send_json({"type": "error", "message": "Invalid session_id"})
            await websocket.close()
            return
            
        current_values = state_resp.values if hasattr(state_resp, 'values') else (state_resp or {})
            
        initial_config = state.pending_sessions.get(session_id)
        if not initial_config:
            from sqlalchemy import select
            from app.models.models import Session as DbSession
            result = await db.execute(select(DbSession).filter(DbSession.id == session_id))
            db_s = result.scalars().first()
            if db_s and db_s.config:
                initial_config = db_s.config
                state.pending_sessions[session_id] = initial_config
            else:
                initial_config = {}

        # An interview lasts minutes, so do not hold a database connection for all of it.
        await db.close()

        if not current_values.get("messages"):
            if not initial_config:
                print(f"[WS] No initial config or state found for session {session_id}. Initializing with robust defaults...")
                initial_config = {
                    "job_title": "Senior AI Engineer",
                    "persona": "balanced",
                    "interview_type": "technical",
                    "language": "ar-eg",
                    "question_count": 0,
                    "max_questions": 5,
                }
            allowed_keys = [
                "messages", "job_title", "persona", "domain_context", "cv_text",
                "interview_type", "language", "telemetry", "interview_context",
                "is_research_done", "question_count", "max_questions",
                "evaluation_payload", "cheat_signals", "latest_cheat_detected",
                "topic_coverage", "follow_up_depth"
            ]
            clean_config = {k: v for k, v in initial_config.items() if k in allowed_keys and v is not None and v != [] and v != ""}
            
            # Guarantee domain_context is present before Question 1 starts
            if not clean_config.get("domain_context"):
                cached_ctx = state.pending_sessions.get(session_id, {}).get("domain_context")
                if cached_ctx:
                    clean_config["domain_context"] = cached_ctx
                else:
                    from app.services.research_service import fetch_domain_context
                    j_title = clean_config.get("job_title", "Software Engineer")
                    i_type = clean_config.get("interview_type", "technical")
                    cv_t = clean_config.get("cv_text", "")
                    clean_config["domain_context"] = await fetch_domain_context(session_id, j_title, i_type, cv_t)

            lang = initial_config.get("language", "ar-eg")
            clean_config["messages"] = [{"type": "human", "content": "Start the interview. Ask the first question now."}]
            
            await start_turn(clean_config, connect_turn, lang)
        else:
            parts = [message_parts(m) for m in current_values["messages"]]
            last_question = next((text for kind, text in reversed(parts) if kind == "ai"), None)
            awaiting_reply = parts[-1][0] == "human" and not current_values.get("evaluation_payload")
            if last_question:
                # The page asks for the voice (repeat_audio) if this question is new to it.
                await safe_send(websocket, {
                    "type": "message",
                    "content": last_question,
                    "question_count": current_values.get("question_count", 0),
                    "is_warning": False,
                    "replay": True,
                    "awaiting_reply": awaiting_reply,
                })
            if awaiting_reply:
                # The connection dropped before the reply was ready, so work on it now.
                ending = current_values.get("question_count", 0) >= current_values.get("max_questions", 5)
                await start_turn({"latest_cheat_detected": False}, connect_turn, current_values.get("language", "en"), ending)

        while True:
            data = await websocket.receive_text()
            
            try:
                payload = json.loads(data)
                msg_type = payload.get("type", "message")
                content = payload.get("content", "")
                turn_id = int(payload.get("turn_id", 0))
            except Exception:
                msg_type = "message"
                content = data
                turn_id = 0

            if msg_type == "interrupt":
                # Barge-in: the candidate starts talking over the voice.
                await cancel_and_wait(repeat_task)
                await cancel_and_wait(active_session_tasks.get(session_id))
                await safe_send(websocket, {"type": "interrupt", "message": "Task cancelled"})
                continue

            state_resp = await graph_app.aget_state({"configurable": {"thread_id": session_id}})
            current_state = state_resp.values if hasattr(state_resp, 'values') else (state_resp or {})
            
            language = current_state.get("language") or initial_config.get("language", "en")

            if msg_type == "tab_switch":
                # Saved with the next turn: writing the state while a turn runs would be lost.
                new_cheat_signals += 1
                warning_text = localized(WARNING_MESSAGES, language)
                await safe_send(websocket, {"type": "message", "content": warning_text, "is_warning": True})
                # Not awaited: an answer sent now must not wait for this voice.
                run_aside(speak(websocket, warning_text, language, session_totals))
                continue

            if msg_type == "repeat_audio":
                parts = [message_parts(m) for m in current_state.get("messages", [])]
                last_question = next((text for kind, text in reversed(parts) if kind == "ai"), None)
                if last_question:
                    await cancel_and_wait(repeat_task)
                    repeat_task = run_aside(speak(websocket, last_question, language, session_totals, turn_id))
                continue

            graph_input = {}
            ending = False
            if msg_type == "change_language":
                if content not in END_MESSAGES:
                    continue
                language = content
                graph_input["language"] = content
                # Re-asking a question must not use up a question or end the interview.
                asked = current_state.get("question_count", 0)
                state_messages = current_state.get("messages") or [{}]
                was_asked = message_parts(state_messages[-1])[0] == "ai"
                graph_input["question_count"] = max(0, asked - 1) if was_asked else asked
                lang_name = "English" if content == "en" else "Egyptian Arabic (Ammiya)" if content == "ar-eg" else "Formal Standard Arabic (Fusha)"
                graph_input["messages"] = [{"type": "human", "content": f"[SYSTEM EVENT: The user has dynamically switched the interface language to {lang_name}. Please briefly acknowledge this change in {lang_name}, and then restate your PREVIOUS question exactly, but translated into {lang_name}. Do NOT evaluate an answer, just translate and re-ask the last question.]"}]
            elif msg_type == "end_interview":
                graph_input["question_count"] = current_state.get("max_questions", 5) + 1
                ending = True
            elif msg_type == "message":
                now_ts = time.time()
                last_ts = session_last_msg_time.get(session_id, 0)
                if now_ts - last_ts < 0.6:
                    # Ignore rapid spam flood
                    continue
                session_last_msg_time[session_id] = now_ts

                # Hard truncate candidate message to 2,000 characters to prevent prompt stuffing / token abuse
                safe_content = str(content or "").strip()
                if len(safe_content) > 2000:
                    safe_content = safe_content[:2000]
                if not safe_content:
                    continue
                graph_input["messages"] = [{"type": "human", "content": safe_content}]
                ending = current_state.get("question_count", 0) >= current_state.get("max_questions", 5)
            else:
                continue

            if new_cheat_signals:
                graph_input["cheat_signals"] = current_state.get("cheat_signals", 0) + new_cheat_signals
                new_cheat_signals = 0
            await start_turn(graph_input, turn_id, language, ending)

    except WebSocketDisconnect:
        print(f"Client disconnected for session {session_id}")
        if session_totals["turns"] > 0:
            avg_latency = session_totals["latency_sum"] / session_totals["turns"]
            token_usage = TokenUsage(
                session_id=session_id,
                prompt_tokens=session_totals["prompt"],
                completion_tokens=session_totals["completion"],
                latency_ms=avg_latency
            )
            db.add(token_usage)
            await db.commit()
            
    except Exception as e:
        print(f"Error in websocket for session {session_id}: {e}")
        try:
            await websocket.send_json({"type": "error", "message": "The interview server hit an error."})
            await websocket.close()
        except Exception:
            pass
    finally:
        keep_alive_task.cancel()
        redis_task.cancel()
        state.global_stats["active_sessions"] = max(0, state.global_stats["active_sessions"] - 1)
        asyncio.create_task(broadcast_dashboard_update())
        # After a quick reconnect the registered task belongs to the new socket, so leave it alone.
        if own_task and active_session_tasks.get(session_id) is own_task:
            active_session_tasks.pop(session_id, None)
        # The page leaves for the scorecard before it is written, so let that finish.
        if own_task and not own_task.done() and session_id not in state.evaluating_sessions:
            own_task.cancel()
        for task in list(side_tasks):
            task.cancel()
        session_last_msg_time.pop(session_id, None)
