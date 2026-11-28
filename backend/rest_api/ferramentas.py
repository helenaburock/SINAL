"""Medições que os agentes podem citar.

Os números da linha 474 vêm do cenário da arquitetura (headway 31 contra 10,
próxima chegada em 7 min). Linha fora desse cenário devolve medição vazia:
o texto não ganha um número no lugar.
"""

from __future__ import annotations

from uuid import uuid4

# Cenário da demo, até a ingestão gravar a medição oficial.
CENARIO = {
    "474": {
        "headway_planejado_min": 10,
        "headway_real_min": 31,
        "previsao_min": 7,
        "comboio": False,
        "eventos": [],
    }
}

FERRAMENTAS = (
    "get_planned_trips",
    "get_vehicle_positions",
    "get_predictions",
    "get_official_metrics",
    "get_street_events",
    "get_reference_table",
)

FATOR_HEADWAY = 2


def novo_id() -> str:
    return "tc-" + uuid4().hex[:8]


def _base(nome: str, linha: str, fonte: str, disponivel: bool) -> dict:
    return {
        "ferramenta": nome,
        "id": novo_id(),
        "linha": linha,
        "fonte": fonte,
        "disponivel": disponivel,
    }


def coletar(linha: str) -> list[dict]:
    med = CENARIO.get(linha or "")
    referencia = _base("get_reference_table", linha, "regra", True)
    referencia.update(
        {
            "metrica": "buraco_de_headway",
            "fator": FATOR_HEADWAY,
            "descricao": "crítico quando o headway real passa de 2 vezes o planejado",
        }
    )
    if med is None:
        vazias = [
            _base(nome, linha, "sem_medicao", False)
            for nome in FERRAMENTAS
            if nome != "get_reference_table"
        ]
        vazias.append(referencia)
        return vazias

    fonte = "cenario_demo"
    planejado = _base("get_planned_trips", linha, fonte, True)
    planejado["headway_planejado_min"] = med["headway_planejado_min"]
    posicoes = _base("get_vehicle_positions", linha, fonte, True)
    posicoes["comboio"] = med["comboio"]
    previsao = _base("get_predictions", linha, fonte, True)
    previsao["previsao_min"] = med["previsao_min"]
    oficial = _base("get_official_metrics", linha, fonte, True)
    oficial["headway_planejado_min"] = med["headway_planejado_min"]
    oficial["headway_real_min"] = med["headway_real_min"]
    eventos = _base("get_street_events", linha, fonte, True)
    eventos["eventos"] = list(med["eventos"])
    return [planejado, posicoes, previsao, oficial, eventos, referencia]


def achar(evidencias: list[dict], nome: str) -> dict:
    for item in evidencias:
        if item.get("ferramenta") == nome:
            return item
    return {"ferramenta": nome, "disponivel": False}


def classificar(evidencias: list[dict]) -> str:
    oficial = achar(evidencias, "get_official_metrics")
    if not oficial.get("disponivel"):
        return "inconclusivo"
    fator = achar(evidencias, "get_reference_table").get("fator", FATOR_HEADWAY)
    plano = oficial.get("headway_planejado_min") or 0
    real = oficial.get("headway_real_min") or 0
    buraco = bool(plano) and real > fator * plano
    posicoes = achar(evidencias, "get_vehicle_positions")
    if posicoes.get("disponivel") and posicoes.get("comboio"):
        return "critico"
    if buraco:
        return "critico"
    grupo = achar(evidencias, "agrupar_relatos")
    if int(grupo.get("n_relatos") or 0) >= 3 and buraco:
        return "critico"
    return "rotina"


def acao_padrao(evidencias: list[dict]) -> str:
    posicoes = achar(evidencias, "get_vehicle_positions")
    if posicoes.get("disponivel") and posicoes.get("comboio"):
        return "segurar_onibus"
    if classificar(evidencias) == "critico":
        return "despachar_reserva"
    return "monitorar"
