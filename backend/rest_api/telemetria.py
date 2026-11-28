"""Painel ao vivo: frota no GPS, respostas e o calor simulado das denúncias.

Os números da frota saem do feed e do GTFS. As respostas saem das mensagens gravadas.
O calor é um mock fixo, espalhado por bairros do Rio, e não entra na fila real.
"""

from __future__ import annotations

import math
from datetime import datetime

from sqlalchemy import select

from rest_api.catalogo import ZONA, servicos_ativos
from rest_api.consulta_onibus import (
    CHUVA_15,
    CHUVA_1H,
    FATOR_INTERVALO,
    GPS_VELHO_S,
    MOVIMENTO_MS,
    _bloco,
    _idade,
    _trajetos,
    canonizar,
)


def _numero(catalogo, veiculo: dict) -> tuple[str, str, str]:
    rota = catalogo.rotas.get(veiculo["route_id"])
    if rota is None:
        return veiculo["route_id"], "", veiculo.get("modo") or "onibus"
    modo = "brt" if rota["tipo"] == "702" or veiculo.get("modo") == "brt" else "onibus"
    return rota["numero"], rota["nome"], modo


def _amostra(pontos: list, limite: int = 80) -> list[list[float]]:
    if not pontos:
        return []
    salto = max(1, len(pontos) // limite)
    escolhidos = list(pontos[::salto])
    if escolhidos[-1] is not pontos[-1]:
        escolhidos.append(pontos[-1])
    return [[round(lat, 5), round(lon, 5)] for lat, lon, *_ in escolhidos]


def _mediana(valores: list[int]) -> int:
    if not valores:
        return 0
    ordenados = sorted(valores)
    return ordenados[len(ordenados) // 2]


def _detalhe(catalogo, numero: str, veiculos: list[dict], agora: datetime) -> dict | None:
    route_ids = catalogo.por_numero.get(numero) or []
    if not route_ids:
        return None
    dia = agora.astimezone(ZONA).date()
    servicos = servicos_ativos(catalogo, dia)
    trajetos = _trajetos(catalogo, route_ids, servicos)
    bloco = _bloco(catalogo, numero, route_ids, veiculos, agora, servicos, trajetos)
    planejado = bloco["headway_planejado_min"]
    observado = bloco["headway_observado_min"]
    bloco["intervalo_furado"] = bool(
        observado is not None and planejado is not None and observado > FATOR_INTERVALO * planejado
    )
    por_sentido: dict[int, dict] = {}
    for item in trajetos:
        atual = por_sentido.get(item["direction_id"])
        if atual is None or len(item["pontos"]) > len(atual["pontos"]):
            por_sentido[item["direction_id"]] = item
    bloco["tracados"] = [_amostra(item["pontos"]) for item in por_sentido.values() if item["pontos"]]
    return bloco


def _chuva(chuva: dict) -> dict:
    estacoes = []
    com_chuva = 0
    maior = None
    for estacao in chuva.get("estacoes") or []:
        mm_15 = estacao["mm_15min"]
        mm_1h = estacao["mm_1h"]
        problema = mm_15 >= CHUVA_15 or mm_1h >= CHUVA_1H
        if problema:
            com_chuva += 1
        item = {
            "estacao": estacao["estacao"],
            "lat": round(estacao["lat"], 5),
            "lon": round(estacao["lon"], 5),
            "mm_15min": mm_15,
            "mm_1h": mm_1h,
            "problema": problema,
        }
        estacoes.append(item)
        if maior is None or (mm_1h, mm_15) > (maior["mm_1h"], maior["mm_15min"]):
            maior = item
    return {
        "erro": bool(chuva.get("erro")),
        "estacoes": len(estacoes),
        "com_chuva": com_chuva,
        "maior": maior,
        "pontos": estacoes,
    }


def montar_telemetria(catalogo, frota: dict, chuva: dict, agora: datetime, linha: str | None = None) -> dict:
    pedido = None
    if linha and linha.strip():
        canon = canonizar(catalogo, linha.strip())
        pedido = canon if canon in catalogo.por_numero else linha.strip()

    grupos: dict[str, dict] = {}
    veiculos = []
    da_linha = []
    em_movimento = 0
    parados = 0
    gps_atrasado = 0
    for veiculo in frota.get("veiculos") or []:
        numero, nome, modo = _numero(catalogo, veiculo)
        if pedido and numero == pedido:
            da_linha.append(veiculo)
        idade = _idade(agora, veiculo.get("timestamp"))
        parado = float(veiculo.get("velocidade_ms") or 0) < MOVIMENTO_MS
        atrasado = idade is not None and idade > GPS_VELHO_S
        kmh = int(round(float(veiculo.get("velocidade_ms") or 0) * 3.6))
        if parado:
            parados += 1
        else:
            em_movimento += 1
        if atrasado:
            gps_atrasado += 1
        grupo = grupos.get(numero)
        if grupo is None:
            grupo = {
                "numero": numero,
                "nome": nome,
                "modo": modo,
                "veiculos": 0,
                "em_movimento": 0,
                "parados": 0,
                "gps_atrasado": 0,
                "velocidades": [],
            }
            grupos[numero] = grupo
        elif modo == "brt":
            grupo["modo"] = "brt"
        grupo["veiculos"] += 1
        grupo["parados" if parado else "em_movimento"] += 1
        if atrasado:
            grupo["gps_atrasado"] += 1
        if not parado:
            grupo["velocidades"].append(kmh)
        veiculos.append(
            {
                "id": veiculo.get("id") or "",
                "linha": numero,
                "lat": round(float(veiculo["lat"]), 5),
                "lon": round(float(veiculo["lon"]), 5),
                "kmh": kmh,
                "modo": modo,
                "idade_s": idade,
                "parado": parado,
                "gps_atrasado": atrasado,
            }
        )

    linhas = []
    for grupo in grupos.values():
        grupo["velocidade_kmh"] = _mediana(grupo.pop("velocidades"))
        linhas.append(grupo)

    def ordem(item: dict):
        numero = item["numero"]
        chave = (0, int(numero), numero) if numero.isdigit() else (1, 0, numero)
        return (-item["gps_atrasado"], -item["parados"], chave)

    linhas.sort(key=ordem)
    return {
        "idade_feed_s": _idade(agora, frota.get("feed_ts")),
        "fontes": list(frota.get("fontes") or []),
        "erros": list(frota.get("erros") or []),
        "linha": pedido,
        "totais": {
            "veiculos": len(veiculos),
            "linhas": len(linhas),
            "em_movimento": em_movimento,
            "parados": parados,
            "gps_atrasado": gps_atrasado,
        },
        "chuva": _chuva(chuva),
        "linhas": linhas,
        "veiculos": veiculos,
        "detalhe": _detalhe(catalogo, pedido, da_linha, agora) if pedido else None,
    }


_PULAR = {"cidadao", "ack"}
_DESFECHOS = ("resposta", "pergunta", "confirmacao", "erro", "espera", "sem_retorno")


def _fala(mensagem) -> str:
    texto = " ".join((mensagem.texto or "").split())
    if texto:
        return texto
    mime = mensagem.mime or ""
    if mime.startswith("audio/"):
        return "Áudio"
    if mime.startswith("image/"):
        return "Foto"
    return "Mensagem sem texto"


def _conversa(chat_id: str) -> str:
    local = (chat_id or "").split("@", 1)[0]
    digitos = "".join(caractere for caractere in local if caractere.isdigit())
    base = digitos or local
    return base[-4:] if len(base) >= 4 else base or "—"


def resumo_respostas(db, limite: int = 40) -> dict:
    """Cada fala do cidadão e o que o SINAL devolveu em seguida. O ack não conta como resposta."""
    from rest_api.models import Mensagem, Relato

    mensagens = list(db.scalars(select(Mensagem).order_by(Mensagem.chat_id, Mensagem.ordem)).all())
    relatos = {item.id: item for item in db.scalars(select(Relato)).all()}
    por_chat: dict[str, list] = {}
    for mensagem in mensagens:
        por_chat.setdefault(mensagem.chat_id, []).append(mensagem)

    desfechos = {nome: 0 for nome in _DESFECHOS}
    trocas = []
    conversas = set()
    for chat_id, itens in por_chat.items():
        for indice, mensagem in enumerate(itens):
            if mensagem.tipo != "cidadao":
                continue
            conversas.add(chat_id)
            seguinte = next((item for item in itens[indice + 1 :] if item.tipo not in _PULAR), None)
            desfecho = seguinte.tipo if seguinte is not None and seguinte.tipo in desfechos else "sem_retorno"
            desfechos[desfecho] += 1
            relato = relatos.get(mensagem.relato_id)
            linha = (relato.linha or "").strip() if relato is not None else ""
            local = (relato.local or "").strip() if relato is not None else ""
            trocas.append(
                {
                    "quando": mensagem.criado_em.isoformat(),
                    "ordem": mensagem.ordem,
                    "conversa": _conversa(chat_id),
                    "texto": _fala(mensagem),
                    "linha": linha or None,
                    "local": local or None,
                    "status": relato.status if relato is not None else None,
                    "desfecho": desfecho,
                    "retorno": None
                    if seguinte is None
                    else {"tipo": seguinte.tipo, "texto": _fala(seguinte)},
                }
            )

    por_linha: dict[str, dict] = {}
    for troca in trocas:
        if not troca["linha"]:
            continue
        item = por_linha.get(troca["linha"])
        if item is None:
            item = {"numero": troca["linha"], "mensagens": 0, "respostas": 0, "perguntas": 0}
            por_linha[troca["linha"]] = item
        item["mensagens"] += 1
        if troca["desfecho"] in {"resposta", "confirmacao"}:
            item["respostas"] += 1
        elif troca["desfecho"] == "pergunta":
            item["perguntas"] += 1

    def ordem_linha(item: dict):
        numero = item["numero"]
        chave = (0, int(numero), numero) if numero.isdigit() else (1, 0, numero)
        return (-item["mensagens"], chave)

    linhas = sorted(por_linha.values(), key=ordem_linha)
    trocas.sort(key=lambda item: (item["quando"], item["ordem"]), reverse=True)
    for troca in trocas:
        troca.pop("ordem", None)
    return {
        "totais": {
            "mensagens": sum(desfechos.values()),
            "conversas": len(conversas),
            "respostas": desfechos["resposta"] + desfechos["confirmacao"],
            "esclarecimentos": desfechos["pergunta"],
            "erros": desfechos["erro"],
            "sem_retorno": desfechos["sem_retorno"],
        },
        "desfechos": desfechos,
        "linhas": linhas[:12],
        "trocas": trocas[:limite],
    }


# Centro do bairro, quantas denúncias e a linha que mais aparece ali.
_BAIRROS = (
    ("Centro", -22.906, -43.177, 48, "474"),
    ("Copacabana", -22.971, -43.183, 42, "410"),
    ("Tijuca", -22.925, -43.236, 36, "457"),
    ("Méier", -22.902, -43.278, 34, "636"),
    ("Madureira", -22.874, -43.337, 32, "624"),
    ("Botafogo", -22.951, -43.184, 28, "410"),
    ("Penha", -22.844, -43.276, 26, "917"),
    ("Campo Grande", -22.902, -43.559, 24, "870"),
    ("Bonsucesso", -22.866, -43.253, 24, "696"),
    ("Bangu", -22.878, -43.466, 22, "917"),
    ("Ipanema", -22.984, -43.204, 22, "474"),
    ("Barra da Tijuca", -23.000, -43.365, 20, "483"),
    ("Irajá", -22.832, -43.324, 20, "629"),
    ("Jacarepaguá", -22.953, -43.390, 18, "371"),
    ("Santa Cruz", -22.921, -43.684, 18, "870"),
    ("São Cristóvão", -22.899, -43.222, 16, "474"),
    ("Realengo", -22.876, -43.430, 16, "803"),
    ("Vila Isabel", -22.916, -43.246, 14, "457"),
    ("Ilha do Governador", -22.806, -43.210, 14, "100"),
    ("Flamengo", -22.929, -43.176, 12, "410"),
    ("Pavuna", -22.806, -43.365, 12, "629"),
    ("Tanque", -22.918, -43.368, 12, "565"),
    ("Leblon", -22.984, -43.223, 10, "474"),
    ("Recreio", -23.017, -43.462, 10, "483"),
)
_PROBLEMAS = (
    "o ônibus não passa",
    "intervalo muito longo",
    "ônibus andando juntos",
    "lotação",
    "atraso no ponto",
)


def _sorteio(estado: int) -> tuple[int, float]:
    estado = (1664525 * estado + 1013904223) & 0xFFFFFFFF
    return estado, estado / 0xFFFFFFFF


def calor_denuncias() -> dict:
    """Denúncias fictícias, sempre as mesmas, agrupadas em bairros do Rio."""
    estado = 20261128
    pontos = []
    denuncias = []
    regioes = []
    for indice, (nome, lat, lon, quantidade, linha) in enumerate(_BAIRROS):
        criticos = 0
        for ordem in range(quantidade):
            estado, u1 = _sorteio(estado)
            estado, u2 = _sorteio(estado)
            raio = math.sqrt(-2 * math.log(max(u1, 1e-6))) * 0.0055
            angulo = 2 * math.pi * u2
            plat = round(lat + raio * math.cos(angulo), 5)
            plon = round(lon + raio * math.sin(angulo) / math.cos(math.radians(lat)), 5)
            critico = ordem < max(1, quantidade // 3)
            if critico:
                criticos += 1
            pontos.append([plat, plon, 1.0 if critico else 0.55])
            denuncias.append(
                {
                    "regiao": nome,
                    "linha": linha,
                    "problema": _PROBLEMAS[(indice + ordem) % len(_PROBLEMAS)],
                    "severidade": "critico" if critico else "rotina",
                    "lat": plat,
                    "lon": plon,
                }
            )
        regioes.append(
            {
                "nome": nome,
                "lat": lat,
                "lon": lon,
                "denuncias": quantidade,
                "criticos": criticos,
                "linha": linha,
            }
        )
    regioes.sort(key=lambda item: (-item["denuncias"], item["nome"]))
    return {
        "simulado": True,
        "total": len(denuncias),
        "regioes": regioes,
        "pontos": pontos,
        "denuncias": denuncias,
    }
