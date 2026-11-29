from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
import app.models  # noqa: F401 - registers models with Base metadata
from app.services.discovery.providers import reset_provider_cooldowns

# Browsers send Origin on every state-changing request; the API now rejects
# unsafe requests without it, so the test clients behave like the frontend.
FRONTEND_ORIGIN = "http://localhost:3000"
FRONTEND_HEADERS = {"Origin": FRONTEND_ORIGIN}


@pytest.fixture
def upload_dir(tmp_path: Path) -> Path:
    return tmp_path / "uploads"


@pytest.fixture
def test_settings(tmp_path: Path, upload_dir: Path) -> Settings:
    return Settings(
        _env_file=None,
        app_environment="test",
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        cors_origins=["http://localhost:3000"],
        document_upload_dir=upload_dir,
        document_max_upload_bytes=1024 * 1024,
        document_chunk_size=256,
        document_chunk_overlap=32,
        document_ingestion_backend="legacy",
        embedding_enabled=False,
        chat_title_llm_enabled=False,
        google_client_id="test-google-client",
        google_client_secret="test-google-secret",
        ingestion_mode="inline",
        worker_enabled=False,
        rate_limit_enabled=False,
    )


@pytest.fixture
def db_engine(test_settings: Settings) -> Generator[Engine, None, None]:
    engine = create_db_engine(test_settings.database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_session_factory(db_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(db_engine)


@pytest.fixture
def db_session(
    db_session_factory: sessionmaker[Session],
) -> Generator[Session, None, None]:
    with db_session_factory() as session:
        yield session


@pytest.fixture
def test_app(test_settings: Settings) -> Generator[FastAPI, None, None]:
    application = create_app(test_settings)
    Base.metadata.create_all(application.state.db_engine)
    try:
        yield application
    finally:
        Base.metadata.drop_all(application.state.db_engine)


@pytest.fixture
def client(test_app: FastAPI) -> Generator[TestClient, None, None]:
    with TestClient(test_app, headers=FRONTEND_HEADERS) as test_client:
        registered = test_client.post("/api/v1/auth/register", json={
            "name": "Test Researcher", "email": "researcher@example.com", "password": "test-password-123",
        })
        assert registered.status_code == 201
        logged_in = test_client.post("/api/v1/auth/login", json={
            "email": "researcher@example.com", "password": "test-password-123",
        })
        assert logged_in.status_code == 200
        yield test_client


@pytest.fixture
def anonymous_client(test_app: FastAPI) -> Generator[TestClient, None, None]:
    with TestClient(test_app, headers=FRONTEND_HEADERS) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def _fresh_provider_cooldowns() -> Generator[None, None, None]:
    """Each test starts with no search provider marked as busy."""
    reset_provider_cooldowns()
    yield
    reset_provider_cooldowns()
