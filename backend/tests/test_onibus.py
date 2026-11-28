import base64
import zipfile
from datetime import datetime, timezone

from google.transit import gtfs_realtime_pb2

from rest_api.agente_onibus import ServicoOnibus
from rest_api.agentes import numeros_de, texto_usa_so
from rest_api.catalogo import Catalogo, construir
from rest_api.consulta_onibus import (
    buscar_linhas,
    extrair_linha,
    montar,
    pede_lista_da_api,
    redigir,
    redigir_trajeto,
    resolver,
    rota_da_linha,
)
from rest_api.frota import ler_chuva, ler_posicoes
from rest_api.main import app

AGORA = datetime(2026, 11, 28, 18, 0, tzinfo=timezone.utc)


def catalogo_reto() -> Catalogo:
    cat = Catalogo()
    cat.rotas["R1"] = {"numero": "483", "nome": "Penha - General Osório", "tipo": "700"}
    cat.rotas["R2"] = {"numero": "474", "nome": "Saúde - Jardim de Alah", "tipo": "700"}
    cat.rotas["R3"] = {"numero": "40", "nome": "Campo Grande - Centro", "tipo": "702"}
    cat.por_numero = {"483": ["R1"], "474": ["R2"], "40": ["R3"]}
    paradas = []
    pontos = []
    for dist, nome in ((0, "Inicio"), (5000, "Rio Branco"), (11132, "General Osório")):
        lat = -23.0 + dist / 111320
        pontos.append((lat, -43.2, float(dist)))
        paradas.append({"nome": nome, "lat": lat, "lon": -43.2, "dist": float(dist)})
    pontos.insert(1, (-23.0 + 2500 / 111320, -43.2, 2500.0))
    pontos.insert(3, (-23.0 + 7500 / 111320, -43.2, 7500.0))
    cat.trajetos["SH1"] = {
        "shape_id": "SH1",
        "route_id": "R1",
        "direction_id": 0,
        "destino": "General Osório",
        "servicos": set(),
        "pontos": pontos,
        "paradas": paradas,
    }
    cat.por_sentido[("R1", 0)] = ["SH1"]
    cat.faixas["R1"] = [("", 0, 24 * 60, 600)]
    return cat


def veiculo(dist, velocidade, sufixo="1", atraso=20):
    return {
        "id": f"BUS-{sufixo}",
        "route_id": "R1",
        "direction_id": 0,
        "lat": -23.0 + dist / 111320,
        "lon": -43.2,
        "velocidade_ms": velocidade,
        "timestamp": int(AGORA.timestamp()) - atraso,
        "modo": "onibus",
    }


def frota(*veiculos, erros=()):
    return {
        "veiculos": list(veiculos),
        "feed_ts": int(AGORA.timestamp()) - 30,
        "fontes": ["onibus"],
        "erros": list(erros),
    }


def chuva_seca():
    return {"estacoes": [{"estacao": "Copacabana", "lat": -22.95, "lon": -43.2, "mm_15min": 0, "mm_1h": 0}], "erro": False}


def pedir(texto, linha=None, local=None):
    pedido = resolver(texto, catalogo_reto(), linha, local)
    return pedido


def test_extrai_linha_e_ignora_minuto_de_espera():
    cat = catalogo_reto()
    assert extrair_linha("o 474 não passa há 40 minutos", cat) == "474"
    assert extrair_linha("linha 040", cat) == "40"
    pedido = pedir("quando o 483 chega na Rio Branco?")
    assert pedido["linha"] == "483"
    assert pedido["local"] == "Rio Branco"


def test_chegada_usa_so_numero_da_medicao():
    ev = montar(
        catalogo_reto(),
        frota(veiculo(2000, 10)),
        chuva_seca(),
        pedir("quando o 483 chega na Rio Branco?"),
        AGORA,
    )
    texto = redigir(ev)
    assert ev["chegadas"][0]["minutos"] == 5
    assert ev["chegadas"][0]["distancia_m"] == 3000
    assert ev["chegadas"][0]["velocidade_kmh"] == 36
    assert "Rio Branco" in texto
    assert texto_usa_so(texto, numeros_de(ev))


