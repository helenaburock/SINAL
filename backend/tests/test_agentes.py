from rest_api.agentes import Agentes, texto_usa_so
from rest_api.grafo import obter_grafo
from rest_api.ferramentas import classificar, coletar
from rest_api.main import app, get_triagem

from test_webhook import PNG, TriagemFixa, enviar, extracao


def _se_rota(schema):
    if "destino" in schema.get("properties", {}):
        return {
            "destino": "denuncia",
            "origem": "",
            "destino_lugar": "",
            "linha": "",
            "local": "",
        }
    return None


def gerador_valido(_settings, _prompt, _usuario, schema):
    rota = _se_rota(schema)
    if rota:
        return rota
    campo = next(iter(schema["properties"]))
    if campo == "acao":
        return {
            "acao": "despachar_reserva",
            "justificativa": "Headway de 31 min contra 10 planejados.",
        }
    if campo == "resposta":
        return {
            "resposta": (
                "Headway de 31 min contra 10 planejados. "
                "Próximo ônibus em cerca de 7 min."
            )
        }
    if campo == "insight":
        return {"insight": "A linha 474 teve headway de 31 min contra 10 planejados."}
    return {"diagnostico": "Headway real de 31 min contra 10 min planejados."}


def gerador_ruim(_settings, _prompt, _usuario, schema):
    rota = _se_rota(schema)
    if rota:
        return rota
    campo = next(iter(schema["properties"]))
    if campo == "acao":
        return {"acao": "despachar_reserva", "justificativa": "Atraso de 99 min."}
    return {campo: "Atraso de 99 min."}


def preparar(gerador):
    app.state.settings.gemini_api_key = "teste"
    app.state.agentes = Agentes(gerar=gerador)


def test_regra_separa_outra_linha_e_segura_o_mesmo_caso():
    from types import SimpleNamespace

    from rest_api.agentes import intencao_por_regra

    caso = SimpleNamespace(linha="474")
    assert intencao_por_regra(caso, "obrigado, ainda não passou") == "continuar"
    assert intencao_por_regra(caso, "já faz 50 min") == "continuar"
    assert intencao_por_regra(caso, "agora a 483 na Central está lotada") == "nova"
    assert intencao_por_regra(caso, "quero falar de outra denúncia") == "nova"


def test_agente_segura_a_sessao_e_nao_repete_o_registro(cliente):
    def gerador(_settings, _prompt, usuario, schema):
        rota = _se_rota(schema)
        if rota:
            return rota
        campo = next(iter(schema["properties"]))
        if campo == "intencao":
            return {"intencao": "continuar"}
        if campo == "resposta":
            if '"mensagem"' in usuario:
                return {"resposta": "Sigo no mesmo caso da linha 483."}
            return {"resposta": "A operação vai olhar a linha 483 na Central."}
        return {"diagnostico": "Sem medição nesta janela."}

    class Api:
        def perguntar(self, _settings, _pergunta, linha=None, local=None, audio=None):
            return {
                "resposta": "A linha 483 na Central segue no GPS.",
                "linha": linha,
                "local": local,
                "fontes": [],
            }

    preparar(gerador)
    app.state.onibus = Api()
    app.dependency_overrides[get_triagem] = lambda: TriagemFixa(
        [extracao(linha="483", local="Central", problema="lotado")]
    )
    primeira = enviar(cliente, "fica@c.us", "483 lotada na Central", "ag6").json()
    segunda = enviar(cliente, "fica@c.us", "obrigado, ainda está lotado?", "ag7").json()
    assert segunda["relato"]["id"] == primeira["relato"]["id"]
    assert len(cliente.get("/denuncias").json()) == 1
    textos = [m["texto"] for m in segunda["mensagens"]]
    assert textos.count("Recebemos sua denúncia e já estamos verificando.") == 1
    assert "Denúncia registrada" not in textos[-1]
    assert textos[-1] == "A linha 483 na Central segue no GPS."


def test_agente_abre_outra_quando_o_contexto_muda(cliente):
    def gerador(_settings, _prompt, _usuario, schema):
        rota = _se_rota(schema)
        if rota:
            return rota
        campo = next(iter(schema["properties"]))
        if campo == "intencao":
            return {"intencao": "nova"}
        if campo == "resposta":
            return {"resposta": "A operação vai olhar a linha 483."}
        return {"diagnostico": "Sem medição nesta janela."}

    preparar(gerador)
    app.dependency_overrides[get_triagem] = lambda: TriagemFixa(
        [
            extracao(linha="483", local="Central", problema="lotado"),
            extracao(linha="483", local="Meier", problema="lotado"),
        ]
    )
    primeira = enviar(cliente, "muda@c.us", "483 lotada na Central", "ag8").json()
    segunda = enviar(cliente, "muda@c.us", "no Meier também está impossível", "ag9").json()
    assert segunda["relato"]["id"] != primeira["relato"]["id"]
    assert len(cliente.get("/denuncias").json()) == 2


def test_linha_da_demo_e_critica_e_linha_desconhecida_nao_tem_numero():
    assert classificar(coletar("474")) == "critico"
    assert classificar(coletar("999")) == "inconclusivo"
    assert texto_usa_so("headway de 31 min", {"31"})
    assert not texto_usa_so("chega em 99 min", {"31", "10"})


