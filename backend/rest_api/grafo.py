"""Grafo do relato, como na arquitetura.

O `relato_id` é o `thread_id`. Esclarecimento e decisão do operador pausam
com `interrupt`. A mensagem seguinte, ou o painel, retomam com `Command(resume=...)`.
O checkpointer é o Postgres quando o banco é Postgres, SQLite no arquivo local,
e memória só no banco efêmero dos testes.
"""

from __future__ import annotations

import logging
import sys
from contextvars import ContextVar
from datetime import timedelta
from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import func, select

from rest_api.agentes import (
    ACOES_TEXTO,
    _diagnostico_padrao,
    _resumo,
    _resposta_padrao,
    agora,
    permitidos_de,
    texto_usa_so,
)
from rest_api.config import Settings
from rest_api.entrada import EntradaInvalida
from rest_api.ferramentas import classificar, coletar, novo_id
from rest_api.models import DecisaoRegistro, Relato
from rest_api.servico import ERRO, SEM_CHAVE, _aplicar, _trechos
from rest_api.triagem import SemModelo

logger = logging.getLogger(__name__)

_ctx: ContextVar[dict | None] = ContextVar("sinal_grafo_ctx", default=None)
_ativo: "GrafoRelato | None" = None


class EstadoRelato(TypedDict, total=False):
    relato_id: str
    chat_id: str
    mensagem_bruta: dict
    relato: dict
    completo: bool
    seguir_agentes: bool
    erro: str
    resposta_cidadao: str
    resumo: dict
    route_id: str
    stop_id: str
    janela: list[str]
    cluster_id: str
    n_relatos_cluster: int
    evidencias: list[dict]
    diagnostico: dict
    tentativas_auditoria: int
    parecer_auditor: str
    motivo_auditor: str
    auditor_ok: bool
    severidade: str
    acao_proposta: str
    acao_justificativa: str
    decisao_operador: dict
    executado: bool


def _contexto() -> dict:
    ctx = _ctx.get()
    if ctx is None:
        raise RuntimeError("Nó do grafo sem contexto da requisição")
    return ctx


def _url_postgres(url: str) -> str:
    for prefixo in ("postgresql+psycopg://", "postgresql+psycopg2://"):
        if url.startswith(prefixo):
            return "postgresql://" + url[len(prefixo) :]
    return url


def _abrir_checkpointer(url: str):
    if url.startswith("postgres"):
        from langgraph.checkpoint.postgres import PostgresSaver

        gerenciador = PostgresSaver.from_conn_string(_url_postgres(url))
        saver = gerenciador.__enter__()
        try:
            saver.setup()
        except Exception:
            gerenciador.__exit__(*sys.exc_info())
            raise
        return saver, gerenciador
    if url.startswith("sqlite") and ":memory:" not in url:
        from langgraph.checkpoint.sqlite import SqliteSaver

        gerenciador = SqliteSaver.from_conn_string(url.removeprefix("sqlite:///"))
        saver = gerenciador.__enter__()
        try:
            saver.setup()
        except Exception:
            gerenciador.__exit__(*sys.exc_info())
            raise
        return saver, gerenciador
    return InMemorySaver(), None


def _resolver_linha(linha: str | None) -> str:
    if not linha:
        return ""
    try:
        from rest_api.catalogo import carregar

        ids = carregar().por_numero.get(linha) or []
    except Exception:
        logger.info("GTFS indisponível para resolver a linha %s", linha)
        return ""
    return ids[0] if ids else ""


