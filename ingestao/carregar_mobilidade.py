#!/usr/bin/env python3
"""Carrega referencias, exemplos e historico no Postgres local do SINAL.

Fonte: https://github.com/jucmaluco/builders-day-rio/tree/main/mobilidade
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import lzma
import os
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
DADOS = RAIZ / "data" / "mobilidade"
SQL = Path(__file__).resolve().parent / "sql" / "001_mobilidade.sql"
BASE = "https://raw.githubusercontent.com/jucmaluco/builders-day-rio/main/mobilidade"
CONTAINER = "sinal-postgres"
IMAGEM = "docker.io/postgis/postgis:16-3.4"
USUARIO = os.environ.get("POSTGRES_USER", "sinal")
SENHA = os.environ.get("POSTGRES_PASSWORD", "sinal")
BANCO = os.environ.get("POSTGRES_DB", "sinal")
PORTA = os.environ.get("POSTGRES_PORT", "5432")
LINHAS = ("483", "557", "629", "863", "867")
DIAS = ("2026-11-07", "2026-11-14", "2026-11-21")

COLS_GPS = (
    "conjunto",
    "recorte",
    "minuto_utc",
    "id_veiculo",
    "modo",
    "servico",
    "sentido",
    "direction_id",
    "latitude",
    "longitude",
    "velocidade",
    "datetime",
    "route_id",
    "trip_id",
    "shape_id",
)
COLS_CHEGADAS = (
    "conjunto",
    "recorte",
    "id_veiculo",
    "servico",
    "shape_id",
    "direction_id",
    "destino",
    "stop_sequence",
    "stop_id",
    "stop_name",
    "chegada_observada",
)
COLS_PEDIDOS = (
    "conjunto",
    "recorte",
    "feita_em",
    "id_veiculo",
    "servico",
    "stop_id",
    "stop_name",
    "chegada_prevista",
)
CHEGADAS_ARQUIVO = (
    "id_veiculo",
    "servico",
    "shape_id",
    "direction_id",
    "destino",
    "stop_sequence",
    "stop_id",
    "stop_name",
    "chegada_observada",
)
PEDIDOS_ARQUIVO = (
    "feita_em",
    "id_veiculo",
    "servico",
    "stop_id",
    "stop_name",
    "chegada_prevista",
)


def psql_base() -> list[str]:
    return [
        "podman",
        "exec",
        "-i",
        CONTAINER,
        "psql",
        "-U",
        USUARIO,
        "-d",
        BANCO,
        "-v",
        "ON_ERROR_STOP=1",
        "-q",
    ]


def executar(sql: str) -> None:
    proc = subprocess.run(psql_base(), input=sql, text=True, capture_output=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        raise SystemExit(f"SQL falhou:\n{sql[:400]}")


def consultar(sql: str) -> str:
    proc = subprocess.run(psql_base() + ["-A", "-F", "\t"], input=sql, text=True, capture_output=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        raise SystemExit("consulta falhou")
    return proc.stdout


def baixar(url: str, destino: Path) -> Path:
    destino.parent.mkdir(parents=True, exist_ok=True)
    if destino.exists() and destino.stat().st_size > 0:
        print(f"  cache {destino.relative_to(RAIZ)}")
        return destino
    print(f"  baixando {destino.name}")
    pedido = urllib.request.Request(url, headers={"User-Agent": "sinal-carga"})
    temporario = destino.with_suffix(destino.suffix + ".part")
    with urllib.request.urlopen(pedido, timeout=120) as origem, temporario.open("wb") as saida:
        while True:
            bloco = origem.read(1024 * 1024)
            if not bloco:
                break
            saida.write(bloco)
    temporario.replace(destino)
    return destino


def abrir_texto(caminho: Path):
    if caminho.name.endswith(".gz"):
        return gzip.open(caminho, "rt", encoding="utf-8-sig", newline="")
    if caminho.name.endswith(".xz"):
        return lzma.open(caminho, "rt", encoding="utf-8")
    return caminho.open("r", encoding="utf-8-sig", newline="")


def texto(valor) -> str:
    if valor is None:
        return ""
    return str(valor).strip()


def numero(valor) -> str:
    bruto = texto(valor)
    if bruto == "":
        return ""
    try:
        float(bruto)
    except ValueError:
        return ""
    return bruto


def inteiro(valor) -> str:
    bruto = numero(valor)
    if bruto == "":
        return ""
    return str(int(float(bruto)))


def copiar(tabela: str, colunas: tuple[str, ...] | list[str], linhas) -> int:
    comando = (
        f"COPY {tabela} ({', '.join(colunas)}) "
        "FROM STDIN WITH (FORMAT csv, NULL '')"
    )
    proc = subprocess.Popen(
        psql_base() + ["-c", comando],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin is not None
    escritor = csv.writer(proc.stdin, lineterminator="\n")
    total = 0
    try:
        for linha in linhas:
            escritor.writerow(linha)
            total += 1
        proc.stdin.close()
    except Exception:
        proc.kill()
        raise
    saida, erro = proc.communicate()
    if proc.returncode != 0:
        sys.stderr.write(erro)
        sys.stderr.write(saida)
        raise SystemExit(f"COPY falhou em {tabela} depois de {total} linhas")
    return total


def registrar(conjunto: str, recorte: str, arquivo: str, linhas: int) -> None:
    executar(
        "INSERT INTO referencia.carga (conjunto, recorte, arquivo, linhas) VALUES ("
        + ", ".join(_literal(v) for v in (conjunto, recorte, arquivo, linhas))
        + ")"
    )
    print(f"  {arquivo}: {linhas} linhas")


def _literal(valor) -> str:
    if isinstance(valor, int):
        return str(valor)
    return "'" + str(valor).replace("'", "''") + "'"


def garantir_banco() -> None:
    existe = subprocess.run(
        ["podman", "container", "exists", CONTAINER],
        capture_output=True,
    )
    if existe.returncode != 0:
        print("subindo Postgres")
        subprocess.run(
            [
                "podman",
                "run",
                "-d",
                "--name",
                CONTAINER,
                "--restart",
                "unless-stopped",
                "-e",
                f"POSTGRES_USER={USUARIO}",
                "-e",
                f"POSTGRES_PASSWORD={SENHA}",
                "-e",
                f"POSTGRES_DB={BANCO}",
                "-p",
                f"{PORTA}:5432",
                "-v",
                "sinal_pgdata:/var/lib/postgresql/data",
                IMAGEM,
            ],
            check=True,
        )
    else:
        estado = subprocess.run(
            ["podman", "inspect", "-f", "{{.State.Running}}", CONTAINER],
            capture_output=True,
            text=True,
            check=True,
        )
        if estado.stdout.strip() != "true":
            subprocess.run(["podman", "start", CONTAINER], check=True)
    for _ in range(60):
        pronto = subprocess.run(
            ["podman", "exec", CONTAINER, "pg_isready", "-U", USUARIO, "-d", BANCO],
            capture_output=True,
        )
        if pronto.returncode == 0:
            return
        time.sleep(1)
    raise SystemExit("Postgres não ficou pronto")


def carregar_gtfs(caminho: Path) -> None:
    with zipfile.ZipFile(caminho) as arquivo:
        nomes = [nome for nome in arquivo.namelist() if nome.endswith(".txt")]
        for nome in nomes:
            with arquivo.open(nome) as bruto:
                leitor = csv.reader(io.TextIOWrapper(bruto, encoding="utf-8-sig", newline=""))
                colunas = next(leitor)
                tabela = "gtfs." + nome[:-4]
                definicao = ", ".join(f'"{coluna}" text' for coluna in colunas)
                executar(f"CREATE TABLE {tabela} ({definicao})")
                total = copiar(tabela, [f'"{coluna}"' for coluna in colunas], leitor)
            registrar("referencias", "gtfs", nome, total)


def geometria_gtfs() -> None:
    print("montando geometria do GTFS")
    executar(
        """
        ALTER TABLE gtfs.stops ADD COLUMN geom geography(Point, 4326);
        UPDATE gtfs.stops
        SET geom = ST_SetSRID(
            ST_MakePoint(stop_lon::double precision, stop_lat::double precision),
            4326
        )::geography
        WHERE NULLIF(stop_lat, '') IS NOT NULL
          AND NULLIF(stop_lon, '') IS NOT NULL;

        CREATE TABLE gtfs.shape_linhas AS
        SELECT shape_id,
               ST_MakeLine(
                   ST_SetSRID(
                       ST_MakePoint(shape_pt_lon::double precision, shape_pt_lat::double precision),
                       4326
                   )
                   ORDER BY shape_pt_sequence::integer
               )::geography AS geom,
               COUNT(*)::integer AS n_pontos
        FROM gtfs.shapes
        WHERE NULLIF(shape_pt_lat, '') IS NOT NULL
          AND NULLIF(shape_pt_lon, '') IS NOT NULL
        GROUP BY shape_id
        HAVING COUNT(*) >= 2;

        CREATE INDEX stops_geom_idx ON gtfs.stops USING GIST (geom);
        CREATE INDEX shape_linhas_geom_idx ON gtfs.shape_linhas USING GIST (geom);
        CREATE INDEX routes_short_idx ON gtfs.routes (route_short_name);
        CREATE INDEX trips_route_idx ON gtfs.trips (route_id);
        CREATE INDEX trips_shape_idx ON gtfs.trips (shape_id);
        CREATE INDEX stop_times_trip_idx ON gtfs.stop_times (trip_id);
        CREATE INDEX stop_times_stop_idx ON gtfs.stop_times (stop_id);
        CREATE INDEX shapes_id_idx ON gtfs.shapes (shape_id, shape_pt_sequence);
        CREATE INDEX frequencies_trip_idx ON gtfs.frequencies (trip_id);
        """
    )


def carregar_modelo(caminho: Path, tabela: str) -> None:
    with caminho.open("r", encoding="utf-8-sig", newline="") as arquivo:
        leitor = csv.reader(arquivo)
        colunas = next(leitor)
        definicao = ", ".join(f'"{coluna}" text' for coluna in colunas)
        executar(f"CREATE TABLE referencia.{tabela} ({definicao})")
        total = copiar(
            f"referencia.{tabela}",
            [f'"{coluna}"' for coluna in colunas],
            leitor,
        )
    registrar("referencias", tabela, caminho.name, total)


def linhas_gps(conjunto: str, recorte: str, caminho: Path):
    with abrir_texto(caminho) as arquivo:
        for bruta in arquivo:
            if not bruta.strip():
                continue
            bloco = json.loads(bruta)
            minuto = texto(bloco.get("minuto_utc"))
            for registro in bloco.get("registros") or []:
                yield (
                    conjunto,
                    recorte,
                    minuto,
                    texto(registro.get("id_veiculo")),
                    texto(registro.get("modo")),
                    texto(registro.get("servico")),
                    texto(registro.get("sentido")),
                    inteiro(registro.get("direction_id")),
                    numero(registro.get("latitude")),
                    numero(registro.get("longitude")),
                    numero(registro.get("velocidade")),
                    texto(registro.get("datetime")),
                    texto(registro.get("route_id")),
                    texto(registro.get("trip_id")),
                    texto(registro.get("shape_id")),
                )


def carregar_gps(conjunto: str, recorte: str, caminho: Path) -> None:
    total = copiar("gps.posicoes", COLS_GPS, linhas_gps(conjunto, recorte, caminho))
    registrar(conjunto, recorte, caminho.name, total)


def _ler_csv(caminho: Path, esperadas: tuple[str, ...]):
    with abrir_texto(caminho) as arquivo:
        leitor = csv.DictReader(arquivo)
        campos = tuple(leitor.fieldnames or ())
        if campos != esperadas:
            raise SystemExit(f"colunas inesperadas em {caminho.name}: {campos}")
        yield from leitor


def carregar_chegadas(conjunto: str, recorte: str, caminho: Path) -> None:
    def linhas():
        for registro in _ler_csv(caminho, CHEGADAS_ARQUIVO):
            yield (
                conjunto,
                recorte,
                texto(registro["id_veiculo"]),
                texto(registro["servico"]),
                texto(registro["shape_id"]),
                inteiro(registro["direction_id"]),
                texto(registro["destino"]),
                inteiro(registro["stop_sequence"]),
                texto(registro["stop_id"]),
                texto(registro["stop_name"]),
                texto(registro["chegada_observada"]),
            )

    total = copiar("gps.chegadas_observadas", COLS_CHEGADAS, linhas())
    registrar(conjunto, recorte, caminho.name, total)


def carregar_pedidos(conjunto: str, recorte: str, caminho: Path) -> None:
    def linhas():
        for registro in _ler_csv(caminho, PEDIDOS_ARQUIVO):
            yield (
                conjunto,
                recorte,
                texto(registro["feita_em"]),
                texto(registro["id_veiculo"]),
                texto(registro["servico"]),
                texto(registro["stop_id"]),
                texto(registro["stop_name"]),
                texto(registro["chegada_prevista"]),
            )

    total = copiar("gps.pedidos_previsao", COLS_PEDIDOS, linhas())
    registrar(conjunto, recorte, caminho.name, total)


def geometria_gps() -> None:
    print("montando pontos de GPS e índices")
    executar(
        """
        UPDATE gps.posicoes
        SET geom = ST_SetSRID(ST_MakePoint(longitude, latitude), 4326)::geography
        WHERE geom IS NULL
          AND latitude IS NOT NULL
          AND longitude IS NOT NULL;

        CREATE INDEX posicoes_servico_dt_idx ON gps.posicoes (servico, datetime);
        CREATE INDEX posicoes_veiculo_dt_idx ON gps.posicoes (id_veiculo, datetime);
        CREATE INDEX posicoes_recorte_idx ON gps.posicoes (conjunto, recorte);
        CREATE INDEX posicoes_shape_idx ON gps.posicoes (shape_id);
        CREATE INDEX posicoes_geom_idx ON gps.posicoes USING GIST (geom);
        CREATE INDEX chegadas_servico_idx ON gps.chegadas_observadas (servico, chegada_observada);
        CREATE INDEX chegadas_recorte_idx ON gps.chegadas_observadas (conjunto, recorte);
        CREATE INDEX pedidos_servico_idx ON gps.pedidos_previsao (servico, feita_em);
        ANALYZE;
        """
    )


def resumo() -> None:
    print(consultar(
        """
        SELECT 'gtfs.routes' AS tabela, count(*)::text FROM gtfs.routes
        UNION ALL SELECT 'gtfs.stops', count(*)::text FROM gtfs.stops
        UNION ALL SELECT 'gtfs.trips', count(*)::text FROM gtfs.trips
        UNION ALL SELECT 'gtfs.stop_times', count(*)::text FROM gtfs.stop_times
        UNION ALL SELECT 'gtfs.shapes', count(*)::text FROM gtfs.shapes
        UNION ALL SELECT 'gtfs.shape_linhas', count(*)::text FROM gtfs.shape_linhas
        UNION ALL SELECT 'gps.posicoes', count(*)::text FROM gps.posicoes
        UNION ALL SELECT 'gps.chegadas_observadas', count(*)::text FROM gps.chegadas_observadas
        UNION ALL SELECT 'gps.pedidos_previsao', count(*)::text FROM gps.pedidos_previsao
        ORDER BY 1;
        """
    ))
    print(consultar(
        """
        SELECT conjunto, recorte, count(*)::text
        FROM gps.posicoes
        GROUP BY conjunto, recorte
        ORDER BY conjunto, recorte;
        """
    ))


def main() -> None:
    garantir_banco()
    print("criando schemas")
    executar(SQL.read_text())

    print("referencias")
    gtfs = baixar(f"{BASE}/referencias/gtfs_schedule.zip", DADOS / "referencias" / "gtfs_schedule.zip")
    carregar_gtfs(gtfs)
    geometria_gtfs()
    for nome in ("modelo-decisoes.csv", "modelo-eventos.csv", "modelo-previsoes.csv"):
        caminho = baixar(f"{BASE}/referencias/{nome}", DADOS / "referencias" / nome)
        carregar_modelo(caminho, nome.removesuffix(".csv").replace("-", "_"))

    print("exemplos")
    for linha in LINHAS:
        recorte = f"linha-{linha}"
        pasta = DADOS / "exemplos" / recorte
        print(recorte)
        carregar_gps(
            "exemplo",
            recorte,
            baixar(f"{BASE}/exemplos/{recorte}/gps.jsonl.gz", pasta / "gps.jsonl.gz"),
        )
        carregar_chegadas(
            "exemplo",
            recorte,
            baixar(
                f"{BASE}/exemplos/{recorte}/chegadas-observadas.csv",
                pasta / "chegadas-observadas.csv",
            ),
        )
        carregar_pedidos(
            "exemplo",
            recorte,
            baixar(
                f"{BASE}/exemplos/{recorte}/pedidos-de-previsao.csv",
                pasta / "pedidos-de-previsao.csv",
            ),
        )

    print("historico")
    for dia in DIAS:
        pasta = DADOS / "historico"
        print(dia)
        carregar_gps(
            "historico",
            dia,
            baixar(f"{BASE}/historico/gps-{dia}.jsonl.xz", pasta / f"gps-{dia}.jsonl.xz"),
        )
        carregar_chegadas(
            "historico",
            dia,
            baixar(
                f"{BASE}/historico/chegadas-observadas-{dia}.csv.gz",
                pasta / f"chegadas-observadas-{dia}.csv.gz",
            ),
        )

    geometria_gps()
    print("resumo")
    resumo()
    print(f"banco postgresql://{USUARIO}@{os.uname().nodename}:{PORTA}/{BANCO}")


if __name__ == "__main__":
    main()
