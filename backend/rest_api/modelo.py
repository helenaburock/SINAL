"""Chamada JSON ao Gemini, compartilhada pelos agentes."""

from __future__ import annotations

import base64
import logging

import httpx

from rest_api.config import Settings
from rest_api.triagem import SemModelo, extrair_json, extrair_texto

logger = logging.getLogger(__name__)

PROMPT_FALA = """Transcreva o áudio em português do Brasil.
A pessoa fala sobre ônibus no Rio de Janeiro: linha, ponto, atraso, lotação ou chuva.
Devolva somente a fala, sem aspas e sem comentário.
Não invente número de linha, nome de lugar nem minuto que não foram ditos.
Se o áudio estiver vazio ou incompreensível, devolva string vazia.
"""

SCHEMA_FALA = {
    "type": "OBJECT",
    "properties": {"transcricao": {"type": "STRING"}},
    "required": ["transcricao"],
}


def gerar_json(settings: Settings, prompt: str, usuario: str, schema: dict) -> dict:
    if not settings.gemini_api_key:
        raise SemModelo()
    pedido = {
        "systemInstruction": {"parts": [{"text": prompt}]},
        "contents": [{"role": "user", "parts": [{"text": usuario}]}],
        "generationConfig": {
            "maxOutputTokens": 700,
            "responseMimeType": "application/json",
            "responseSchema": schema,
        },
    }
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.gemini_model}:generateContent"
    )
    with httpx.Client(timeout=45) as http:
        resposta = http.post(url, params={"key": settings.gemini_api_key}, json=pedido)
    if resposta.status_code >= 400:
        logger.error("Gemini HTTP %s: %s", resposta.status_code, resposta.text[:500])
        raise RuntimeError(f"Gemini HTTP {resposta.status_code}")
    dados = extrair_json(extrair_texto(resposta.json()))
    if not isinstance(dados, dict):
        raise RuntimeError("JSON do Gemini não é um objeto")
    return dados


def transcrever(settings: Settings, audio: bytes, mime: str) -> str:
    if not settings.gemini_api_key:
        raise SemModelo()
    mime = (mime or "audio/webm").split(";", 1)[0].strip().lower()
    pedido = {
        "systemInstruction": {"parts": [{"text": PROMPT_FALA}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "inlineData": {
                            "mimeType": mime,
                            "data": base64.b64encode(audio).decode("ascii"),
                        }
                    },
                    {"text": "Transcreva este áudio."},
                ],
            }
        ],
        "generationConfig": {
            "maxOutputTokens": 400,
            "responseMimeType": "application/json",
            "responseSchema": SCHEMA_FALA,
        },
    }
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.gemini_model}:generateContent"
    )
    with httpx.Client(timeout=45) as http:
        resposta = http.post(url, params={"key": settings.gemini_api_key}, json=pedido)
    if resposta.status_code >= 400:
        logger.error("Gemini HTTP %s: %s", resposta.status_code, resposta.text[:500])
        raise RuntimeError(f"Gemini HTTP {resposta.status_code}")
    dados = extrair_json(extrair_texto(resposta.json()))
    if not isinstance(dados, dict):
        raise RuntimeError("JSON do Gemini não é um objeto")
    return " ".join(str(dados.get("transcricao") or "").split())[:4000]
