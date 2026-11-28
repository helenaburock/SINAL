from pathlib import Path

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from rest_api.config import Settings
from rest_api.models import Base

engine = None
SessionLocal = None


def init_db(settings: Settings) -> None:
    global engine, SessionLocal
    kwargs: dict = {}
    if settings.database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in settings.database_url:
            kwargs["poolclass"] = StaticPool
    engine = create_engine(settings.database_url, **kwargs)
    if settings.database_url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _chaves_estrangeiras(dbapi_conn, _conexao):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    Path(settings.midia_dir).mkdir(parents=True, exist_ok=True)
    if settings.database_url.startswith("sqlite:///") and ":memory:" not in settings.database_url:
        Path(settings.database_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(engine)
    _garantir_colunas(engine)


def _garantir_colunas(ativo) -> None:
    inspetor = inspect(ativo)
    if not inspetor.has_table("relatos"):
        return
    atuais = {coluna["name"] for coluna in inspetor.get_columns("relatos")}
    novas = {
        "severidade": "VARCHAR(16)",
        "diagnostico": "TEXT",
        "parecer_auditor": "TEXT",
        "acao_proposta": "VARCHAR(64)",
        "acao_justificativa": "TEXT",
        "n_relatos_cluster": "INTEGER",
    }
    with ativo.begin() as conexao:
        for nome, tipo in novas.items():
            if nome not in atuais:
                conexao.execute(text(f"ALTER TABLE relatos ADD COLUMN {nome} {tipo}"))


def obter_engine():
    if engine is None:
        raise RuntimeError("Banco ainda não iniciado")
    return engine


def obter_sessao():
    if SessionLocal is None:
        raise RuntimeError("Banco ainda não iniciado")
    return SessionLocal()