def no_triagem(state: EstadoRelato) -> dict:
    ctx = _contexto()
    relato = ctx["relato"]
    try:
        extracao = ctx["triagem"].analisar(_trechos(ctx["db"], ctx["settings"], relato.id))
    except SemModelo:
        relato.status = "erro_triagem"
        return {
            "erro": "sem_modelo",
            "completo": False,
            "seguir_agentes": False,
            "resposta_cidadao": SEM_CHAVE,
            "resumo": {},
        }
    except Exception:
        logger.exception("Falha na triagem do relato %s", relato.id)
        relato.status = "erro_triagem"
        return {
            "erro": "triagem",
            "completo": False,
            "seguir_agentes": False,
            "resposta_cidadao": ERRO,
            "resumo": {},
        }
    tipo, texto, resumo = _aplicar(ctx["db"], relato, extracao)
    completo = tipo == "confirmacao"
    seguir = completo and ctx["agentes"] is not None and bool(ctx["settings"].gemini_api_key)
    return {
        "erro": "",
        "completo": completo,
        "seguir_agentes": seguir,
        "resposta_cidadao": texto,
        "resumo": resumo or {},
        "relato": {
            "linha": relato.linha or "",
            "local": relato.local or "",
            "problema": relato.problema or "",
            "urgencia": relato.urgencia or "",
            "confianca": relato.confianca or 0,
            "descricao_foto": relato.descricao_foto or "",
        },
    }


def depois_triagem(state: EstadoRelato) -> str:
    if state.get("erro"):
        return "fim"
    if not state.get("completo"):
        return "esclarecer"
    if not state.get("seguir_agentes"):
        return "fim"
    return "resolver"


def no_esclarecer(state: EstadoRelato) -> dict:
    relato = _contexto()["relato"]
    relato.status = "aguardando_esclarecimento"
    pedido = interrupt(
        {
            "tipo": "esclarecimento",
            "pergunta": state.get("resposta_cidadao") or "",
        }
    )
    texto = ""
    if isinstance(pedido, dict):
        texto = str(pedido.get("texto") or "")
    elif pedido is not None:
        texto = str(pedido)
    return {"mensagem_bruta": {"texto": texto}}


def no_resolver(state: EstadoRelato) -> dict:
    relato = _contexto()["relato"]
    momento = agora()
    route_id = _resolver_linha(relato.linha)
    if route_id:
        relato.route_id = route_id
    return {
        "route_id": route_id,
        "stop_id": relato.stop_id or "",
        "janela": [
            (momento - timedelta(minutes=30)).isoformat(),
            momento.isoformat(),
        ],
    }


def no_agrupar(state: EstadoRelato) -> dict:
    ctx = _contexto()
    relato = ctx["relato"]
    desde = agora() - timedelta(minutes=30)
    n_relatos = int(
        ctx["db"].scalar(
            select(func.count())
            .select_from(Relato)
            .where(Relato.linha == relato.linha, Relato.atualizado_em >= desde)
        )
        or 0
    )
    evidencias = coletar(relato.linha or "")
    evidencias.append(
        {
            "ferramenta": "agrupar_relatos",
            "id": novo_id(),
            "linha": relato.linha,
            "n_relatos": n_relatos,
            "janela_min": 30,
            "disponivel": True,
            "fonte": "relatos",
        }
    )
    cluster = f"{relato.linha or ''}:{relato.local or ''}"[:64]
    relato.cluster_id = cluster or None
    relato.n_relatos_cluster = n_relatos
    return {
        "evidencias": evidencias,
        "n_relatos_cluster": n_relatos,
        "cluster_id": cluster,
    }


def no_investigador(state: EstadoRelato) -> dict:
    ctx = _contexto()
    relato = ctx["relato"]
    evidencias = state.get("evidencias") or []
    texto = ctx["agentes"].rascunho_diagnostico(
        ctx["settings"],
        relato,
        evidencias,
        state.get("motivo_auditor") or "",
    )
    return {"diagnostico": {"texto": texto, "evidencias": evidencias}}


def no_auditor(state: EstadoRelato) -> dict:
    relato = _contexto()["relato"]
    evidencias = state.get("evidencias") or []
    texto = (state.get("diagnostico") or {}).get("texto") or ""
    tentativas = int(state.get("tentativas_auditoria") or 0) + 1
    if texto and texto_usa_so(texto, permitidos_de(evidencias, relato)):
        return {
            "tentativas_auditoria": tentativas,
            "auditor_ok": True,
            "parecer_auditor": "Os números do diagnóstico aparecem nas ferramentas consultadas.",
            "motivo_auditor": "",
        }
    return {
        "tentativas_auditoria": tentativas,
        "auditor_ok": False,
        "parecer_auditor": "Número sem origem na medição.",
        "motivo_auditor": (
            "\nA tentativa anterior citou número que não está nos dados. Reescreva sem esse número."
        ),
    }


