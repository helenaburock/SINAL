"""GTFS estático da SMTR: linha, trajeto, ponto e intervalo planejado.

O zip grande vira um índice em memória, gravado em catalogo.pkl ao lado do arquivo.
A primeira carga lê o zip; as seguintes abrem o pickle.
"""

from __future__ import annotations

import csv
import io
import logging
import math
import pickle
import re
import unicodedata
import zipfile
from datetime import date, datetime
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ZONA = ZoneInfo("America/Sao_Paulo")
M_LAT = 111_320.0
M_LON = 111_320.0 * math.cos(math.radians(-22.9))
_LOCK = Lock()
_CACHE: dict[str, Catalogo] = {}


class Catalogo:
    def __init__(self):
        self.rotas: dict[str, dict] = {}
        self.por_numero: dict[str, list[str]] = {}
        self.trajetos: dict[str, dict] = {}
        self.por_sentido: dict[tuple[str, int], list[str]] = {}
        self.faixas: dict[str, list[tuple]] = {}
        self.calendario: dict[str, dict] = {}
        self.excecoes: dict[date, dict[str, int]] = {}


def caminho_gtfs() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "mobilidade" / "referencias" / "gtfs_schedule.zip"


def normalizar(texto: str) -> str:
    base = unicodedata.normalize("NFD", texto or "")
    base = "".join(c for c in base if unicodedata.category(c) != "Mn")
    return " ".join(re.findall(r"[a-z0-9]+", base.lower()))


def nome_bate(consulta: str, nome: str) -> bool:
    pergunta = normalizar(consulta)
    alvo = normalizar(nome)
    if len(pergunta) < 3 or not alvo:
        return False
    return pergunta == alvo or pergunta in alvo


def distancia_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    return math.hypot((lat1 - lat2) * M_LAT, (lon1 - lon2) * M_LON)


def projetar(pontos: list[tuple[float, float, float]], lat: float, lon: float):
    """Devolve (distância ao longo do traçado, distância até o traçado), em metros."""
    if not pontos:
        return None
    px, py = lon * M_LON, lat * M_LAT
    if len(pontos) == 1:
        lat0, lon0, dist0 = pontos[0]
        return dist0, math.hypot(px - lon0 * M_LON, py - lat0 * M_LAT)
    melhor = None
    for i in range(len(pontos) - 1):
        lat0, lon0, dist0 = pontos[i]
        lat1, lon1, dist1 = pontos[i + 1]
        x0, y0 = lon0 * M_LON, lat0 * M_LAT
        x1, y1 = lon1 * M_LON, lat1 * M_LAT
        vx, vy = x1 - x0, y1 - y0
        seg = vx * vx + vy * vy
        if seg <= 1:
            t = 0.0
        else:
            t = ((px - x0) * vx + (py - y0) * vy) / seg
            t = 0.0 if t < 0 else 1.0 if t > 1 else t
        perp = math.hypot(px - (x0 + t * vx), py - (y0 + t * vy))
        along = dist0 + t * (dist1 - dist0)
        if melhor is None or perp < melhor[1]:
            melhor = (along, perp)
    return melhor


def servicos_ativos(catalogo: Catalogo, dia: date) -> set[str] | None:
    if not catalogo.calendario:
        return None
    ativos = set()
    indice = dia.weekday()
    for codigo, item in catalogo.calendario.items():
        if item["inicio"] <= dia <= item["fim"] and item["dias"][indice]:
            ativos.add(codigo)
    for codigo, tipo in catalogo.excecoes.get(dia, {}).items():
        if tipo == 1:
            ativos.add(codigo)
        elif tipo == 2:
            ativos.discard(codigo)
    return ativos


def carregar(caminho: Path | None = None) -> Catalogo:
    caminho = Path(caminho or caminho_gtfs())
    chave = str(caminho.resolve()) if caminho.exists() else str(caminho)
    with _LOCK:
        pronto = _CACHE.get(chave)
        if pronto is not None:
            return pronto
        catalogo = _do_disco(caminho)
        _CACHE[chave] = catalogo
        return catalogo


