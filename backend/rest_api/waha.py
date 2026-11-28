"""Envio de texto de volta ao WhatsApp, quando o WAHA está configurado."""

from __future__ import annotations

import httpx

from rest_api.config import Settings


def enviar_textos(
    settings: Settings,
    chat_id: str,
    textos: list[str],
    canal: str,
    cliente: httpx.Client | None = None,
) -> None:
    textos = [texto for texto in textos if texto]
    if canal == "simulador" or not settings.waha_base_url or not textos:
        return
    url = settings.waha_base_url.rstrip("/") + "/api/sendText"
    headers = {}
    if settings.waha_api_key:
        headers["X-Api-Key"] = settings.waha_api_key

    def postar(http: httpx.Client) -> None:
        for texto in textos:
            resposta = http.post(
                url,
                headers=headers,
                json={
                    "session": settings.waha_session,
                    "chatId": chat_id,
                    "text": texto,
                },
            )
            resposta.raise_for_status()

    if cliente is not None:
        postar(cliente)
        return
    with httpx.Client(timeout=15) as http:
        postar(http)
