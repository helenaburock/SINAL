"""Mede chegada, intervalo e problema no caminho.

O texto do agente só pode citar número que esta consulta devolveu.
"""

from __future__ import annotations

import re
from datetime import datetime

from rest_api.catalogo import (
    ZONA,
    Catalogo,
    distancia_m,
    nome_bate,
    normalizar,
    projetar,
    servicos_ativos,
)

TIPICA_KMH = 15
TIPICA_MS = TIPICA_KMH / 3.6
MOVIMENTO_MS = 1.0
GPS_VELHO_S = 180
FORA_M = 150
CHUVA_15 = 1.0
CHUVA_1H = 5.0
RAIO_CHUVA_M = 2500
FATOR_INTERVALO = 2

_LIXO = {
    "o", "a", "os", "as", "um", "uma", "de", "da", "do", "das", "dos",
    "meu", "minha", "que", "por", "favor", "ai", "onibus", "brt", "linha",
    "ponto", "parada", "paradas", "caminho", "trajeto", "via", "hoje", "agora",
    "ainda", "vem", "vindo", "chega", "chegar", "proximo", "proxima", "para",
    "pro", "pra", "no", "na", "em", "ate", "tem", "esta", "estao", "ta",
    "com", "sem", "problema", "problemas", "quando", "onde", "qual", "meu",
}
_CHAVES = {
    "onibus", "brt", "ponto", "parada", "paradas", "linha", "chuva", "atraso",
    "atrasado", "problema", "problemas", "caminho", "trajeto", "demora",
    "lotado", "lotacao", "gps", "horario", "vem", "vindo", "chega", "chegar",
    "passa", "transito", "alagado", "alaga",
}
_LISTA = (
    "quais onibus",
    "quais linhas",
    "lista de onibus",
    "lista de linhas",
    "lista as linhas",
    "onibus no ar",
    "linhas no ar",
    "tem nessa api",
    "tem na api",
    "dessa api",
    "da api",
)
_LISTA_SOLTA = {"a", "o", "os", "as", "essa", "esse", "agora", "hoje", "tem", "ai", "me", "mostra", "ver", "veja"}


def parece_onibus(texto: str) -> bool:
    tokens = set(normalizar(texto).split())
    if tokens & _CHAVES:
        return True
    if any(token.startswith("cheg") or token.startswith("atras") for token in tokens):
        return True
    return len(tokens) <= 4 and bool(tokens & {"quando", "e", "cade", "ainda", "sim", "nao"})


def extrair_linha(texto: str, catalogo: Catalogo) -> str | None:
    explicitos = re.findall(r"\b(?:linha|onibus|ônibus|brt)\s*(\d{2,4})\b", texto, flags=re.I)
    for numero in explicitos:
        canon = canonizar(catalogo, numero)
        if canon in catalogo.por_numero:
            return canon
    for achado in re.finditer(r"\b(\d{2,4})\b", texto):
        canon = canonizar(catalogo, achado.group(1))
        if canon not in catalogo.por_numero:
            continue
        antes = normalizar(texto[max(0, achado.start() - 16) : achado.start()])
        if antes.endswith(("ha", "min", "minuto", "minutos", "cerca")):
            continue
        return canon
    if explicitos:
        return canonizar(catalogo, explicitos[0])
    return None


def canonizar(catalogo: Catalogo, numero: str | None) -> str | None:
    if not numero:
        return None
    limpo = numero.strip()
    if limpo in catalogo.por_numero:
        return limpo
    sem_zero = limpo.lstrip("0")
    if sem_zero in catalogo.por_numero:
        return sem_zero
    return limpo


def extrair_local(texto: str, linha: str | None) -> str | None:
    limpo = texto
    if linha:
        limpo = re.sub(
            rf"\b(?:linha|onibus|ônibus|brt)?\s*0*{re.escape(linha)}\b",
            " ",
            limpo,
            count=1,
            flags=re.I,
        )
    achado = re.search(
        r"\b(?:na|no|em|para|pro|pra|até|ate|ponto|parada)\s+([^?.!]*)",
        limpo,
        flags=re.I,
    )
    if not achado:
        return None
    tokens = []
    for parte in re.findall(r"[A-Za-zÀ-ú0-9]+", achado.group(1)):
        if normalizar(parte) in _LIXO:
            if tokens:
                break
            continue
        tokens.append(parte)
    while tokens and normalizar(tokens[-1]) in _LIXO:
        tokens.pop()
    if not tokens or len(normalizar(" ".join(tokens))) < 3:
        return None
    return " ".join(tokens)


