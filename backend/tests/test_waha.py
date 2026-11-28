import json

import httpx

from rest_api.config import Settings
from rest_api.waha import enviar_textos


def test_simulador_nao_chama_o_whatsapp_e_o_waha_sim():
    pedidos = []

    def handler(request: httpx.Request) -> httpx.Response:
        pedidos.append(request)
        return httpx.Response(200, json={"ok": True})

    settings = Settings(
        database_url="sqlite:///:memory:",
        midia_dir="/tmp",
        waha_base_url="http://waha:3000",
        waha_api_key="segredo",
        waha_session="default",
        gemini_api_key="",
    )
    http = httpx.Client(transport=httpx.MockTransport(handler))
    enviar_textos(settings, "5511@c.us", ["Olá"], "simulador", http)
    assert pedidos == []
    enviar_textos(settings, "5511@c.us", ["Olá"], "", http)
    assert pedidos[0].url.path == "/api/sendText"
    assert pedidos[0].headers["x-api-key"] == "segredo"
    corpo = json.loads(pedidos[0].content)
    assert corpo["chatId"] == "5511@c.us"
    assert corpo["text"] == "Olá"
    assert corpo["session"] == "default"
