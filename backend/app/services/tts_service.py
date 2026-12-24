"""
Speech for the interviewer.

ElevenLabs is used when a key is set, then Gemini for Egyptian, then Microsoft
neural voices through edge-tts. Sentences are synthesized at the same time and returned in order. When
no engine works, the caller gets the text, so the browser can read it out.
"""
import asyncio
import base64
import io
import os
import re
import time
import wave
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, NamedTuple, Optional, Tuple

import edge_tts
import httpx
from dotenv import load_dotenv

from app.services.speech_text import speech_text, split_sentences

load_dotenv()

# A recording of the Gemini voice, so the sample button uses none of its quota.
EGYPTIAN_SAMPLE = Path(__file__).parent.parent / "assets" / "voice_sample_ar_eg.mp3"

# 68MRVrnQAt8vLbu0FCzw is Mamdoh and jsCqWAovK2zikIGpzIma is Tarek, both Egyptian.
ELEVENLABS_VOICES = {
    "ar-eg": os.getenv("ELEVENLABS_EGYPTIAN_VOICE_ID", "68MRVrnQAt8vLbu0FCzw"),
    "ar": os.getenv("ELEVENLABS_ARABIC_VOICE_ID", "jsCqWAovK2zikIGpzIma"),
    "en": os.getenv("ELEVENLABS_VOICE_ID", "IKne3meq5aSn9XLyUdCD"),
}

# All male, so the interviewer never changes gender. ar-EG-ShakirNeural is the
# Egyptian one, but on the live server it took 5 seconds or never answered
# (2026-12-24), while Hamed took under 1. So Shakir is only a last resort.
VOICE_PROFILES: Dict[str, Dict[str, Any]] = {
    "ar-eg": {"voices": ["ar-SA-HamedNeural", "ar-EG-ShakirNeural"], "rate": "+0%"},
    "ar": {"voices": ["ar-SA-HamedNeural", "ar-EG-ShakirNeural"], "rate": "+4%"},
    "en": {"voices": ["en-US-BrianNeural", "en-US-ChristopherNeural"], "rate": "+4%"},
}

# Gemini speaks Egyptian Arabic, which it lists as a language of its own.
# Each model has its own quota and its own busy times, so the second one steps in
# with the same voice when the first refuses.
GEMINI_TTS_MODELS = [
    os.getenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts"),
    os.getenv("GEMINI_TTS_BACKUP_MODEL", "gemini-3.8-flash-tts"),
]
GEMINI_TTS_VOICE = os.getenv("GEMINI_TTS_VOICE", "Charon")
GEMINI_TTS_TIMEOUT = 12.0
# If Gemini is not done by now, a Microsoft voice starts too and the first one ready wins.
GEMINI_HEAD_START = 6.0
# The free quota counts requests (3 a minute here), so a question goes in one piece.
GEMINI_MAX_CHARS = 400

ELEVENLABS_TIMEOUT = 5.0
EDGE_TIMEOUT = 6.0
# Then the browser reads the sentence, which beats a longer silence.
EDGE_TOTAL_TIMEOUT = 10.0
# Leave an engine alone for this long after a refusal, instead of failing on every sentence.
REFUSED_PAUSE = 600.0
BUSY_PAUSE = 60.0
DAILY_LIMIT_PAUSE = 3600.0
MAX_PARALLEL = 3


class SpeechChunk(NamedTuple):
    text: str
    audio_base64: Optional[str]  # None when no engine could speak the text


class EngineError(Exception):
    pass


class HttpEngine:
    """A paid voice API that is paused when it refuses or stalls."""

    name = ""
    timeout = 5.0

    def __init__(self, keys: List[str]):
        self.keys = keys
        self.paused_until = 0.0
        self._client: Optional[httpx.AsyncClient] = None

    def is_available(self) -> bool:
        return bool(self.keys) and time.monotonic() >= self.paused_until

    def pause(self, reason: str, seconds: float = REFUSED_PAUSE):
        if self.is_available():
            print(f"[TTS] {self.name} paused for {seconds:.0f}s: {reason}")
        self.paused_until = max(self.paused_until, time.monotonic() + seconds)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(self.timeout, connect=2.5))
        return self._client

    async def _request(self, key: str, text: str, language: str) -> httpx.Response:
        raise NotImplementedError

    def _audio(self, response: httpx.Response) -> bytes:
        return response.content

    async def synthesize(self, text: str, language: str) -> Optional[bytes]:
        """Audio, or None after pausing the engine."""
        try:
            for key in self.keys:
                res = await asyncio.wait_for(self._request(key, text, language), self.timeout)
                if res.status_code == 200:
                    audio = self._audio(res)
                    if audio:
                        return audio
                    raise EngineError("no audio in the reply")
            # The body says why: a wrong key, a plan limit or a used-up quota.
            reason = " ".join(re.findall(r'"quotaId":\s*"([^"]+)"', res.text)) or " ".join(res.text.split())[:300]
            if "PerDay" in reason:
                seconds = DAILY_LIMIT_PAUSE
            else:
                seconds = BUSY_PAUSE if res.status_code >= 429 else REFUSED_PAUSE
            self.pause(f"HTTP {res.status_code} {reason}", seconds)
        except Exception as e:
            self.pause(f"{type(e).__name__} {e}", BUSY_PAUSE)
        return None


