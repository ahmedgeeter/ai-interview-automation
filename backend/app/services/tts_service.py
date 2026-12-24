"""
Speech for the interviewer.

ElevenLabs is used when a key is set, then Microsoft neural voices through
edge-tts. Sentences are synthesized at the same time and returned in order. When
no engine works, the caller gets the text, so the browser can read it out.
"""
import asyncio
import base64
import os
import time
from typing import Any, AsyncGenerator, Dict, List, NamedTuple, Optional, Tuple

import edge_tts
import httpx
from dotenv import load_dotenv

from app.services.speech_text import speech_text, split_sentences

load_dotenv()

# 68MRVrnQAt8vLbu0FCzw is Mamdoh and jsCqWAovK2zikIGpzIma is Tarek, both Egyptian.
ELEVENLABS_VOICES = {
    "ar-eg": os.getenv("ELEVENLABS_EGYPTIAN_VOICE_ID", "68MRVrnQAt8vLbu0FCzw"),
    "ar": os.getenv("ELEVENLABS_ARABIC_VOICE_ID", "jsCqWAovK2zikIGpzIma"),
    "en": os.getenv("ELEVENLABS_VOICE_ID", "IKne3meq5aSn9XLyUdCD"),
}

# All male, so the interviewer never changes gender. Egyptian uses an Egyptian
# voice first: a Saudi voice reads the same words with a Gulf accent.
VOICE_PROFILES: Dict[str, Dict[str, Any]] = {
    "ar-eg": {"voices": ["ar-EG-ShakirNeural", "ar-SA-HamedNeural"], "rate": "+0%"},
    "ar": {"voices": ["ar-SA-HamedNeural", "ar-EG-ShakirNeural"], "rate": "+4%"},
    "en": {"voices": ["en-US-BrianNeural", "en-US-ChristopherNeural"], "rate": "+4%"},
}

ELEVENLABS_TIMEOUT = 5.0
EDGE_TIMEOUT = 6.0
# Then the browser reads the sentence, which beats a longer silence.
EDGE_TOTAL_TIMEOUT = 10.0
# Leave ElevenLabs alone for this long after a refusal, instead of failing on every sentence.
ELEVENLABS_COOLDOWN = 600.0
MAX_PARALLEL = 3


class SpeechChunk(NamedTuple):
    text: str
    audio_base64: Optional[str]  # None when no engine could speak the text


class ElevenLabsError(Exception):
    pass


class ElevenLabsProvider:
    def __init__(self):
        # ELEVEN_API_KEY is the name used on the Render service.
        names = ("ELEVENLABS_API_KEY", "ELEVEN_API_KEY", "ELEVENLABS_API_KEY_FALLBACK")
        self.keys: List[str] = list(dict.fromkeys(k for n in names if (k := os.getenv(n, "").strip())))
        self.paused_until = 0.0
        self._client: Optional[httpx.AsyncClient] = None

    def is_available(self) -> bool:
        return bool(self.keys) and time.monotonic() >= self.paused_until

    def pause(self, reason: str, seconds: float = ELEVENLABS_COOLDOWN):
        if self.is_available():
            print(f"[TTS] ElevenLabs paused for {seconds:.0f}s: {reason}")
        self.paused_until = max(self.paused_until, time.monotonic() + seconds)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(ELEVENLABS_TIMEOUT, connect=2.5))
        return self._client

    async def synthesize(self, text: str, language: str) -> bytes:
        voice_id = ELEVENLABS_VOICES.get(language, ELEVENLABS_VOICES["en"])
        body = {
            "text": text,
            "model_id": "eleven_flash_v2_5",
            "voice_settings": {"stability": 0.45, "similarity_boost": 0.85},
        }
        status = None
        for key in list(self.keys):
            res = await self._http().post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
                json=body,
                headers={"Accept": "audio/mpeg", "xi-api-key": key},
            )
            if res.status_code == 200 and res.content:
                return res.content
            status = res.status_code
        # 401, 402 and 429 mean the key, the plan or the quota. None of them passes by the next sentence.
        self.pause(f"HTTP {status}")
        raise ElevenLabsError(f"HTTP {status}")


_eleven_provider = ElevenLabsProvider()


async def _edge_synthesize(text: str, voice: str, rate: str) -> bytes:
    audio = b""
    async for part in edge_tts.Communicate(text, voice, rate=rate).stream():
        if part["type"] == "audio":
            audio += part["data"]
    if not audio:
        raise RuntimeError("no audio returned")
    return audio


async def _synthesize(text: str, language: str) -> Optional[bytes]:
    """Audio for one sentence from the first engine that works."""
    if _eleven_provider.is_available():
        try:
            return await asyncio.wait_for(
                _eleven_provider.synthesize(speech_text(text, language, latin_terms=True), language),
                ELEVENLABS_TIMEOUT,
            )
        except ElevenLabsError:
            pass
        except Exception as e:
            _eleven_provider.pause(type(e).__name__, seconds=60.0)

    profile = VOICE_PROFILES.get(language, VOICE_PROFILES["en"])
    spoken = speech_text(text, language)
    first, *others = profile["voices"]
    deadline = time.monotonic() + EDGE_TOTAL_TIMEOUT
    # The first voice gets a second try: many failures are a dropped connection.
    for voice in (first, first, *others):
        time_left = deadline - time.monotonic()
        if time_left <= 0:
            break
        try:
            return await asyncio.wait_for(
                _edge_synthesize(spoken, voice, profile["rate"]), min(EDGE_TIMEOUT, time_left)
            )
        except Exception as e:
            print(f"[TTS] {voice} failed: {type(e).__name__} {e}")
    return None


async def stream_speech(text: str, language: str = "en") -> AsyncGenerator[SpeechChunk, None]:
    """Yield the sentences in order, each as soon as it and those before it are ready."""
    slots = asyncio.Semaphore(MAX_PARALLEL)

    async def speak(sentence: str) -> Optional[bytes]:
        async with slots:
            return await _synthesize(sentence, language)

    sentences = split_sentences(text or "")
    tasks = [asyncio.create_task(speak(s)) for s in sentences]
    try:
        for sentence, task in zip(sentences, tasks):
            audio = await task
            yield SpeechChunk(sentence, base64.b64encode(audio).decode("ascii") if audio else None)
    finally:
        for task in tasks:
            task.cancel()


async def generate_full_audio_from_text(text: str, language: str = "en") -> Tuple[str, int]:
    """One audio clip for the voice sample button."""
    audio = await _synthesize(text, language) if text and text.strip() else None
    return (base64.b64encode(audio).decode("ascii"), len(text)) if audio else ("", 0)
