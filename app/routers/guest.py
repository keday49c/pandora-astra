"""Modo visitante: chat direto na tela inicial, sem cadastro.

Ordem do David (2026-12-23 19:46 -03): quem clica no link cai direto no
chat/home e testa com limite pequeno; ao atingir, mensagem amigável
pedindo cadastro. Regras backend-enforced:

- Sessão visitante temporária e isolada (cookie httpOnly, só hash no
  banco), sem acesso a dados de usuários, projetos, downloads ou admin.
- Limite: 5 mensagens no total por sessão; modos até Balanced;
  mensagem até 4.000 caracteres; sem anexos.
- Anti-abuso: teto diário por IP+dispositivo (hashes, sem IP cru no
  banco) para trocar de sessão não furar a cota facilmente.
- Ao cadastrar/entrar, a conversa visitante migra para a conta.
- Free cadastrado continua 5/dia; plano pago só libera quando pagar.
"""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .. import db
from ..deps import get_settings
from ..security import now_iso
from ..services import ai as ai_service
from ..services import link_fetch as link_fetch_service

router = APIRouter(prefix="/api/v1/guest", tags=["guest"])

GUEST_COOKIE = "pandora_guest"
GUEST_LIMIT = 5                 # tarefas/mensagens no total por sessão
GUEST_IP_DAILY_LIMIT = 15       # teto diário por IP+dispositivo
GUEST_TTL_DAYS = 7
GUEST_MODES = ("flash", "economy", "balanced")

LIMIT_MESSAGE = (
    "Você aproveitou suas 5 mensagens de teste como visitante. "
    "Faça seu cadastro grátis para continuar criando — sua conversa "
    "vem junto com você."
)


class GuestMessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    mode: str | None = None


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _client_ip(request: Request) -> str:
    host = request.client.host if request.client else ""
    # Atrás do Caddy local, o IP real vem em X-Forwarded-For; só confiar
    # nele quando a conexão direta é loopback (proxy da própria VM).
    if host in ("127.0.0.1", "::1", "localhost"):
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return host or "desconhecido"


def _ip_hash(request: Request) -> str:
    return _hash("guest-ip:" + _client_ip(request))


def _device_hash(request: Request) -> str:
    raw = (request.headers.get("user-agent", "") + "|"
           + request.headers.get("accept-language", ""))
    return _hash("guest-device:" + raw)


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


def _status_payload(session) -> dict:
    used = int(session["used"]) if session else 0
    messages = []
    if session is not None:
        messages = [
            {"role": m["role"], "content": m["content"]}
            for m in db.query_all(
                "SELECT role, content FROM guest_messages"
                " WHERE guest_session_id = ? ORDER BY id",
                (session["id"],),
            )
        ]
    return {
        "guest": True,
        "limit": GUEST_LIMIT,
        "used": used,
        "remaining": max(0, GUEST_LIMIT - used),
        "modes": list(GUEST_MODES),
        "messages": messages,
        "limit_message": LIMIT_MESSAGE if used >= GUEST_LIMIT else None,
    }


@router.get("/status")
def guest_status(request: Request, response: Response):
    session = _guest_session(request, response)
    return _status_payload(session)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/chat/stream")
async def guest_chat_stream(payload: GuestMessageIn, request: Request,
                            response: Response):
    settings = get_settings(request)
    session = _guest_session(request, response)
    mode = payload.mode if payload.mode in GUEST_MODES else "balanced"

    # Anti-abuso: teto diário por IP+dispositivo, mesmo trocando de sessão.
    today = datetime.now(timezone.utc).date().isoformat()
    ip_used = db.query_one(
        "SELECT COUNT(*) AS c FROM guest_messages gm"
        " JOIN guest_sessions gs ON gs.id = gm.guest_session_id"
        " WHERE gs.ip_hash = ? AND gs.device_hash = ? AND gm.role = 'user'"
        " AND substr(gm.created_at, 1, 10) = ?",
        (_ip_hash(request), _device_hash(request), today),
    )["c"]
    if ip_used >= GUEST_IP_DAILY_LIMIT:
        raise HTTPException(status_code=429, detail={
            "code": "guest_limit", "message": LIMIT_MESSAGE})

    # Reserva atômica da cota da sessão (corrida não fura o limite).
    reserved = db.execute_count(
        "UPDATE guest_sessions SET used = used + 1"
        " WHERE id = ? AND used < ? AND migrated_user_id IS NULL",
        (session["id"], GUEST_LIMIT),
    )
    if reserved == 0:
        raise HTTPException(status_code=429, detail={
            "code": "guest_limit", "message": LIMIT_MESSAGE})

    def _refund() -> None:
        db.execute(
            "UPDATE guest_sessions SET used = MAX(used - 1, 0) WHERE id = ?",
            (session["id"],),
        )

    try:
        ai_service.ensure_configured(settings)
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
        "content": ai_service.IDENTITY_PROMPT + "\n"
        + ai_service.MODES[mode]["style"]
        + "\nO usuário está no modo visitante (teste limitado, sem conta): "
          "responda normalmente; projetos, arquivos e downloads exigem cadastro.",
    })
    session_id = session["id"]
    used_after = int(session["used"]) + 1
    # StreamingResponse não herda cookies da Response injetada: gravar nela.
    fresh_token = getattr(request.state, "guest_new_token", None)

    async def event_stream():
        yield _sse("response.started", {
            "guest": True, "mode": mode,
            "used": used_after, "limit": GUEST_LIMIT,
            "remaining": max(0, GUEST_LIMIT - used_after),
        })
        if link_sources or link_failures:
            yield _sse("response.sources",
                       {"sources": link_sources, "failures": link_failures})
        parts: list[str] = []
        try:
            async for delta in ai_service.stream_chat(
                    settings, history, mode=mode, on_usage=lambda usage: None):
                parts.append(delta)
                yield _sse("response.delta", {"delta": delta})
        except ai_service.ProviderError as exc:
            _refund()
            yield _sse("response.failed", {"error": str(exc)})
            return
        answer = "".join(parts)
        db.execute(
            "INSERT INTO guest_messages"
            " (guest_session_id, role, content, created_at)"
            " VALUES (?, 'assistant', ?, ?)",
            (session_id, answer, now_iso()),
        )
        yield _sse("response.completed", {
            "guest": True, "used": used_after, "limit": GUEST_LIMIT,
            "remaining": max(0, GUEST_LIMIT - used_after),
            "limit_message": LIMIT_MESSAGE if used_after >= GUEST_LIMIT else None,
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
