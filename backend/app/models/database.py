import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

# Base URL from environment
RAW_URL = os.getenv("POSTGRES_URL", "").strip()

# Normalize URL for asyncpg
def get_async_url(url: str) -> str:
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+asyncpg://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    elif not url.startswith("postgresql+asyncpg://"):
        url = "postgresql+asyncpg://" + url.split("://", 1)[-1]
    
    # Strip incompatible sslmode from query string if present for asyncpg
    if "?" in url:
        base, query = url.split("?", 1)
        # asyncpg rejects libpq-only options (sslmode, channel_binding); SSL is set via connect_args.
        drop = ("sslmode=", "ssl=", "channel_binding=")
        params = [p for p in query.split("&") if not p.startswith(drop)]
        url = base + ("?" + "&".join(params) if params else "")
    return url

# Normalize URL for synchronous psycopg2 (used by Celery worker)
def get_sync_url(url: str) -> str:
    if "postgresql+asyncpg://" in url:
        url = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    elif url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    return url

# The "postgres" host only resolves inside docker-compose, which sets DOCKER_CONTAINER.
unreachable_compose_host = "@postgres:5432" in RAW_URL and not os.getenv("DOCKER_CONTAINER")

# Auto-detect SQLite fallback if running locally or in tests
if RAW_URL and "sqlite" in RAW_URL:
    if "sqlite+aiosqlite://" in RAW_URL:
        ASYNC_POSTGRES_URL = RAW_URL
        SYNC_POSTGRES_URL = RAW_URL.replace("sqlite+aiosqlite://", "sqlite://")
    else:
        ASYNC_POSTGRES_URL = RAW_URL.replace("sqlite://", "sqlite+aiosqlite://")
        SYNC_POSTGRES_URL = RAW_URL
elif not RAW_URL or os.getenv("USE_SQLITE", "").lower() in ("true", "1") or unreachable_compose_host:
    ASYNC_POSTGRES_URL = "sqlite+aiosqlite:///./autohire.db"
    SYNC_POSTGRES_URL = "sqlite:///./autohire.db"
else:
    ASYNC_POSTGRES_URL = get_async_url(RAW_URL)
    SYNC_POSTGRES_URL = get_sync_url(RAW_URL)

connect_args = {}
if "postgresql+asyncpg://" in ASYNC_POSTGRES_URL:
    connect_args["timeout"] = 5.0
    if not any(h in ASYNC_POSTGRES_URL for h in ["localhost", "127.0.0.1", "postgres:5432"]):
        connect_args["ssl"] = True

engine = create_async_engine(
    ASYNC_POSTGRES_URL,
    echo=False,
    future=True,
    pool_pre_ping=True,
    connect_args=connect_args
)

async_session_maker = sessionmaker(
    engine, class_=AsyncSession, expire_on_commit=False
)

# Synchronous engine for Celery background tasks or thread executor
try:
    sync_engine = create_engine(
        SYNC_POSTGRES_URL,
        echo=False,
        pool_pre_ping=True
    )
    sync_session_maker = sessionmaker(
        sync_engine, expire_on_commit=False
    )
except Exception:
    sync_engine = None
    sync_session_maker = None

def fallback_to_sqlite():
    """Dynamically swap engine and session makers to local SQLite if PostgreSQL fails."""
    global engine, async_session_maker, sync_engine, sync_session_maker, ASYNC_POSTGRES_URL, SYNC_POSTGRES_URL
    ASYNC_POSTGRES_URL = "sqlite+aiosqlite:///./autohire.db"
    SYNC_POSTGRES_URL = "sqlite:///./autohire.db"
    engine = create_async_engine(
        ASYNC_POSTGRES_URL,
        echo=False,
        future=True,
        pool_pre_ping=True
    )
    async_session_maker = sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    try:
        sync_engine = create_engine(
            SYNC_POSTGRES_URL,
            echo=False,
            pool_pre_ping=True
        )
        sync_session_maker = sessionmaker(
            sync_engine, expire_on_commit=False
        )
    except Exception:
        sync_engine = None
        sync_session_maker = None

async def get_db():
    global engine, async_session_maker
    if async_session_maker is None:
        fallback_to_sqlite()

    try:
        session = async_session_maker()
    except Exception as e:
        print(f"[Database Error] Primary DB session creation failed: {e}. Activating SQLite fallback.")
        fallback_to_sqlite()
        session = async_session_maker()

    async with session:
        yield session


def add_missing_columns(conn, metadata):
    """
    Add nullable columns that the models have and an older database lacks.

    create_all only creates missing tables. Without this, a new column makes every
    insert into an existing table fail. Nothing is changed or dropped.
    """
    inspector = inspect(conn)
    quote = conn.dialect.identifier_preparer.quote
    for table in metadata.sorted_tables:
        existing = {c["name"] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name not in existing and column.nullable:
                kind = column.type.compile(conn.dialect)
                conn.execute(text(f"ALTER TABLE {quote(table.name)} ADD COLUMN {quote(column.name)} {kind}"))
                print(f"[DB] Added column {table.name}.{column.name}")
