"""Turns interview text into text that a voice can read well."""
import re
from typing import List

# How Egyptian engineers say common English terms. The Microsoft Arabic voices
# read Latin letters badly in the middle of an Arabic sentence, so they get these.
SPOKEN_TERMS = {
    "API": "إيه بي آي", "APIs": "إيه بي آيز", "REST": "ريست", "GraphQL": "جراف كيو إل",
    "SQL": "إس كيو إل", "NoSQL": "نو إس كيو إل", "PostgreSQL": "بوستجريس", "Postgres": "بوستجريس",
    "MySQL": "ماي إس كيو إل", "MongoDB": "مونجو دي بي", "Redis": "ريديس", "Kafka": "كافكا",
    "RabbitMQ": "رابت إم كيو", "Docker": "دوكر", "Kubernetes": "كوبرنيتس", "AWS": "إيه دبليو إس",
    "CI/CD": "سي آي سي دي", "Git": "جيت", "Python": "بايثون", "JavaScript": "جافا سكريبت",
    "TypeScript": "تايب سكريبت", "React": "رياكت", "Next.js": "نكست جي إس", "Node.js": "نود جي إس",
    "FastAPI": "فاست إيه بي آي", "Django": "جانجو", "PyTorch": "باي تورش", "TensorFlow": "تنسور فلو",
    "LangChain": "لانج تشين", "LangGraph": "لانج جراف",
    "AI": "إيه آي", "ML": "إم إل", "LLM": "إل إل إم", "LLMs": "إل إل إمز", "RAG": "راج", "GPU": "جي بي يو",
    "CPU": "سي بي يو", "RAM": "رام", "P99": "بي تسعة وتسعين", "P95": "بي خمسة وتسعين",
    "embedding": "إمبدنج", "embeddings": "إمبدنجز", "token": "توكن", "tokens": "توكنز", "prompt": "برومبت",
    "model": "موديل", "models": "موديلز", "training": "تريننج", "inference": "إنفرنس", "dataset": "داتا سيت",
    "fine-tuning": "فاين تيوننج", "overfitting": "أوفر فيتنج", "hallucination": "هالوسينيشن",
    "vector database": "فيكتور داتا بيز", "pipeline": "بايب لاين", "batch": "باتش",
    "cache": "كاش", "caching": "كاشنج", "cache invalidation": "كاش إنفاليديشن", "database": "داتا بيز",
    "index": "إندكس", "indexes": "إندكسز", "query": "كويري", "queries": "كويريز", "transaction": "ترانزاكشن",
    "deadlock": "ديد لوك", "lock": "لوك", "race condition": "ريس كونديشن", "latency": "ليتنسي",
    "throughput": "ثروبوت", "bottleneck": "بوتل نيك", "bottlenecks": "بوتل نكس", "timeout": "تايم أوت",
    "retry": "ريتراي", "retries": "ريترايز", "queue": "كيو", "traffic": "ترافيك", "load balancer": "لود بالانسر",
    "scale": "سكيل", "scaling": "سكيلنج", "concurrency": "كونكرنسي", "consistency": "كونسيستنسي",
    "microservices": "مايكرو سيرفسز", "microservice": "مايكرو سيرفس", "monolith": "مونوليث",
    "service": "سيرفس", "services": "سيرفسز", "server": "سيرفر", "servers": "سيرفرز", "client": "كلاينت",
    "circuit breaker": "سيركت بريكر", "backpressure": "باك بريشر", "rate limiting": "ريت ليميتنج",
    "architecture": "أركيتكتشر", "design": "ديزاين", "system design": "سيستم ديزاين", "trade-off": "تريد أوف",
    "trade-offs": "تريد أوفس", "framework": "فريمورك", "frontend": "فرونت إند", "backend": "باك إند",
    "component": "كومبوننت", "state": "ستيت", "hook": "هوك", "hooks": "هوكس", "rendering": "رندرنج",
    "deploy": "ديبلوي", "deployment": "ديبلويمنت", "production": "برودكشن", "staging": "ستيدجنج",
    "container": "كونتينر", "containers": "كونتينرز", "cluster": "كلاستر", "monitoring": "مونيتورنج",
    "log": "لوج", "logs": "لوجز", "bug": "باج", "bugs": "باجز", "debug": "ديباج", "debugging": "ديباجنج",
    "test": "تيست", "tests": "تيستس", "testing": "تيستنج", "unit test": "يونت تيست", "code review": "كود ريفيو",
    "code": "كود", "feature": "فيتشر", "release": "ريليز", "rollback": "رول باك", "memory": "ميموري",
    "memory leak": "ميموري ليك", "thread": "ثريد", "threads": "ثريدز", "async": "أسينك", "event": "إيفنت",
    "stream": "ستريم", "streaming": "ستريمنج", "schema": "سكيما", "migration": "ميجريشن", "backup": "باك أب",
    "replication": "ربليكيشن", "replica": "ربليكا", "sharding": "شاردنج", "partition": "بارتيشن",
    "security": "سيكيوريتي", "authentication": "أوثنتيكيشن", "session": "سيشن", "request": "ريكوست",
    "requests": "ريكوستس", "response": "ريسبونس", "endpoint": "إند بوينت", "webhook": "ويب هوك",
    "project": "بروجكت", "team": "تيم", "deadline": "ديدلاين", "feedback": "فيدباك", "senior": "سينيور",
    "junior": "جونيور", "data": "داتا", "system": "سيستم", "performance": "بيرفورمانس", "error": "إيرور",
}
_BY_LOWER = {term.lower(): spoken for term, spoken in SPOKEN_TERMS.items()}
_TERMS = re.compile(
    r"(?<![A-Za-z0-9])(" + "|".join(sorted(map(re.escape, SPOKEN_TERMS), key=len, reverse=True)) + r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)
# "الـ cache" is read as two words with a gap. The article has to touch its word.
_ARTICLE = re.compile(r"(?<![\u0621-\u064A])([وفبلك]?(?:ال|ل))ـ+\s*(?=[\u0621-\u064A])")


def speech_text(text: str, language: str, latin_terms: bool = False) -> str:
    """
    Text for the voice. The screen keeps the original.

    With latin_terms, English terms stay in English for voices that speak both.
    """
    spoken = re.sub(r"[*_#`]+", "", text)
    if language in ("ar", "ar-eg"):
        if not latin_terms:
            spoken = _TERMS.sub(lambda m: _BY_LOWER[m.group(1).lower()], spoken)
        spoken = _ARTICLE.sub(r"\1", spoken)
        spoken = spoken.replace("ـ", "")
    return re.sub(r"\s+", " ", spoken).strip()


def split_sentences(text: str, max_length: int = 220) -> List[str]:
    """
    Split at sentence ends only.

    Cutting at a comma makes the voice restart its tone in mid-sentence, so that
    is done only for a sentence too long to wait for.
    """
    chunks: List[str] = []
    for sentence in re.split(r"(?<=[.!?؟])\s+|\n+", text.strip()):
        sentence = sentence.strip()
        if len(sentence) <= max_length:
            parts = [sentence]
        else:
            parts, buffer = [], ""
            for piece in re.split(r"(?<=[،,;؛:])\s+", sentence):
                if buffer and len(buffer) + len(piece) > max_length:
                    parts.append(buffer)
                    buffer = piece
                else:
                    buffer = f"{buffer} {piece}".strip()
            parts.append(buffer)
        for part in parts:
            # A very short opener ("حلو.") sounds better joined to what follows.
            if chunks and len(chunks[-1]) < 12:
                chunks[-1] = f"{chunks[-1]} {part}".strip()
            elif part:
                chunks.append(part)
    return chunks