def test_onibus_parado_estima_com_15_kmh_e_chuva_entra_no_texto():
    parada = catalogo_reto().trajetos["SH1"]["paradas"][1]
    estacoes = {
        "estacoes": [
            {
                "estacao": "Centro",
                "lat": parada["lat"] + 0.001,
                "lon": parada["lon"],
                "mm_15min": 2,
                "mm_1h": 8,
            }
        ],
        "erro": False,
    }
    ev = montar(
        catalogo_reto(),
        frota(veiculo(2000, 0)),
        estacoes,
        pedir("o 483 vem na Rio Branco?"),
        AGORA,
    )
    texto = redigir(ev)
    assert ev["chegadas"][0]["velocidade_assumida"] is True
    assert ev["chegadas"][0]["velocidade_kmh"] == 15
    assert any(item["tipo"] == "chuva" for item in ev["problemas"])
    assert "Centro" in texto
    assert texto_usa_so(texto, numeros_de(ev))


def test_sem_onibus_a_frente_nao_inventa_minuto():
    ev = montar(
        catalogo_reto(),
        frota(veiculo(8000, 8)),
        {"estacoes": [], "erro": True},
        pedir("quando o 483 chega na Rio Branco?"),
        AGORA,
    )
    texto = redigir(ev)
    assert ev["chegadas"] == []
    assert "não aparece outro a caminho" in texto
    assert texto_usa_so(texto, numeros_de(ev))


def test_trajeto_acha_a_linha_no_gtfs_e_nao_inventa_outra():
    linhas, total = buscar_linhas(catalogo_reto(), "Penha", "General Osório")
    assert total == 1
    assert linhas[0]["numero"] == "483"
    assert linhas[0]["nome"] == "Penha - General Osório"
    no_ponto, _ = buscar_linhas(catalogo_reto(), "Rio Branco", "General Osório")
    assert no_ponto[0]["em_ordem"] is True
    assert no_ponto[0]["numero"] == "483"
    reverso, _ = buscar_linhas(catalogo_reto(), "General Osório", "Rio Branco")
    assert reverso == []
    texto = redigir_trajeto(
        {
            "origem": "Penha",
            "destino": "General Osório",
            "linhas_trajeto": linhas,
            "total_linhas": total,
            "linha_pedida": "",
        }
    )
    assert "483" in texto
    assert "999" not in texto
    assert texto_usa_so(texto, numeros_de({"linhas_trajeto": linhas, "total_linhas": total}))


def test_rota_da_linha_sai_do_gtfs():
    rota = rota_da_linha(catalogo_reto(), "483")
    assert rota["nome"] == "Penha - General Osório"
    assert rota["sentidos"][0]["destino"] == "General Osório"
    assert "Rio Branco" in rota["sentidos"][0]["paradas"]
    texto = redigir_trajeto(
        {
            "origem": "",
            "destino": "",
            "linha_pedida": "",
            "linhas_trajeto": [
                {
                    "numero": rota["numero"],
                    "nome": rota["nome"],
                    "sentidos": rota["sentidos"],
                }
            ],
        }
    )
    assert "483" in texto
    assert "Rio Branco" in texto
    assert "denúncia" not in texto.casefold()
    assert rota_da_linha(catalogo_reto(), "999") is None


def test_lista_sai_dos_veiculos_da_api_e_ignora_linha_sem_gps():
    assert pede_lista_da_api("quais onibus tem na api")
    assert not pede_lista_da_api("quais onibus tem na Central")
    pedido = resolver("quais onibus tem na api?", catalogo_reto(), "483", "Rio Branco")
    assert pedido["lista"] is True
    assert pedido["linha"] is None
    ev = montar(catalogo_reto(), frota(veiculo(2000, 10)), chuva_seca(), pedido, AGORA)
    texto = redigir(ev)
    assert ev["total_veiculos"] == 1
    assert ev["linhas_no_ar"] == [{"numero": "483", "nome": "Penha - General Osório", "veiculos": 1}]
    assert "474" not in texto
    assert "483:1" in texto
    assert texto_usa_so(texto, numeros_de(ev))


