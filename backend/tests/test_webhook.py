import base64

from rest_api.grafo import obter_grafo
from rest_api.main import app, get_triagem
from rest_api.servico import ACK
from rest_api.triagem import Extracao

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class TriagemFixa:
    def __init__(self, resultados):
        self.resultados = list(resultados)
        self.historicos = []

    def analisar(self, historico):
        self.historicos.append(historico)
        return self.resultados.pop(0)


def extracao(**kwargs) -> Extracao:
    base = dict(
        linha="",
        local="",
        problema="",
        urgencia="media",
        confianca=0.9,
        descricao_foto="",
        resposta="",
    )
    base.update(kwargs)
    return Extracao(**base)


def enviar(cliente, chat, texto, waha_id, foto=None):
    media = None
    if foto is not None:
        media = {"mimetype": "image/png", "data": base64.b64encode(foto).decode()}
    return cliente.post(
        "/webhooks/waha",
        headers={"X-Sinal-Canal": "simulador"},
        json={
            "event": "message",
            "payload": {
                "id": waha_id,
                "chatId": chat,
                "body": texto,
                "fromMe": False,
                "hasMedia": foto is not None,
                "media": media,
            },
        },
    )


def test_health_e_simulador(cliente):
    assert cliente.get("/health").json()["status"] == "ok"
    pagina = cliente.get("/simulador")
    assert pagina.status_code == 200
    assert "Denúncia" in pagina.text
    assert "/webhooks/waha" in pagina.text
    assert cliente.get("/", follow_redirects=False).headers["location"] == "/simulador"


def test_conversa_completa_sem_abrir_outra_denuncia(cliente):
    fixa = TriagemFixa(
        [
            extracao(linha="474", problema="não passa", resposta="Em qual ponto você está?"),
            extracao(local="Rio Branco", resposta="Qual a linha?"),
        ]
    )
    app.dependency_overrides[get_triagem] = lambda: fixa
    primeira = enviar(cliente, "cidadao@c.us", "o 474 não passa há 40 min", "m1")
    assert primeira.status_code == 200
    corpo = primeira.json()
    relato_id = corpo["relato"]["id"]
    assert corpo["relato"]["status"] == "aguardando_esclarecimento"
    assert obter_grafo().pausa(relato_id)["tipo"] == "esclarecimento"
    textos = [m["texto"] for m in corpo["mensagens"] if m["papel"] == "sinal"]
    assert textos[0] == ACK
    assert textos[1] == "Em qual ponto você está?"

    segunda = enviar(cliente, "cidadao@c.us", "ponto da Rio Branco", "m2")
    corpo = segunda.json()
    assert corpo["relato"]["id"] == relato_id
    assert corpo["relato"]["status"] == "triada"
    assert corpo["relato"]["linha"] == "474"
    assert corpo["relato"]["local"] == "Rio Branco"
    assert corpo["mensagens"][-1]["resumo"]["linha"] == "474"
    assert "Denúncia registrada" in corpo["mensagens"][-1]["texto"]
    assert len(cliente.get("/denuncias").json()) == 1

    app.dependency_overrides[get_triagem] = lambda: TriagemFixa(
        [extracao(linha="483", local="Central", problema="lotado")]
    )
    terceira = enviar(cliente, "cidadao@c.us", "agora a 483 na Central está lotada", "m3")
    assert terceira.json()["relato"]["id"] != relato_id
    assert len(cliente.get("/denuncias").json()) == 2


