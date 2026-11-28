"""Lê texto e foto da denúncia e devolve um relato estruturado.

A regra de completo fica no código: linha, local e problema. O modelo só interpreta.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)

PROMPT = """Você ajuda o cidadão a registrar uma denúncia de ônibus no Rio de Janeiro pelo WhatsApp.

Leia o texto e as fotos desta denúncia. A foto pode mostrar o ponto, o letreiro da linha, o ônibus, uma placa de rua ou um problema na via.

Preencha o JSON:
- linha: só o número da linha, como "474". String vazia se não der para saber.
- local: ponto, rua ou referência. String vazia se não der para saber.
- problema: o que está acontecendo, em uma frase. String vazia se não der para saber.
- urgencia: baixa, media ou alta. Use alta se o ônibus não passa, há comboio, risco ou muita gente esperando.
- confianca: número de 0 a 1.
- o_que_a_foto_mostra: uma frase sobre a foto, ou string vazia se não houver foto útil.
- resposta: mensagem curta de WhatsApp, em português, sem markdown.
  Se faltar linha ou local, faça uma única pergunta. Se a foto sugerir a linha ou o ponto, diga o que você viu e peça confirmação.
  Se linha, local e problema estiverem claros, confirme a denúncia e diga que a operação vai verificar.

Não invente número de linha nem nome de lugar que não estejam no texto ou na foto.
Não escreva a palavra null. Use string vazia.
"""

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "linha": {"type": "STRING"},
        "local": {"type": "STRING"},
        "problema": {"type": "STRING"},
        "urgencia": {"type": "STRING", "enum": ["baixa", "media", "alta"]},
        "confianca": {"type": "NUMBER"},
        "o_que_a_foto_mostra": {"type": "STRING"},
        "resposta": {"type": "STRING"},
    },
    "required": [
        "linha",
        "local",
        "problema",
        "urgencia",
        "confianca",
        "o_que_a_foto_mostra",
        "resposta",
    ],
}

VAZIOS = {
    "",
    "null",
    "none",
    "n/a",
    "na",
    "nenhum",
    "nenhuma",
    "desconhecido",
    "desconhecida",
    "nao identificado",
    "não identificado",
    "nao identificada",
    "não identificada",
    "nao sei",
    "não sei",
}


class SemModelo(Exception):
    """A chave do Gemini não está configurada."""


@dataclass
class Trecho:
    papel: str
    texto: str
    imagem: bytes | None = None
    mime: str | None = None


@dataclass
class Extracao:
    linha: str
    local: str
    problema: str
    urgencia: str
    confianca: float
    descricao_foto: str
    resposta: str


def limpar_campo(valor: object) -> str:
    texto = " ".join(str(valor or "").split())
    if texto.casefold() in VAZIOS:
        return ""
    return texto


def normalizar_linha(valor: object) -> str:
    texto = limpar_campo(valor)
    if not texto:
        return ""
    achado = re.search(r"\d{2,4}", texto)
    if achado:
        return achado.group(0)
    return texto[:32]


def normalizar_urgencia(valor: object) -> str:
    texto = limpar_campo(valor).casefold()
    texto = texto.replace("é", "e").replace("á", "a").replace("í", "i")
    if texto in {"alta", "high", "critica", "critico"}:
        return "alta"
    if texto in {"baixa", "low"}:
        return "baixa"
    return "media"


def normalizar_confianca(valor: object) -> float:
    try:
        numero = float(valor)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    if numero > 1 and numero <= 100:
        numero /= 100
    return max(0.0, min(1.0, numero))


def limpar_extracao(dados: dict) -> Extracao:
    return Extracao(
        linha=normalizar_linha(dados.get("linha")),
        local=limpar_campo(dados.get("local"))[:240],
        problema=limpar_campo(dados.get("problema"))[:400],
        urgencia=normalizar_urgencia(dados.get("urgencia")),
        confianca=normalizar_confianca(dados.get("confianca")),
        descricao_foto=limpar_campo(dados.get("o_que_a_foto_mostra"))[:400],
        resposta=" ".join(str(dados.get("resposta") or "").split())[:500],
    )


def confirmacao(linha: str, local: str, problema: str) -> str:
    problema = problema.rstrip(".")
    return (
        f"Denúncia registrada: linha {linha}, {local}. "
        f"{problema}. A operação vai verificar."
    )


def pergunta(linha: str, local: str, problema: str) -> str:
    if not linha and not local:
        return "Para registrar a denúncia, preciso do número da linha e do ponto ou da rua."
    if not linha and not problema:
        return f"Anotei o local ({local}). Qual é a linha e o que está acontecendo?"
    if not local and not problema:
        return f"Anotei a linha {linha}. Em qual ponto ou rua, e o que está acontecendo?"
    if not linha:
        return f"Anotei o local ({local}). Qual é o número da linha?"
    if not local:
        return f"Anotei a linha {linha}. Em qual ponto ou rua isso está acontecendo?"
    return "O que está acontecendo? Pode descrever o problema em uma frase."


def decidir_resposta(
    linha: str, local: str, problema: str, resposta_modelo: str
) -> tuple[bool, str]:
    completo = bool(linha and local and problema)
    if completo:
        if resposta_modelo and "?" not in resposta_modelo:
            return True, resposta_modelo
        return True, confirmacao(linha, local, problema)
    if resposta_modelo and "?" in resposta_modelo:
        return False, resposta_modelo
    return False, pergunta(linha, local, problema)


def montar_pedido(historico: list[Trecho]) -> dict:
    """Um único turno do cidadão.

    Os modelos novos recusam histórico com fala do modelo já preenchida.
    O que o SINAL já perguntou entra no texto da conversa.
    """
    fotos = [trecho for trecho in historico if trecho.papel == "cidadao" and trecho.imagem]
    partes: list[dict] = []
    for trecho in fotos[-3:]:
        partes.append(
            {
                "inlineData": {
                    "mimeType": trecho.mime or "image/jpeg",
                    "data": base64.b64encode(trecho.imagem or b"").decode("ascii"),
                }
            }
        )
    linhas = []
    for trecho in historico:
        quem = "Cidadão" if trecho.papel == "cidadao" else "SINAL"
        texto = " ".join(trecho.texto.split())
        marca = " [foto]" if trecho.imagem and trecho.papel == "cidadao" else ""
        if texto:
            linhas.append(f"{quem}: {texto}{marca}")
        elif marca:
            linhas.append(f"{quem}: [foto]")
    partes.append(
        {
            "text": "Conversa desta denúncia:\n" + ("\n".join(linhas) or "Cidadão: [sem texto]")
        }
    )
    return {
        "systemInstruction": {"parts": [{"text": PROMPT}]},
        "contents": [{"role": "user", "parts": partes}],
        "generationConfig": {
            "maxOutputTokens": 800,
            "responseMimeType": "application/json",
            "responseSchema": SCHEMA,
        },
    }


def extrair_texto(dados: dict) -> str:
    candidatos = dados.get("candidates") or []
    if not candidatos:
        motivo = (dados.get("promptFeedback") or {}).get("blockReason")
        raise RuntimeError(motivo or "resposta vazia do Gemini")
    partes = (candidatos[0].get("content") or {}).get("parts") or []
    texto = "\n".join(parte.get("text", "") for parte in partes if parte.get("text"))
    if not texto.strip():
        raise RuntimeError("resposta vazia do Gemini")
    return texto


def extrair_json(texto: str) -> dict:
    inicio = texto.find("{")
    if inicio < 0:
        raise ValueError("Gemini não devolveu JSON")
    dados, _fim = json.JSONDecoder().raw_decode(texto[inicio:])
    if not isinstance(dados, dict):
        raise ValueError("JSON do Gemini não é um objeto")
    return dados


class GeminiTriagem:
    def __init__(self, api_key: str, model: str, cliente: httpx.Client | None = None):
        self.api_key = api_key
        self.model = model
        self.cliente = cliente

    def analisar(self, historico: list[Trecho]) -> Extracao:
        if not self.api_key:
            raise SemModelo()
        pedido = montar_pedido(historico)
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent"
        )

        def postar(http: httpx.Client) -> httpx.Response:
            return http.post(url, params={"key": self.api_key}, json=pedido)

        if self.cliente is not None:
            resposta = postar(self.cliente)
        else:
            with httpx.Client(timeout=45) as http:
                resposta = postar(http)
        if resposta.status_code >= 400:
            logger.error("Gemini HTTP %s: %s", resposta.status_code, resposta.text[:500])
            raise RuntimeError(f"Gemini HTTP {resposta.status_code}")
        return limpar_extracao(extrair_json(extrair_texto(resposta.json())))
