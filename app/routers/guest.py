"""Modo visitante: chat direto na tela inicial, sem cadastro.

Ordem do David (2026-12-23 19:46 -03): quem clica no link cai direto no
chat/home e testa com limite pequeno; ao atingir, mensagem amigável
pedindo cadastro. Regras backend-enforced:

- Sessão visitante temporária e isolada (cookie httpOnly, só hash no
  banco), sem acesso a dados de usuários, projetos, downloads ou admin.
- Limite: 5 mensagens no total por sessão; qualidade real (todos os
  modos, inclusive Pro/Ultra/Auto — amostra do potencial, limite de
  quantidade); mensagem até 4.000 caracteres; sem anexos.
- Anti-abuso: teto diário por IP+dispositivo (HMAC com salt, sem IP
  cru no banco) para trocar de sessão não furar a cota facilmente.
- Ao cadastrar/entrar, a conversa visitante migra para a conta.
- Free cadastrado continua 5/dia com a mesma qualidade e limites de
  quantidade; plano pago só libera quando pagar.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import (APIRouter, File, Form, HTTPException, Request,
                     Response, UploadFile)
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import db
from ..deps import get_settings
from ..security import now_iso
from ..services import ai as ai_service
from ..services import i18n
from ..services import governor
from ..services import link_fetch as link_fetch_service
from ..services import media as media_service

router = APIRouter(prefix="/api/v1/guest", tags=["guest"])

GUEST_COOKIE = "pandora_guest"
GUEST_LIMIT = 5                 # tarefas/mensagens no total por sessão
GUEST_IP_DAILY_LIMIT = 15       # teto diário por IP+dispositivo
GUEST_IP_ONLY_DAILY_LIMIT = 45  # teto só-IP (trocar UA não fura)
GUEST_TTL_DAYS = 7
# Modo de voz visitante (amostra): teto por sessão e teto diário por
# IP (trocar de sessão não fura). Whisper/TTS são locais; sem artefato
# persistido p/ visitante (sem conta, sem biblioteca).
GUEST_VOICE_LIMIT = 5
GUEST_VOICE_IP_DAILY_LIMIT = 15
GUEST_MODES = ("flash", "economy", "balanced", "pro", "ultra", "auto")

LIMIT_MESSAGE = i18n.t("pt", "guest_limit")


def _limit_message(lang: str) -> str:
    return i18n.t(lang, "guest_limit")


class GuestMessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    mode: str | None = None
    # Modelo escolhido (gpt-6.3 | grok-4.7 | claude-opus-5.6): mesma
    # amostra de qualidade p/ visitante; limite é de quantidade (5).
    model: str | None = None
    lang: str | None = None


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _client_ip(request: Request) -> str:
    host = request.client.host if request.client else ""
    # Atrás do Caddy local, o IP real vem em X-Forwarded-For; só confiar
    # nele quando a conexão direta é loopback (proxy da própria VM).
    if host in ("127.0.0.1", "::1", "localhost"):
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            # Última entrada: a que o Caddy anexou (IP real do peer).
            # A primeira é forjável pelo cliente e furava o teto diário.
            return forwarded.split(",")[-1].strip()
    return host or "desconhecido"


def _hash_salt() -> bytes:
    """Salt do HMAC de IP/dispositivo do visitante.

    Sem salt, sha256("guest-ip:"+ipv4) é reversível por dicionário
    (espaço IPv4 inteiro é enumerável). Preferência: pepper fora do
    banco via PANDORA_GUEST_HASH_SALT; sem ele, salt aleatório
    persistido em app_state (mesmo padrão do salt de visitas) —
    protege contra vazamento só da tabela de sessões, não do banco
    inteiro. Não gira por dia: o teto anti-abuso precisa casar a
    sessão criada ontem com a mensagem de hoje.
    """
    env = os.environ.get("PANDORA_GUEST_HASH_SALT", "").strip()
    if env:
        return env.encode()
    row = db.query_one(
        "SELECT value FROM app_state WHERE key = 'guest_hash_salt'")
    if row is None:
        db.execute(
            "INSERT OR IGNORE INTO app_state (key, value) VALUES (?, ?)",
            ("guest_hash_salt", secrets.token_hex(32)))
        row = db.query_one(
            "SELECT value FROM app_state WHERE key = 'guest_hash_salt'")
    try:
        return bytes.fromhex(row["value"])
    except (TypeError, ValueError):
        return str(row["value"]).encode()


def _salted(kind: str, value: str) -> str:
    return hmac.new(_hash_salt(), f"{kind}:{value}".encode(),
                    hashlib.sha256).hexdigest()


def _ip_hash(request: Request) -> str:
    return _salted("guest-ip-v2", _client_ip(request))


def _device_raw(request: Request) -> str:
    return (request.headers.get("user-agent", "") + "|"
            + request.headers.get("accept-language", ""))


def _device_hash(request: Request) -> str:
    return _salted("guest-device-v2", _device_raw(request))


# Hashes legados (sem salt, pré-2026-12-24): só para a contagem
# anti-abuso reconhecer sessões criadas antes da troca e o teto
# diário não resetar no deploy. Sessão nova grava só o formato novo.
def _legacy_ip_hash(request: Request) -> str:
    return _hash("guest-ip:" + _client_ip(request))


def _legacy_device_hash(request: Request) -> str:
    return _hash("guest-device:" + _device_raw(request))


def _set_guest_cookie(response: Response, request: Request, token: str) -> None:
    settings = get_settings(request)
    response.set_cookie(
        GUEST_COOKIE, token,
        max_age=GUEST_TTL_DAYS * 24 * 3600,
        httponly=True, samesite="lax",
        secure=(settings.cookie_secure or request.url.scheme == "https"
                or request.headers.get("x-forwarded-proto") == "https"),
        path="/",
    )


def _guest_session(request: Request, response: Response | None = None,
                   create: bool = True):
    token = request.cookies.get(GUEST_COOKIE)
    if token:
        row = db.query_one(
            "SELECT * FROM guest_sessions WHERE token_hash = ?"
            " AND expires_at > ? AND migrated_user_id IS NULL",
            (_hash(token), now_iso()),
        )
        if row is not None:
            return row
    if not create:
        return None
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    session_id = db.execute(
        "INSERT INTO guest_sessions"
        " (token_hash, ip_hash, device_hash, used, expires_at, created_at)"
        " VALUES (?, ?, ?, 0, ?, ?)",
        (_hash(token), _ip_hash(request), _device_hash(request),
         (now + timedelta(days=GUEST_TTL_DAYS)).isoformat(), now.isoformat()),
    )
    request.state.guest_new_token = token
    if response is not None:
        _set_guest_cookie(response, request, token)
    return db.query_one("SELECT * FROM guest_sessions WHERE id = ?", (session_id,))


def set_guest_cookie(response: Response, request: Request, token: str) -> None:
    """Cookie visitante p/ respostas construídas fora deste router."""
    _set_guest_cookie(response, request, token)


def ensure_guest_session(request: Request,
                         response: Response | None = None):
    """Sessão visitante p/ ação explícita (chat, demo GameVerse).

    GET /status continua sem criar sessão (flood anônimo); quem cria é
    o POST explícito do visitante, que recebe o cookie na resposta.
    Token novo fica em ``request.state.guest_new_token``.
    """
    return _guest_session(request, response, create=True)


def _status_payload(session, settings, lang: str = "pt") -> dict:
    used = int(session["used"]) if session else 0
    messages = []
    if session is not None:
        messages = [
            {"role": m["role"], "content": m["content"]}
            for m in db.query_all(
                "SELECT role, content FROM guest_messages"
                " WHERE guest_session_id = ?"
                " AND NOT (role = 'assistant' AND TRIM(content) = '')"
                " ORDER BY id",
                (session["id"],),
            )
        ]
    return {
        "guest": True,
        "lang": lang,
        "limit": GUEST_LIMIT,
        "used": used,
        "remaining": max(0, GUEST_LIMIT - used),
        "modes": list(GUEST_MODES),
        # Catálogo público por modelo (configured/status/reason,
        # sem segredo): modelo não provado/ativo — ex.: Opus com
        # o gate desligado — aparece not_configured, nunca ativo.
        "models": ai_service.public_models(settings),
        "default_model": ai_service.resolve_model(
            settings, surface="guest"),
        "quality": "same_for_all_plans",
        "sample_note": (
            "Guest mode is a sample of the potential: real GPT-6.3 "
            "quality, limit of 5 messages in total. Create a free "
            "account to continue; subscribe to produce at volume."
            if lang == "en" else
            "Visitante é amostra do potencial: qualidade "
            "real do GPT-6.3, limite de 5 mensagens no total. "
            "Cadastre-se grátis para continuar; assine para "
            "produzir em volume."),
        "messages": messages,
        "limit_message": _limit_message(lang) if used >= GUEST_LIMIT else None,
    }


@router.get("/status")
def guest_status(request: Request, response: Response):
    # GET não cria sessão: sem cookie válido, devolve o estado zerado
    # sem gravar linha nem Set-Cookie (flood anônimo no banco). A
    # sessão nasce no primeiro POST /chat/stream.
    session = _guest_session(request, response, create=False)
    return _status_payload(session, get_settings(request),
                           i18n.request_lang(request))


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/chat/stream")
async def guest_chat_stream(payload: GuestMessageIn, request: Request,
                            response: Response):
    settings = get_settings(request)
    session = _guest_session(request, response)
    lang = i18n.request_lang(request, explicit=payload.lang)
    mode = payload.mode if payload.mode in GUEST_MODES else "balanced"
    # Modelo inválido = 422 ANTES de consumir qualquer cota do visitante.
    try:
        model = ai_service.normalize_model(payload.model)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Anti-abuso: teto diário por IP+dispositivo, mesmo trocando de sessão.
    today = datetime.now(timezone.utc).date().isoformat()
    ip_used = db.query_one(
        "SELECT COUNT(*) AS c FROM guest_messages gm"
        " JOIN guest_sessions gs ON gs.id = gm.guest_session_id"
        " WHERE gs.ip_hash IN (?, ?) AND gs.device_hash IN (?, ?)"
        " AND gm.role = 'user'"
        " AND substr(gm.created_at, 1, 10) = ?",
        (_ip_hash(request), _legacy_ip_hash(request),
         _device_hash(request), _legacy_device_hash(request), today),
    )["c"]
    if ip_used >= GUEST_IP_DAILY_LIMIT:
        raise HTTPException(status_code=429, detail={
            "code": "guest_limit", "message": _limit_message(lang)})
    ip_only_used = db.query_one(
        "SELECT COUNT(*) AS c FROM guest_messages gm"
        " JOIN guest_sessions gs ON gs.id = gm.guest_session_id"
        " WHERE gs.ip_hash IN (?, ?) AND gm.role = 'user'"
        " AND substr(gm.created_at, 1, 10) = ?",
        (_ip_hash(request), _legacy_ip_hash(request), today),
    )["c"]
    if ip_only_used >= GUEST_IP_ONLY_DAILY_LIMIT:
        raise HTTPException(status_code=429, detail={
            "code": "guest_limit", "message": _limit_message(lang)})

    # Reserva atômica da cota da sessão (corrida não fura o limite).
    reserved = db.execute_count(
        "UPDATE guest_sessions SET used = used + 1"
        " WHERE id = ? AND used < ? AND migrated_user_id IS NULL",
        (session["id"], GUEST_LIMIT),
    )
    if reserved == 0:
        raise HTTPException(status_code=429, detail={
            "code": "guest_limit", "message": _limit_message(lang)})

    def _refund() -> None:
        db.execute(
            "UPDATE guest_sessions SET used = MAX(used - 1, 0) WHERE id = ?",
            (session["id"],),
        )

    try:
        ai_service.ensure_configured(settings, model=model, surface="guest")
    except ai_service.ProviderNotConfigured as exc:
        _refund()
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    db.execute(
        "INSERT INTO guest_messages (guest_session_id, role, content, created_at)"
        " VALUES (?, 'user', ?, ?)",
        (session["id"], payload.content, now_iso()),
    )
    history = [
        {"role": m["role"], "content": m["content"]}
        for m in db.query_all(
            "SELECT role, content FROM guest_messages"
            " WHERE guest_session_id = ? ORDER BY id",
            (session["id"],),
        )
    ][-12:]
    # Sandbox interno: link público da mensagem lido com anti-SSRF e
    # teto do visitante; contexto citado entra só nesta chamada.
    link_context, link_sources, link_failures = (
        await link_fetch_service.guest_link_context(
            settings, session["id"], payload.content))
    if link_context and history:
        history[-1] = {"role": "user",
                       "content": f"{history[-1]['content']}\n\n{link_context}"}
    history.insert(0, {
        "role": "system",
        "content": ai_service.identity_prompt(model, lang) + "\n"
        + ai_service.MODES[mode]["style_en" if lang == "en" else "style"]
        + ("\nThe user is in guest mode (limited test, no account): "
           "reply normally; projects, files, and downloads require an account."
           if lang == "en" else
           "\nO usuário está no modo visitante (teste limitado, sem conta): "
           "responda normalmente; projetos, arquivos e downloads exigem cadastro."),
    })
    session_id = session["id"]
    used_after = int(session["used"]) + 1
    # StreamingResponse não herda cookies da Response injetada: gravar nela.
    fresh_token = getattr(request.state, "guest_new_token", None)

    async def event_stream():
        yield _sse("response.started", {
            "guest": True, "mode": mode, "model": model,
            "used": used_after, "limit": GUEST_LIMIT,
            "remaining": max(0, GUEST_LIMIT - used_after),
        })
        if link_sources or link_failures:
            yield _sse("response.sources",
                       {"sources": link_sources, "failures": link_failures})
        parts: list[str] = []
        usage_box: dict = {"usage": None}
        try:
            async for delta in ai_service.stream_chat(
                    settings, history, mode=mode, model=model,
                    surface="guest", lang=lang,
                    on_usage=lambda usage: usage_box.update(usage=usage)):
                parts.append(delta)
                yield _sse("response.delta", {"delta": delta})
        except ai_service.ProviderError as exc:
            _refund()
            yield _sse("response.failed", {"error": str(exc)})
            return
        answer = "".join(parts)
        if not answer.strip():
            # Nunca balão vazio cobrando cota (David 2026-12-24).
            _refund()
            yield _sse("response.failed", {"error": (
                "O modelo não devolveu texto desta vez. "
                "Tente de novo — esta tentativa não contou "
                "nas suas mensagens de teste.")})
            return
        db.execute(
            "INSERT INTO guest_messages"
            " (guest_session_id, role, content, created_at)"
            " VALUES (?, 'assistant', ?, ?)",
            (session_id, answer, now_iso()),
        )
        usage = usage_box["usage"]
        yield _sse("response.completed", {
            "guest": True, "used": used_after, "limit": GUEST_LIMIT,
            "model": (usage or {}).get("model") or model,
            "requested_model": model, "usage": usage,
            "remaining": max(0, GUEST_LIMIT - used_after),
            "limit_message": _limit_message(lang) if used_after >= GUEST_LIMIT else None,
        })

    stream_response = StreamingResponse(
        event_stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
    if fresh_token:
        _set_guest_cookie(stream_response, request, fresh_token)
    return stream_response


def migrate_guest_conversation(request: Request, response: Response,
                               user, workspace_id: int) -> int | None:
    """Ao cadastrar/entrar: conversa visitante vira conversa da conta."""
    token = request.cookies.get(GUEST_COOKIE)
    if not token:
        return None
    session = db.query_one(
        "SELECT * FROM guest_sessions WHERE token_hash = ?"
        " AND migrated_user_id IS NULL",
        (_hash(token),),
    )
    response.delete_cookie(GUEST_COOKIE, path="/")
    if session is None:
        return None
    messages = db.query_all(
        "SELECT role, content, created_at FROM guest_messages"
        " WHERE guest_session_id = ? ORDER BY id",
        (session["id"],),
    )
    db.execute(
        "UPDATE guest_sessions SET migrated_user_id = ? WHERE id = ?",
        (user["id"], session["id"]),
    )
    if not messages:
        return None
    now = now_iso()
    first_user = next((m["content"] for m in messages if m["role"] == "user"),
                      "Conversa de visitante")
    conv_id = db.execute(
        "INSERT INTO conversations"
        " (workspace_id, owner_id, project_id, title, mode, created_at, updated_at)"
        " VALUES (?, ?, NULL, ?, 'balanced', ?, ?)",
        (workspace_id, user["id"], first_user.strip()[:60] or "Conversa de visitante",
         now, now),
    )
    for m in messages:
        db.execute(
            "INSERT INTO messages (conversation_id, role, content, mode, created_at)"
            " VALUES (?, ?, ?, 'balanced', ?)",
            (conv_id, m["role"], m["content"], m["created_at"]),
        )
    return conv_id


# ---------------------------------------------------------------------------
# Modo de voz visitante: transcrição (whisper local) + TTS local.
# Antes só existiam /media/transcribe e /media/tts (exigem conta):
# na tela inicial do visitante o modo de voz não tinha backend (401).
# ---------------------------------------------------------------------------

_VOICE_COLUMNS = {
    "transcribe": "voice_transcribe_used",
    "tts": "voice_tts_used",
}


def _reserve_guest_voice(request: Request, session, kind: str) -> None:
    column = _VOICE_COLUMNS[kind]
    today = datetime.now(timezone.utc).date().isoformat()
    row = db.query_one(
        f"SELECT COALESCE(SUM({column}), 0) AS total FROM guest_sessions"
        " WHERE ip_hash IN (?, ?) AND substr(created_at, 1, 10) = ?",
        (_ip_hash(request), _legacy_ip_hash(request), today))
    if row and int(row["total"]) >= GUEST_VOICE_IP_DAILY_LIMIT:
        raise HTTPException(status_code=429, detail=(
            "Limite de voz do modo visitante atingido por hoje. "
            "Crie sua conta grátis para continuar por voz."))
    # Reserva atômica na sessão (sem corrida entre abas).
    changed = db.execute_count(
        f"UPDATE guest_sessions SET {column} = {column} + 1"
        f" WHERE id = ? AND {column} < ?",
        (session["id"], GUEST_VOICE_LIMIT))
    if not changed:
        raise HTTPException(status_code=429, detail=(
            "Você usou as 5 falas do modo visitante. Crie sua conta "
            "grátis para continuar conversando por voz."))


def _refund_guest_voice(session, kind: str) -> None:
    column = _VOICE_COLUMNS[kind]
    db.execute(
        f"UPDATE guest_sessions SET {column} = MAX({column} - 1, 0)"
        " WHERE id = ?", (session["id"],))


def _guest_voice_cookie(request: Request, response) -> None:
    token = getattr(request.state, "guest_new_token", None)
    if token:
        _set_guest_cookie(response, request, token)


@router.post("/transcribe")
async def guest_transcribe(request: Request,
                           file: UploadFile = File(...),
                           lang: str = Form("pt")):
    settings = get_settings(request)
    session = _guest_session(request)
    data = await file.read(settings.max_upload_bytes + 1)
    if not data:
        raise HTTPException(status_code=422,
                            detail="Áudio vazio: grave de novo.")
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail=(
            "Áudio acima do limite de "
            f"{settings.max_upload_bytes // (1024 * 1024)} MB."))
    _reserve_guest_voice(request, session, "transcribe")
    try:
        def _transcribe():
            with governor.slot("media", settings.data_dir, timeout=300,
                               caller="guest_transcribe", ceiling=2):
                return media_service.transcribe_audio(
                    data, file.filename or "voz.webm", lang=lang)
        result = await asyncio.to_thread(_transcribe)
    except media_service.MediaUnavailable as exc:
        _refund_guest_voice(session, "transcribe")
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except media_service.MediaError as exc:
        _refund_guest_voice(session, "transcribe")
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    response = JSONResponse({**result, "guest": True,
                             "chars": len(result["text"])})
    _guest_voice_cookie(request, response)
    return response


class GuestTtsIn(BaseModel):
    text: str = Field(min_length=1, max_length=media_service.TTS_MAX_CHARS)
    lang: str = Field(default="pt-BR", max_length=20)


@router.post("/tts")
def guest_tts(payload: GuestTtsIn, request: Request):
    settings = get_settings(request)
    session = _guest_session(request)
    _reserve_guest_voice(request, session, "tts")
    try:
        # Sem camada de direção: fala a resposta literal, sem espera
        # extra de até 30 s do diretor (ver /media/tts direct=False).
        with governor.slot("media", settings.data_dir, timeout=30,
                           caller="guest_tts", ceiling=4):
            result = media_service.synthesize_tts(
                payload.text, lang=payload.lang)
    except media_service.MediaUnavailable as exc:
        _refund_guest_voice(session, "tts")
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except media_service.MediaError as exc:
        _refund_guest_voice(session, "tts")
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    response = Response(content=result["wav"], media_type="audio/wav",
                        headers={
                            "X-TTS-Provider": result["provider"],
                            "X-TTS-Voice": result["voice"],
                            "Content-Disposition":
                                'attachment; filename="voz.wav"',
                        })
    _guest_voice_cookie(request, response)
    return response