def depois_auditor(state: EstadoRelato) -> str:
    if state.get("auditor_ok"):
        return "severidade"
    if int(state.get("tentativas_auditoria") or 0) >= 2:
        return "corrigir"
    return "investigador"


def no_corrigir(state: EstadoRelato) -> dict:
    """Segunda reprovação: a frase guardada passa a ser a da medição."""
    relato = _contexto()["relato"]
    evidencias = state.get("evidencias") or []
    return {
        "diagnostico": {
            "texto": _diagnostico_padrao(relato, evidencias),
            "evidencias": evidencias,
        },
        "parecer_auditor": "O diagnóstico usou a frase da medição consultada.",
        "auditor_ok": True,
        "motivo_auditor": "",
    }


def no_severidade(state: EstadoRelato) -> dict:
    relato = _contexto()["relato"]
    evidencias = state.get("evidencias") or []
    severidade = classificar(evidencias)
    relato.severidade = severidade
    relato.parecer_auditor = state.get("parecer_auditor")
    relato.diagnostico = state.get("diagnostico")
    relato.n_relatos_cluster = state.get("n_relatos_cluster")
    return {"severidade": severidade}


def depois_severidade(state: EstadoRelato) -> str:
    if state.get("severidade") == "critico":
        return "propor"
    if state.get("severidade") == "inconclusivo":
        return "inconclusivo"
    return "comunicador"


def no_inconclusivo(state: EstadoRelato) -> dict:
    _contexto()["relato"].severidade = "inconclusivo"
    return {"severidade": "inconclusivo"}


def no_propor(state: EstadoRelato) -> dict:
    ctx = _contexto()
    relato = ctx["relato"]
    evidencias = state.get("evidencias") or []
    acao, justificativa = ctx["agentes"]._propor(
        ctx["settings"],
        relato,
        evidencias,
        permitidos_de(evidencias, relato),
    )
    relato.acao_proposta = acao
    relato.acao_justificativa = justificativa
    return {"acao_proposta": acao, "acao_justificativa": justificativa}


def no_hitl(state: EstadoRelato) -> dict:
    relato = _contexto()["relato"]
    relato.status = "aguardando_decisao"
    relato.acao_proposta = state.get("acao_proposta")
    relato.acao_justificativa = state.get("acao_justificativa")
    texto = (
        f"A denúncia da linha {relato.linha}, em {relato.local}, "
        "foi para a operação. Aviso aqui quando houver uma decisão."
    )
    decisao = interrupt(
        {
            "tipo": "hitl",
            "resumo": _resumo(relato, state.get("severidade")),
            "evidencia": state.get("evidencias") or [],
            "acao": state.get("acao_proposta"),
            "texto": texto,
        }
    )
    if not isinstance(decisao, dict):
        decisao = {"decisao": str(decisao)}
    return {"decisao_operador": decisao}


def no_log(state: EstadoRelato) -> dict:
    ctx = _contexto()
    dados = state.get("decisao_operador") or {}
    ctx["db"].add(
        DecisaoRegistro(
            id=novo_id(),
            relato_id=ctx["relato"].id,
            operador=dados.get("operador") or "painel",
            decisao=dados.get("decisao") or "",
            comentario=dados.get("comentario") or "",
            acao_proposta=dados.get("acao_proposta"),
            acao_final=dados.get("acao_final"),
            criado_em=agora(),
        )
    )
    return {}


def depois_log(state: EstadoRelato) -> str:
    if (state.get("decisao_operador") or {}).get("decisao") == "rejeitar":
        return "comunicador"
    return "executar"


def no_executar(state: EstadoRelato) -> dict:
    acao = (state.get("decisao_operador") or {}).get("acao_final")
    logger.info("Alerta operacional simulado para o relato %s: %s", state.get("relato_id"), acao)
    return {"executado": True}


