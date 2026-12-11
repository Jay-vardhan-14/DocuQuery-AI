"""Async SQLAlchemy database engine, session factory, and dependency injection."""

import asyncio
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from app.config import settings

logger = logging.getLogger(__name__)


def normalize_asyncpg_scheme(raw_url: str) -> str:
    """Ensure PostgreSQL URLs use asyncpg and encode extra '@' in passwords."""
    url_str = raw_url.strip()
    if url_str.startswith("postgres://"):
        url_str = "postgresql+asyncpg://" + url_str[len("postgres://"):]
    elif url_str.startswith("postgresql://"):
        url_str = "postgresql+asyncpg://" + url_str[len("postgresql://"):]

    if "://" in url_str:
        scheme, rest = url_str.split("://", 1)
        authority, sep, tail = rest.partition("/")
        if authority.count("@") > 1:
            userinfo, host_port = authority.rsplit("@", 1)
            user, colon, password = userinfo.partition(":")
            if colon:
                userinfo = f"{user}:{password.replace('@', '%40')}"
            url_str = f"{scheme}://{userinfo}@{host_port}{sep}{tail}"
    return url_str


def prepare_async_db_config(raw_url: str) -> tuple[str, dict]:
    """Normalize scheme, strip unsupported asyncpg params, and map sslmode/pooler."""
    url = make_url(normalize_asyncpg_scheme(raw_url))
    query = dict(url.query)
    connect_args: dict = {}

    sslmode = query.pop("sslmode", None)
    query.pop("channel_binding", None)
    pgbouncer = query.pop("pgbouncer", None)
    if sslmode:
        connect_args["ssl"] = sslmode

    # Disable prepared statement caches for PgBouncer / Supabase Supavisor poolers
    is_pooler = (
        (url.host and "pooler.supabase.com" in url.host)
        or url.port == 6543
        or str(pgbouncer).lower() == "true"
    )
    if is_pooler:
        connect_args["statement_cache_size"] = 0
        connect_args["prepared_statement_cache_size"] = 0

    cleaned_url = url.set(query=query).render_as_string(hide_password=False)
    return cleaned_url, connect_args


_db_url, _connect_args = prepare_async_db_config(settings.DATABASE_URL)
_is_serverless = bool(os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"))

# Use NullPool in serverless runtimes so short-lived functions don't exhaust DB connections.
if _is_serverless:
    engine = create_async_engine(
        _db_url,
        echo=False,
        poolclass=NullPool,
        connect_args=_connect_args,
    )
else:
    engine = create_async_engine(
        _db_url,
        echo=False,
        pool_size=20,
        max_overflow=10,
        pool_pre_ping=True,
        connect_args=_connect_args,
    )

# Async session factory
async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""
    pass


_db_initialized = False
_init_lock = asyncio.Lock()


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency that yields an async database session.

    The session is automatically closed when the request completes.
    """
    if not _db_initialized:
        await init_db()

    async with async_session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def init_db() -> None:
    """Initialize the database: ensure pgvector, tables, and default admin exist."""
    global _db_initialized
    async with _init_lock:
        if _db_initialized:
            return

        import app.models  # noqa: F401 — register all ORM tables on Base.metadata
        from app.services.auth_service import hash_password

        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL search_path TO public, extensions"))
            ext = await conn.execute(
                text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
            )
            if ext.scalar_one_or_none() is None:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.create_all)

            existing_admin = await conn.execute(
                text("SELECT 1 FROM users WHERE email = :email"),
                {"email": "admin@docuquery.ai"},
            )
            if existing_admin.scalar_one_or_none() is None:
                now = datetime.now(timezone.utc)
                await conn.execute(
                    text(
                        "INSERT INTO users "
                        "(id, email, password_hash, full_name, role, is_active, created_at, updated_at) "
                        "VALUES (:id, :email, :password_hash, :full_name, :role, :is_active, :created_at, :updated_at) "
                        "ON CONFLICT (email) DO NOTHING"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "email": "admin@docuquery.ai",
                        "password_hash": hash_password("password123"),
                        "full_name": "System Admin",
                        "role": "admin",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                )
                logger.info("Seeded default admin user (admin@docuquery.ai)")

            logger.info("Database schema and pgvector extension ensured")

        _db_initialized = True
