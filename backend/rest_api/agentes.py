"""Investigador, auditor, propositor, comunicador e analista.

O auditor é uma regra: todo número do texto precisa existir na medição.
Se o modelo citar outro, o texto guardado passa a ser a frase das ferramentas.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from rest_api.config import Settings
from rest_api.entrada import EntradaInvalida
from rest_api.ferramentas import acao_padrao, achar, classificar, coletar, novo_id
from rest_api.modelo import gerar_json
from rest_api.triagem import SemModelo

logger = logging.getLogger(__name__)


def agora() -> datetime:
    return datetime.now(timezone.utc)

ACOES = ("despachar_reserva", "segurar_onibus", "alerta_frota", "monitorar")
ACOES_TEXTO = {
    "despachar_reserva": "liberar um ônibus reserva",
    "segurar_onibus": "segurar o ônibus da frente para equilibrar o intervalo",
    "alerta_frota": "alertar a frota da linha",
    "monitorar": "seguir monitorando a linha",
}

PROMPT_INVESTIGADOR = """Você é o investigador do SINAL. Escreva um diagnóstico curto, em português, para o operador.
Use somente números que já aparecem no JSON de evidências. Não invente minuto, distância, quantidade de ônibus nem previsão.
Se disponivel for false, diga que não há medição nesta janela e não cite headway.
Não use markdown.
"""

PROMPT_PROPOSITOR = """Você sugere uma ação operacional para o ônibus no Rio de Janeiro.
Escolha exatamente uma ação: despachar_reserva, segurar_onibus, alerta_frota ou monitorar.
A justificativa só pode usar números que já estão no JSON. Não use markdown.
"""

PROMPT_COMUNICADOR = """Você responde ao cidadão no WhatsApp, em português, curto, sem markdown.
Use somente números que já aparecem no JSON. Não prometa horário nem ônibus que não esteja nos dados.
Se houver acao_decidida, diga o que a operação decidiu, com as palavras do campo acao_em_palavras.
Se não houver medição, diga que a denúncia foi registrada e que a operação vai verificar, sem citar minuto.
"""

PROMPT_ANALISTA = """Você escreve um insight curto para a SMTR, em português, sem markdown.
Use somente números que já aparecem no JSON. Não invente percentual, dia nem minuto.
"""

PROMPT_SESSAO = """Você decide se a mensagem nova continua a denúncia já aberta ou começa outra.
continuar: agradecimento, pergunta sobre o mesmo caso, correção ou detalhe a mais.
nova: outra linha, outro problema, outro lugar, ou a pessoa pede para registrar outra denúncia.
Não invente linha nem lugar.
"""

SCHEMA_DIAGNOSTICO = {
    "type": "OBJECT",
    "properties": {"diagnostico": {"type": "STRING"}},
    "required": ["diagnostico"],
}
SCHEMA_ACAO = {
    "type": "OBJECT",
    "properties": {
        "acao": {"type": "STRING", "enum": list(ACOES)},
        "justificativa": {"type": "STRING"},
    },
    "required": ["acao", "justificativa"],
}
SCHEMA_RESPOSTA = {
    "type": "OBJECT",
    "properties": {"resposta": {"type": "STRING"}},
    "required": ["resposta"],
}
SCHEMA_INSIGHT = {
    "type": "OBJECT",
    "properties": {"insight": {"type": "STRING"}},
    "required": ["insight"],
}
SCHEMA_SESSAO = {
    "type": "OBJECT",
    "properties": {"intencao": {"type": "STRING", "enum": ["continuar", "nova"]}},
    "required": ["intencao"],
}

PROMPT_ROTA = """Você separa denúncia de pergunta sobre ônibus no WhatsApp do SINAL, no Rio de Janeiro.
Uma pergunta nunca vira denúncia só porque a conversa anterior era uma denúncia. A palavra "chat" é só a pessoa falando com o bot.

destino denuncia, só nestes casos:
- a pessoa relata um problema: não passa, sumiu, sem ar, lotado, parado, comboio, acidente, sujeira, risco, motorista;
- ou responde o que faltava numa denúncia aberta (o ponto, a linha, "é isso", "finalizar"), sem fazer uma pergunta nova.

destino trajeto: quer saber qual ônibus, qual linha, qual rota ou qual caminho.
Exemplos: "qual a rota do 467", "qual ônibus vai do Méier ao Leblon", "qual ônibus me leva pro Leblon".

destino consulta: quer saber se vem, em quanto tempo, qual o próximo, a previsão, a chuva ou o intervalo.
Exemplos: "o 457 tá a quanto tempo de mim", "qual o próximo 457 no Norte Shopping", "quando o 483 chega na Rio Branco".

