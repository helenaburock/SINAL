from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DecisaoNome = Literal["aprovar", "editar", "rejeitar"]


class DenunciaIn(BaseModel):
    chat_id: str
    texto: str


class DenunciaPatch(BaseModel):
    status: str | None = None
    route_id: str | None = None
    stop_id: str | None = None
    cluster_id: str | None = None


class RelatoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    chat_id: str
    status: str
    texto_bruto: str
    linha: str | None = None
    local: str | None = None
    problema: str | None = None
    urgencia: str | None = None
    confianca: float | None = None
    descricao_foto: str | None = None
    route_id: str | None = None
    stop_id: str | None = None
    cluster_id: str | None = None
    severidade: str | None = None
    diagnostico: dict | None = None
    parecer_auditor: str | None = None
    acao_proposta: str | None = None
    acao_justificativa: str | None = None
    n_relatos_cluster: int | None = None
    criado_em: datetime
    atualizado_em: datetime


class MensagemOut(BaseModel):
    id: str
    papel: Literal["cidadao", "sinal"]
    tipo: str
    texto: str
    midia_url: str | None = None
    mime: str | None = None
    resumo: dict | None = None
    criado_em: datetime


class DecisaoIn(BaseModel):
    decisao: DecisaoNome
    comentario: str = ""
    acao_final: str | None = None


class DecisaoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    relato_id: str
    operador: str
    decisao: str
    comentario: str
    acao_proposta: str | None = None
    acao_final: str | None = None
    criado_em: datetime


class InsightOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    texto: str
    evidencias: dict | None = None
    criado_em: datetime


class AudioIn(BaseModel):
    mime: str = "audio/webm"
    data: str


class PerguntaIn(BaseModel):
    pergunta: str = ""
    linha: str | None = None
    local: str | None = None
    audio: AudioIn | None = None

    @model_validator(mode="after")
    def tem_pergunta_ou_audio(self):
        if len(self.pergunta.strip()) < 2 and self.audio is None:
            raise ValueError("Escreva a pergunta ou grave um áudio.")
        if len(self.pergunta) > 500:
            raise ValueError("A pergunta passou de 500 caracteres.")
        return self


class OnibusOut(BaseModel):
    resposta: str
    transcricao: str = ""
    linha: str | None = None
    local: str | None = None
    chegadas: list[dict] = Field(default_factory=list)
    problemas: list[dict] = Field(default_factory=list)
    fontes: list[str] = Field(default_factory=list)
    evidencias: dict = Field(default_factory=dict)


class ConversaOut(BaseModel):
    chat_id: str | None = None
    duplicada: bool = False
    ignorado: bool = False
    relato: RelatoOut | None = None
    mensagens: list[MensagemOut] = Field(default_factory=list)
