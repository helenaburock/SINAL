"""API da denúncia.

Rode a partir de backend/:

    uvicorn rest_api.main:app --reload --port 8000

O simulador fica em http://127.0.0.1:8000/simulador
O agente dos ônibus fica em http://127.0.0.1:8000/onibus
A telemetria da frota fica em http://127.0.0.1:8000/telemetria
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session

from rest_api.agente_onibus import ServicoOnibus
from rest_api.agentes import Agentes
from rest_api.config import Settings
from rest_api.db import init_db, obter_sessao
from rest_api.entrada import EntradaInvalida, decodificar_audio, interpretar, sniff_audio, validar_chat_id
from rest_api.schemas import (
    ConversaOut,
    DecisaoIn,
    DecisaoOut,
    DenunciaIn,
    DenunciaPatch,
    InsightOut,
    OnibusOut,
    PerguntaIn,
    RelatoOut,
)
from rest_api.servico import (
    NaoEncontrado,
    aplicar_decisao,
    atualizar_denuncia,
    criar_direto,
    gerar_insight,
    ler_midia,
    listar_decisoes,
    listar_denuncias,
    listar_insights,
    listar_pendentes,
    montar_conversa,
    obter_denuncia,
    processar_webhook,
)
from rest_api.telemetria import calor_denuncias, montar_telemetria, resumo_respostas
from rest_api.triagem import GeminiTriagem

SIMULADOR = Path(__file__).resolve().parent / "static" / "simulador.html"
OPERACAO = Path(__file__).resolve().parent / "static" / "operacao.html"
ONIBUS = Path(__file__).resolve().parent / "static" / "onibus.html"
TELEMETRIA = Path(__file__).resolve().parent / "static" / "telemetria.html"


@lru_cache
def get_settings() -> Settings:
    return Settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    init_db(settings)
    app.state.settings = settings
    app.state.triagem = GeminiTriagem(settings.gemini_api_key, settings.gemini_model)
    app.state.agentes = Agentes()
    from rest_api.grafo import abrir_grafo

    app.state.grafo = abrir_grafo(settings)
    try:
        yield
    finally:
        app.state.grafo.fechar()


app = FastAPI(
    title="SINAL",
    version="0.1.0",
    description="Denúncia do cidadão por texto, foto e áudio, com leitura da IA.",
    lifespan=lifespan,
)


def get_db():
    db = obter_sessao()
    try:
        yield db
    finally:
        db.close()


def get_triagem(request: Request) -> GeminiTriagem:
    return request.app.state.triagem


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, NaoEncontrado):
        return HTTPException(404, detail="Denúncia não encontrada")
    if isinstance(exc, EntradaInvalida):
        return HTTPException(422, detail=str(exc))
    raise exc


@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.get("/")
def raiz():
    return RedirectResponse("/simulador")


@app.get("/simulador")
def simulador():
    return FileResponse(SIMULADOR, media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get("/operacao")
def operacao():
    return FileResponse(OPERACAO, media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get("/onibus")
def pagina_onibus():
    return FileResponse(ONIBUS, media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get("/telemetria")
def pagina_telemetria():
    return FileResponse(TELEMETRIA, media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get("/dashboard/telemetria/calor")
def telemetria_calor():
    return calor_denuncias()


@app.get("/dashboard/telemetria/respostas")
def telemetria_respostas(
    db: Session = Depends(get_db),
    limite: int = Query(40, ge=1, le=100),
):
    return resumo_respostas(db, limite)


@app.get("/dashboard/telemetria")
def telemetria(request: Request, linha: str | None = Query(None, max_length=12)):
    servico = obter_onibus(request)
    return montar_telemetria(
        servico.catalogo(),
        servico.frota(),
        servico.chuva(),
        datetime.now(timezone.utc),
        linha,
    )


def obter_onibus(request: Request) -> ServicoOnibus:
    servico = getattr(request.app.state, "onibus", None)
    if servico is None:
        servico = ServicoOnibus()
        request.app.state.onibus = servico
    return servico


@app.post("/onibus/perguntar", response_model=OnibusOut)
def perguntar_onibus(dados: PerguntaIn, request: Request):
    audio = None
    if dados.audio is not None:
        try:
            bruto = decodificar_audio(dados.audio.data)
            mime = sniff_audio(bruto, dados.audio.mime)
        except EntradaInvalida as exc:
            raise HTTPException(422, detail=str(exc)) from exc
        audio = (bruto, mime)
    return obter_onibus(request).perguntar(
        request.app.state.settings,
        dados.pergunta,
        dados.linha,
        dados.local,
        audio,
    )


@app.get("/dashboard/pendentes", response_model=list[RelatoOut])
def pendentes(db: Session = Depends(get_db)):
    return listar_pendentes(db)


@app.get("/dashboard/historico", response_model=list[DecisaoOut])
def historico(db: Session = Depends(get_db), limite: int = Query(50, ge=1, le=100)):
    return listar_decisoes(db, limite)


@app.post("/dashboard/decisao/{relato_id}", response_model=ConversaOut)
def decisao(relato_id: str, dados: DecisaoIn, request: Request, db: Session = Depends(get_db)):
    try:
        return aplicar_decisao(db, request.app.state.settings, request.app.state.agentes, relato_id, dados)
    except (NaoEncontrado, EntradaInvalida) as exc:
        raise _http(exc) from exc


@app.get("/dashboard/insights", response_model=list[InsightOut])
def insights(db: Session = Depends(get_db), limite: int = Query(20, ge=1, le=50)):
    return listar_insights(db, limite)


@app.post("/dashboard/insights/gerar", response_model=InsightOut)
def post_insight(request: Request, db: Session = Depends(get_db)):
    return gerar_insight(db, request.app.state.settings, request.app.state.agentes)


@app.post("/webhooks/waha", response_model=ConversaOut)
def webhook(
    corpo: dict,
    request: Request,
    db: Session = Depends(get_db),
    triagem: GeminiTriagem = Depends(get_triagem),
):
    try:
        entrada = interpretar(corpo, request.app.state.settings)
    except EntradaInvalida as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    if entrada is None:
        return ConversaOut(ignorado=True)
    return processar_webhook(
        db,
        request.app.state.settings,
        triagem,
        entrada,
        request.headers.get("x-sinal-canal", ""),
        request.app.state.agentes,
        getattr(request.app.state, "onibus", None),
    )


@app.get("/conversas/{chat_id:path}", response_model=ConversaOut)
def conversa(chat_id: str, db: Session = Depends(get_db)):
    try:
        chat_id = validar_chat_id(chat_id)
    except EntradaInvalida as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    return montar_conversa(db, chat_id)


@app.get("/denuncias", response_model=list[RelatoOut])
def get_denuncias(
    db: Session = Depends(get_db),
    limite: int = Query(50, ge=1, le=100),
):
    return listar_denuncias(db, limite)


@app.post("/denuncias", response_model=RelatoOut, status_code=201)
def post_denuncia(dados: DenunciaIn, db: Session = Depends(get_db)):
    try:
        return criar_direto(db, dados.chat_id, dados.texto)
    except EntradaInvalida as exc:
        raise _http(exc) from exc


@app.get("/denuncias/{relato_id}", response_model=RelatoOut)
def get_denuncia(relato_id: str, db: Session = Depends(get_db)):
    try:
        return obter_denuncia(db, relato_id)
    except NaoEncontrado as exc:
        raise _http(exc) from exc


@app.patch("/denuncias/{relato_id}", response_model=RelatoOut)
def patch_denuncia(relato_id: str, dados: DenunciaPatch, db: Session = Depends(get_db)):
    try:
        return atualizar_denuncia(db, relato_id, dados)
    except (NaoEncontrado, EntradaInvalida) as exc:
        raise _http(exc) from exc


@app.get("/midia/{mensagem_id}")
def midia(mensagem_id: str, request: Request, db: Session = Depends(get_db)):
    try:
        UUID(mensagem_id)
        dados, mime = ler_midia(db, request.app.state.settings, mensagem_id)
    except (ValueError, NaoEncontrado) as exc:
        raise HTTPException(404, detail="Mídia não encontrada") from exc
    return Response(content=dados, media_type=mime, headers={"Cache-Control": "private, max-age=3600"})


app.mount(
    "/estatico",
    StaticFiles(directory=Path(__file__).resolve().parent / "static"),
    name="estatico",
)


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    uvicorn.run("rest_api.main:app", host="127.0.0.1", port=8000, reload=True)