def test_foto_vai_para_a_ia_e_fica_so_referenciada(cliente):
    fixa = TriagemFixa(
        [
            extracao(
                linha="474",
                local="Rio Branco",
                problema="não passa",
                descricao_foto="letreiro da linha 474",
            )
        ]
    )
    app.dependency_overrides[get_triagem] = lambda: fixa
    resposta = enviar(cliente, "foto@c.us", "não passa", "f1", foto=PNG)
    assert resposta.status_code == 200
    corpo = resposta.json()
    assert corpo["relato"]["status"] == "triada"
    assert "iVBORw0KGgo" not in corpo["relato"]["texto_bruto"]
    assert fixa.historicos[0][0].imagem.startswith(b"\x89PNG")
    assert corpo["mensagens"][-1]["resumo"]["tem_foto"] is True
    assert corpo["mensagens"][-1]["resumo"]["descricao_foto"] == "letreiro da linha 474"
    midia = cliente.get(corpo["mensagens"][0]["midia_url"])
    assert midia.status_code == 200
    assert midia.content == PNG
    assert midia.headers["content-type"].startswith("image/png")


def test_sem_chave_guarda_e_nao_abre_outra(cliente):
    primeira = enviar(cliente, "sem@c.us", "o ônibus não passa", "s1")
    assert primeira.status_code == 200
    assert primeira.json()["relato"]["status"] == "erro_triagem"
    assert "Gemini" in primeira.json()["mensagens"][-1]["texto"]
    segunda = enviar(cliente, "sem@c.us", "linha 474", "s2")
    assert segunda.json()["relato"]["id"] == primeira.json()["relato"]["id"]


def test_mensagem_repetida_nao_duplica(cliente):
    app.dependency_overrides[get_triagem] = lambda: TriagemFixa(
        [extracao(problema="atraso", resposta="Qual a linha?")]
    )
    primeira = enviar(cliente, "dup@c.us", "está atrasado", "mesmo")
    segunda = enviar(cliente, "dup@c.us", "outro texto", "mesmo")
    assert segunda.json()["duplicada"] is True
    assert len(segunda.json()["mensagens"]) == len(primeira.json()["mensagens"])


def test_ignora_eco_e_evento_estranho_e_recusa_vazio(cliente):
    eco = cliente.post(
        "/webhooks/waha",
        json={"event": "message", "payload": {"fromMe": True, "chatId": "a@c.us", "body": "oi", "id": "z"}},
    )
    assert eco.json()["ignorado"] is True
    outro = cliente.post("/webhooks/waha", json={"event": "session.status", "payload": {}})
    assert outro.json()["ignorado"] is True
    vazio = cliente.post(
        "/webhooks/waha",
        json={"event": "message", "payload": {"chatId": "a@c.us", "body": "  ", "id": "1"}},
    )
    assert vazio.status_code == 422
    assert cliente.get("/denuncias").json() == []


def test_audio_vira_texto_da_denuncia(cliente, monkeypatch):
    def ouvir(_settings, audio, mime):
        assert audio.startswith(b"OggS")
        assert mime == "audio/ogg"
        return "o 474 não passa na Rio Branco"

    monkeypatch.setattr("rest_api.servico.transcrever", ouvir)
    fixa = TriagemFixa(
        [extracao(linha="474", local="Rio Branco", problema="não passa")]
    )
    app.dependency_overrides[get_triagem] = lambda: fixa
    ogg = base64.b64encode(b"OggS" + b"\x00" * 32).decode()
    resposta = cliente.post(
        "/webhooks/waha",
        headers={"X-Sinal-Canal": "simulador"},
        json={
            "event": "message",
            "payload": {
                "id": "voz1",
                "chatId": "voz@c.us",
                "body": "",
                "fromMe": False,
                "hasMedia": True,
                "media": {"mimetype": "audio/ogg; codecs=opus", "data": ogg},
            },
        },
    )
    assert resposta.status_code == 200
    corpo = resposta.json()
    assert corpo["relato"]["status"] == "triada"
    assert "474" in corpo["relato"]["texto_bruto"]
    assert "Rio Branco" in corpo["relato"]["texto_bruto"]
    assert fixa.historicos[0][0].imagem is None
    assert "Rio Branco" in fixa.historicos[0][0].texto
    cidadao = corpo["mensagens"][0]
    assert cidadao["mime"] == "audio/ogg"
    midia = cliente.get(cidadao["midia_url"])
    assert midia.status_code == 200
    assert midia.content.startswith(b"OggS")
    assert midia.headers["content-type"].startswith("audio/ogg")
    pagina = cliente.get("/simulador")
    assert "Gravar áudio" in pagina.text