def pede_lista_da_api(texto: str) -> bool:
    """A pessoa quer as linhas que a API de posições está transmitindo agora."""
    chave = normalizar(texto)
    if not any(gatilho in chave for gatilho in _LISTA):
        return False
    resto = chave
    for gatilho in _LISTA:
        resto = resto.replace(gatilho, " ")
    tokens = [token for token in resto.split() if token not in _LISTA_SOLTA]
    return not tokens


def resolver(texto: str, catalogo: Catalogo, linha_ctx: str | None, local_ctx: str | None) -> dict:
    linha_vista = extrair_linha(texto, catalogo)
    if not parece_onibus(texto) and not (linha_vista and linha_vista in catalogo.por_numero):
        return {"sobre_onibus": False, "linha": None, "local": None, "conhecida": False, "intencao": "outro", "lista": False}
    if pede_lista_da_api(texto):
        return {
            "sobre_onibus": True,
            "linha": None,
            "local": None,
            "conhecida": False,
            "intencao": "frota",
            "lista": True,
        }
    linha = extrair_linha(texto, catalogo)
    local = extrair_local(texto, linha)
    if linha is None and linha_ctx:
        linha = canonizar(catalogo, linha_ctx)
        if local is None and local_ctx:
            local = local_ctx.strip() or None
    elif local is None and local_ctx and linha and canonizar(catalogo, linha_ctx) == linha:
        local = local_ctx.strip() or None
    return {
        "sobre_onibus": True,
        "linha": linha,
        "local": local,
        "conhecida": bool(linha and linha in catalogo.por_numero),
        "intencao": "outro",
        "lista": False,
    }


def _lugar_na_rota(consulta: str, nome: str) -> bool:
    chave = normalizar(consulta)
    alvo = normalizar(nome)
    return len(chave) >= 3 and chave in alvo


def _rota_cobre(nome: str, sentido: str, origem: str, destino: str) -> bool:
    texto = f"{nome} {sentido}".strip()
    if origem and destino:
        return _lugar_na_rota(origem, texto) and _lugar_na_rota(destino, texto)
    return _lugar_na_rota(destino or origem, texto)


def _ordem(paradas: list[dict], origem: str, destino: str) -> tuple[bool, str, str]:
    if not origem or not destino:
        return False, "", ""
    origens = [parada for parada in paradas if nome_bate(origem, parada["nome"])]
    destinos = [parada for parada in paradas if nome_bate(destino, parada["nome"])]
    for saida in origens:
        for chegada in destinos:
            if saida["dist"] < chegada["dist"] and saida["nome"] != chegada["nome"]:
                return True, saida["nome"], chegada["nome"]
    return False, "", ""


def _guardar(por_numero: dict[str, dict], item: dict) -> None:
    atual = por_numero.get(item["numero"])
    if atual is not None and (atual["em_ordem"] or not item["em_ordem"]):
        return
    por_numero[item["numero"]] = item


def buscar_linhas(catalogo: Catalogo, origem: str | None, destino: str | None) -> tuple[list[dict], int]:
    """Linhas do GTFS que ligam a origem ao destino. A ordem vem do traçado."""
    origem = " ".join(str(origem or "").split())
    destino = " ".join(str(destino or "").split())
    if not origem and not destino:
        return [], 0
    por_numero: dict[str, dict] = {}
    for shape in catalogo.trajetos.values():
        rota = catalogo.rotas.get(shape["route_id"])
        if rota is None:
            continue
        em_ordem, parada_o, parada_d = _ordem(shape["paradas"], origem, destino)
        nome_ok = _rota_cobre(rota["nome"], shape.get("destino") or "", origem, destino)
        parada_ok = False
        if not (origem and destino):
            lugar = destino or origem
            parada_ok = any(nome_bate(lugar, parada["nome"]) for parada in shape["paradas"])
        if origem and destino:
            if not em_ordem and not nome_ok:
                continue
        elif not nome_ok and not parada_ok:
            continue
        _guardar(
            por_numero,
            {
                "numero": rota["numero"],
                "nome": rota["nome"],
                "sentido": shape.get("destino") or "",
                "em_ordem": em_ordem,
                "parada_origem": parada_o,
                "parada_destino": parada_d,
            },
        )
    for rota in catalogo.rotas.values():
        if rota["numero"] in por_numero:
            continue
        if not _rota_cobre(rota["nome"], "", origem, destino):
            continue
        _guardar(
            por_numero,
            {
                "numero": rota["numero"],
                "nome": rota["nome"],
                "sentido": "",
                "em_ordem": False,
                "parada_origem": "",
                "parada_destino": "",
            },
        )
    linhas = sorted(por_numero.values(), key=lambda item: (not item["em_ordem"], item["numero"]))
    return linhas[:5], len(linhas)