def no_comunicador(state: EstadoRelato) -> dict:
    ctx = _contexto()
    relato = ctx["relato"]
    evidencias = state.get("evidencias") or []
    permitidos = permitidos_de(evidencias, relato)
    decisao = (state.get("decisao_operador") or {}).get("decisao")
    if decisao == "rejeitar":
        texto = (
            f"A operação registrou a denúncia da linha {relato.linha} em {relato.local} "
            "e segue monitorando, sem uma ação extra agora."
        )
        relato.status = "rejeitado"
        acao = None
    else:
        acao = None
        if decisao in {"aprovar", "editar"}:
            acao = (state.get("decisao_operador") or {}).get("acao_final")
        texto = ctx["agentes"]._comunicar(ctx["settings"], relato, evidencias, permitidos, acao)
        frase = ACOES_TEXTO.get(acao or "", "")
        if frase and frase not in texto:
            texto = texto.rstrip(".") + f". A operação decidiu {frase}."
        relato.status = "inconclusivo" if state.get("severidade") == "inconclusivo" else "respondido"
    if not texto_usa_so(texto, permitidos):
        texto = _resposta_padrao(relato, evidencias, acao)
    return {"resposta_cidadao": texto, "resumo": _resumo(relato, relato.severidade)}


def compilar(checkpointer):
    grafo = StateGraph(EstadoRelato)
    grafo.add_node("triagem", no_triagem)
    grafo.add_node("esclarecer", no_esclarecer)
    grafo.add_node("resolver", no_resolver)
    grafo.add_node("agrupar", no_agrupar)
    grafo.add_node("investigador", no_investigador)
    grafo.add_node("auditor", no_auditor)
    grafo.add_node("corrigir", no_corrigir)
    grafo.add_node("severidade", no_severidade)
    grafo.add_node("inconclusivo", no_inconclusivo)
    grafo.add_node("propor", no_propor)
    grafo.add_node("hitl", no_hitl)
    grafo.add_node("log", no_log)
    grafo.add_node("executar", no_executar)
    grafo.add_node("comunicador", no_comunicador)

    grafo.add_edge(START, "triagem")
    grafo.add_conditional_edges(
        "triagem",
        depois_triagem,
        {"esclarecer": "esclarecer", "resolver": "resolver", "fim": END},
    )
    grafo.add_edge("esclarecer", "triagem")
    grafo.add_edge("resolver", "agrupar")
    grafo.add_edge("agrupar", "investigador")
    grafo.add_edge("investigador", "auditor")
    grafo.add_conditional_edges(
        "auditor",
        depois_auditor,
        {"investigador": "investigador", "corrigir": "corrigir", "severidade": "severidade"},
    )
    grafo.add_edge("corrigir", "severidade")
    grafo.add_conditional_edges(
        "severidade",
        depois_severidade,
        {"propor": "propor", "inconclusivo": "inconclusivo", "comunicador": "comunicador"},
    )
    grafo.add_edge("inconclusivo", "comunicador")
    grafo.add_edge("propor", "hitl")
    grafo.add_edge("hitl", "log")
    grafo.add_conditional_edges(
        "log",
        depois_log,
        {"executar": "executar", "comunicador": "comunicador"},
    )
    grafo.add_edge("executar", "comunicador")
    grafo.add_edge("comunicador", END)
    return grafo.compile(checkpointer=checkpointer)