def test_linha_474_espera_a_operacao_e_so_entao_cita_a_medicao(cliente):
    preparar(gerador_valido)
    app.dependency_overrides[get_triagem] = lambda: TriagemFixa(
        [extracao(linha="474", local="Rio Branco", problema="não passa", urgencia="alta")]
    )
    corpo = enviar(cliente, "fila@c.us", "o 474 não passa na Rio Branco", "ag1").json()
    relato = corpo["relato"]
    assert relato["status"] == "aguardando_decisao"
    assert obter_grafo().pausa(relato["id"])["tipo"] == "hitl"
    assert relato["severidade"] == "critico"
    assert relato["acao_proposta"] == "despachar_reserva"
    assert "31" in relato["diagnostico"]["texto"]
    assert "31" not in corpo["mensagens"][-1]["texto"]
    assert cliente.get("/dashboard/pendentes").json()[0]["id"] == relato["id"]

    decisao = cliente.post(f"/dashboard/decisao/{relato['id']}", json={"decisao": "aprovar"})
    assert decisao.status_code == 200
    final = decisao.json()
    assert final["relato"]["status"] == "respondido"
    texto = final["mensagens"][-1]["texto"]
    assert "31" in texto and "7" in texto
    assert "ônibus reserva" in texto
    assert cliente.get("/dashboard/pendentes").json() == []
    assert cliente.get("/operacao").status_code == 200
    assert "Aprovar" in cliente.get("/operacao").text


def test_numero_inventado_nao_chega_no_cidadao(cliente):
    preparar(gerador_ruim)
    app.dependency_overrides[get_triagem] = lambda: TriagemFixa(
        [extracao(linha="474", local="Rio Branco", problema="não passa")]
    )
    corpo = enviar(cliente, "ruim@c.us", "não passa", "ag2").json()
    assert "99" not in corpo["relato"]["diagnostico"]["texto"]
    assert "99" not in (corpo["relato"]["acao_justificativa"] or "")
    decisao = cliente.post(
        f"/dashboard/decisao/{corpo['relato']['id']}",
        json={"decisao": "aprovar"},
    )
    assert "99" not in decisao.json()["mensagens"][-1]["texto"]


def test_sem_medicao_nao_inventa_headway(cliente):
    preparar(gerador_ruim)
    app.dependency_overrides[get_triagem] = lambda: TriagemFixa(
        [extracao(linha="483", local="Central", problema="lotado")]
    )
    corpo = enviar(cliente, "sem-med@c.us", "483 lotada na Central", "ag3").json()
    assert corpo["relato"]["status"] == "inconclusivo"
    assert "99" not in corpo["mensagens"][-1]["texto"]
    assert "31" not in corpo["mensagens"][-1]["texto"]
    assert "medição" in corpo["mensagens"][-1]["texto"]


def test_editar_e_rejeitar_exigem_comentario(cliente):
    preparar(gerador_valido)
    app.dependency_overrides[get_triagem] = lambda: TriagemFixa(
        [extracao(linha="474", local="Rio Branco", problema="não passa")]
    )
    relato_id = enviar(cliente, "hitl@c.us", "474 na Rio Branco", "ag4").json()["relato"]["id"]
    sem_comentario = cliente.post(
        f"/dashboard/decisao/{relato_id}",
        json={"decisao": "rejeitar"},
    )
    assert sem_comentario.status_code == 422
    editada = cliente.post(
        f"/dashboard/decisao/{relato_id}",
        json={"decisao": "editar", "comentario": "melhor segurar o da frente", "acao_final": "segurar_onibus"},
    )
    assert editada.status_code == 200
    assert "segurar o ônibus da frente" in editada.json()["mensagens"][-1]["texto"]
    historico = cliente.get("/dashboard/historico").json()
    assert historico[0]["acao_final"] == "segurar_onibus"
    assert historico[0]["acao_proposta"] == "despachar_reserva"


def test_analista_cita_so_a_contagem_e_a_medicao(cliente):
    preparar(gerador_valido)
    app.dependency_overrides[get_triagem] = lambda: TriagemFixa(
        [extracao(linha="474", local="Rio Branco", problema="não passa")]
    )
    enviar(cliente, "smtr@c.us", "474", "ag5")
    insight = cliente.post("/dashboard/insights/gerar")
    assert insight.status_code == 200
    assert "474" in insight.json()["texto"]
    assert "99" not in insight.json()["texto"]
    assert insight.json()["texto"] in cliente.get("/dashboard/insights").json()[0]["texto"]


def test_foto_ainda_existe():
    assert PNG.startswith(b"\x89PNG")


def test_rotear_so_aceita_o_que_o_gemini_devolveu():
    from rest_api.triagem import SemModelo

    def gerar(_settings, _prompt, _usuario, schema):
        assert "destino" in schema["properties"]
        return {
            "destino": "trajeto",
            "origem": "Paris",
            "destino_lugar": "General Osório",
            "linha": "999",
            "local": "Copacabana",
        }

    rota = Agentes(gerar=gerar).rotear(
        None,
        "qual ônibus faz o trajeto até General Osório?",
        [],
    )
    assert rota == {
        "destino": "trajeto",
        "origem": "",
        "destino_lugar": "General Osório",
        "linha": "",
        "local": "",
    }

    def invalido(*_args, **_kwargs):
        return {"destino": "passeio", "origem": "", "destino_lugar": "", "linha": "", "local": ""}

    try:
        Agentes(gerar=invalido).rotear(None, "qual ônibus faz o trajeto da Penha", [])
    except RuntimeError:
        pass
    else:
        raise AssertionError("destino inválido não pode virar denúncia por regra")

    def sem_modelo(*_args, **_kwargs):
        raise SemModelo()

    try:
        Agentes(gerar=sem_modelo).rotear(None, "qual ônibus faz o trajeto da Penha até General Osório", [])
    except SemModelo:
        pass
    else:
        raise AssertionError("sem Gemini o roteamento não pode cair numa regra")
