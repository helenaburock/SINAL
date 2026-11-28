CREATE EXTENSION IF NOT EXISTS postgis;

DROP SCHEMA IF EXISTS gtfs CASCADE;
DROP SCHEMA IF EXISTS gps CASCADE;
DROP SCHEMA IF EXISTS referencia CASCADE;

CREATE SCHEMA gtfs;
CREATE SCHEMA gps;
CREATE SCHEMA referencia;

CREATE TABLE gps.posicoes (
    conjunto text NOT NULL,
    recorte text NOT NULL,
    minuto_utc timestamptz,
    id_veiculo text,
    modo text,
    servico text,
    sentido text,
    direction_id integer,
    latitude double precision,
    longitude double precision,
    velocidade double precision,
    datetime timestamptz,
    route_id text,
    trip_id text,
    shape_id text,
    geom geography(Point, 4326)
);

CREATE TABLE gps.chegadas_observadas (
    conjunto text NOT NULL,
    recorte text NOT NULL,
    id_veiculo text,
    servico text,
    shape_id text,
    direction_id integer,
    destino text,
    stop_sequence integer,
    stop_id text,
    stop_name text,
    chegada_observada timestamptz
);

CREATE TABLE gps.pedidos_previsao (
    conjunto text NOT NULL,
    recorte text NOT NULL,
    feita_em timestamptz,
    id_veiculo text,
    servico text,
    stop_id text,
    stop_name text,
    chegada_prevista timestamptz
);

CREATE TABLE referencia.carga (
    conjunto text NOT NULL,
    recorte text NOT NULL,
    arquivo text NOT NULL,
    linhas bigint NOT NULL,
    carregado_em timestamptz NOT NULL DEFAULT now()
);