class GrafoRelato:
    def __init__(self, graph, gerenciador):
        self.graph = graph
        self._gerenciador = gerenciador

    @classmethod
    def abrir(cls, settings: Settings) -> "GrafoRelato":
        checkpointer, gerenciador = _abrir_checkpointer(settings.database_url)
        return cls(compilar(checkpointer), gerenciador)

    def fechar(self) -> None:
        if self._gerenciador is None:
            return
        self._gerenciador.__exit__(None, None, None)
        self._gerenciador = None

    def _config(self, relato_id: str) -> dict:
        return {"configurable": {"thread_id": relato_id}, "recursion_limit": 40}

    def pausa(self, relato_id: str) -> dict | None:
        snap = self.graph.get_state(self._config(relato_id))
        interrupcoes = list(getattr(snap, "interrupts", ()) or ())
        if not interrupcoes:
            for tarefa in getattr(snap, "tasks", ()) or ():
                interrupcoes.extend(getattr(tarefa, "interrupts", ()) or ())
        if not interrupcoes:
            return None
        valor = interrupcoes[0].value
        if isinstance(valor, dict):
            return valor
        return {"tipo": "esclarecimento", "pergunta": str(valor)}

    def _entrar(self, db, settings, triagem, agentes, relato):
        token = _ctx.set(
            {
                "db": db,
                "settings": settings,
                "triagem": triagem,
                "agentes": agentes,
                "relato": relato,
            }
        )
        return token

    def rodar(self, db, settings, triagem, agentes, relato, texto: str = "") -> list[tuple[str, str, dict | None]]:
        config = self._config(relato.id)
        token = self._entrar(db, settings, triagem, agentes, relato)
        try:
            pausa = self.pausa(relato.id)
            if pausa and pausa.get("tipo") == "esclarecimento":
                resultado = self.graph.invoke(
                    Command(resume={"texto": texto or relato.texto_bruto or ""}),
                    config,
                )
            elif pausa and pausa.get("tipo") == "hitl":
                return []
            else:
                resultado = self.graph.invoke(self._entrada(relato), config)
            return self._saidas(resultado)
        finally:
            _ctx.reset(token)

    def retomar(self, db, settings, agentes, relato, decisao: dict) -> tuple[str, dict]:
        config = self._config(relato.id)
        token = self._entrar(db, settings, None, agentes, relato)
        try:
            pausa = self.pausa(relato.id)
            if not pausa or pausa.get("tipo") != "hitl":
                raise EntradaInvalida("Esta denúncia não está aguardando decisão.")
            resultado = self.graph.invoke(Command(resume=decisao), config)
            saidas = self._saidas(resultado)
        finally:
            _ctx.reset(token)
        if not saidas or saidas[0][0] != "resposta":
            raise EntradaInvalida("A decisão não retomou o fluxo.")
        return saidas[0][1], saidas[0][2] or {}

    def _entrada(self, relato) -> dict:
        return {
            "relato_id": relato.id,
            "chat_id": relato.chat_id,
            "mensagem_bruta": {"texto": relato.texto_bruto or ""},
            "completo": False,
            "seguir_agentes": False,
            "erro": "",
            "resposta_cidadao": "",
            "resumo": {},
            "tentativas_auditoria": 0,
            "auditor_ok": False,
            "motivo_auditor": "",
            "parecer_auditor": "",
            "evidencias": [],
            "diagnostico": {},
            "severidade": "",
            "acao_proposta": "",
            "decisao_operador": {},
            "executado": False,
        }

    def _saidas(self, resultado) -> list[tuple[str, str, dict | None]]:
        if not isinstance(resultado, dict):
            interrupcoes = list(getattr(resultado, "interrupts", ()) or ())
            resultado = getattr(resultado, "value", {}) or {}
        else:
            interrupcoes = list(resultado.get("__interrupt__") or ())
        if interrupcoes:
            bruto = interrupcoes[0]
            valor = bruto.value if hasattr(bruto, "value") else bruto
            if not isinstance(valor, dict):
                valor = {"tipo": "esclarecimento", "pergunta": str(valor)}
            if valor.get("tipo") == "hitl":
                return [("espera", valor.get("texto") or "", valor.get("resumo"))]
            return [("pergunta", valor.get("pergunta") or "", None)]
        if resultado.get("erro") == "sem_modelo":
            return [("erro", resultado.get("resposta_cidadao") or SEM_CHAVE, None)]
        if resultado.get("erro"):
            return [("erro", resultado.get("resposta_cidadao") or ERRO, None)]
        texto = resultado.get("resposta_cidadao") or ""
        resumo = resultado.get("resumo") or None
        if resultado.get("seguir_agentes") and resultado.get("completo"):
            return [("resposta", texto, resumo)]
        tipo = "confirmacao" if resultado.get("completo") else "pergunta"
        return [(tipo, texto, resumo)]


def abrir_grafo(settings: Settings) -> GrafoRelato:
    global _ativo
    _ativo = GrafoRelato.abrir(settings)
    return _ativo


def obter_grafo() -> GrafoRelato:
    if _ativo is None:
        raise RuntimeError("Grafo do relato ainda não foi compilado")
    return _ativo