def rota_da_linha(catalogo: Catalogo, numero: str | None) -> dict | None:
    """Nome e sentidos de uma linha, tirados do GTFS."""
    numero = canonizar(catalogo, numero)
    ids = catalogo.por_numero.get(numero or "") or []
    if not numero or not ids:
        return None
    nome = catalogo.rotas[ids[0]]["nome"]
    sentidos = []
    vistos = set()
    for route_id in ids:
        for direcao in (0, 1):
            melhor = None
            for shape_id in catalogo.por_sentido.get((route_id, direcao), []):
                item = catalogo.trajetos.get(shape_id)
                if item is None or not item["paradas"]:
                    continue
                if melhor is None or len(item["paradas"]) > len(melhor["paradas"]):
                    melhor = item
            if melhor is None:
                continue
            destino = melhor.get("destino") or melhor["paradas"][-1]["nome"]
            if destino in vistos:
                continue
            vistos.add(destino)
            paradas = melhor["paradas"]
            amostra = [paradas[0]["nome"]]
            meio = paradas[len(paradas) // 2]["nome"]
            if meio not in amostra:
                amostra.append(meio)
            fim = paradas[-1]["nome"]
            if fim not in amostra:
                amostra.append(fim)
            sentidos.append({"destino": destino, "paradas": amostra})
    return {"numero": numero, "nome": nome, "sentidos": sentidos[:2]}


def _mm(valor: float) -> int | float:
    arred = round(float(valor), 1)
    if arred.is_integer():
        return int(arred)
    return arred


def _idade(agora: datetime, instante: int | None) -> int | None:
    if not instante:
        return None
    return max(0, int(agora.timestamp()) - int(instante))


def _trajetos(catalogo: Catalogo, route_ids: list[str], servicos: set[str] | None) -> list[dict]:
    def juntar(filtrar: bool) -> list[dict]:
        saida = []
        for route_id in route_ids:
            for direcao in (0, 1):
                for shape_id in catalogo.por_sentido.get((route_id, direcao), []):
                    item = catalogo.trajetos[shape_id]
                    if filtrar and servicos is not None and item["servicos"] and servicos.isdisjoint(item["servicos"]):
                        continue
                    saida.append(item)
        return saida

    escolhidos = juntar(True)
    return escolhidos or juntar(False)


def _headway_planejado(catalogo: Catalogo, route_ids: list[str], agora: datetime, servicos) -> int | None:
    minuto = agora.astimezone(ZONA).hour * 60 + agora.astimezone(ZONA).minute
    faixas = []
    for route_id in route_ids:
        faixas.extend(catalogo.faixas.get(route_id, []))
    if servicos is not None:
        do_dia = [faixa for faixa in faixas if faixa[0] in servicos]
        if do_dia:
            faixas = do_dia

    def cobre(inicio: int, fim: int, marca: int) -> bool:
        if fim >= 24 * 60 and marca < fim - 24 * 60:
            marca += 24 * 60
        return inicio <= marca < fim

    segundos = [faixa[3] for faixa in faixas if cobre(faixa[1], faixa[2], minuto)]
    if not segundos:
        segundos = [faixa[3] for faixa in faixas]
    if not segundos:
        return None
    segundos.sort()
    return max(1, int(round(segundos[len(segundos) // 2] / 60)))


def _escolher(trajetos: list[dict], lat: float, lon: float, local: str | None):
    ranked = []
    for item in trajetos:
        proj = projetar(item["pontos"], lat, lon)
        if proj is None:
            continue
        along, perp = proj
        ranked.append((perp, along, item))
    if not ranked:
        return None
    ranked.sort(key=lambda item: item[0])
    if local:
        for perp, along, item in ranked:
            if perp <= 180 and any(nome_bate(local, parada["nome"]) for parada in item["paradas"]):
                return perp, along, item
    return ranked[0]


def _eta(metros: float, velocidade_ms: float) -> dict:
    assumida = velocidade_ms < MOVIMENTO_MS
    vel = TIPICA_MS if assumida else velocidade_ms
    segundos = metros / vel if vel else 0
    if metros < 80:
        minutos = 0
    elif segundos < 90:
        minutos = 1
    else:
        minutos = int(round(segundos / 60))
    return {
        "minutos": minutos,
        "distancia_m": int(round(metros)),
        "velocidade_kmh": TIPICA_KMH if assumida else int(round(velocidade_ms * 3.6)),
        "velocidade_assumida": assumida,
    }


def _bloco(catalogo, numero: str, route_ids: list[str], veiculos: list[dict], agora, servicos, trajetos) -> dict:
    contagem = {}
    for veiculo in veiculos:
        contagem[veiculo["route_id"]] = contagem.get(veiculo["route_id"], 0) + 1
    route_id = max(route_ids, key=lambda item: contagem.get(item, 0))
    rota = catalogo.rotas[route_id]
    andando = sum(1 for veiculo in veiculos if veiculo["velocidade_ms"] >= MOVIMENTO_MS)
    idades = [_idade(agora, veiculo["timestamp"]) for veiculo in veiculos]
    atrasados = sum(1 for idade in idades if idade is not None and idade > GPS_VELHO_S)
    projecoes = []
    for veiculo in veiculos:
        do_sentido = [item for item in trajetos if item["direction_id"] == veiculo["direction_id"]]
        escolhido = _escolher(do_sentido or trajetos, veiculo["lat"], veiculo["lon"], None)
        if escolhido is None:
            continue
        perp, along, item = escolhido
        projecoes.append({"perp": perp, "along": along, "shape_id": item["shape_id"], "vel": veiculo["velocidade_ms"]})
    fora = sum(1 for item in projecoes if item["perp"] > FORA_M)
    velocidades = [item["vel"] for item in projecoes if item["vel"] >= MOVIMENTO_MS]
    velocidades.sort()
    vel_gap = velocidades[len(velocidades) // 2] if velocidades else TIPICA_MS
    grupos: dict[str, list[float]] = {}
    for item in projecoes:
        if item["perp"] <= FORA_M:
            grupos.setdefault(item["shape_id"], []).append(item["along"])
    buraco = None
    for alongs in grupos.values():
        alongs.sort()
        for antes, depois in zip(alongs, alongs[1:]):
            gap = (depois - antes) / vel_gap / 60
            if buraco is None or gap > buraco:
                buraco = gap
    destinos = []
    for item in trajetos:
        if item["destino"] and item["destino"] not in destinos:
            destinos.append(item["destino"])
    return {
        "numero": numero,
        "nome": rota["nome"],
        "tipo": rota["tipo"],
        "veiculos": len(veiculos),
        "em_movimento": andando,
        "parados": len(veiculos) - andando,
        "gps_atrasado": atrasados,
        "fora_do_tracado": fora,
        "headway_planejado_min": _headway_planejado(catalogo, route_ids, agora, servicos),
        "headway_observado_min": None if buraco is None else int(round(buraco)),
        "destinos": destinos[:4],
    }


def _sugestoes(trajetos: list[dict], local: str) -> list[str]:
    tokens = [token for token in normalizar(local).split() if len(token) >= 4]
    nomes = []
    for item in trajetos:
        for parada in item["paradas"]:
            alvo = normalizar(parada["nome"])
            if tokens and any(token in alvo for token in tokens) and parada["nome"] not in nomes:
                nomes.append(parada["nome"])
    if nomes:
        return nomes[:4]
    destinos = []
    for item in trajetos:
        if item["destino"] and item["destino"] not in destinos:
            destinos.append(item["destino"])
    return destinos[:4]


def _chegadas_linha(trajetos, veiculos, local, agora) -> list[dict]:
    saida = []
    for veiculo in veiculos:
        do_sentido = [item for item in trajetos if item["direction_id"] == veiculo["direction_id"]]
        escolhido = _escolher(do_sentido or trajetos, veiculo["lat"], veiculo["lon"], local)
        if escolhido is None:
            continue
        perp, along, item = escolhido
        if perp > 400:
            continue
        idade = _idade(agora, veiculo["timestamp"])
        for parada in item["paradas"]:
            if not nome_bate(local, parada["nome"]):
                continue
            metros = parada["dist"] - along
            if metros < -40:
                continue
            eta = _eta(max(0.0, metros), veiculo["velocidade_ms"])
            incerto = (idade is not None and idade > GPS_VELHO_S) or (
                eta["velocidade_assumida"] and eta["distancia_m"] > 3000
            )
            saida.append(
                {
                    "numero": None,
                    "destino": item["destino"],
                    "parada": parada["nome"],
                    "lat": parada["lat"],
                    "lon": parada["lon"],
                    "veiculo": veiculo["id"],
                    "gps_ha_s": idade,
                    "vai_chegar": "incerto" if incerto else "sim",
                    "no_ponto": eta["minutos"] == 0,
                    **eta,
                }
            )
    saida.sort(key=lambda item: (item["minutos"], item["distancia_m"]))
    unicos = []
    vistos = set()
    for item in saida:
        chave = (item["parada"], item["destino"], item["veiculo"])
        if chave in vistos:
            continue
        vistos.add(chave)
        unicos.append(item)
        if len(unicos) == 5:
            break
    return unicos


def _chuva(estacoes: list[dict], pontos: list[tuple[float, float]]) -> dict | None:
    if not estacoes or not pontos:
        return None
    melhor = None
    for estacao in estacoes:
        dist = min(distancia_m(estacao["lat"], estacao["lon"], lat, lon) for lat, lon in pontos)
        if dist > RAIO_CHUVA_M:
            continue
        mm_15 = _mm(estacao["mm_15min"])
        mm_1h = _mm(estacao["mm_1h"])
        candidato = {
            "estacao": estacao["estacao"],
            "mm_15min": mm_15,
            "mm_1h": mm_1h,
            "distancia_m": int(round(dist)),
            "problema": mm_15 >= CHUVA_15 or mm_1h >= CHUVA_1H,
        }
        if melhor is None:
            melhor = candidato
            continue
        atual = (candidato["problema"], candidato["mm_1h"], candidato["mm_15min"], -candidato["distancia_m"])
        anterior = (melhor["problema"], melhor["mm_1h"], melhor["mm_15min"], -melhor["distancia_m"])
        if atual > anterior:
            melhor = candidato
    return melhor


def _problemas(bloco: dict | None, chuva: dict | None, chegadas: list[dict], feed_incompleto: bool) -> list[dict]:
    problemas = []
    if feed_incompleto and bloco and bloco["veiculos"] == 0:
        problemas.append({"tipo": "feed"})
    if bloco and bloco["veiculos"] == 0 and not feed_incompleto:
        problemas.append({"tipo": "sem_onibus"})
    if bloco and bloco["fora_do_tracado"]:
        problemas.append({"tipo": "fora_do_tracado", "quantidade": bloco["fora_do_tracado"]})
    if bloco and bloco["gps_atrasado"]:
        problemas.append({"tipo": "gps_atrasado", "quantidade": bloco["gps_atrasado"]})
    planejado = bloco.get("headway_planejado_min") if bloco else None
    observado = bloco.get("headway_observado_min") if bloco else None
    if observado is not None and planejado is not None and observado > FATOR_INTERVALO * planejado:
        problemas.append(
            {
                "tipo": "intervalo",
                "headway_observado_min": observado,
                "headway_planejado_min": planejado,
            }
        )
    if chuva and chuva["problema"]:
        problemas.append({"tipo": "chuva", **chuva})
    if bloco and bloco["veiculos"] and not chegadas:
        problemas.append({"tipo": "ja_passou"})
    return problemas


def _fontes(frota: dict, chuva: dict) -> list[str]:
    fontes = []
    if "onibus" in frota.get("fontes", []):
        fontes.append("GPS dos ônibus (GTFS-Realtime, SMTR)")
    if "brt" in frota.get("fontes", []):
        fontes.append("GPS do BRT (GTFS-Realtime, SMTR)")
    fontes.extend(frota.get("urls") or [])
    fontes.append("Linhas, pontos e trajetos (GTFS, SMTR)")
    if chuva.get("estacoes") and not chuva.get("erro"):
        fontes.append("Chuva (Alerta Rio)")
    return fontes


def _ordem_linha(numero: str):
    if numero.isdigit():
        return (0, int(numero), numero)
    return (1, numero)


def linhas_no_ar(catalogo: Catalogo, frota: dict) -> list[dict]:
    grupos: dict[str, dict] = {}
    for veiculo in frota.get("veiculos") or []:
        rota = catalogo.rotas.get(veiculo["route_id"])
        numero = rota["numero"] if rota else veiculo["route_id"]
        item = grupos.get(numero)
        if item is None:
            item = {"numero": numero, "nome": rota["nome"] if rota else "", "veiculos": 0}
            grupos[numero] = item
        item["veiculos"] += 1
    return sorted(grupos.values(), key=lambda item: _ordem_linha(item["numero"]))


def montar(catalogo: Catalogo, frota: dict, chuva: dict, pedido: dict, agora: datetime) -> dict:
    evidencias = {
        "sobre_onibus": True,
        "linha": pedido.get("linha"),
        "local": pedido.get("local"),
        "conhecida": pedido.get("conhecida", False),
        "idade_feed_s": _idade(agora, frota.get("feed_ts")),
        "erro_feed": not frota.get("veiculos") and len(frota.get("erros") or []) >= 2,
        "linhas": [],
        "chegadas": [],
        "paradas_parecidas": [],
        "ponto_encontrado": False,
        "chuva": None,
        "problemas": [],
        "fontes": _fontes(frota, chuva),
    }
    if pedido.get("lista"):
        linhas = linhas_no_ar(catalogo, frota)
        evidencias["linhas_no_ar"] = linhas
        evidencias["total_veiculos"] = sum(item["veiculos"] for item in linhas)
        evidencias["total_linhas"] = len(linhas)
        return evidencias
    if not pedido.get("linha") and not pedido.get("local"):
        return evidencias
    if pedido.get("linha") and not pedido.get("conhecida"):
        return evidencias

    servicos = servicos_ativos(catalogo, agora.astimezone(ZONA).date())
    veiculos = frota.get("veiculos") or []
    if pedido.get("linha"):
        route_ids = catalogo.por_numero[pedido["linha"]]
        da_linha = [veiculo for veiculo in veiculos if veiculo["route_id"] in set(route_ids)]
        trajetos = _trajetos(catalogo, route_ids, servicos)
        bloco = _bloco(catalogo, pedido["linha"], route_ids, da_linha, agora, servicos, trajetos)
        feed_da_linha = "brt" if bloco["tipo"] == "702" else "onibus"
        incompleto = feed_da_linha in (frota.get("erros") or []) and not da_linha
        evidencias["linhas"] = [bloco]
        evidencias["nome"] = bloco["nome"]
        chegadas = []
        if pedido.get("local"):
            alvos = [
                parada["nome"]
                for item in trajetos
                for parada in item["paradas"]
                if nome_bate(pedido["local"], parada["nome"])
            ]
            evidencias["ponto_encontrado"] = bool(alvos)
            if alvos:
                chegadas = _chegadas_linha(trajetos, da_linha, pedido["local"], agora)
                for item in chegadas:
                    item["numero"] = pedido["linha"]
            else:
                evidencias["paradas_parecidas"] = _sugestoes(trajetos, pedido["local"])
        evidencias["chegadas"] = chegadas
        pontos = [(item["lat"], item["lon"]) for item in chegadas]
        if not pontos:
            pontos = [(veiculo["lat"], veiculo["lon"]) for veiculo in da_linha[:30]]
        evidencias["chuva"] = _chuva(chuva.get("estacoes") or [], pontos)
        evidencias["problemas"] = _problemas(bloco, evidencias["chuva"], chegadas, incompleto)
        if not pedido.get("local") or not evidencias["ponto_encontrado"]:
            evidencias["problemas"] = [p for p in evidencias["problemas"] if p["tipo"] != "ja_passou"]
        return evidencias

    grupos: dict[str, list] = {}
    for numero, route_ids in catalogo.por_numero.items():
        for route_id in route_ids:
            for direcao in (0, 1):
                for shape_id in catalogo.por_sentido.get((route_id, direcao), []):
                    item = catalogo.trajetos[shape_id]
                    if any(nome_bate(pedido["local"], parada["nome"]) for parada in item["paradas"]):
                        grupos.setdefault(numero, []).append(item)
    nomes = []
    for itens in grupos.values():
        for item in itens:
            for parada in item["paradas"]:
                if nome_bate(pedido["local"], parada["nome"]) and parada["nome"] not in nomes:
                    nomes.append(parada["nome"])
    evidencias["pontos_parecidos"] = len(nomes)
    if len(nomes) > 12:
        evidencias["paradas_parecidas"] = nomes[:4]
        return evidencias
    chegadas = []
    linhas = []
    for numero, itens in grupos.items():
        route_ids = catalogo.por_numero[numero]
        da_linha = [veiculo for veiculo in veiculos if veiculo["route_id"] in set(route_ids)]
        if not da_linha:
            continue
        bloco = _bloco(catalogo, numero, route_ids, da_linha, agora, servicos, itens)
        linhas.append(bloco)
        lote = _chegadas_linha(itens, da_linha, pedido["local"], agora)
        for item in lote[:1]:
            item["numero"] = numero
            chegadas.append(item)
    chegadas.sort(key=lambda item: (item["minutos"], item["distancia_m"]))
    evidencias["linhas"] = linhas
    evidencias["chegadas"] = chegadas[:5]
    evidencias["ponto_encontrado"] = bool(nomes)
    evidencias["paradas_parecidas"] = nomes[:4]
    pontos = [(item["lat"], item["lon"]) for item in evidencias["chegadas"]]
    evidencias["chuva"] = _chuva(chuva.get("estacoes") or [], pontos)
    evidencias["problemas"] = _problemas(None, evidencias["chuva"], evidencias["chegadas"], False)
    return evidencias


def _mm_txt(valor) -> str:
    if isinstance(valor, float):
        return str(valor).replace(".", ",")
    return str(valor)


def _frota_txt(bloco: dict) -> str:
    n = bloco["veiculos"]
    base = "A linha tem 1 ônibus no ar" if n == 1 else f"A linha tem {n} ônibus no ar"
    andando = bloco["em_movimento"]
    parados = bloco["parados"]
    if andando == 0:
        return base + " e nenhum está andando."
    if andando == 1 and parados == 0:
        return base + ", andando."
    if parados == 0:
        return base + f", {andando} andando."
    if andando == 1 and parados == 1:
        return base + ", 1 andando e 1 parado."
    return base + f", {andando} andando e {parados} parados."


def _frase_chegada(item: dict) -> str:
    sentido = f", sentido {item['destino']}" if item.get("destino") else ""
    if item["no_ponto"]:
        return f"O ônibus da linha {item['numero']}{sentido} está na parada {item['parada']} agora."
    corpo = (
        f"O próximo da linha {item['numero']}{sentido}, chega em {item['parada']} "
        f"em cerca de {item['minutos']} min ({item['distancia_m']} m, {item['velocidade_kmh']} km/h)."
    )
    if item["velocidade_assumida"]:
        corpo += f" Ele está parado; a conta usa {item['velocidade_kmh']} km/h."
    if item.get("gps_ha_s") is not None and item["gps_ha_s"] >= 15:
        corpo += f" O GPS desse ônibus tem {item['gps_ha_s']} s."
    if item["vai_chegar"] == "incerto":
        corpo += " A chegada está incerta."
    return corpo


def _frases_extra(ev: dict) -> list[str]:
    frases = []
    chuva = ev.get("chuva")
    if chuva and chuva["problema"]:
        frases.append(
            f"Chove na estação {chuva['estacao']}, a {chuva['distancia_m']} m: "
            f"{_mm_txt(chuva['mm_1h'])} mm na última hora e {_mm_txt(chuva['mm_15min'])} mm em 15 min."
        )
    elif chuva:
        frases.append(f"Não há chuva na estação {chuva['estacao']}.")
    if not ev.get("linha"):
        return frases
    bloco = (ev.get("linhas") or [None])[0]
    for problema in ev.get("problemas") or []:
        if problema["tipo"] == "intervalo":
            frases.append(
                f"O maior intervalo entre os ônibus está em {problema['headway_observado_min']} min; "
                f"o planejado nesta hora é {problema['headway_planejado_min']} min."
            )
        elif problema["tipo"] == "fora_do_tracado":
            qtd = problema["quantidade"]
            frases.append(
                "1 ônibus está fora do traçado da linha."
                if qtd == 1
                else f"{qtd} ônibus estão fora do traçado da linha."
            )
        elif problema["tipo"] == "gps_atrasado" and not (ev.get("chegadas") and problema["quantidade"] == 1):
            qtd = problema["quantidade"]
            frases.append(
                "1 ônibus está com o GPS atrasado."
                if qtd == 1
                else f"{qtd} ônibus estão com o GPS atrasado."
            )
    if bloco and not any(p["tipo"] == "intervalo" for p in ev.get("problemas") or []):
        if bloco.get("headway_planejado_min") and bloco.get("headway_observado_min") is not None:
            frases.append(
                f"O maior intervalo entre os ônibus está em {bloco['headway_observado_min']} min; "
                f"o planejado nesta hora é {bloco['headway_planejado_min']} min."
            )
    return frases


def _texto_lista(ev: dict) -> str:
    if ev.get("erro_feed"):
        return "Não consegui ler o GPS da SMTR agora. Sem essa posição eu não calculo horário."
    linhas = ev.get("linhas_no_ar") or []
    if not linhas:
        return "A API de posições não devolveu ônibus agora."
    pares = " ".join(f"{item['numero']}:{item['veiculos']}" for item in linhas)
    return (
        f"Consultei a API de posições agora: {ev['total_veiculos']} ônibus "
        f"em {ev['total_linhas']} linhas. "
        f"O número depois dos dois pontos é quantos veículos estão transmitindo. {pares}"
    )


def redigir(ev: dict) -> str:
    if ev.get("linhas_no_ar") is not None:
        return _texto_lista(ev)
    if not ev.get("sobre_onibus"):
        return (
            "Eu olho ônibus no Rio: se ele vem, em quanto tempo e se tem chuva, "
            "GPS atrasado ou intervalo furado no caminho. Manda a linha e o ponto."
        )
    if ev.get("erro_feed"):
        return "Não consegui ler o GPS da SMTR agora. Sem essa posição eu não calculo horário."
    if ev.get("linha") and not ev.get("conhecida"):
        return f"Não achei a linha {ev['linha']} no GTFS da SMTR."
    if not ev.get("linha") and not ev.get("local"):
        return "Me fala o número da linha e o nome do ponto."
    if not ev.get("linha") and ev.get("pontos_parecidos", 0) > 12:
        exemplos = ", ".join(ev.get("paradas_parecidas") or [])
        return (
            f"Achei {ev['pontos_parecidos']} pontos com esse nome. "
            f"Manda a linha ou um nome mais completo. Exemplos: {exemplos}."
        )
    chegadas = ev.get("chegadas") or []
    bloco = (ev.get("linhas") or [None])[0]
    if not ev.get("linha") and ev.get("local"):
        if not chegadas:
            return f"Não aparece ônibus a caminho de {ev['local']} no GPS agora."
        frases = [_frase_chegada(chegadas[0])]
        for item in chegadas[1:3]:
            frases.append(f"Também a linha {item['numero']} em {item['parada']}, cerca de {item['minutos']} min.")
        frases.extend(_frases_extra(ev))
        return " ".join(frases)
    if bloco and bloco["veiculos"] == 0:
        if any(p["tipo"] == "feed" for p in ev.get("problemas") or []):
            return (
                f"A linha {bloco['numero']} ({bloco['nome']}) não apareceu no GPS, "
                "e a fonte dessa frota falhou agora. Não dá para cravar se ela vem."
            )
        return (
            f"A linha {bloco['numero']} ({bloco['nome']}) não tem ônibus transmitindo GPS agora. "
            "Não dá para saber se vem."
        )
    if ev.get("local") and not ev.get("ponto_encontrado"):
        dica = ""
        if ev.get("paradas_parecidas"):
            dica = " No trajeto aparecem: " + ", ".join(ev["paradas_parecidas"]) + "."
        return f"Não achei um ponto com o nome {ev['local']} no trajeto da linha {ev['linha']}.{dica}"
    if ev.get("local") and not chegadas:
        frase = (
            f"A linha {bloco['numero']} ({bloco['nome']}) tem ônibus no GPS, "
            f"mas nenhum está antes de {ev['local']}. Neste instante não aparece outro a caminho desse ponto."
        )
        return " ".join([frase, _frota_txt(bloco), *_frases_extra(ev)])
    if ev.get("local") and chegadas:
        frases = [_frase_chegada(chegadas[0]), _frota_txt(bloco)]
        if chegadas[0]["vai_chegar"] == "sim" and not chegadas[0]["velocidade_assumida"]:
            frases.insert(0, "Sim.")
        frases.extend(_frases_extra(ev))
        return " ".join(frases)
    frases = [
        f"A linha {bloco['numero']}, {bloco['nome']}.",
        _frota_txt(bloco),
        "Me diz o ponto que eu calculo a chegada.",
    ]
    if bloco.get("destinos"):
        frases.insert(2, "Destinos no GTFS: " + " e ".join(bloco["destinos"][:3]) + ".")
    frases.extend(_frases_extra(ev))
    return " ".join(frases)


def _frase_da_linha(item: dict) -> str:
    nome = item.get("nome") or "cadastrada no GTFS"
    frase = f"A linha {item['numero']} faz o trajeto {nome}."
    for sentido in (item.get("sentidos") or [])[:2]:
        pontos = ", ".join(sentido.get("paradas") or [])
        if pontos:
            frase += f" Sentido {sentido['destino']}: {pontos}."
        elif sentido.get("destino"):
            frase += f" Sentido {sentido['destino']}."
    return frase


def redigir_trajeto(ev: dict) -> str:
    origem = ev.get("origem") or ""
    destino = ev.get("destino") or ""
    linhas = ev.get("linhas_trajeto") or []
    pedida = ev.get("linha_pedida") or ""
    if not origem and not destino:
        if linhas and linhas[0].get("sentidos") is not None:
            return _frase_da_linha(linhas[0])
        if pedida:
            return f"Não achei a linha {pedida} no GTFS da SMTR."
        return "Me diz de onde até onde. Por exemplo: da Penha até General Osório."
    caminho = f"de {origem} até {destino}" if origem and destino else f"para {destino or origem}"
    if pedida and all(item["numero"] != pedida for item in linhas):
        if not linhas:
            return f"A linha {pedida} não faz o trajeto {caminho}, e eu não achei outra no GTFS."
        outras = ", ".join(f"{item['numero']} ({item['nome']})" for item in linhas[:3])
        return f"A linha {pedida} não faz o trajeto {caminho}. Nesse caminho eu achei: {outras}."
    if not linhas:
        return f"Não achei no GTFS uma linha que faça o trajeto {caminho}."
    primeira = linhas[0]
    frase = f"O trajeto {caminho} é da linha {primeira['numero']} ({primeira['nome']})"
    sentido = primeira.get("sentido") or ""
    if sentido and (primeira.get("em_ordem") or (destino and nome_bate(destino, sentido))):
        frase += f", sentido {sentido}"
    frase += "."
    extras = [f"Também a linha {item['numero']} ({item['nome']})." for item in linhas[1:3]]
    total = int(ev.get("total_linhas") or len(linhas))
    if total > len(linhas):
        extras.append(f"São {total} linhas nesse caminho.")
    return " ".join([frase, *extras])
