"""Agente que responde sobre o ônibus no Rio.

Ele mede com o GPS, o GTFS e a chuva. O modelo só escreve.
Se o texto citar um número que a medição não devolveu, fica a frase da medição.
"""

from __future__ import annotations

import json
import logging
import re

from rest_api.agentes import limpar, numeros_de, texto_usa_so
from rest_api.catalogo import carregar, normalizar
from rest_api.consulta_onibus import (
    buscar_linhas,
    canonizar,
    montar,
    pede_lista_da_api,
    redigir,
    redigir_trajeto,
    resolver,
    rota_da_linha,
)
from rest_api.frota import chuva_ao_vivo, frota_ao_vivo
from rest_api.modelo import gerar_json, transcrever
from rest_api.triagem import SemModelo

logger = logging.getLogger(__name__)

PROMPT = """Você é o agente de ônibus do SINAL, no Rio de Janeiro.
Responda em português, curto, para quem está no ponto.
A intenção já classificada está no campo intencao. Responda a essa intenção.
Use somente números que já aparecem no JSON. Não invente minuto, distância, velocidade, milímetro nem quantidade de ônibus.
Se não houver ônibus à frente do ponto, diga isso.
Não use markdown.
"""

PROMPT_TRAJETO = """Você responde no WhatsApp qual ônibus faz o trajeto pedido, no Rio de Janeiro.
Use somente as linhas que estão em linhas_trajeto. Não invente número de linha.
Se linhas_trajeto estiver vazio, diga que não achou esse trajeto no GTFS.
Se linha_pedida não estiver entre as linhas achadas, diga que essa linha não faz o trajeto.
Não use markdown. Seja curto.
"""

PROMPT_CLASSE = """Você classifica a mensagem de quem espera ônibus no Rio de Janeiro.
sobre_onibus é true se a pessoa fala de ônibus, BRT, linha, ponto, chegada, atraso, lotação, intervalo ou chuva no caminho.
Se não for sobre transporte, sobre_onibus é false e linha e local ficam vazios.
linha é só o número citado, ou o número do contexto se a frase for continuação. Não invente linha.
local é só o ponto ou o lugar citado, ou o do contexto na continuação. Não invente lugar.
intencao é chegada, problema, chuva, frota ou outro.
"""

SCHEMA_CLASSE = {
    "type": "OBJECT",
    "properties": {
        "sobre_onibus": {"type": "BOOLEAN"},
        "linha": {"type": "STRING"},
        "local": {"type": "STRING"},
        "intencao": {
            "type": "STRING",
            "enum": ["chegada", "problema", "chuva", "frota", "outro"],
        },
    },
    "required": ["sobre_onibus", "linha", "local", "intencao"],
}

_INTENCOES = {"chegada", "problema", "chuva", "frota", "outro"}

SCHEMA = {
    "type": "OBJECT",
    "properties": {"resposta": {"type": "STRING"}},
    "required": ["resposta"],
}


def _json(dados) -> str:
    return json.dumps(dados, ensure_ascii=False)


