from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, ForeignKey, Integer, JSON, String, Text, TypeDecorator
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class DataHora(TypeDecorator):
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return value

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class Base(DeclarativeBase):
    pass


class Relato(Base):
    __tablename__ = "relatos"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    chat_id: Mapped[str] = mapped_column(String(128), index=True)
    status: Mapped[str] = mapped_column(String(40), index=True)
    texto_bruto: Mapped[str] = mapped_column(Text, default="")
    arquivo_bruto: Mapped[str | None] = mapped_column(String(255))
    linha: Mapped[str | None] = mapped_column(String(32))
    local: Mapped[str | None] = mapped_column(String(240))
    problema: Mapped[str | None] = mapped_column(Text)
    urgencia: Mapped[str | None] = mapped_column(String(16))
    confianca: Mapped[float | None] = mapped_column(Float)
    descricao_foto: Mapped[str | None] = mapped_column(Text)
    route_id: Mapped[str | None] = mapped_column(String(64))
    stop_id: Mapped[str | None] = mapped_column(String(64))
    cluster_id: Mapped[str | None] = mapped_column(String(64))
    severidade: Mapped[str | None] = mapped_column(String(16))
    diagnostico: Mapped[dict | None] = mapped_column(JSON)
    parecer_auditor: Mapped[str | None] = mapped_column(Text)
    acao_proposta: Mapped[str | None] = mapped_column(String(64))
    acao_justificativa: Mapped[str | None] = mapped_column(Text)
    n_relatos_cluster: Mapped[int | None] = mapped_column(Integer)
    criado_em: Mapped[datetime] = mapped_column(DataHora)
    atualizado_em: Mapped[datetime] = mapped_column(DataHora)


class Mensagem(Base):
    __tablename__ = "mensagens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    relato_id: Mapped[str] = mapped_column(ForeignKey("relatos.id"), index=True)
    chat_id: Mapped[str] = mapped_column(String(128), index=True)
    waha_id: Mapped[str | None] = mapped_column(String(256), unique=True)
    ordem: Mapped[int] = mapped_column(Integer, nullable=False)
    tipo: Mapped[str] = mapped_column(String(24))
    texto: Mapped[str] = mapped_column(Text, default="")
    arquivo: Mapped[str | None] = mapped_column(String(255))
    mime: Mapped[str | None] = mapped_column(String(64))
    resumo: Mapped[dict | None] = mapped_column(JSON)
    criado_em: Mapped[datetime] = mapped_column(DataHora)


class DecisaoRegistro(Base):
    __tablename__ = "decisoes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    relato_id: Mapped[str] = mapped_column(ForeignKey("relatos.id"), index=True)
    operador: Mapped[str] = mapped_column(String(64))
    decisao: Mapped[str] = mapped_column(String(16))
    comentario: Mapped[str] = mapped_column(Text, default="")
    acao_proposta: Mapped[str | None] = mapped_column(String(64))
    acao_final: Mapped[str | None] = mapped_column(String(64))
    criado_em: Mapped[datetime] = mapped_column(DataHora)


class Insight(Base):
    __tablename__ = "insights"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    texto: Mapped[str] = mapped_column(Text)
    evidencias: Mapped[dict | None] = mapped_column(JSON)
    criado_em: Mapped[datetime] = mapped_column(DataHora)
