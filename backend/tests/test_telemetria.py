from rest_api.main import app
from rest_api.telemetria import montar_telemetria
from test_onibus import AGORA, catalogo_reto, chuva_seca, frota, veiculo


def test_resume_frota_e_marca_gps_atrasado():
    painel = montar_telemetria(
        catalogo_reto(),
        frota(veiculo(1000, 5, "1", 20), veiculo(2000, 0, "2", 200)),
        chuva_seca(),
        AGORA,
    )
    assert painel["totais"] == {
        "veiculos": 2,
        "linhas": 1,
        "em_movimento": 1,
        "parados": 1,
        "gps_atrasado": 1,
    }
    assert painel["linhas"][0]["numero"] == "483"
    assert painel["linhas"][0]["gps_atrasado"] == 1
    assert painel["linhas"][0]["velocidade_kmh"] == 18
    assert painel["detalhe"] is None
    assert painel["idade_feed_s"] == 30
    assert painel["chuva"]["com_chuva"] == 0


def test_linha_traz_intervalo_e_tracado():
    outro = veiculo(0, 4, "3")
    outro["route_id"] = "R3"
    outro["modo"] = "brt"
    painel = montar_telemetria(
        catalogo_reto(),
        frota(veiculo(0, 5, "1"), veiculo(11132, 5, "2"), outro),
        {"estacoes": [{"estacao": "Copacabana", "lat": -22.95, "lon": -43.2, "mm_15min": 0, "mm_1h": 8}], "erro": False},
        AGORA,
        "0483",
    )
    detalhe = painel["detalhe"]
    assert painel["linha"] == "483"
    assert painel["totais"]["veiculos"] == 3
    assert detalhe["veiculos"] == 2
    assert detalhe["numero"] == "483"
    assert detalhe["headway_planejado_min"] == 10
    assert detalhe["headway_observado_min"] == 37
    assert detalhe["intervalo_furado"] is True
    assert detalhe["tracados"]
    assert detalhe["tracados"][0][0] == [-23.0, -43.2]
    assert painel["chuva"]["com_chuva"] == 1
    assert painel["chuva"]["maior"]["estacao"] == "Copacabana"


def test_linha_desconhecida_nao_inventa_trajeto():
    painel = montar_telemetria(catalogo_reto(), frota(veiculo(1000, 5)), chuva_seca(), AGORA, "999")
    assert painel["linha"] == "999"
    assert painel["detalhe"] is None
    assert painel["totais"]["veiculos"] == 1


def test_resume_as_respostas_sem_expor_o_chat(cliente):
    from datetime import datetime, timezone

    from rest_api.db import obter_sessao
    from rest_api.models import Mensagem, Relato
    from rest_api.telemetria import resumo_respostas

    db = obter_sessao()
    cedo = datetime(2026, 11, 28, 18, 0, tzinfo=timezone.utc)
    tarde = datetime(2026, 11, 28, 18, 5, tzinfo=timezone.utc)
    db.add_all(
        [
            Relato(
                id="r1",
                chat_id="5511999999999@c.us",
                status="consulta",
                texto_bruto="quando vem o 474",
                linha="474",
                local="Rio Branco",
                criado_em=cedo,
                atualizado_em=cedo,
            ),
            Relato(
                id="r2",
                chat_id="outra-conversa@lid",
                status="aguardando_esclarecimento",
                texto_bruto="o ônibus não passa",
                criado_em=tarde,
                atualizado_em=tarde,
            ),
        ]
    )
    db.flush()
    db.add(
        Mensagem(
            id="m1",
            relato_id="r1",
            chat_id="5511999999999@c.us",
            ordem=1,
            tipo="cidadao",
            texto="quando vem o 474 na Rio Branco",
            criado_em=cedo,
        )
    )
    db.add(
        Mensagem(
            id="m2",
            relato_id="r1",
            chat_id="5511999999999@c.us",
            ordem=2,
            tipo="ack",
            texto="Recebemos sua denúncia e já estamos verificando.",
            criado_em=cedo,
        )
    )
    db.add(
        Mensagem(
            id="m3",
            relato_id="r1",
            chat_id="5511999999999@c.us",
            ordem=3,
            tipo="resposta",
            texto="Chega em 7 min.",
            criado_em=cedo,
        )
    )
    db.add(
        Mensagem(
            id="m4",
            relato_id="r2",
            chat_id="outra-conversa@lid",
            ordem=1,
            tipo="cidadao",
            texto="o ônibus não passa",
            criado_em=tarde,
        )
    )
    db.add(
        Mensagem(
            id="m5",
            relato_id="r2",
            chat_id="outra-conversa@lid",
            ordem=2,
            tipo="pergunta",
            texto="Qual linha?",
            criado_em=tarde,
        )
    )
    db.commit()

    painel = resumo_respostas(db)
    assert painel["totais"] == {
        "mensagens": 2,
        "conversas": 2,
        "respostas": 1,
        "esclarecimentos": 1,
        "erros": 0,
        "sem_retorno": 0,
    }
    assert painel["trocas"][0]["texto"] == "o ônibus não passa"
    assert painel["trocas"][0]["retorno"]["texto"] == "Qual linha?"
    assert painel["trocas"][1]["retorno"]["texto"] == "Chega em 7 min."
    assert painel["trocas"][1]["linha"] == "474"
    assert painel["linhas"] == [{"numero": "474", "mensagens": 1, "respostas": 1, "perguntas": 0}]
    assert "5511999999999" not in str(painel)
    assert "Recebemos sua denúncia" not in str(painel)

    http = cliente.get("/dashboard/telemetria/respostas")
    assert http.status_code == 200
    assert http.json()["totais"]["mensagens"] == 2
    db.close()


def test_calor_simulado_fica_nos_bairros_do_rio():
    from rest_api.telemetria import calor_denuncias

    painel = calor_denuncias()
    assert painel == calor_denuncias()
    assert painel["simulado"] is True
    assert painel["total"] == len(painel["pontos"]) == len(painel["denuncias"])
    assert painel["total"] == sum(regiao["denuncias"] for regiao in painel["regioes"])
    assert painel["regioes"][0]["nome"] == "Centro"
    assert painel["regioes"][0]["denuncias"] > painel["regioes"][-1]["denuncias"]
    for lat, lon, peso in painel["pontos"]:
        assert -23.12 <= lat <= -22.74
        assert -43.78 <= lon <= -43.10
        assert peso in (0.55, 1.0)


def test_rota_da_telemetria(cliente):
    class Servico:
        def catalogo(self):
            return catalogo_reto()

        def frota(self):
            return frota(veiculo(1000, 4))

        def chuva(self):
            return chuva_seca()

    app.state.onibus = Servico()
    resposta = cliente.get("/dashboard/telemetria")
    assert resposta.status_code == 200
    assert resposta.json()["totais"]["veiculos"] == 1
    pagina = cliente.get("/telemetria")
    assert pagina.status_code == 200
    assert "Telemetria da frota" in pagina.text