class ServicoOnibus:
    def __init__(self, catalogo=None, frota=None, chuva=None, gerar=None, relogio=None, ouvir=None):
        self._catalogo = catalogo
        self.frota = frota or frota_ao_vivo()
        self.chuva = chuva or chuva_ao_vivo()
        self.gerar = gerar or gerar_json
        self.ouvir = ouvir or transcrever
        self.relogio = relogio

    def catalogo(self):
        if self._catalogo is None:
            self._catalogo = carregar()
        return self._catalogo

    def perguntar(
        self,
        settings,
        pergunta: str,
        linha: str | None = None,
        local: str | None = None,
        audio: tuple[bytes, str] | None = None,
        pedido: dict | None = None,
    ) -> dict:
        from datetime import datetime, timezone

        fala = ""
        if audio:
            try:
                fala = self.ouvir(settings, audio[0], audio[1])
            except SemModelo:
                if len(pergunta.strip()) < 2:
                    return _saida(
                        "A escuta do áudio precisa da chave do Gemini.",
                        None,
                        None,
                        {},
                        [],
                    )
            except Exception:
                logger.exception("Falha ao transcrever a consulta")
                if len(pergunta.strip()) < 2:
                    return _saida(
                        "Não consegui ouvir a pergunta. Pode repetir ou escrever?",
                        None,
                        None,
                        {},
                        [],
                    )
            fala = " ".join(str(fala or "").split())
            if fala and len(pergunta.strip()) < 2:
                pergunta = fala
            elif not fala and len(pergunta.strip()) < 2:
                return _saida(
                    "Não consegui ouvir a pergunta. Pode repetir ou escrever?",
                    None,
                    None,
                    {},
                    [],
                )

        agora = self.relogio() if self.relogio else datetime.now(timezone.utc)
        def responder(texto: str, linha_out, local_out, evidencias: dict, fontes: list[str]) -> dict:
            saida = _saida(texto, linha_out, local_out, evidencias, fontes)
            saida["transcricao"] = fala
            return saida

        try:
            catalogo = self.catalogo()
        except FileNotFoundError:
            texto = "O GTFS das linhas não está disponível, então eu não calculo trajeto nem chegada."
            return responder(texto, None, None, {}, [])
        if pedido is None:
            pedido = self._classificar(settings, catalogo, pergunta, linha, local)
        else:
            numero = canonizar(catalogo, pedido.get("linha")) if pedido.get("linha") else None
            intencao = pedido.get("intencao") if pedido.get("intencao") in _INTENCOES else "outro"
            pedido = {
                "sobre_onibus": True,
                "linha": numero,
                "local": pedido.get("local") or None,
                "conhecida": bool(numero and numero in catalogo.por_numero),
                "intencao": intencao,
                "lista": False,
            }
        if pede_lista_da_api(pergunta):
            pedido = {
                "sobre_onibus": True,
                "linha": None,
                "local": None,
                "conhecida": False,
                "intencao": "frota",
                "lista": True,
            }
        if not pedido["sobre_onibus"]:
            evidencias = {"sobre_onibus": False}
            return responder(redigir(evidencias), None, None, evidencias, [])
        try:
            frota = self.frota()
        except Exception:
            logger.exception("GPS indisponível")
            frota = {"veiculos": [], "feed_ts": None, "fontes": [], "erros": ["onibus", "brt"]}
        try:
            chuva = self.chuva()
        except Exception:
            logger.exception("chuva indisponível")
            chuva = {"estacoes": [], "erro": True}
        evidencias = montar(catalogo, frota, chuva, pedido, agora)
        evidencias["intencao"] = pedido.get("intencao") or "outro"
        for item in evidencias.get("chegadas") or []:
            item.pop("lat", None)
            item.pop("lon", None)
        texto = redigir(evidencias)
        if not pedido.get("lista"):
            texto = self._escrever(settings, pergunta, evidencias, texto)
        return responder(
            texto,
            evidencias.get("linha"),
            evidencias.get("local"),
            evidencias,
            evidencias.get("fontes") or [],
        )

    def responder_trajeto(
        self,
        settings,
        pergunta: str,
        origem: str | None,
        destino: str | None,
        linha: str | None = None,
    ) -> dict:
        try:
            catalogo = self.catalogo()
        except FileNotFoundError:
            texto = "O GTFS das linhas não está disponível, então eu não sei qual ônibus faz esse trajeto."
            return _saida(texto, None, None, {}, [])
        origem = " ".join(str(origem or "").split())
        destino = " ".join(str(destino or "").split())
        numero = canonizar(catalogo, linha) if linha else None
        if numero and not origem and not destino:
            rota = rota_da_linha(catalogo, numero)
            if rota is None:
                linhas, total, pedida = [], 0, numero
            else:
                linhas = [
                    {
                        "numero": rota["numero"],
                        "nome": rota["nome"],
                        "sentido": rota["sentidos"][0]["destino"] if rota["sentidos"] else "",
                        "em_ordem": False,
                        "sentidos": rota["sentidos"],
                    }
                ]
                total, pedida = 1, ""
        else:
            linhas, total = buscar_linhas(catalogo, origem, destino)
            pedida = ""
            if numero:
                if any(item["numero"] == numero for item in linhas):
                    linhas = [item for item in linhas if item["numero"] == numero]
                    total = len(linhas)
                else:
                    pedida = numero
        evidencias = {
            "intencao": "trajeto",
            "sobre_onibus": True,
            "origem": origem,
            "destino": destino,
            "linha_pedida": pedida,
            "linhas_trajeto": linhas,
            "total_linhas": total,
            "fontes": ["Linhas, pontos e trajetos (GTFS, SMTR)"],
        }
        padrao = redigir_trajeto(evidencias)
        if any(item.get("sentidos") is not None for item in linhas):
            texto = padrao
        else:
            texto = self._escrever(settings, pergunta, evidencias, padrao, PROMPT_TRAJETO)
        linha_out = linhas[0]["numero"] if linhas else (pedida or None)
        local_out = " até ".join(parte for parte in (origem, destino) if parte) or None
        return _saida(texto, linha_out, local_out, evidencias, evidencias["fontes"])

    def _classificar(self, settings, catalogo, pergunta: str, linha: str | None, local: str | None) -> dict:
        base = resolver(pergunta, catalogo, linha, local)
        try:
            dados = self.gerar(
                settings,
                PROMPT_CLASSE,
                _json(
                    {
                        "mensagem": pergunta,
                        "linha_anterior": linha or "",
                        "local_anterior": local or "",
                    }
                ),
                SCHEMA_CLASSE,
            )
        except SemModelo:
            return base
        except Exception:
            logger.exception("Classificação caiu na regra")
            return base
        if not isinstance(dados, dict) or "sobre_onibus" not in dados:
            return base
        if not dados.get("sobre_onibus") and not base["sobre_onibus"]:
            return {
                "sobre_onibus": False,
                "linha": None,
                "local": None,
                "conhecida": False,
                "intencao": "outro",
            }
        linha_final = _linha_classificada(dados.get("linha"), catalogo, pergunta, linha) or base["linha"]
        local_final = _local_classificado(dados.get("local"), pergunta, local) or base["local"]
        intencao = dados.get("intencao") if dados.get("intencao") in _INTENCOES else "outro"
        return {
            "sobre_onibus": True,
            "linha": linha_final,
            "local": local_final,
            "conhecida": bool(linha_final and linha_final in catalogo.por_numero),
            "intencao": intencao,
        }

    def _escrever(self, settings, pergunta: str, evidencias: dict, padrao: str, prompt: str | None = None) -> str:
        permitidos = numeros_de(evidencias)
        aviso = ""
        for _ in range(2):
            try:
                dados = self.gerar(
                    settings,
                    (prompt or PROMPT) + aviso,
                    _json({"pergunta": pergunta, "medicao": evidencias}),
                    SCHEMA,
                )
            except SemModelo:
                return padrao
            except Exception:
                logger.exception("Agente de ônibus usou a frase da medição")
                return padrao
            texto = limpar(dados.get("resposta"))
            if texto and texto_usa_so(texto, permitidos) and _fiel(texto, evidencias):
                return texto
            aviso = "\nA tentativa anterior citou número que não está na medição. Reescreva sem esse número."
        return padrao


