import asyncio
import base64
from unittest.mock import patch

import httpx
import pytest

from app.services import tts_service as tts

TEXT = "الجملة الأولى طويلة شوية. الجملة التانية هنا برضه."


@pytest.fixture(autouse=True)
def no_elevenlabs():
    provider = tts.ElevenLabsProvider()
    provider.keys = []
    with patch.object(tts, "_eleven_provider", provider):
        yield provider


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
async def test_egyptian_uses_the_egyptian_voice_and_retries_it():
    used = []

    async def edge(text, voice, rate):
        used.append(voice)
        if len(used) == 1:
            raise ConnectionError("dropped")
        return b"mp3"

    with patch.object(tts, "_edge_synthesize", edge):
        chunks = await collect("جملة واحدة بس هنا.")
    assert used == ["ar-EG-ShakirNeural"] * 2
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
async def test_refused_elevenlabs_is_not_called_again(no_elevenlabs):
    calls = []

    def refuse(request):
        calls.append(request)
        return httpx.Response(402)

    async def edge(*_):
        return b"mp3"

    no_elevenlabs.keys = ["k"]
    no_elevenlabs._client = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    with patch.object(tts, "_edge_synthesize", edge):
        assert (await collect("جملة أولى كاملة هنا."))[0].audio_base64
        assert (await collect("جملة تانية كاملة هنا."))[0].audio_base64
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_real_elevenlabs_client_can_be_created(no_elevenlabs):
    # http2=True needs the h2 package, which was missing in production.
    assert no_elevenlabs._http()
    await no_elevenlabs._http().aclose()
