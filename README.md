# AutoHire

An AI technical interviewer that works by voice or text, in English and Egyptian Arabic. It asks questions, follows up on the answers and scores the interview at the end. This is an independent project and a deployed demo, not a product used for real hiring.

**[Open the demo](https://ai-automation-interview.vercel.app/)**. The backend runs on free hosting, so the first load can take up to a minute.

## Problem

Practice interviews with fixed question lists do not react to what the candidate says, and few of them support Egyptian Arabic, where engineers mix Arabic sentences with English technical terms. AutoHire tests whether an LLM can run that kind of conversation in real time.

## Architecture

```mermaid
flowchart LR
    U[Candidate] -->|speech or text| F[Next.js frontend]
    F <-->|WebSocket: text and audio| B[FastAPI backend]
    B --> G[LangGraph interviewer]
    R[Web search for the role] --> G
    G --> L{Model}
    L -->|first| Q[Groq]
    L -->|if Groq fails| M[Gemini]
    G --> T[Text to speech]
    T --> B
    B -->|interview ends| E[Scoring task]
    E --> D[(PostgreSQL or SQLite)]
    E -->|scorecard| F
```

- **Turn handling.** Text is streamed as it is written, with audio in chunks. When the candidate interrupts, the running answer is cancelled before the next one starts. Each reply carries a turn number, so late audio from an older question is dropped, and a dropped connection picks up where it stopped.
- **Egyptian Arabic.** The prompt sets a spoken Egyptian register, and a question that slips into formal Arabic is rewritten once. English terms stay in Latin letters on screen and are spelled the way they are said for the Edge voices.
- **Questions for the role.** A web search at the start gives the model current topics for the job title and the uploaded CV.
- **Deliberate mistake.** One question contains a wrong technical claim, to see whether the candidate corrects it.
- **Scoring.** A Celery worker scores the transcript when Redis is configured. Otherwise the API does it in the background. The result is checked against a Pydantic schema, and an invalid one is sent to the next model.
- **Limits.** Requests are limited per IP, answers are cut at 2,000 characters, and uploads must be real PDF, DOCX or text files.

## Tech stack

| Part | Tools |
|---|---|
| Backend | Python 3.11, FastAPI, WebSockets, LangGraph, SQLAlchemy, Celery, Redis |
| Frontend | Next.js 16, React 19, TypeScript, browser speech recognition |
| Models | Groq (`openai/gpt-oss-120b`, then `openai/gpt-oss-20b`), Google Gemini |
| Voice | ElevenLabs when a key is set, then Gemini for Egyptian Arabic, then Edge TTS, then the browser's own voice |
| Delivery | Docker Compose, GitHub Actions, Vercel (frontend), Render (backend) |

## Run it

Backend, with Python 3.11 or newer:

```bash
git clone https://github.com/ahmedgeeter/ai-interview-automation.git
cd ai-interview-automation/backend
python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

Create `backend/.env` with at least one model key. Without `POSTGRES_URL` the app uses SQLite.

```env
GROQ_API_KEY=your_groq_api_key
GOOGLE_API_KEY=your_gemini_api_key
USE_SQLITE=true
```

```bash
uvicorn app.main:app --port 8000 --reload
```

Frontend, with Node.js 20 or newer:

```bash
cd frontend
npm install
echo "NEXT_PUBLIC_API_URL=http://localhost:8000" > .env.local
echo "NEXT_PUBLIC_WS_URL=ws://localhost:8000" >> .env.local
npm run dev
```

Open `http://localhost:3000`. To run everything with PostgreSQL, Redis and the Celery worker, copy `backend/.env.example` to `backend/.env`, fill in the keys and use `docker compose up --build`.

## Tests

```bash
cd backend
pytest
```

The tests replace the models with fakes, so they need no API keys.

`python -m evals.eval_injection` scores the prompt injection check on a small hand-written set of English and Arabic messages, and lists what it misses.

## Limitations

- The scores have not been compared with human interviewers, so they are practice feedback and not a hiring decision.
- Speech recognition comes from the browser. It works best in Chrome and makes mistakes on English terms inside Arabic speech.
- Response time has not been benchmarked.
- The tab-switch check is a simple signal. It does not prove cheating.
- A live interview is held in the memory of one backend process, so a restart ends it.

## Next

1. Compare the scores with ratings from human reviewers on the same transcripts.
2. Measure time to the first spoken word and speech recognition errors in Egyptian Arabic.
3. Resume an interview after a backend restart.