def _numero_linha(valor) -> str | None:
    digitos = re.sub(r"\D", "", str(valor or ""))
    if 2 <= len(digitos) <= 4:
        return digitos
    return None


def _linha_classificada(valor, catalogo, texto: str, contexto: str | None) -> str | None:
    numero = _numero_linha(valor)
    if not numero:
        return None
    canon = canonizar(catalogo, numero)
    citados = set(re.findall(r"\d{2,4}", texto))
    if numero in citados or (canon and canon in citados):
        return canon
    if contexto and canonizar(catalogo, contexto) == canon:
        return canon
    return None


def _local_classificado(valor, texto: str, contexto: str | None) -> str | None:
    nome = " ".join(str(valor or "").split())[:80]
    chave = normalizar(nome)
    if len(chave) < 3:
        return None
    if chave in normalizar(texto):
        return nome
    if contexto and chave == normalizar(contexto):
        return contexto.strip()
    return None


def _fiel(texto: str, evidencias: dict) -> bool:
    """O modelo só passa se repetir o ponto, o minuto e o alerta que a medição deu."""
    if evidencias.get("intencao") == "trajeto":
        linhas = evidencias.get("linhas_trajeto") or []
        pedida = str(evidencias.get("linha_pedida") or "")
        if pedida and pedida not in texto:
            return False
        for item in linhas[:3]:
            if str(item["numero"]) not in texto:
                return False
            nome = normalizar(item.get("nome") or "")
            if nome and nome not in normalizar(texto):
                return False
        return True
    baixo = normalizar(texto)
    chegadas = evidencias.get("chegadas") or []
    if chegadas:
        primeira = chegadas[0]
        if not primeira.get("no_ponto") and str(primeira["minutos"]) not in texto:
            return False
        if primeira.get("parada") and primeira["parada"] not in texto:
            return False
        if primeira.get("velocidade_assumida") and "parad" not in baixo:
            return False
    if evidencias.get("pontos_parecidos", 0) > 12 and str(evidencias["pontos_parecidos"]) not in texto:
        return False
    if evidencias.get("linha") and not evidencias.get("local") and evidencias.get("linhas"):
        if "nao ha onibus" in baixo or "nenhum onibus" in baixo:
            return False
    tipos = {item["tipo"] for item in evidencias.get("problemas") or []}
    if "chuva" not in tipos and "chove" in baixo:
        return False
    return True


def _saida(texto: str, linha, local, evidencias: dict, fontes: list[str]) -> dict:
    return {
        "resposta": texto,
        "transcricao": "",
        "linha": linha,
        "local": local,
        "chegadas": evidencias.get("chegadas") or [],
        "problemas": evidencias.get("problemas") or [],
        "fontes": fontes,
        "evidencias": evidencias,
    }