def test_linha_desconhecida_e_assunto_fora():
    assert "999" in redigir(montar(catalogo_reto(), frota(), chuva_seca(), pedir("linha 999"), AGORA))
    fora = resolver("qual a capital da franca", catalogo_reto(), "483", "Rio Branco")
    assert fora["sobre_onibus"] is False
    assert "Manda a linha" in redigir({"sobre_onibus": False})


def test_frase_com_numero_de_linha_entra_mesmo_sem_palavra_chave():
    pedido = resolver("me fala da 474 por favor agora", catalogo_reto(), None, None)
    assert pedido["linha"] == "474"
    assert pedido["sobre_onibus"] is True


def test_pergunta_seguinte_reusa_a_linha():
    pedido = pedir("e na General Osório?", "483", "Rio Branco")
    assert pedido["linha"] == "483"
    assert pedido["local"] == "General Osório"


def test_feed_protobuf_e_xml_de_chuva():
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.timestamp = 100
    entidade = feed.entity.add()
    entidade.id = "1"
    entidade.vehicle.vehicle.id = "A2-087"
    entidade.vehicle.trip.route_id = "R1"
    entidade.vehicle.trip.direction_id = 1
    entidade.vehicle.position.latitude = -22.9
    entidade.vehicle.position.longitude = -43.2
    entidade.vehicle.position.speed = 3.5
    entidade.vehicle.timestamp = 90
    instante, veiculos = ler_posicoes(feed.SerializeToString(), "onibus")
    assert instante == 100
    assert veiculos[0]["id"] == "A2-087"
    assert veiculos[0]["direction_id"] == 1
    assert veiculos[0]["velocidade_ms"] == 3.5
    xml = b"""<?xml version="1.0"?><estacoes>
      <estacao nome="Vidigal"><localizacao latitude="-22.99" longitude="-43.23"/>
      <chuvas m15="1.5" h01="6"/></estacao></estacoes>"""
    estacoes = ler_chuva(xml)
    assert estacoes[0]["estacao"] == "Vidigal"
    assert estacoes[0]["mm_1h"] == 6


def test_gtfs_minimo_guarda_ponto_e_intervalo(tmp_path):
    pasta = tmp_path / "gtfs"
    pasta.mkdir()
    arquivos = {
        "routes.txt": "route_id,route_short_name,route_long_name,route_type\nR1,483,Penha - General Osorio,700\n",
        "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\nS_REG,0,0,0,0,0,1,0,20200101,20300101\n",
        "trips.txt": "trip_id,route_id,service_id,trip_headsign,direction_id,shape_id\nT1,R1,S_REG,General Osorio,0,SH1\n",
        "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\nS1,Rio Branco,-22.955,-43.2\n",
        "stop_times.txt": "trip_id,stop_sequence,stop_id,shape_dist_traveled\nT1,0,S1,5000\n",
        "shapes.txt": "shape_id,shape_pt_sequence,shape_pt_lat,shape_pt_lon,shape_dist_traveled\nSH1,0,-23.0,-43.2,0\nSH1,1,-22.9,-43.2,11132\n",
        "frequencies.txt": "trip_id,start_time,end_time,headway_secs\nT1,06:00:00,23:00:00,600\n",
    }
    for nome, conteudo in arquivos.items():
        (pasta / nome).write_text(conteudo, encoding="utf-8")
    destino = tmp_path / "gtfs.zip"
    with zipfile.ZipFile(destino, "w") as pacote:
        for nome in arquivos:
            pacote.write(pasta / nome, nome)
    cat = construir(destino)
    assert cat.por_numero["483"] == ["R1"]
    parada = cat.trajetos["SH1"]["paradas"][0]
    assert parada["nome"] == "Rio Branco"
    assert parada["dist"] == 5000
    assert cat.faixas["R1"][0][3] == 600