def test_audio_incompreensivel_pede_para_repetir(cliente, monkeypatch):
    monkeypatch.setattr("rest_api.servico.transcrever", lambda *_args, **_kwargs: "  ")
    ogg = base64.b64encode(b"OggS" + b"\x00" * 16).decode()
    resposta = cliente.post(
        "/webhooks/waha",
        json={
            "event": "message",
            "payload": {
                "id": "voz2",
                "chatId": "mudo@c.us",
                "body": "",
                "fromMe": False,
                "hasMedia": True,
                "media": {"mimetype": "audio/ogg", "data": ogg},
            },
        },
    )
    assert resposta.status_code == 200
    corpo = resposta.json()
    assert corpo["relato"]["status"] == "aguardando_esclarecimento"
    assert "ouvir" in corpo["mensagens"][-1]["texto"]


def test_sessao_segue_no_mesmo_caso_sem_repetir_o_registro(cliente):
    class Api:
        def __init__(self):
            self.chamadas = []

        def perguntar(self, _settings, pergunta, linha=None, local=None, audio=None):
            self.chamadas.append((pergunta, linha, local))
            return {
                "resposta": "O 474 na Rio Branco segue no GPS. O próximo passa em cerca de 5 min.",
                "linha": linha,
                "local": local,
                "fontes": ["GPS dos ônibus (GTFS-Realtime, SMTR)"],
            }

    api = Api()
    app.state.onibus = api
    fixa = TriagemFixa(
        [extracao(linha="474", local="Rio Branco", problema="não passa")]
    )
    app.dependency_overrides[get_triagem] = lambda: fixa
    primeira = enviar(cliente, "sessao@c.us", "o 474 não passa na Rio Branco", "ss1").json()
    segunda = enviar(cliente, "sessao@c.us", "obrigado, ainda não passou", "ss2").json()
    assert segunda["relato"]["id"] == primeira["relato"]["id"]
    assert len(cliente.get("/denuncias").json()) == 1
    textos = [m["texto"] for m in segunda["mensagens"]]
    assert textos.count(ACK) == 1
    assert "Denúncia registrada" not in textos[-1]
    assert "Recebemos" not in textos[-1]
    assert textos[-1].startswith("O 474 na Rio Branco")
    assert api.chamadas == [("obrigado, ainda não passou", "474", "Rio Branco")]
    assert len(fixa.historicos) == 1


def test_sessao_o_modelo_reescreve_a_api_e_numero_inventado_cai(cliente):
    from rest_api.agente_onibus import ServicoOnibus
    from rest_api.triagem import SemModelo
    from test_onibus import AGORA, catalogo_reto, chuva_seca, frota, veiculo

    def fiel(_settings, _prompt, _usuario, schema):
        if "sobre_onibus" in schema["properties"]:
            raise SemModelo()
        return {
            "resposta": "Confirmado: chega em Rio Branco em cerca de 5 min, a 3000 m e 36 km/h."
        }

    def inventa(_settings, _prompt, _usuario, schema):
        if "sobre_onibus" in schema["properties"]:
            raise SemModelo()
        return {"resposta": "Chega em 99 min."}

    fixa = TriagemFixa(
        [
            extracao(linha="483", local="Rio Branco", problema="não passa"),
            extracao(linha="483", local="Rio Branco", problema="não passa"),
        ]
    )
    app.dependency_overrides[get_triagem] = lambda: fixa
    base = dict(
        catalogo=catalogo_reto(),
        frota=lambda: frota(veiculo(2000, 10)),
        chuva=chuva_seca,
        relogio=lambda: AGORA,
    )
    app.state.onibus = ServicoOnibus(gerar=fiel, **base)
    fiel_resp = enviar(cliente, "reescrita@c.us", "o 483 não passa na Rio Branco", "rw1").json()
    seguida = enviar(cliente, "reescrita@c.us", "quando ele passa?", "rw2").json()
    assert seguida["relato"]["id"] == fiel_resp["relato"]["id"]
    assert seguida["mensagens"][-1]["texto"].startswith("Confirmado")
    assert "99" not in seguida["mensagens"][-1]["texto"]

    app.state.onibus = ServicoOnibus(gerar=inventa, **base)
    enviar(cliente, "inventa@c.us", "o 483 não passa na Rio Branco", "rw3")
    caida = enviar(cliente, "inventa@c.us", "quando ele passa?", "rw4").json()
    texto = caida["mensagens"][-1]["texto"]
    assert "99" not in texto
    assert "5" in texto
    assert "Rio Branco" in texto


