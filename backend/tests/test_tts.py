import asyncio
import base64
import time
from unittest.mock import patch

import httpx
import pytest

from app.services import tts_service as tts

TEXT = "الجملة الأولى طويلة شوية. الجملة التانية هنا برضه."


@pytest.fixture(autouse=True)
def engines():
    """Both paid engines, switched off until a test gives them a key."""
    with patch.object(tts, "_elevenlabs", tts.ElevenLabsEngine([])), patch.object(
        tts, "_geminis", [tts.GeminiEngine([], m) for m in tts.GEMINI_TTS_MODELS]
    ):
        yield tts


def answer_with(engine, handler):
    engine.keys = ["k"]
    engine._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def microsoft(*_):
    return b"mp3"


def gemini_reply(audio):
    part = {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(audio).decode()}}
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [part]}}]})


async def collect(text=TEXT, language="ar-eg"):
    return [c async for c in tts.stream_speech(text, language)]


@pytest.mark.asyncio
async def test_sentences_are_made_together_and_sent_in_order():
    async def edge(text, voice, rate):
        await asyncio.sleep(0.2 if "الأولى" in text else 0.01)
        return text.encode()

    started = asyncio.get_running_loop().time()
    with patch.object(tts, "_edge_synthesize", edge):
        chunks = await collect()
    assert asyncio.get_running_loop().time() - started < 0.35
    spoken = [base64.b64decode(c.audio_base64).decode() for c in chunks]
    assert "الأولى" in spoken[0] and "التانية" in spoken[1]


@pytest.mark.asyncio
async def test_a_dropped_microsoft_voice_is_tried_again():
    used = []

    async def edge(text, voice, rate):
        used.append(voice)
        if len(used) == 1:
            raise ConnectionError("dropped")
        return b"mp3"

    with patch.object(tts, "_edge_synthesize", edge):
        chunks = await collect("جملة واحدة بس هنا.")
    assert used == ["ar-SA-HamedNeural"] * 2
    assert chunks[0].audio_base64


@pytest.mark.asyncio
async def test_text_comes_back_when_every_voice_fails():
    async def edge(*_):
        raise ConnectionError("down")

    with patch.object(tts, "_edge_synthesize", edge):
        chunks = await collect()
    assert [c.audio_base64 for c in chunks] == [None, None]
    assert " ".join(c.text for c in chunks) == TEXT


@pytest.mark.asyncio
async def test_refused_elevenlabs_is_not_called_again(engines):
    calls = []

    def refuse(request):
        calls.append(request)
        return httpx.Response(401, json={"detail": "invalid key"})

    answer_with(engines._elevenlabs, refuse)
    with patch.object(tts, "_edge_synthesize", microsoft):
        assert (await collect("جملة أولى كاملة هنا."))[0].audio_base64
        assert (await collect("جملة تانية كاملة هنا."))[0].audio_base64
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_gemini_speaks_egyptian_only(engines):
    answer_with(engines._geminis[0], lambda _: gemini_reply(b"RIFFwav"))
    with patch.object(tts, "_edge_synthesize", microsoft):
        assert base64.b64decode((await collect("جملة أولى كاملة هنا."))[0].audio_base64) == b"RIFFwav"
        assert base64.b64decode((await collect("A full sentence here.", "en"))[0].audio_base64) == b"mp3"


@pytest.mark.asyncio
async def test_bare_gemini_samples_become_a_wav(engines):
    answer_with(engines._geminis[0], lambda _: gemini_reply(b"\x00\x01" * 100))
    assert base64.b64decode((await collect("جملة أولى كاملة هنا."))[0].audio_base64).startswith(b"RIFF")


@pytest.mark.asyncio
async def test_microsoft_takes_over_from_a_slow_or_refused_gemini(engines):
    async def slow(_):
        await asyncio.sleep(5)

    with patch.object(tts, "_edge_synthesize", microsoft), patch.object(tts, "GEMINI_HEAD_START", 0.05):
        answer_with(engines._geminis[0], slow)
        started = asyncio.get_running_loop().time()
        assert base64.b64decode((await collect("جملة أولى كاملة هنا."))[0].audio_base64) == b"mp3"
        assert asyncio.get_running_loop().time() - started < 1
        answer_with(engines._geminis[0], lambda _: httpx.Response(429, text="quota"))
        assert base64.b64decode((await collect("جملة أولى كاملة هنا."))[0].audio_base64) == b"mp3"
    assert not engines._geminis[0].is_available()


@pytest.mark.asyncio
async def test_real_http_client_can_be_created(engines):
    # http2=True needs the h2 package, which was missing in production.
    await engines._elevenlabs._http().aclose()


@pytest.mark.asyncio
async def test_gemini_gets_a_question_in_one_request_and_rests_after_the_daily_limit(engines):
    calls = []

    def once(request):
        calls.append(request)
        if len(calls) == 1:
            return gemini_reply(b"RIFFwav")
        return httpx.Response(429, json={"error": {"details": [{"quotaId": "RequestsPerDayPerProject-FreeTier"}]}})

    answer_with(engines._geminis[0], once)
    with patch.object(tts, "_edge_synthesize", microsoft):
        assert len(await collect("جملة أولى كاملة هنا. وسؤال كامل بعدها؟")) == 1
        assert (await collect("جملة تانية كاملة هنا."))[0].audio_base64
    assert len(calls) == 2
    assert engines._geminis[0].paused_until - time.monotonic() > 3000


@pytest.mark.asyncio
async def test_the_second_gemini_model_steps_in_when_the_first_is_busy(engines):
    answer_with(engines._geminis[0], lambda _: httpx.Response(503, text="high demand"))
    answer_with(engines._geminis[1], lambda _: gemini_reply(b"RIFFwav"))
    assert base64.b64decode((await collect("جملة أولى كاملة هنا."))[0].audio_base64) == b"RIFFwav"


@pytest.mark.asyncio
async def test_the_egyptian_sample_needs_no_engine():
    audio, _ = await tts.generate_full_audio_from_text("أهلاً", "ar-eg")
    assert len(base64.b64decode(audio)) > 10000