Se houver denúncia aberta e a mensagem for só o lugar ou a linha que faltava, destino é denuncia.
Se a mensagem for uma pergunta de rota ou de tempo, destino é trajeto ou consulta, mesmo com denúncia aberta.

origem e destino_lugar: lugares citados numa pergunta de trajeto. String vazia se não houver.
linha: só o número citado na mensagem ou na denúncia aberta, se a frase continuar o assunto. String vazia se não houver.
local: ponto citado. String vazia se não houver.
Não invente linha nem lugar.
"""

SCHEMA_ROTA = {
    "type": "OBJECT",
    "properties": {
        "destino": {"type": "STRING", "enum": ["denuncia", "trajeto", "consulta"]},
        "origem": {"type": "STRING"},
        "destino_lugar": {"type": "STRING"},
        "linha": {"type": "STRING"},
        "local": {"type": "STRING"},
    },
    "required": ["destino", "origem", "destino_lugar", "linha", "local"],
}

_DESTINOS = {"denuncia", "trajeto", "consulta"}

_LINHA = re.compile(r"(?:linha\s+|(?:^|\s)[oa]\s+)(\d{2,4})\b(?!\s*min)")
_LINHA_LONGA = re.compile(r"\b(\d{3,4})\b(?!\s*min)")
_FRASE_NOVA = (
    "outra denuncia",
    "outro problema",
    "outra linha",
    "novo problema",
)


def limpar(valor: object, limite: int = 700) -> str:
    return " ".join(str(valor or "").split())[:limite]


def numeros_de(valor) -> set[str]:
    achados: set[str] = set()

    def visitar(item) -> None:
        if isinstance(item, bool) or item is None:
            return
        if isinstance(item, (int, float)):
            if isinstance(item, float) and item.is_integer():
                achados.add(str(int(item)))
            else:
                achados.add(str(item))
            return
        if isinstance(item, str):
            for bruto in re.findall(r"\d+(?:[.,]\d+)?", item):
                canon = bruto.replace(",", ".")
                achados.add(canon)
                if "." in canon:
                    achados.add(canon.split(".", 1)[0])
            return
        if isinstance(item, dict):
            for chave, filho in item.items():
                if chave in {"id", "ferramenta"}:
                    continue
                visitar(filho)
            return
        if isinstance(item, (list, tuple)):
            for filho in item:
                visitar(filho)

    visitar(valor)
    return achados


def texto_usa_so(texto: str, permitidos: set[str]) -> bool:
    for bruto in re.findall(r"\d+(?:[.,]\d+)?", texto):
        canon = bruto.replace(",", ".")
        if canon not in permitidos and canon.split(".", 1)[0] not in permitidos:
            return False
    return True


def permitidos_de(evidencias: list[dict], relato) -> set[str]:
    return (
        numeros_de(evidencias)
        | numeros_de(relato.linha)
        | numeros_de(relato.local)
        | numeros_de(relato.problema)
    )


def _json(dados) -> str:
    return json.dumps(dados, ensure_ascii=False)


class Agentes:
    def __init__(self, gerar=None):
        self.gerar = gerar or gerar_json

    def intencao_sessao(self, settings: Settings, relato, mensagem: str, historico: list[str]) -> str:
        regra = intencao_por_regra(relato, mensagem)
        if regra == "nova" or not settings.gemini_api_key:
            return regra
        try:
            dados = self.gerar(
                settings,
                PROMPT_SESSAO,
                _json(
                    {
                        "denuncia": {
                            "linha": relato.linha or "",
                            "local": relato.local or "",
                            "problema": relato.problema or "",
                            "status": relato.status,
                        },
                        "conversa": historico[-6:],
                        "mensagem_nova": mensagem,
                    }
                ),
                SCHEMA_SESSAO,
            )
        except SemModelo:
            return regra
        except Exception:
            logger.exception("Sessão usou a regra da linha")
            return regra
        intencao = dados.get("intencao") if isinstance(dados, dict) else None
        if intencao in {"continuar", "nova"}:
            return intencao
        return regra

    def rotear(
        self,
        settings: Settings,
        texto: str,
        historico: list[str] | None = None,
        denuncia_aberta: dict | None = None,
    ) -> dict:
        """O Gemini escolhe o destino. Sem resposta válida, a chamada falha."""
        dados = self.gerar(
            settings,
            PROMPT_ROTA,
            _json(
                {
                    "denuncia_aberta": denuncia_aberta or {},
                    "conversa": (historico or [])[-6:],
                    "mensagem": texto or "",
                }
            ),
            SCHEMA_ROTA,
        )
        if not isinstance(dados, dict) or dados.get("destino") not in _DESTINOS:
            raise RuntimeError("Gemini não devolveu o destino da mensagem")
        corpus = _sem_acento(" ".join([texto or "", *(historico or [])]).casefold())
        return {
            "destino": dados["destino"],
            "origem": _citado(dados.get("origem"), corpus),
            "destino_lugar": _citado(dados.get("destino_lugar"), corpus),
            "linha": _linha_citada(dados.get("linha"), corpus),
            "local": _citado(dados.get("local"), corpus),
        }

    def rascunho_diagnostico(self, settings, relato, evidencias, aviso: str) -> str:
        """Uma tentativa do investigador. O auditor do grafo decide se volta."""
        try:
            dados = self.gerar(
                settings,
                PROMPT_INVESTIGADOR + (aviso or ""),
                _json(
                    {
                        "linha": relato.linha,
                        "local": relato.local,
                        "problema": relato.problema,
                        "evidencias": evidencias,
                    }
                ),
                SCHEMA_DIAGNOSTICO,
            )
        except Exception:
            logger.exception("Investigador não respondeu")
            return ""
        if not isinstance(dados, dict):
            return ""
        return limpar(dados.get("diagnostico"))

    def analisar(self, db: Session, settings: Settings):
        from rest_api.models import Insight, Relato

        linhas = db.execute(
            select(Relato.linha, func.count())
            .where(Relato.linha.is_not(None))
            .group_by(Relato.linha)
            .order_by(func.count().desc())
        ).all()
        fatos = []
        for linha, quantidade in linhas:
            if not linha:
                continue
            item = {"linha": linha, "relatos": int(quantidade)}
            oficial = achar(coletar(linha), "get_official_metrics")
            if oficial.get("disponivel"):
                item["headway_planejado_min"] = oficial["headway_planejado_min"]
                item["headway_real_min"] = oficial["headway_real_min"]
                item["fonte"] = oficial.get("fonte")
            fatos.append(item)
        evidencias = {"linhas": fatos}
        permitidos = numeros_de(evidencias)
        if not fatos:
            texto = "Ainda não há denúncia com linha para analisar."
        else:
            texto, _usou_medicao = self._texto(
                settings,
                PROMPT_ANALISTA,
                _json(evidencias),
                SCHEMA_INSIGHT,
                "insight",
                permitidos,
                _insight_padrao(fatos),
            )
        insight = Insight(
            id=novo_id(),
            texto=texto,
            evidencias=evidencias,
            criado_em=agora(),
        )
        db.add(insight)
        return insight

    def _propor(self, settings, relato, evidencias, permitidos) -> tuple[str, str]:
        padrao = acao_padrao(evidencias)
        justificativa_padrao = _diagnostico_padrao(relato, evidencias)
        try:
            dados = self.gerar(
                settings,
                PROMPT_PROPOSITOR,
                _json({"diagnostico": relato.diagnostico, "evidencias": evidencias}),
                SCHEMA_ACAO,
            )
        except Exception:
            logger.exception("Propositor usou a ação padrão")
            return padrao, justificativa_padrao
        acao = dados.get("acao")
        if acao not in ACOES:
            acao = padrao
        justificativa = limpar(dados.get("justificativa"))
        if not justificativa or not texto_usa_so(justificativa, permitidos):
            justificativa = justificativa_padrao
        return acao, justificativa

    def _comunicar(self, settings, relato, evidencias, permitidos, acao: str | None) -> str:
        padrao = _resposta_padrao(relato, evidencias, acao)
        contexto = {
            "linha": relato.linha,
            "local": relato.local,
            "problema": relato.problema,
            "evidencias": evidencias,
            "acao_decidida": acao or "",
            "acao_em_palavras": ACOES_TEXTO.get(acao or "", ""),
        }
        texto, _usou_medicao = self._texto(
            settings,
            PROMPT_COMUNICADOR,
            _json(contexto),
            SCHEMA_RESPOSTA,
            "resposta",
            permitidos,
            padrao,
        )
        return texto

    def _texto(self, settings, prompt, usuario, schema, campo, permitidos, padrao) -> tuple[str, bool]:
        aviso = ""
        for _ in range(2):
            try:
                dados = self.gerar(settings, prompt + aviso, usuario, schema)
            except SemModelo:
                return padrao, True
            except Exception:
                logger.exception("Agente não respondeu; usando o texto das ferramentas")
                return padrao, True
            texto = limpar(dados.get(campo))
            if texto and texto_usa_so(texto, permitidos):
                return texto, False
            aviso = "\nA tentativa anterior citou número que não está nos dados. Reescreva sem esse número."
        return padrao, True


def _sem_acento(texto: str) -> str:
    return texto.translate(str.maketrans("áàâãéêíóôõúç", "aaaaeeiooouc"))


def _citado(valor: object, corpus: str) -> str:
    nome = " ".join(str(valor or "").split())[:80]
    chave = " ".join(_sem_acento(nome.casefold()).split())
    if len(chave) < 3 or chave not in corpus:
        return ""
    return nome


def _linha_citada(valor: object, corpus: str) -> str:
    numero = re.sub(r"\D", "", str(valor or ""))
    if not 2 <= len(numero) <= 4:
        return ""
    citados = set(re.findall(r"\d{2,4}", corpus))
    if numero in citados or numero.lstrip("0") in citados:
        return numero.lstrip("0") or numero
    return ""


def validar_decisao(relato, dados) -> dict:
    if relato.status != "aguardando_decisao":
        raise EntradaInvalida("Esta denúncia não está aguardando decisão.")
    decisao = dados.decisao
    comentario = limpar(dados.comentario, 500)
    if decisao in {"editar", "rejeitar"} and not comentario:
        raise EntradaInvalida("Comentário obrigatório ao editar ou rejeitar.")
    acao_final = relato.acao_proposta
    if decisao == "editar":
        acao_final = dados.acao_final
        if acao_final not in ACOES:
            raise EntradaInvalida("Escolha uma ação da lista.")
    elif decisao == "rejeitar":
        acao_final = None
    elif decisao != "aprovar":
        raise EntradaInvalida("Decisão inválida.")
    return {
        "decisao": decisao,
        "comentario": comentario,
        "acao_final": acao_final,
        "acao_proposta": relato.acao_proposta,
        "operador": "painel",
    }


def intencao_por_regra(relato, texto: str) -> str:
    limpo = " ".join(str(texto or "").split())
    if len(limpo) < 2:
        return "continuar"
    dobrado = _sem_acento(limpo.casefold())
    if any(frase in dobrado for frase in _FRASE_NOVA):
        return "nova"
    linhas = set(_LINHA.findall(dobrado))
    linhas.update(_LINHA_LONGA.findall(dobrado))
    if not relato.linha or not linhas:
        return "continuar"
    if relato.linha not in linhas or any(item != relato.linha for item in linhas):
        return "nova"
    return "continuar"


def _resumo(relato, severidade: str | None) -> dict:
    return {
        "linha": relato.linha,
        "local": relato.local,
        "problema": relato.problema,
        "urgencia": relato.urgencia,
        "descricao_foto": relato.descricao_foto or "",
        "severidade": severidade,
    }


def _diagnostico_padrao(relato, evidencias: list[dict]) -> str:
    oficial = achar(evidencias, "get_official_metrics")
    if not oficial.get("disponivel"):
        return (
            f"Linha {relato.linha} em {relato.local}. "
            "Não há medição oficial nesta janela."
        )
    return (
        f"Linha {relato.linha} em {relato.local}. Headway real de "
        f"{oficial['headway_real_min']} min contra {oficial['headway_planejado_min']} min planejados."
    )


def _resposta_padrao(relato, evidencias: list[dict], acao: str | None) -> str:
    oficial = achar(evidencias, "get_official_metrics")
    if not oficial.get("disponivel"):
        return (
            f"Denúncia registrada: linha {relato.linha}, {relato.local}. "
            f"{relato.problema}. Não há medição oficial nesta janela. A operação vai verificar."
        )
    texto = (
        f"Sobre a linha {relato.linha} em {relato.local}: a medição consultada mostra headway de "
        f"{oficial['headway_real_min']} min contra {oficial['headway_planejado_min']} min planejados."
    )
    previsao = achar(evidencias, "get_predictions")
    if previsao.get("disponivel"):
        texto += f" A próxima chegada prevista está em cerca de {previsao['previsao_min']} min."
    if acao in ACOES_TEXTO:
        texto += f" A operação decidiu {ACOES_TEXTO[acao]}."
    elif classificar(evidencias) == "rotina":
        texto += " O intervalo segue dentro da referência."
    return texto


def _insight_padrao(fatos: list[dict]) -> str:
    primeiro = fatos[0]
    texto = f"A linha {primeiro['linha']} concentra {primeiro['relatos']} relatos."
    if "headway_real_min" in primeiro:
        texto += (
            f" A medição consultada mostra headway de {primeiro['headway_real_min']} min "
            f"contra {primeiro['headway_planejado_min']} min planejados."
        )
    return texto
