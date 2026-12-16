"""Isola os testes do .env real: sem credenciais, sem rede e sem o banco de verdade."""

import os

import pytest

from app.core.config import Settings

Settings.model_config["env_file"] = None
for _name in Settings.model_fields:
    os.environ.pop(_name.upper(), None)
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
os.environ["DATABASE_URL"] = (
    TEST_DATABASE_URL or "postgresql+psycopg://test:test@127.0.0.1:1/inexistente"
)
os.environ["ALLOWED_HOSTS"] = "testserver,localhost"
os.environ["LLM_PROVIDER"] = "disabled"


@pytest.fixture(autouse=True)
def _fresh_config():
    from app.core import runtime_config
    from app.core.config import get_settings

    get_settings.cache_clear()
    runtime_config.invalidate_config()
    runtime_config._last_overrides = {}
    yield
    get_settings.cache_clear()
    runtime_config.invalidate_config()


@pytest.fixture
def db():
    """Banco Postgres limpo. Exige TEST_DATABASE_URL apontando para um banco descartável."""
    if not TEST_DATABASE_URL:
        pytest.skip("defina TEST_DATABASE_URL para rodar os testes de integração")
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text

    from app.core.database import SessionLocal, engine
    from app.models import Base

    assert "test" in (engine.url.database or ""), "o nome do banco de teste deve conter 'test'"
    command.upgrade(Config("alembic.ini"), "head")

    def clean():
        with engine.begin() as conn:
            tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
            conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))

    clean()
    session = SessionLocal()
    yield session
    session.close()
    clean()
