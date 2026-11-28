"""Converte o webhook do WAHA na mensagem que a denúncia guarda."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass

import httpx

from rest_api.config import Settings

LIMITE_FOTO = 8_000_000
LIMITE_AUDIO = 8_000_000
EVENTOS = {"message", "message.any"}
MIME_AUDIO = {
    "audio/ogg": "audio/ogg",
    "audio/opus": "audio/ogg",
    "audio/webm": "audio/webm",
    "audio/wav": "audio/wav",
    "audio/x-wav": "audio/wav",
    "audio/wave": "audio/wav",
    "audio/mpeg": "audio/mpeg",
    "audio/mp3": "audio/mpeg",
    "audio/mp4": "audio/mp4",
    "audio/m4a": "audio/mp4",
    "audio/x-m4a": "audio/mp4",
    "audio/aac": "audio/aac",
    "audio/flac": "audio/flac",
}


class EntradaInvalida(Exception):
    pass


@dataclass
class Entrada:
    chat_id: str
    waha_id: str | None
    texto: str
    imagem: bytes | None
    mime: str | None
    audio: bytes | None = None
    audio_mime: str | None = None


def validar_chat_id(chat_id: str) -> str:
    chat_id = chat_id.strip()
    if not chat_id or len(chat_id) > 128 or "/" in chat_id or any(c in chat_id for c in "\n\r"):
        raise EntradaInvalida("chatId inválido")
    return chat_id


def sniff(dados: bytes) -> str:
    if dados.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if dados.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(dados) >= 12 and dados.startswith(b"RIFF") and dados[8:12] == b"WEBP":
        return "image/webp"
    raise EntradaInvalida("Envie a foto em JPG, PNG ou WebP.")


def mime_audio(declarado: str) -> str:
    bruto = (declarado or "").split(";", 1)[0].strip().lower()
    return MIME_AUDIO.get(bruto, "")


def sniff_audio(dados: bytes, declarado: str = "") -> str:
    if dados.startswith(b"OggS"):
        return "audio/ogg"
    if dados.startswith(b"\x1a\x45\xdf\xa3"):
        return "audio/webm"
    if len(dados) >= 12 and dados.startswith(b"RIFF") and dados[8:12] == b"WAVE":
        return "audio/wav"
    if dados.startswith(b"ID3") or (len(dados) > 2 and dados[0] == 0xFF and (dados[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    if len(dados) > 12 and dados[4:8] == b"ftyp":
        return "audio/mp4"
    if dados.startswith(b"fLaC"):
        return "audio/flac"
    reconhecido = mime_audio(declarado)
    if reconhecido:
        return reconhecido
    raise EntradaInvalida("Envie o áudio em OGG, WebM, MP3, M4A ou WAV.")


def _decodificar(data: str, leitura: str, limite: int, tamanho: str) -> bytes:
    if data.strip().startswith("data:") and "," in data:
        data = data.split(",", 1)[1]
    data = re.sub(r"\s+", "", data)
    data += "=" * ((-len(data)) % 4)
    try:
        bruto = base64.b64decode(data, validate=True)
    except Exception as exc:
        raise EntradaInvalida(leitura) from exc
    if len(bruto) > limite:
        raise EntradaInvalida(tamanho)
    return bruto


def decodificar_base64(data: str) -> bytes:
    return _decodificar(data, "Não consegui ler a foto.", LIMITE_FOTO, "A foto passou de 8 MB.")


def decodificar_audio(data: str) -> bytes:
    return _decodificar(data, "Não consegui ler o áudio.", LIMITE_AUDIO, "O áudio passou de 8 MB.")


def baixar_waha(url: str, settings: Settings) -> bytes:
    base = settings.waha_base_url.rstrip("/")
    if not base or not (url.startswith(base + "/") or url == base):
        raise EntradaInvalida("A mídia precisa vir do WhatsApp ou do simulador.")
    headers = {}
    if settings.waha_api_key:
        headers["X-Api-Key"] = settings.waha_api_key
    try:
        resposta = httpx.get(url, headers=headers, timeout=20, follow_redirects=False)
        resposta.raise_for_status()
    except httpx.HTTPError as exc:
        raise EntradaInvalida("Não consegui baixar a mídia do WhatsApp.") from exc
    if len(resposta.content) > LIMITE_AUDIO:
        raise EntradaInvalida("A mídia passou de 8 MB.")
    return resposta.content


def _bytes_da_midia(bloco: dict, settings: Settings, audio: bool) -> bytes | None:
    data = bloco.get("data")
    url = bloco.get("url")
    if not data and not url:
        return None
    if data:
        return decodificar_audio(str(data)) if audio else decodificar_base64(str(data))
    return baixar_waha(str(url), settings)


def classificar(bruto: bytes, declarado: str) -> tuple[str, str]:
    declarado = (declarado or "").split(";", 1)[0].strip().lower()
    if declarado.startswith("audio/") or mime_audio(declarado):
        return "audio", sniff_audio(bruto, declarado)
    try:
        return "image", sniff(bruto)
    except EntradaInvalida:
        return "audio", sniff_audio(bruto, declarado)


def ler_anexos(payload: dict, settings: Settings) -> tuple[bytes | None, str | None, bytes | None, str | None]:
    media = payload.get("media") or {}
    if not isinstance(media, dict):
        media = {}
    extra = payload.get("audio") if isinstance(payload.get("audio"), dict) else {}
    tem_media = bool(media.get("data") or media.get("url") or payload.get("mediaUrl"))
    tem_audio = bool(extra.get("data") or extra.get("url"))
    if not tem_media and not tem_audio:
        if payload.get("hasMedia"):
            raise EntradaInvalida("A mensagem veio com mídia, mas sem o arquivo.")
        return None, None, None, None
    if payload.get("mediaUrl") and "url" not in media:
        media = {**media, "url": payload.get("mediaUrl")}

    imagem = mime = audio = audio_mime = None
    if tem_media:
        declarado = str(media.get("mimetype") or "")
        bruto = _bytes_da_midia(media, settings, mime_audio(declarado) != "" or declarado.startswith("audio/"))
        if bruto is None:
            raise EntradaInvalida("A mensagem veio com mídia, mas sem o arquivo.")
        tipo, reconhecido = classificar(bruto, declarado)
        if tipo == "image":
            imagem, mime = bruto, reconhecido
        else:
            audio, audio_mime = bruto, reconhecido
    if tem_audio and audio is None:
        bruto = _bytes_da_midia(extra, settings, True)
        if bruto is None:
            raise EntradaInvalida("Não consegui ler o áudio.")
        audio, audio_mime = bruto, sniff_audio(bruto, str(extra.get("mimetype") or extra.get("mime") or ""))
    return imagem, mime, audio, audio_mime


def interpretar(corpo: dict, settings: Settings) -> Entrada | None:
    evento = str(corpo.get("event") or "message")
    if evento not in EVENTOS:
        return None
    payload = corpo.get("payload") or {}
    if not isinstance(payload, dict):
        raise EntradaInvalida("payload inválido")
    if payload.get("fromMe"):
        return None
    chat_id = validar_chat_id(str(payload.get("chatId") or payload.get("from") or ""))
    texto = " ".join(str(payload.get("body") or "").split())
    if len(texto) > 4000:
        raise EntradaInvalida("O texto passou de 4000 caracteres.")
    waha_id = payload.get("id")
    waha_id = str(waha_id)[:256] if waha_id else None
    imagem, mime, audio, audio_mime = ler_anexos(payload, settings)
    if not texto and imagem is None and audio is None:
        raise EntradaInvalida("Envie um texto, uma foto ou um áudio.")
    return Entrada(chat_id, waha_id, texto, imagem, mime, audio, audio_mime)