def test_sessao_expira_e_a_proxima_mensagem_abre_outra(cliente, monkeypatch):
    from datetime import datetime, timedelta, timezone

    class Relogio:
        def __init__(self):
            self.momento = datetime(2026, 11, 28, 15, tzinfo=timezone.utc)

        def __call__(self):
            return self.momento

    relogio = Relogio()
    monkeypatch.setattr("rest_api.servico.agora", relogio)
    fixa = TriagemFixa(
        [
            extracao(linha="474", local="Rio Branco", problema="não passa"),
            extracao(linha="474", local="Rio Branco", problema="não passa"),
        ]
    )
    app.dependency_overrides[get_triagem] = lambda: fixa
    primeira = enviar(cliente, "velha@c.us", "o 474 não passa na Rio Branco", "sv1").json()
    relogio.momento = relogio.momento + timedelta(minutes=31)
    segunda = enviar(cliente, "velha@c.us", "ainda não passou", "sv2").json()
    assert segunda["relato"]["id"] != primeira["relato"]["id"]
    assert [m["texto"] for m in segunda["mensagens"]].count(ACK) == 2
    assert len(cliente.get("/denuncias").json()) == 2


def test_chat_responde_qual_onibus_faz_o_trajeto(cliente):
    from rest_api.agente_onibus import ServicoOnibus
    from rest_api.triagem import SemModelo
    from test_onibus import AGORA, catalogo_reto, chuva_seca, frota

    app.state.agentes.rotear = lambda _settings, _texto, _historico=None, _aberta=None: {
        "destino": "trajeto",
        "origem": "Penha",
        "destino_lugar": "General Osório",
        "linha": "",
        "local": "",
    }
    app.state.onibus = ServicoOnibus(
        catalogo=catalogo_reto(),
        frota=lambda: frota(),
        chuva=chuva_seca,
        gerar=lambda *_args, **_kwargs: {"resposta": "A linha 999 faz esse trajeto."},
        relogio=lambda: AGORA,
    )
    fixa = TriagemFixa([extracao(linha="474", local="Rio Branco", problema="não passa")])
    app.dependency_overrides[get_triagem] = lambda: fixa
    corpo = enviar(
        cliente,
        "trajeto@c.us",
        "qual ônibus faz o trajeto da Penha até General Osório?",
        "tr1",
    ).json()
    assert fixa.historicos == []
    textos = [m["texto"] for m in corpo["mensagens"]]
    assert ACK not in textos
    assert "999" not in textos[-1]
    assert "483" in textos[-1]
    assert "Penha" in textos[-1]
    assert corpo["relato"]["status"] == "consulta"
    assert cliente.get("/denuncias").json() == []

    def sem_modelo(*_args, **_kwargs):
        raise SemModelo()

    app.state.onibus = ServicoOnibus(
        catalogo=catalogo_reto(),
        frota=lambda: frota(veiculo_chegada()),
        chuva=chuva_seca,
        gerar=sem_modelo,
        relogio=lambda: AGORA,
    )
    app.state.agentes.rotear = lambda _settings, _texto, _historico=None, _aberta=None: {
        "destino": "consulta",
        "origem": "",
        "destino_lugar": "",
        "linha": "483",
        "local": "Rio Branco",
    }
    consulta = enviar(cliente, "consulta@c.us", "quando o 483 chega na Rio Branco?", "tr2").json()
    assert consulta["relato"]["status"] == "consulta"
    assert "5" in consulta["mensagens"][-1]["texto"]
    assert ACK not in [m["texto"] for m in consulta["mensagens"]]
    assert cliente.get("/denuncias").json() == []