def _do_disco(caminho: Path) -> Catalogo:
    if not caminho.exists():
        raise FileNotFoundError(f"GTFS não encontrado: {caminho}")
    cache = caminho.with_name("catalogo.pkl")
    stat = caminho.stat()
    if cache.exists() and cache.stat().st_mtime >= stat.st_mtime:
        with cache.open("rb") as arquivo:
            embalado = pickle.load(arquivo)
        if embalado.get("size") == stat.st_size:
            logger.info("catálogo GTFS aberto do cache")
            return embalado["catalogo"]
    catalogo = construir(caminho)
    with cache.open("wb") as arquivo:
        pickle.dump({"size": stat.st_size, "catalogo": catalogo}, arquivo, protocol=pickle.HIGHEST_PROTOCOL)
    return catalogo


def construir(caminho: Path) -> Catalogo:
    catalogo = Catalogo()
    with zipfile.ZipFile(caminho) as pacote:
        _ler_rotas(pacote, catalogo)
        viagens, shapes = _ler_viagens(pacote)
        _ler_calendario(pacote, catalogo)
        _ler_faixas(pacote, catalogo, viagens)
        paradas = _ler_paradas(pacote)
        _ler_paradas_do_shape(pacote, shapes, paradas)
        _ler_pontos(pacote, shapes)
    for shape_id, item in shapes.items():
        if not item["pontos"]:
            continue
        item["pontos"].sort(key=lambda p: p[0])
        item["paradas"].sort(key=lambda p: (p["dist"], p["seq"]))
        pontos = [(lat, lon, dist) for _, lat, lon, dist in item["pontos"]]
        paradas_shape = [
            {"nome": p["nome"], "lat": p["lat"], "lon": p["lon"], "dist": p["dist"]}
            for p in item["paradas"]
        ]
        catalogo.trajetos[shape_id] = {
            "shape_id": shape_id,
            "route_id": item["route_id"],
            "direction_id": item["direction_id"],
            "destino": item["destino"],
            "servicos": item["servicos"],
            "pontos": pontos,
            "paradas": paradas_shape,
        }
        catalogo.por_sentido.setdefault((item["route_id"], item["direction_id"]), []).append(shape_id)
    logger.info(
        "catálogo GTFS: %s linhas, %s trajetos",
        len(catalogo.por_numero),
        len(catalogo.trajetos),
    )
    return catalogo


def _abrir(pacote: zipfile.ZipFile, nome: str):
    if nome not in pacote.namelist():
        return None
    bruto = pacote.open(nome)
    return csv.DictReader(io.TextIOWrapper(bruto, encoding="utf-8-sig", newline=""))


def _ler_rotas(pacote, catalogo: Catalogo) -> None:
    leitor = _abrir(pacote, "routes.txt")
    if leitor is None:
        raise FileNotFoundError("routes.txt ausente no GTFS")
    for linha in leitor:
        route_id = (linha.get("route_id") or "").strip()
        numero = (linha.get("route_short_name") or "").strip()
        if not route_id or not numero:
            continue
        catalogo.rotas[route_id] = {
            "numero": numero,
            "nome": (linha.get("route_long_name") or "").strip(),
            "tipo": (linha.get("route_type") or "").strip(),
        }
        catalogo.por_numero.setdefault(numero, []).append(route_id)


def _ler_viagens(pacote):
    leitor = _abrir(pacote, "trips.txt")
    if leitor is None:
        raise FileNotFoundError("trips.txt ausente no GTFS")
    viagens = {}
    shapes = {}
    for linha in leitor:
        trip_id = (linha.get("trip_id") or "").strip()
        route_id = (linha.get("route_id") or "").strip()
        servico = (linha.get("service_id") or "").strip()
        shape_id = (linha.get("shape_id") or "").strip()
        if trip_id and route_id:
            viagens[trip_id] = (route_id, servico)
        if not shape_id or not route_id:
            continue
        try:
            direcao = int(linha.get("direction_id") or 0)
        except ValueError:
            direcao = 0
        destino = (linha.get("trip_headsign") or "").strip()
        atual = shapes.get(shape_id)
        if atual is None:
            shapes[shape_id] = {
                "route_id": route_id,
                "direction_id": direcao,
                "destino": destino,
                "servicos": {servico} if servico else set(),
                "trip_id": trip_id,
                "pontos": [],
                "paradas": [],
            }
            continue
        if servico:
            atual["servicos"].add(servico)
        if destino and not atual["destino"]:
            atual["destino"] = destino
    return viagens, shapes