def test_ia_classifica_frase_que_a_regra_recusa(cliente):
    def gerar(_settings, _prompt, _usuario, schema):
        if "sobre_onibus" in schema["properties"]:
            return {
                "sobre_onibus": True,
                "linha": "474",
                "local": "Rio Branco",
                "intencao": "problema",
            }
        return {"resposta": "Chega em 99 min."}

    app.state.onibus = ServicoOnibus(
        catalogo=catalogo_reto(),
        frota=lambda: frota(veiculo(2000, 10)),
        chuva=chuva_seca,
        gerar=gerar,
        relogio=lambda: AGORA,
    )
    corpo = cliente.post(
        "/onibus/perguntar",
        json={"pergunta": "busao parado demais na rio branco hoje de manha cedo"},
    ).json()
    assert corpo["linha"] is None
    assert corpo["local"] == "Rio Branco"
    assert corpo["evidencias"]["intencao"] == "problema"
    assert corpo["chegadas"][0]["numero"] == "483"
    assert "99" not in corpo["resposta"]
    assert "5" in corpo["resposta"]


def test_modelo_sem_o_ponto_cai_na_medicao_e_modelo_fiel_passa(cliente):
    def sem_ponto(_settings, _prompt, _usuario, schema):
        return {"resposta": "Chega em cerca de 5 min, a 3000 m, a 36 km/h."}

    def fiel(_settings, _prompt, _usuario, schema):
        return {
            "resposta": "Confirmado: chega em Rio Branco em cerca de 5 min, a 3000 m e 36 km/h."
        }

    base = dict(
        catalogo=catalogo_reto(),
        frota=lambda: frota(veiculo(2000, 10)),
        chuva=chuva_seca,
        relogio=lambda: AGORA,
    )
    app.state.onibus = ServicoOnibus(gerar=sem_ponto, **base)
    sem = cliente.post("/onibus/perguntar", json={"pergunta": "quando o 483 chega na Rio Branco?"}).json()
    assert "Rio Branco" in sem["resposta"]
    assert "Confirmado" not in sem["resposta"]

    app.state.onibus = ServicoOnibus(gerar=fiel, **base)
    com = cliente.post("/onibus/perguntar", json={"pergunta": "quando o 483 chega na Rio Branco?"}).json()
    assert com["resposta"].startswith("Confirmado")
    assert com["chegadas"][0]["minutos"] == 5


def test_endpoint_responde_a_chegada_e_rejeita_numero_inventado(cliente):
    def gerador_ruim(_settings, _prompt, _usuario, schema):
        return {"resposta": "Chega em 99 min."}

    app.state.onibus = ServicoOnibus(
        catalogo=catalogo_reto(),
        frota=lambda: frota(veiculo(2000, 10)),
        chuva=chuva_seca,
        gerar=gerador_ruim,
        relogio=lambda: AGORA,
    )
    resposta = cliente.post("/onibus/perguntar", json={"pergunta": "quando o 483 chega na Rio Branco?"})
    assert resposta.status_code == 200
    corpo = resposta.json()
    assert "99" not in corpo["resposta"]
    assert "5" in corpo["resposta"]
    assert corpo["chegadas"][0]["minutos"] == 5
    assert cliente.get("/onibus").status_code == 200
    pagina = cliente.get("/onibus").text
    assert "Agente dos ônibus" in pagina
    assert "Gravar pergunta" in pagina


def test_audio_da_consulta_vira_pergunta(cliente):
    def ouvir(_settings, audio, mime):
        assert audio.startswith(b"OggS")
        assert mime == "audio/ogg"
        return "quando o 483 chega na Rio Branco?"

    app.state.onibus = ServicoOnibus(
        catalogo=catalogo_reto(),
        frota=lambda: frota(veiculo(2000, 10)),
        chuva=chuva_seca,
        gerar=lambda *_args, **_kwargs: {"resposta": "Chega em 99 min."},
        ouvir=ouvir,
        relogio=lambda: AGORA,
    )
    ogg = base64.b64encode(b"OggS" + b"\x00" * 24).decode()
    resposta = cliente.post(
        "/onibus/perguntar",
        json={"pergunta": "", "audio": {"mime": "audio/ogg", "data": ogg}},
    )
    assert resposta.status_code == 200
    corpo = resposta.json()
    assert corpo["transcricao"].startswith("quando o 483")
    assert "Rio Branco" in corpo["resposta"]
    assert "99" not in corpo["resposta"]
    vazio = cliente.post("/onibus/perguntar", json={"pergunta": ""})
    assert vazio.status_code == 422