def veiculo_chegada():
    from test_onibus import veiculo

    return veiculo(2000, 10)


def test_pergunta_de_onibus_sai_da_denuncia_aberta(cliente):
    from rest_api.agente_onibus import ServicoOnibus
    from rest_api.triagem import SemModelo
    from test_onibus import AGORA, catalogo_reto, chuva_seca, frota

    fixa = TriagemFixa(
        [
            extracao(linha="467", problema="não passa", resposta="Em qual ponto você está?"),
            extracao(linha="467", local="Centro", problema="não passa"),
        ]
    )
    app.dependency_overrides[get_triagem] = lambda: fixa
    primeira = enviar(cliente, "misto@c.us", "o 467 não passa", "mx1").json()
    assert primeira["relato"]["status"] == "aguardando_esclarecimento"
    assert len(fixa.historicos) == 1

    def sem_modelo(*_args, **_kwargs):
        raise SemModelo()

    app.state.agentes.rotear = lambda _settings, _texto, _historico=None, _aberta=None: {
        "destino": "trajeto",
        "origem": "",
        "destino_lugar": "",
        "linha": "483",
        "local": "",
    }
    app.state.onibus = ServicoOnibus(
        catalogo=catalogo_reto(),
        frota=lambda: frota(),
        chuva=chuva_seca,
        gerar=sem_modelo,
        relogio=lambda: AGORA,
    )
    segunda = enviar(cliente, "misto@c.us", "qual a rota do 483", "mx2").json()
    textos = [m["texto"] for m in segunda["mensagens"]]
    assert textos.count(ACK) == 1
    assert "faz o trajeto" in textos[-1]
    assert "483" in textos[-1]
    assert "Denúncia registrada" not in textos[-1]
    assert len(fixa.historicos) == 1
    assert primeira["relato"]["status"] == "aguardando_esclarecimento"
    assert cliente.get("/denuncias").json()[0]["id"] == primeira["relato"]["id"]


def test_sem_gemini_o_chat_nao_adivinha_o_trajeto(cliente):
    from rest_api.agentes import Agentes

    app.state.agentes = Agentes()
    fixa = TriagemFixa([extracao(linha="483", local="Penha", problema="não passa")])
    app.dependency_overrides[get_triagem] = lambda: fixa
    corpo = enviar(
        cliente,
        "sem-gemini@c.us",
        "qual ônibus faz o trajeto da Penha até General Osório?",
        "tr3",
    ).json()
    assert fixa.historicos == []
    assert "Gemini" in corpo["mensagens"][-1]["texto"]
    assert "483" not in corpo["mensagens"][-1]["texto"]
    assert ACK not in [m["texto"] for m in corpo["mensagens"]]
    assert corpo["relato"]["status"] == "erro_rota"
    assert cliente.get("/denuncias").json() == []


def test_crud_nao_apaga_o_texto(cliente):
    criado = cliente.post("/denuncias", json={"chat_id": "op@c.us", "texto": "ônibus parado"}).json()
    assert criado["status"] == "recebida"
    atualizado = cliente.patch(
        f"/denuncias/{criado['id']}",
        json={"route_id": "474", "stop_id": "123", "cluster_id": "c1"},
    ).json()
    assert atualizado["texto_bruto"] == "ônibus parado"
    assert atualizado["route_id"] == "474"
    assert atualizado["stop_id"] == "123"
    lido = cliente.get(f"/denuncias/{criado['id']}").json()
    assert lido["cluster_id"] == "c1"
    assert cliente.get("/denuncias/nao-existe").status_code == 404