def _data(valor: str) -> date:
    return datetime.strptime(valor.strip(), "%Y%m%d").date()


def _ler_calendario(pacote, catalogo: Catalogo) -> None:
    leitor = _abrir(pacote, "calendar.txt")
    if leitor is not None:
        colunas = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
        for linha in leitor:
            codigo = (linha.get("service_id") or "").strip()
            if not codigo:
                continue
            catalogo.calendario[codigo] = {
                "dias": [linha.get(coluna) == "1" for coluna in colunas],
                "inicio": _data(linha["start_date"]),
                "fim": _data(linha["end_date"]),
            }
    leitor = _abrir(pacote, "calendar_dates.txt")
    if leitor is None:
        return
    for linha in leitor:
        codigo = (linha.get("service_id") or "").strip()
        bruto = (linha.get("date") or "").strip()
        if not codigo or not bruto:
            continue
        try:
            catalogo.excecoes.setdefault(_data(bruto), {})[codigo] = int(linha.get("exception_type") or 0)
        except ValueError:
            continue


def _minutos(valor: str) -> int:
    hora, minuto, *_ = valor.split(":")
    return int(hora) * 60 + int(minuto)


def _ler_faixas(pacote, catalogo: Catalogo, viagens: dict) -> None:
    leitor = _abrir(pacote, "frequencies.txt")
    if leitor is None:
        return
    vistos: dict[str, set] = {}
    for linha in leitor:
        info = viagens.get((linha.get("trip_id") or "").strip())
        if info is None:
            continue
        route_id, servico = info
        try:
            faixa = (servico, _minutos(linha["start_time"]), _minutos(linha["end_time"]), int(linha["headway_secs"]))
        except (KeyError, ValueError):
            continue
        balde = vistos.setdefault(route_id, set())
        if faixa in balde:
            continue
        balde.add(faixa)
        catalogo.faixas.setdefault(route_id, []).append(faixa)


def _ler_paradas(pacote) -> dict[str, dict]:
    leitor = _abrir(pacote, "stops.txt")
    if leitor is None:
        raise FileNotFoundError("stops.txt ausente no GTFS")
    paradas = {}
    for linha in leitor:
        stop_id = (linha.get("stop_id") or "").strip()
        if not stop_id:
            continue
        try:
            paradas[stop_id] = {
                "nome": (linha.get("stop_name") or "").strip(),
                "lat": float(linha["stop_lat"]),
                "lon": float(linha["stop_lon"]),
            }
        except (KeyError, ValueError):
            continue
    return paradas


def _ler_paradas_do_shape(pacote, shapes: dict, paradas: dict) -> None:
    trip_shape = {item["trip_id"]: shape_id for shape_id, item in shapes.items() if item.get("trip_id")}
    leitor = _abrir(pacote, "stop_times.txt")
    if leitor is None:
        raise FileNotFoundError("stop_times.txt ausente no GTFS")
    for linha in leitor:
        shape_id = trip_shape.get((linha.get("trip_id") or "").strip())
        if shape_id is None:
            continue
        parada = paradas.get((linha.get("stop_id") or "").strip())
        if parada is None:
            continue
        try:
            dist = float(linha.get("shape_dist_traveled") or 0)
            seq = int(linha.get("stop_sequence") or 0)
        except ValueError:
            continue
        shapes[shape_id]["paradas"].append({**parada, "dist": dist, "seq": seq})


def _ler_pontos(pacote, shapes: dict) -> None:
    leitor = _abrir(pacote, "shapes.txt")
    if leitor is None:
        raise FileNotFoundError("shapes.txt ausente no GTFS")
    for linha in leitor:
        item = shapes.get((linha.get("shape_id") or "").strip())
        if item is None:
            continue
        try:
            item["pontos"].append(
                (
                    int(linha.get("shape_pt_sequence") or 0),
                    float(linha["shape_pt_lat"]),
                    float(linha["shape_pt_lon"]),
                    float(linha.get("shape_dist_traveled") or 0),
                )
            )
        except (KeyError, ValueError):
            continue