class ElevenLabsEngine(HttpEngine):
    name = "ElevenLabs"
    timeout = ELEVENLABS_TIMEOUT

    async def _request(self, key, text, language):
        voice_id = ELEVENLABS_VOICES.get(language, ELEVENLABS_VOICES["en"])
        return await self._http().post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
            json={
                "text": text,
                "model_id": "eleven_flash_v2_5",
                "voice_settings": {"stability": 0.45, "similarity_boost": 0.85},
            },
            headers={"Accept": "audio/mpeg", "xi-api-key": key},
        )


class GeminiEngine(HttpEngine):
    timeout = GEMINI_TTS_TIMEOUT

    def __init__(self, keys: List[str], model: str = GEMINI_TTS_MODELS[0]):
        super().__init__(keys)
        self.model = model
        self.name = f"Gemini voice {model}"

    async def _request(self, key, text, language):
        return await self._http().post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
            json={
                "contents": [{"parts": [{"text": text}]}],
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": GEMINI_TTS_VOICE}}},
                },
            },
            headers={"x-goog-api-key": key},
        )

    def _audio(self, response):
        try:
            data = response.json()["candidates"][0]["content"]["parts"][0]["inlineData"]
        except (KeyError, IndexError) as e:
            raise EngineError("no audio in the reply") from e
        audio = base64.b64decode(data["data"])
        return audio if audio.startswith(b"RIFF") else pcm_to_wav(audio)


def pcm_to_wav(pcm: bytes, rate: int = 24000) -> bytes:
    """Older Gemini voices return bare 16-bit samples, which browsers cannot play."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm)
    return buffer.getvalue()


def _keys(*names: str) -> List[str]:
    return list(dict.fromkeys(k for n in names if (k := os.getenv(n, "").strip())))


# ELEVEN_API_KEY is the name used on the Render service.
_elevenlabs = ElevenLabsEngine(_keys("ELEVENLABS_API_KEY", "ELEVEN_API_KEY", "ELEVENLABS_API_KEY_FALLBACK"))
_geminis = [GeminiEngine(_keys("GOOGLE_API_KEY"), model) for model in GEMINI_TTS_MODELS]


async def _gemini_speak(text: str, language: str) -> Optional[bytes]:
    for engine in _geminis:
        if engine.is_available():
            audio = await engine.synthesize(speech_text(text, language, latin_terms=True), language)
            if audio:
                return audio
    return None


def _gemini_ready() -> bool:
    return any(engine.is_available() for engine in _geminis)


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
    if _elevenlabs.is_available():
        audio = await _elevenlabs.synthesize(speech_text(text, language, latin_terms=True), language)
        if audio:
            return audio
    if language != "ar-eg" or not _gemini_ready():
        return await _microsoft(text, language)

    gemini = asyncio.create_task(_gemini_speak(text, language))
    microsoft = None
    try:
        await asyncio.wait({gemini}, timeout=GEMINI_HEAD_START)
        if gemini.done() and gemini.result():
            return gemini.result()
        microsoft = asyncio.create_task(_microsoft(text, language))
        waiting = {microsoft} if gemini.done() else {gemini, microsoft}
        while waiting:
            done, waiting = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task.result():
                    return task.result()
        return None
    finally:
        for task in (gemini, microsoft):
            if task:
                task.cancel()


async def _microsoft(text: str, language: str) -> Optional[bytes]:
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

    text = (text or "").strip()
    whole = language == "ar-eg" and _gemini_ready() and not _elevenlabs.is_available()
    sentences = [text] if whole and 0 < len(text) <= GEMINI_MAX_CHARS else split_sentences(text)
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
    if language == "ar-eg":
        audio = None
        if _elevenlabs.is_available():
            audio = await _elevenlabs.synthesize(speech_text(text, language, latin_terms=True), language)
        audio = audio or EGYPTIAN_SAMPLE.read_bytes()
    else:
        audio = await _synthesize(text, language) if text and text.strip() else None
    return (base64.b64encode(audio).decode("ascii"), len(text)) if audio else ("", 0)
