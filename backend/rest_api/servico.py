"""Grava a denúncia e segura a conversa enquanto o cidadão ainda está no caso."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from rest_api.config import Settings
from rest_api.entrada import Entrada, EntradaInvalida, validar_chat_id
from rest_api.modelo import transcrever
from rest_api.models import Mensagem, Relato
from rest_api.schemas import ConversaOut, MensagemOut, RelatoOut
from rest_api.agentes import intencao_por_regra
from rest_api.triagem import (
    Extracao,
    SemModelo,
    Trecho,
    decidir_resposta,
)
from rest_api.waha import enviar_textos

logger = logging.getLogger(__name__)

ACK = "Recebemos sua denúncia e já estamos verificando."
SEM_CHAVE = (
    "Sua mensagem foi guardada, mas a análise por IA não está "
    "configurada neste ambiente. Falta a chave do Gemini."
)
SEM_ROTA = (
    "Para eu saber se isso é denúncia ou pergunta de trajeto, preciso do Gemini. "
    "A chave não está configurada neste ambiente."
)
NAO_OUVI = "Não consegui ouvir o áudio. Pode repetir ou escrever a denúncia?"
ERRO = "Não consegui analisar a denúncia agora. Pode enviar de novo em instantes?"
ABERTOS = {"aguardando_esclarecimento", "erro_triagem"}
ENCERRADOS = {"triada", "aguardando_decisao", "respondido", "inconclusivo", "rejeitado"}
SESSAO = ABERTOS | ENCERRADOS
STATUSES = SESSAO | {"recebida", "consulta", "erro_rota"}
FORA_DA_FILA = {"consulta", "erro_rota"}
EXTENSAO = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "audio/ogg": ".ogg",
    "audio/webm": ".webm",
    "audio/wav": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
}

_travas: dict[str, threading.Lock] = {}
_guarda = threading.Lock()


class NaoEncontrado(Exception):
    pass


def agora() -> datetime:
    return datetime.now(timezone.utc)


def trava(chat_id: str) -> threading.Lock:
    with _guarda:
        if chat_id not in _travas:
            _travas[chat_id] = threading.Lock()
        return _travas[chat_id]


def para_mensagem(mensagem: Mensagem) -> MensagemOut:
    return MensagemOut(
        id=mensagem.id,
        papel="cidadao" if mensagem.tipo == "cidadao" else "sinal",
        tipo=mensagem.tipo,
        texto=mensagem.texto,
        midia_url=f"/midia/{mensagem.id}" if mensagem.arquivo else None,
        mime=mensagem.mime,
        resumo=mensagem.resumo,
        criado_em=mensagem.criado_em,
    )


def para_relato(relato: Relato | None) -> RelatoOut | None:
    if relato is None:
        return None
    return RelatoOut.model_validate(relato)


def montar_conversa(db: Session, chat_id: str, duplicada: bool = False) -> ConversaOut:
    mensagens = db.scalars(
        select(Mensagem).where(Mensagem.chat_id == chat_id).order_by(Mensagem.ordem)
    ).all()
    relato = db.scalar(
        select(Relato)
        .where(Relato.chat_id == chat_id)
        .order_by(Relato.atualizado_em.desc())
    )
    return ConversaOut(
        chat_id=chat_id,
        duplicada=duplicada,
        relato=para_relato(relato),
        mensagens=[para_mensagem(mensagem) for mensagem in mensagens],
    )


def listar_denuncias(db: Session, limite: int) -> list[Relato]:
    return list(
        db.scalars(
            select(Relato)
            .where(Relato.status.notin_(FORA_DA_FILA))
            .order_by(Relato.criado_em.desc())
            .limit(limite)
        ).all()
    )


def obter_denuncia(db: Session, relato_id: str) -> Relato:
    relato = db.get(Relato, relato_id)
    if relato is None:
        raise NaoEncontrado()
    return relato


def atualizar_denuncia(db: Session, relato_id: str, dados) -> Relato:
    relato = obter_denuncia(db, relato_id)
    if dados.status is not None:
        if dados.status not in STATUSES:
            raise EntradaInvalida("status inválido")
        relato.status = dados.status
    for campo in ("route_id", "stop_id", "cluster_id"):
        valor = getattr(dados, campo)
        if valor is not None:
            setattr(relato, campo, valor)
    relato.atualizado_em = agora()
    db.commit()
    return relato


def criar_direto(db: Session, chat_id: str, texto: str) -> Relato:
    chat_id = validar_chat_id(chat_id)
    texto = " ".join(texto.split())
    if not texto:
        raise EntradaInvalida("Informe o texto da denúncia.")
    with trava(chat_id):
        momento = agora()
        relato = Relato(
            id=str(uuid4()),
            chat_id=chat_id,
            status="recebida",
            texto_bruto=texto,
            criado_em=momento,
            atualizado_em=momento,
        )
        db.add(relato)
        db.flush()
        db.add(
            Mensagem(
                id=str(uuid4()),
                relato_id=relato.id,
                chat_id=chat_id,
                ordem=_proxima_ordem(db, chat_id),
                tipo="cidadao",
                texto=texto,
                criado_em=momento,
            )
        )
        db.commit()
        return relato


def processar_webhook(
    db: Session,
    settings: Settings,
    triagem,
    entrada: Entrada,
    canal: str,
    agentes=None,
    onibus=None,
) -> ConversaOut:
    with trava(entrada.chat_id):
        if entrada.waha_id:
            ja = db.scalar(select(Mensagem).where(Mensagem.waha_id == entrada.waha_id))
            if ja is not None:
                return montar_conversa(db, entrada.chat_id, duplicada=True)

        sem_modelo = False
        if entrada.audio:
            try:
                fala = transcrever(settings, entrada.audio, entrada.audio_mime or "audio/webm")
            except SemModelo:
                sem_modelo = True
                fala = ""
            except Exception:
                logger.exception("Falha ao transcrever áudio do chat %s", entrada.chat_id)
                fala = ""
            fala = " ".join(fala.split())
            if fala:
                entrada.texto = " ".join(f"{entrada.texto} {fala}".split())[:4000]

        momento = agora()
        texto_roteavel = bool(entrada.texto.strip() or entrada.imagem)
        relato_aberto = _relato_recente(db, entrada.chat_id, momento, settings.sessao_minutos)
        aberta = None
        if relato_aberto is not None and relato_aberto.status in ABERTOS:
            aberta = {
                "linha": relato_aberto.linha or "",
                "local": relato_aberto.local or "",
                "problema": relato_aberto.problema or "",
            }
        rota = None
        if texto_roteavel:
            mensagem = entrada.texto
            if entrada.imagem:
                mensagem = " ".join(f"{mensagem} [foto]".split())
            rota = _encaminhar(
                agentes,
                settings,
                mensagem,
                _historico_chat(db, entrada.chat_id),
                aberta,
            )
            if rota:
                logger.info("chat %s encaminhado para %s", entrada.chat_id, rota.get("destino"))
        if rota and rota["destino"] in {"trajeto", "consulta", "sem_modelo", "erro"}:
            relato, seguir = None, False
        else:
            relato, seguir = _sessao(db, settings, agentes, entrada.chat_id, entrada.texto, momento)
        novo = relato is None
        if novo:
            relato = Relato(
                id=str(uuid4()),
                chat_id=entrada.chat_id,
                status="recebida",
                texto_bruto=entrada.texto,
                criado_em=momento,
                atualizado_em=momento,
            )
            db.add(relato)
            db.flush()

        ordem = _proxima_ordem(db, entrada.chat_id)
        saida: list[str] = []

        def registrar(tipo: str, texto: str, *, arquivo: str | None = None, mime: str | None = None, resumo: dict | None = None, waha_id: str | None = None) -> None:
            nonlocal ordem
            db.add(
                Mensagem(
                    id=str(uuid4()),
                    relato_id=relato.id,
                    chat_id=entrada.chat_id,
                    waha_id=waha_id,
                    ordem=ordem,
                    tipo=tipo,
                    texto=texto,
                    arquivo=arquivo,
                    mime=mime,
                    resumo=resumo,
                    criado_em=agora(),
                )
            )
            ordem += 1
            if tipo != "cidadao":
                saida.append(texto)

        arquivo = None
        mime_salvo = None
        if entrada.imagem and entrada.mime:
            arquivo = _salvar_midia(settings.midia_dir, str(uuid4()), entrada.imagem, entrada.mime)
            mime_salvo = entrada.mime
            if not relato.arquivo_bruto:
                relato.arquivo_bruto = arquivo
        elif entrada.audio and entrada.audio_mime:
            arquivo = _salvar_midia(settings.midia_dir, str(uuid4()), entrada.audio, entrada.audio_mime)
            mime_salvo = entrada.audio_mime
        registrar(
            "cidadao",
            entrada.texto,
            arquivo=arquivo,
            mime=mime_salvo,
            waha_id=entrada.waha_id,
        )
        if novo and (rota is None or rota.get("destino") == "denuncia"):
            registrar("ack", ACK)
        if entrada.audio and not entrada.texto and not entrada.imagem:
            if sem_modelo:
                registrar("erro", SEM_CHAVE)
                relato.status = "erro_triagem"
            else:
                registrar("pergunta", NAO_OUVI)
                relato.status = "aguardando_esclarecimento"
            relato.atualizado_em = agora()
            db.commit()
            enviar_textos(settings, entrada.chat_id, saida, canal)
            return montar_conversa(db, entrada.chat_id)

        db.flush()
        if rota and rota["destino"] in {"sem_modelo", "erro"}:
            registrar("erro", SEM_ROTA if rota["destino"] == "sem_modelo" else ERRO)
            relato.status = "erro_rota"
        elif rota and rota["destino"] in {"trajeto", "consulta"}:
            try:
                texto, linha, local = _responder_encaminhado(onibus, settings, rota, entrada.texto)
            except Exception:
                logger.exception("Falha ao responder o chat %s", entrada.chat_id)
                registrar("erro", ERRO)
                relato.status = "erro_rota"
            else:
                registrar("resposta", texto)
                relato.status = "consulta"
                if linha:
                    relato.linha = linha
                if local:
                    relato.local = local
        elif seguir:
            texto, resumo = _consultar_sessao(onibus, settings, relato, entrada.texto)
            registrar("resposta", texto, resumo=resumo)
        else:
            _triar(db, settings, triagem, agentes, relato, registrar, entrada.texto)
        relato.atualizado_em = agora()
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return montar_conversa(db, entrada.chat_id, duplicada=True)

    try:
        enviar_textos(settings, entrada.chat_id, saida, canal)
    except Exception:
        logger.exception("Falha ao enviar a resposta pelo WhatsApp")
    return montar_conversa(db, entrada.chat_id)


def _triar(db: Session, settings: Settings, triagem, agentes, relato: Relato, registrar, texto: str = "") -> None:
    from rest_api.grafo import obter_grafo

    try:
        saidas = obter_grafo().rodar(db, settings, triagem, agentes, relato, texto)
    except Exception:
        logger.exception("Falha no grafo do relato %s", relato.id)
        registrar(
            "erro",
            "A denúncia foi registrada, mas a verificação automática falhou. A operação vai olhar o caso.",
        )
        relato.status = "triada"
    else:
        for tipo_saida, texto_saida, resumo_saida in saidas:
            registrar(tipo_saida, texto_saida, resumo=resumo_saida)


def _encaminhar(
    agentes,
    settings: Settings,
    texto: str,
    historico: list[str],
    denuncia_aberta: dict | None = None,
) -> dict:
    try:
        if agentes is None:
            raise RuntimeError("agentes ausentes")
        return agentes.rotear(settings, texto, historico, denuncia_aberta)
    except SemModelo:
        return {"destino": "sem_modelo"}
    except Exception:
        logger.exception("Gemini não encaminhou a mensagem")
        return {"destino": "erro"}


def _onibus(onibus):
    if onibus is None:
        from rest_api.agente_onibus import ServicoOnibus

        return ServicoOnibus()
    return onibus


def _responder_encaminhado(onibus, settings: Settings, rota: dict, texto: str) -> tuple[str, str | None, str | None]:
    servico = _onibus(onibus)
    if rota["destino"] == "trajeto":
        saida = servico.responder_trajeto(
            settings,
            texto,
            rota.get("origem") or "",
            rota.get("destino_lugar") or "",
            rota.get("linha") or None,
        )
    else:
        saida = servico.perguntar(
            settings,
            texto,
            rota.get("linha") or None,
            rota.get("local") or None,
            pedido={
                "linha": rota.get("linha") or None,
                "local": rota.get("local") or None,
                "intencao": "chegada",
                "sobre_onibus": True,
            },
        )
    return saida.get("resposta") or "", saida.get("linha"), saida.get("local")


def _historico_chat(db: Session, chat_id: str) -> list[str]:
    mensagens = db.scalars(
        select(Mensagem).where(Mensagem.chat_id == chat_id).order_by(Mensagem.ordem.desc()).limit(6)
    ).all()
    linhas = []
    for mensagem in reversed(mensagens):
        if not mensagem.texto:
            continue
        quem = "Cidadão" if mensagem.tipo == "cidadao" else "SINAL"
        linhas.append(f"{quem}: {mensagem.texto}")
    return linhas


def _consultar_sessao(onibus, settings: Settings, relato: Relato, texto: str) -> tuple[str, dict]:
    """A medição vem da API. O modelo só reescreve a frase que ela devolveu."""
    if onibus is None:
        from rest_api.agente_onibus import ServicoOnibus

        onibus = ServicoOnibus()
    saida = onibus.perguntar(
        settings,
        texto or relato.problema or relato.texto_bruto or "",
        relato.linha,
        relato.local,
    )
    if saida.get("linha"):
        relato.linha = saida["linha"]
    if saida.get("local"):
        relato.local = saida["local"]
    return saida.get("resposta") or "", {
        "linha": relato.linha,
        "local": relato.local,
        "problema": relato.problema,
        "fontes": saida.get("fontes") or [],
    }


def _sessao(db: Session, settings: Settings, agentes, chat_id: str, texto: str, momento: datetime):
    relato = _relato_recente(db, chat_id, momento, settings.sessao_minutos)
    if relato is None:
        return None, False
    historico = _historico_curto(db, relato.id)
    if agentes is None:
        intencao = intencao_por_regra(relato, texto)
    else:
        intencao = agentes.intencao_sessao(settings, relato, texto, historico)
    if intencao == "nova":
        return None, False
    return relato, relato.status not in ABERTOS


def _relato_recente(db: Session, chat_id: str, momento: datetime, minutos: int) -> Relato | None:
    relato = db.scalar(
        select(Relato)
        .where(Relato.chat_id == chat_id, Relato.status.in_(tuple(SESSAO)))
        .order_by(Relato.atualizado_em.desc())
    )
    if relato is None:
        return None
    atualizado = relato.atualizado_em
    if atualizado.tzinfo is None:
        atualizado = atualizado.replace(tzinfo=timezone.utc)
    if momento - atualizado > timedelta(minutes=max(1, minutos)):
        return None
    return relato


def _historico_curto(db: Session, relato_id: str) -> list[str]:
    mensagens = db.scalars(
        select(Mensagem).where(Mensagem.relato_id == relato_id).order_by(Mensagem.ordem.desc()).limit(6)
    ).all()
    linhas = []
    for mensagem in reversed(mensagens):
        if not mensagem.texto:
            continue
        quem = "Cidadão" if mensagem.tipo == "cidadao" else "SINAL"
        linhas.append(f"{quem}: {mensagem.texto}")
    return linhas


def aplicar_decisao(db: Session, settings: Settings, agentes, relato_id: str, dados) -> ConversaOut:
    from rest_api.agentes import validar_decisao
    from rest_api.grafo import obter_grafo

    relato = obter_denuncia(db, relato_id)
    decisao = validar_decisao(relato, dados)
    texto, resumo = obter_grafo().retomar(db, settings, agentes, relato, decisao)
    db.add(
        Mensagem(
            id=str(uuid4()),
            relato_id=relato.id,
            chat_id=relato.chat_id,
            ordem=_proxima_ordem(db, relato.chat_id),
            tipo="resposta",
            texto=texto,
            resumo=resumo,
            criado_em=agora(),
        )
    )
    relato.atualizado_em = agora()
    db.commit()
    try:
        enviar_textos(settings, relato.chat_id, [texto], "")
    except Exception:
        logger.exception("Falha ao enviar a decisão pelo WhatsApp")
    return montar_conversa(db, relato.chat_id)


def listar_pendentes(db: Session) -> list[Relato]:
    return list(
        db.scalars(
            select(Relato)
            .where(Relato.status == "aguardando_decisao")
            .order_by(Relato.atualizado_em.desc())
        ).all()
    )


def listar_decisoes(db: Session, limite: int) -> list:
    from rest_api.models import DecisaoRegistro

    return list(
        db.scalars(
            select(DecisaoRegistro).order_by(DecisaoRegistro.criado_em.desc()).limit(limite)
        ).all()
    )


def listar_insights(db: Session, limite: int) -> list:
    from rest_api.models import Insight

    return list(
        db.scalars(select(Insight).order_by(Insight.criado_em.desc()).limit(limite)).all()
    )


def gerar_insight(db: Session, settings: Settings, agentes):
    insight = agentes.analisar(db, settings)
    db.commit()
    return insight


def ler_midia(db: Session, settings: Settings, mensagem_id: str) -> tuple[bytes, str]:
    mensagem = db.get(Mensagem, mensagem_id)
    if mensagem is None or not mensagem.arquivo or not mensagem.mime:
        raise NaoEncontrado()
    base = Path(settings.midia_dir).resolve()
    caminho = (base / mensagem.arquivo).resolve()
    if not caminho.is_relative_to(base) or not caminho.is_file():
        raise NaoEncontrado()
    return caminho.read_bytes(), mensagem.mime


def _proxima_ordem(db: Session, chat_id: str) -> int:
    atual = db.scalar(select(func.max(Mensagem.ordem)).where(Mensagem.chat_id == chat_id))
    return int(atual or 0) + 1


def _salvar_midia(diretorio: str, mensagem_id: str, dados: bytes, mime: str) -> str:
    nome = f"{mensagem_id}{EXTENSAO[mime]}"
    destino = Path(diretorio) / nome
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(dados)
    return nome


def _trechos(db: Session, settings: Settings, relato_id: str) -> list[Trecho]:
    mensagens = db.scalars(
        select(Mensagem)
        .where(
            Mensagem.relato_id == relato_id,
            Mensagem.tipo.in_(("cidadao", "pergunta", "confirmacao")),
        )
        .order_by(Mensagem.ordem)
    ).all()
    base = Path(settings.midia_dir).resolve()
    trechos = []
    for mensagem in mensagens:
        imagem = None
        if mensagem.arquivo and mensagem.tipo == "cidadao" and (mensagem.mime or "").startswith("image/"):
            caminho = (base / mensagem.arquivo).resolve()
            if caminho.is_relative_to(base) and caminho.is_file():
                imagem = caminho.read_bytes()
        trechos.append(
            Trecho(
                papel="cidadao" if mensagem.tipo == "cidadao" else "sinal",
                texto=mensagem.texto or "",
                imagem=imagem,
                mime=mensagem.mime,
            )
        )
    return trechos


def _aplicar(db: Session, relato: Relato, extracao: Extracao) -> tuple[str, str, dict | None]:
    linha = extracao.linha or relato.linha or ""
    local = extracao.local or relato.local or ""
    problema = extracao.problema or relato.problema or ""
    completo, resposta = decidir_resposta(linha, local, problema, extracao.resposta)
    relato.linha = linha or None
    relato.local = local or None
    relato.problema = problema or None
    relato.urgencia = extracao.urgencia
    relato.confianca = extracao.confianca
    if extracao.descricao_foto:
        relato.descricao_foto = extracao.descricao_foto
    if completo:
        relato.status = "triada"
        tem_foto = (
            db.scalar(
                select(Mensagem.id).where(
                    Mensagem.relato_id == relato.id,
                    Mensagem.arquivo.is_not(None),
                )
            )
            is not None
        )
        return (
            "confirmacao",
            resposta,
            {
                "linha": linha,
                "local": local,
                "problema": problema,
                "urgencia": extracao.urgencia,
                "descricao_foto": relato.descricao_foto or "",
                "tem_foto": tem_foto,
            },
        )
    relato.status = "aguardando_esclarecimento"
    return "pergunta", resposta, None
