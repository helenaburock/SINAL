"""Posição ao vivo da frota e chuva do Alerta Rio.

O GPS chega em GTFS-Realtime (protobuf). A chuva chega em XML.
Cada consulta de ônibus baixa o feed na hora. A chuva fica em cache curto.
"""

from __future__ import annotations

import logging
import time
import xml.etree.ElementTree as ET
from threading import Lock

import httpx
from google.transit import gtfs_realtime_pb2

logger = logging.getLogger(__name__)

FEEDS = (
    ("onibus", "https://dados.mobilidade.rio/gtfs/realtime/onibus/vehicle-positions"),
    ("brt", "https://dados.mobilidade.rio/gtfs/realtime/brt/vehicle-positions"),
)
CHUVA_URL = "https://alertario.rio.rj.gov.br/upload/xml/Chuvas.xml"
AGENTE = "sinal-onibus/0.1"


def ler_posicoes(conteudo: bytes, modo: str) -> tuple[int, list[dict]]:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.ParseFromString(conteudo)
    veiculos = []
    for entidade in feed.entity:
        if not entidade.HasField("vehicle"):
            continue
        veiculo = entidade.vehicle
        if not veiculo.HasField("position"):
            continue
        viagem = veiculo.trip
        if not viagem.route_id:
            continue
        direcao = int(viagem.direction_id) if viagem.HasField("direction_id") else 0
        velocidade = float(veiculo.position.speed) if veiculo.position.HasField("speed") else 0.0
        veiculos.append(
            {
                "id": veiculo.vehicle.id or entidade.id,
                "route_id": viagem.route_id,
                "direction_id": direcao,
                "lat": float(veiculo.position.latitude),
                "lon": float(veiculo.position.longitude),
                "velocidade_ms": velocidade,
                "timestamp": int(veiculo.timestamp or 0),
                "modo": modo,
            }
        )
    return int(feed.header.timestamp or 0), veiculos


def _numero(atributos: dict, *chaves: str) -> float:
    for chave in chaves:
        bruto = atributos.get(chave)
        if bruto in (None, "", "None"):
            continue
        try:
            return float(bruto)
        except ValueError:
            continue
    return 0.0


def ler_chuva(conteudo: bytes) -> list[dict]:
    raiz = ET.fromstring(conteudo)
    estacoes = []
    for estacao in raiz.iter("estacao"):
        nome = (estacao.attrib.get("nome") or "").strip()
        local = estacao.find("localizacao")
        chuva = estacao.find("chuvas")
        if not nome or local is None or chuva is None:
            continue
        try:
            lat = float(local.attrib["latitude"])
            lon = float(local.attrib["longitude"])
        except (KeyError, ValueError):
            continue
        estacoes.append(
            {
                "estacao": nome,
                "lat": lat,
                "lon": lon,
                "mm_15min": _numero(chuva.attrib, "m15", "m15min"),
                "mm_1h": _numero(chuva.attrib, "h01", "h1"),
            }
        )
    return estacoes


class _Cache:
    def __init__(self, ler, ttl: float):
        self.ler = ler
        self.ttl = ttl
        self._lock = Lock()
        self._ate = 0.0
        self._dado = None

    def __call__(self):
        with self._lock:
            agora = time.monotonic()
            if self._dado is not None and agora < self._ate:
                return self._dado
            dado = self.ler()
            ttl = self.ttl if dado.get("ok") else min(self.ttl, 3)
            self._dado = dado
            self._ate = time.monotonic() + ttl
            return dado


def _baixar(url: str) -> bytes:
    with httpx.Client(timeout=25, headers={"User-Agent": AGENTE}) as http:
        resposta = http.get(url)
        resposta.raise_for_status()
        return resposta.content


def _ler_frota() -> dict:
    veiculos = []
    fontes = []
    erros = []
    selo = 0
    for modo, url in FEEDS:
        try:
            instante, lote = ler_posicoes(_baixar(url), modo)
        except Exception:
            logger.exception("feed %s indisponível", modo)
            erros.append(modo)
            continue
        veiculos.extend(lote)
        fontes.append(modo)
        selo = max(selo, instante)
    return {
        "ok": bool(veiculos),
        "veiculos": veiculos,
        "feed_ts": selo or None,
        "fontes": fontes,
        "urls": [url for modo, url in FEEDS if modo in fontes],
        "erros": erros,
    }


def _ler_chuva_ao_vivo() -> dict:
    try:
        estacoes = ler_chuva(_baixar(CHUVA_URL))
    except Exception:
        logger.exception("chuva do Alerta Rio indisponível")
        return {"ok": False, "estacoes": [], "erro": True}
    return {"ok": bool(estacoes), "estacoes": estacoes, "erro": not estacoes}


def frota_ao_vivo():
    return _Cache(_ler_frota, 0)


def chuva_ao_vivo():
    return _Cache(_ler_chuva_ao_vivo, 180)
