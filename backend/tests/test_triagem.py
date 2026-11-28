import base64

from rest_api.triagem import (
    Extracao,
    Trecho,
    decidir_resposta,
    limpar_extracao,
    montar_pedido,
)


def test_limpa_linha_e_descarta_null():
    extracao = limpar_extracao(
        {
            "linha": "linha 474",
            "local": "null",
            "problema": "não passa",
            "urgencia": "alta",
            "confianca": 80,
            "o_que_a_foto_mostra": "nenhuma",
            "resposta": "Qual o ponto?",
        }
    )
    assert extracao.linha == "474"
    assert extracao.local == ""
    assert extracao.descricao_foto == ""
    assert extracao.confianca == 0.8
    assert extracao.urgencia == "alta"


def test_relato_completo_nao_fica_em_forma_de_pergunta():
    completo, texto = decidir_resposta("474", "Rio Branco", "não passa", "Qual a linha?")
    assert completo is True
    assert texto.startswith("Denúncia registrada")
    assert "474" in texto
    assert "Rio Branco" in texto


def test_relato_incompleto_usa_a_pergunta_do_modelo():
    completo, texto = decidir_resposta("474", "", "não passa", "Em qual ponto você está?")
    assert completo is False
    assert texto == "Em qual ponto você está?"


def test_pedido_manda_a_foto_num_unico_turno():
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    pedido = montar_pedido(
        [
            Trecho("cidadao", "o 474 não passa", png, "image/png"),
            Trecho("sinal", "Em qual ponto?"),
            Trecho("cidadao", "Rio Branco"),
        ]
    )
    assert pedido["contents"][0]["role"] == "user"
    assert len(pedido["contents"]) == 1
    partes = pedido["contents"][0]["parts"]
    assert partes[0]["inlineData"]["mimeType"] == "image/png"
    assert "474" in partes[-1]["text"]
    assert "SINAL: Em qual ponto?" in partes[-1]["text"]
    assert pedido["generationConfig"]["responseMimeType"] == "application/json"


def test_extracao_aceita_campos_vazios():
    extracao = Extracao("", "", "", "media", 0, "", "")
    assert extracao.resposta == ""
