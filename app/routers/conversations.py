"""Conversas persistentes e chat com streaming SSE (Azure OpenAI).

Sem provedor configurado: a mensagem do usuário é salva, o job é marcado
como falho e a API responde 503 com mensagem clara. Nunca há resposta
simulada.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import zlib
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..security import now_iso
from ..services import ai as ai_service
from ..services import context as context_service
from ..services import governor
from ..services import jobs as jobs_service
from ..services import link_fetch as link_fetch_service
from ..services import media as media_service
from ..services.quotas import (
    QuotaExceeded,
    check_mode_allowed,
    check_storage_quota,
    record_usage,
    reserve_ai_quota,
    reserve_daily_kind,
)

ATTACHMENT_CONTENT_TYPES = {
    ".txt": "text/plain", ".md": "text/markdown", ".json": "application/json",
    ".csv": "text/csv", ".log": "text/plain", ".png": "image/png",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".webp": "image/webp", ".mp3": "audio/mpeg", ".wav": "audio/wav",
    ".ogg": "audio/ogg", ".m4a": "audio/mp4", ".webm": "audio/webm",
    ".pdf": "application/pdf",
}

router = APIRouter(prefix="/api/v1", tags=["conversations"])

# Anexos do chat: tipos seguros com magic bytes conferidos no upload.
# Texto e PDF entram extraídos no contexto; imagem pendente vai como
# input_image (data URL base64, só em memória — nunca persistida);
# áudio é transcrito pelo whisper local na hora do envio.
TEXT_ATTACHMENT_EXTENSIONS = {".txt", ".md", ".json", ".csv", ".log"}
IMAGE_ATTACHMENT_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
# .webm é o formato do MediaRecorder (voz gravada no navegador);
# media_service.transcribe_audio já o aceita.
AUDIO_ATTACHMENT_EXTENSIONS = {".mp3", ".wav", ".ogg", ".m4a", ".webm"}
BINARY_ATTACHMENT_EXTENSIONS = (
    IMAGE_ATTACHMENT_EXTENSIONS | AUDIO_ATTACHMENT_EXTENSIONS | {".pdf"}
)
ALLOWED_ATTACHMENT_EXTENSIONS = TEXT_ATTACHMENT_EXTENSIONS | BINARY_ATTACHMENT_EXTENSIONS

# Tetos de visão, além do max_upload e da cota de storage do plano:
# base64 infla ~33%, então imagem grande demais estoura a requisição
# ao provedor. Por imagem no upload (413); por mensagem no envio —
# excedentes ficam pendentes para a próxima mensagem, não somem.
VISION_IMAGE_MAX_BYTES = 10 * 1024 * 1024
VISION_MAX_IMAGES_PER_MESSAGE = 4
VISION_TOTAL_MAX_BYTES = 20 * 1024 * 1024


class ConversationIn(BaseModel):
    title: str = Field(default="Nova conversa", max_length=160)
    project_id: int | None = None
    mode: str | None = None


class ConversationPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    archived: bool | None = None
    mode: str | None = None


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=32000)
    mode: str | None = None


class FeedbackIn(BaseModel):
    # None remove o voto (clicar de novo no mesmo botão desfaz).
    rating: str | None = Field(default=None, pattern="^(like|dislike)$")
    reason: str = Field(default="", max_length=500)


class RegenerateIn(BaseModel):
    mode: str | None = None


def _mode_or_422(mode: str | None, fallback: str | None = None) -> str:
    try:
        return ai_service.normalize_mode(mode if mode is not None else fallback)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _own_conversation(request: Request, conversation_id: int):
    user = current_user(request)
    conv = db.query_one(
        "SELECT * FROM conversations WHERE id = ? AND owner_id = ?",
        (conversation_id, user["id"]),
    )
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversa não encontrada.")
    return user, conv


@router.get("/conversations")
def list_conversations(request: Request, q: str | None = None,
                       archived: bool | None = None):
    """Lista conversas; por padrão só as não arquivadas. ``q`` busca em
    título e conteúdo das mensagens; ``archived=true`` lista as arquivadas."""
    user = current_user(request)
    sql = (
        "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id)"
        " AS message_count FROM conversations c WHERE c.owner_id = ?"
    )
    params: list = [user["id"]]
    if archived is None:
        sql += " AND c.archived = 0"
    else:
        sql += " AND c.archived = ?"
        params.append(1 if archived else 0)
    if q:
        sql += (
            " AND (c.title LIKE ? OR EXISTS (SELECT 1 FROM messages m"
            " WHERE m.conversation_id = c.id AND m.content LIKE ?))"
        )
        params.extend([f"%{q}%", f"%{q}%"])
    sql += " ORDER BY c.updated_at DESC"
    rows = db.query_all(sql, tuple(params))
    conversations = []
    for r in rows:
        item = dict(r)
        item["archived"] = bool(item["archived"])
        conversations.append(item)
    return {"conversations": conversations}


@router.post("/conversations", status_code=201)
def create_conversation(payload: ConversationIn, request: Request):
    user = current_user(request)
    if payload.project_id is not None:
        project = db.query_one(
            "SELECT id FROM projects WHERE id = ? AND owner_id = ?",
            (payload.project_id, user["id"]),
        )
        if project is None:
            raise HTTPException(status_code=404, detail="Projeto não encontrado.")
    mode = _mode_or_422(payload.mode)
    now = now_iso()
    conv_id = db.execute(
        "INSERT INTO conversations"
        " (workspace_id, owner_id, project_id, title, mode, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (workspace_of(user), user["id"], payload.project_id,
         payload.title.strip() or "Nova conversa", mode, now, now),
    )
    conv = db.query_one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    return {"conversation": _conversation_dict(conv)}


def _conversation_dict(conv) -> dict:
    data = dict(conv)
    data["archived"] = bool(data.get("archived"))
    data.setdefault("mode", ai_service.DEFAULT_MODE)
    return data


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: int, request: Request):
    user, conv = _own_conversation(request, conversation_id)
    messages = db.query_all(
        "SELECT m.id, m.role, m.content, m.mode, m.edited_at, m.created_at,"
        " f.rating AS feedback, f.reason AS feedback_reason"
        " FROM messages m"
        " LEFT JOIN message_feedback f"
        "   ON f.message_id = m.id AND f.user_id = ?"
        " WHERE m.conversation_id = ? ORDER BY m.id",
        (user["id"], conversation_id),
    )
    attachments = db.query_all(
        "SELECT * FROM attachments WHERE conversation_id = ? ORDER BY id",
        (conversation_id,),
    )
    return {
        "conversation": _conversation_dict(conv),
        "messages": [dict(m) for m in messages],
        "attachments": [_attachment_dict(a) for a in attachments],
    }


@router.patch("/conversations/{conversation_id}")
def patch_conversation(conversation_id: int, payload: ConversationPatch,
                       request: Request):
    _, conv = _own_conversation(request, conversation_id)
    title = payload.title.strip() if payload.title else conv["title"]
    if not title:
        raise HTTPException(status_code=422, detail="Título vazio.")
    archived = conv["archived"] if payload.archived is None else (1 if payload.archived else 0)
    mode = _mode_or_422(payload.mode, conv["mode"]) if payload.mode is not None else conv["mode"]
    db.execute(
        "UPDATE conversations SET title = ?, archived = ?, mode = ?, updated_at = ?"
        " WHERE id = ?",
        (title, archived, mode, now_iso(), conversation_id),
    )
    updated = db.query_one(
        "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
    )
    return {"conversation": _conversation_dict(updated)}


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: int, request: Request):
    user, _ = _own_conversation(request, conversation_id)
    settings = get_settings(request)
    for a in db.query_all(
        "SELECT storage_path FROM attachments WHERE conversation_id = ?",
        (conversation_id,),
    ):
        (settings.storage_dir / a["storage_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM attachments WHERE conversation_id = ?", (conversation_id,))
    db.execute(
        "UPDATE artifacts SET conversation_id = NULL WHERE conversation_id = ?",
        (conversation_id,),
    )
    db.execute(
        "DELETE FROM message_feedback WHERE conversation_id = ?",
        (conversation_id,),
    )
    db.execute("DELETE FROM messages WHERE conversation_id = ?", (conversation_id,))
    db.execute(
        "DELETE FROM conversations WHERE id = ? AND owner_id = ?",
        (conversation_id, user["id"]),
    )
    return {"ok": True}


# ---------------------------------------------------------------------------
# Anexos do chat (v0.3)
# ---------------------------------------------------------------------------

def _attachment_dict(row) -> dict:
    return {
        "id": row["id"],
        "conversation_id": row["conversation_id"],
        "filename": row["filename"],
        "content_type": row["content_type"],
        "size_bytes": row["size_bytes"],
        "has_extracted_text": row["extracted_text"] is not None,
        "extracted_chars": len(row["extracted_text"] or ""),
        "extracted_truncated": bool(row["extracted_truncated"]),
        "consumed_at": row["consumed_at"],
        "created_at": row["created_at"],
    }


def _magic_matches(extension: str, data: bytes) -> bool:
    """Assinatura real do arquivo confere com a extensão declarada?

    Extensão sozinha não prova nada: um executável renomeado .png é
    recusado aqui, antes de ir ao storage ou ao modelo de visão.
    """
    if extension == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if extension in (".jpg", ".jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if extension == ".gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if extension == ".webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if extension == ".pdf":
        return data.startswith(b"%PDF-")
    if extension == ".wav":
        return (len(data) >= 12 and data[:4] in (b"RIFF", b"RF64")
                and data[8:12] == b"WAVE")
    if extension == ".ogg":
        return data.startswith(b"OggS")
    if extension == ".mp3":
        if data.startswith(b"ID3"):
            return True
        # Frame MPEG: sync 11 bits, versão e layer não reservados.
        return (len(data) >= 2 and data[0] == 0xFF
                and (data[1] & 0xE0) == 0xE0
                and (data[1] & 0x18) != 0x08
                and (data[1] & 0x06) != 0)
    if extension == ".webm":
        return data.startswith(b"\x1a\x45\xdf\xa3")  # cabeçalho EBML
    if extension == ".m4a":
        # Caixa ftyp ISO-BMFF com brand de áudio MP4 (Safari/Chrome).
        return (len(data) >= 12 and data[4:8] == b"ftyp"
                and data[8:12] in (b"M4A ", b"M4B ", b"M4P ", b"mp42",
                                   b"mp41", b"isom", b"iso2"))
    return True  # texto: sem assinatura binária para conferir


def _validate_attachment_magic(extension: str, data: bytes) -> None:
    if extension in BINARY_ATTACHMENT_EXTENSIONS \
            and not _magic_matches(extension, data):
        raise HTTPException(
            status_code=422,
            detail=(
                f"O conteúdo do arquivo não corresponde à extensão "
                f"{extension}. Envie o arquivo original, sem renomear "
                "outro formato."
            ),
        )


# ---------------------------------------------------------------------------
# PDF: extração de texto só com stdlib (nenhuma lib de PDF nas deps;
# Pillow não extrai texto). Parser seguro e limitado: lê os streams de
# conteúdo (FlateDecode via zlib com teto de descompressão), interpreta
# os operadores de texto Tj/TJ/'/" e nada além disso — sem executar,
# sem seguir referências externas, sem ToUnicode (fonte subset sem
# mapa pode render texto ilegível, que é descartado pelo filtro de
# qualidade em vez de ir como lixo ao modelo). PDF digitalizado (só
# imagem) não tem texto extraível e o contexto avisa isso com honestidade.
# ---------------------------------------------------------------------------

_PDF_STREAM_RE = re.compile(
    rb"stream(?:\r\n|\n|\r)(.*?)(?:\r\n|\n|\r)?endstream", re.DOTALL)
_PDF_MAX_STREAMS = 100
_PDF_MAX_STREAM_BYTES = 4 * 1024 * 1024
_PDF_MAX_TOKENS = 200_000


def _pdf_bytes_to_text(raw: bytes) -> str:
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", "replace")
    if len(raw) >= 4 and raw[1::2].count(0) > len(raw) // 4:
        # UTF-16BE sem BOM (comum em strings hexadecimais).
        return raw.decode("utf-16-be", "replace")
    return raw.decode("cp1252", "replace").replace("\x00", "")


def _pdf_parse_literal(data: bytes, start: int) -> tuple[str, int]:
    """String literal (...) do PDF a partir de ``start`` (o '(')."""
    out = bytearray()
    depth = 1
    i = start + 1
    escapes = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8,
               ord("f"): 12, ord("("): 40, ord(")"): 41, ord("\\"): 92}
    while i < len(data) and depth:
        byte = data[i]
        if byte == 0x5C:  # barra invertida
            nxt = data[i + 1] if i + 1 < len(data) else None
            if nxt is None:
                break
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
            elif 0x30 <= nxt <= 0x37:  # octal de até 3 dígitos
                j = i + 1
                value = 0
                while j < len(data) and j < i + 4 and 0x30 <= data[j] <= 0x37:
                    value = value * 8 + (data[j] - 0x30)
                    j += 1
                out.append(value & 0xFF)
                i = j
            elif nxt in (0x0A, 0x0D):  # continuação de linha
                i += 2
                if nxt == 0x0D and i < len(data) and data[i] == 0x0A:
                    i += 1
            else:
                out.append(nxt)
                i += 2
        elif byte == 0x28:
            depth += 1
            out.append(byte)
            i += 1
        elif byte == 0x29:
            depth -= 1
            if depth:
                out.append(byte)
            i += 1
        else:
            out.append(byte)
            i += 1
    return _pdf_bytes_to_text(bytes(out)), i


def _pdf_parse_hex(data: bytes, start: int) -> tuple[str, int]:
    end = data.find(b">", start)
    if end == -1:
        return "", len(data)
    digits = re.sub(rb"[^0-9A-Fa-f]", b"", data[start + 1:end])
    if len(digits) % 2:
        digits += b"0"
    try:
        raw = bytes.fromhex(digits.decode("ascii"))
    except ValueError:
        return "", end + 1
    return _pdf_bytes_to_text(raw), end + 1


def _pdf_parse_array(data: bytes, start: int) -> tuple[list, int]:
    """Array [...] do TJ: strings e ajustes numéricos de espaçamento."""
    items: list = []
    i = start + 1
    while i < len(data) and data[i:i + 1] != b"]":
        char = data[i:i + 1]
        if char == b"(":
            text, i = _pdf_parse_literal(data, i)
            items.append(text)
        elif char == b"<" and data[i + 1:i + 2] != b"<":
            text, i = _pdf_parse_hex(data, i)
            items.append(text)
        elif char.isspace():
            i += 1
        else:
            match = re.match(rb"[+-]?(?:\d+\.?\d*|\.\d+)", data[i:])
            if match:
                items.append(float(match.group()))
                i += match.end()
            else:
                i += 1
    return items, min(i + 1, len(data))


def _pdf_content_text(content: bytes, char_budget: int) -> str:
    """Texto dos operadores Tj/TJ/'/" de um stream de conteúdo."""
    pieces: list[str] = []
    total = 0
    operands: list = []
    i = 0
    tokens = 0
    while i < len(content) and total <= char_budget:
        tokens += 1
        if tokens > _PDF_MAX_TOKENS:
            break
        char = content[i:i + 1]
        if char.isspace():
            i += 1
        elif char == b"%":
            end = content.find(b"\n", i)
            i = len(content) if end == -1 else end + 1
        elif char == b"(":
            text, i = _pdf_parse_literal(content, i)
            operands.append(text)
        elif char == b"<":
            if content[i + 1:i + 2] == b"<":
                end = content.find(b">>", i)
                i = len(content) if end == -1 else end + 2
                operands.append(None)
            else:
                text, i = _pdf_parse_hex(content, i)
                operands.append(text)
        elif char == b"[":
            items, i = _pdf_parse_array(content, i)
            operands.append(items)
        elif char in b"])>":
            i += 1
        else:
            match = re.match(rb"[^\s\(\)<>\[\]{}/%]+", content[i:])
            if not match:  # nome /Fonte ou delimitador solto
                name = re.match(rb"/[^\s\(\)<>\[\]{}/%]*", content[i:])
                i += name.end() if name else 1
                operands.append(None)
                continue
            token = match.group().decode("latin-1")
            i += match.end()
            try:
                operands.append(float(token))
                continue
            except ValueError:
                pass
            # Operador: consome os operandos acumulados.
            text = ""
            if token == "Tj" and operands and isinstance(operands[-1], str):
                text = operands[-1]
            elif token == "TJ" and operands and isinstance(operands[-1], list):
                parts = []
                for item in operands[-1]:
                    if isinstance(item, str):
                        parts.append(item)
                    elif isinstance(item, float) and item <= -120:
                        parts.append(" ")  # deslocamento = espaço entre palavras
                text = "".join(parts)
            elif token in ("'", '"') and operands \
                    and isinstance(operands[-1], str):
                text = "\n" + operands[-1]
            elif token in ("Td", "TD", "T*"):
                text = "\n"
            if text:
                pieces.append(text)
                total += len(text)
            operands = []
    return "".join(pieces)


def _extract_pdf_text(data: bytes, max_chars: int) -> tuple[str, bool]:
    """(texto, truncado). Vazio = sem texto extraível (digitalizado,
    criptografado ou fonte sem mapa) — quem chama avisa, não inventa."""
    if b"/Encrypt" in data:
        return "", False
    budget = max_chars + 1  # 1 a mais para saber se truncou
    collected: list[str] = []
    total = 0
    for index, match in enumerate(_PDF_STREAM_RE.finditer(data)):
        if index >= _PDF_MAX_STREAMS or total > budget:
            break
        raw = match.group(1)
        try:
            content = zlib.decompressobj().decompress(
                raw, _PDF_MAX_STREAM_BYTES)
        except zlib.error:
            content = raw  # stream sem compressão
        if b"Tj" not in content and b"TJ" not in content:
            continue  # imagem/fonte/metadados: não é conteúdo de texto
        text = _pdf_content_text(content, budget - total)
        if text.strip():
            collected.append(text)
            total += len(text)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(collected)).strip()
    if text:
        printable = sum(1 for c in text if c.isprintable() or c in "\n\t")
        if printable / len(text) < 0.7 or text.count("\ufffd") > len(text) // 10:
            return "", False  # ilegível (fonte subset sem ToUnicode)
    truncated = len(text) > max_chars
    return text[:max_chars], truncated


@router.post("/conversations/{conversation_id}/attachments", status_code=201)
async def upload_attachment(conversation_id: int, request: Request,
                            file: UploadFile = File(...)):
    user, _ = _own_conversation(request, conversation_id)
    settings = get_settings(request)
    filename = Path(file.filename or "anexo").name
    extension = Path(filename).suffix.lower()
    if extension not in ALLOWED_ATTACHMENT_EXTENSIONS:
        raise HTTPException(
            status_code=422,
            detail=(
                "Tipo de anexo não permitido. Permitidos: "
                + ", ".join(sorted(e.lstrip(".") for e in ALLOWED_ATTACHMENT_EXTENSIONS))
                + "."
            ),
        )
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Anexo acima do limite de {settings.max_upload_bytes // (1024*1024)} MB.",
        )
    if not data:
        raise HTTPException(status_code=422, detail="Anexo vazio.")
    _validate_attachment_magic(extension, data)
    if extension in IMAGE_ATTACHMENT_EXTENSIONS \
            and len(data) > VISION_IMAGE_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=(
                f"Imagem acima do limite de "
                f"{VISION_IMAGE_MAX_BYTES // (1024 * 1024)} MB para "
                "análise visual no chat. Reduza a imagem e tente de novo."
            ),
        )
    try:
        check_storage_quota(user, len(data))
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    extracted_text = None
    truncated = 0
    if extension in TEXT_ATTACHMENT_EXTENSIONS:
        text = data.decode("utf-8", "replace")
        if len(text) > settings.attachment_text_chars:
            text = text[: settings.attachment_text_chars]
            truncated = 1
        extracted_text = text
    elif extension == ".pdf":
        # Extração no upload (limitada, stdlib): o texto persiste e
        # entra no contexto no envio. Sem texto extraível fica None e
        # o envio avisa com honestidade em vez de fingir leitura.
        text, was_truncated = _extract_pdf_text(
            data, settings.attachment_text_chars)
        extracted_text = text or None
        truncated = 1 if was_truncated else 0
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", filename).strip("-") or "anexo"
    now = now_iso()
    attachment_id = db.execute(
        "INSERT INTO attachments"
        " (conversation_id, workspace_id, owner_id, filename, content_type,"
        "  size_bytes, storage_path, extracted_text, extracted_truncated, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, ?)",
        (conversation_id, workspace_of(user), user["id"], filename,
         ATTACHMENT_CONTENT_TYPES.get(extension, "application/octet-stream"),
         len(data),
         extracted_text, truncated, now),
    )
    relative = f"attachments/{conversation_id}/{attachment_id}_{safe_name}"
    target = settings.storage_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    db.execute(
        "UPDATE attachments SET storage_path = ? WHERE id = ?",
        (relative, attachment_id),
    )
    row = db.query_one("SELECT * FROM attachments WHERE id = ?", (attachment_id,))
    return {"attachment": _attachment_dict(row)}


@router.get("/conversations/{conversation_id}/attachments")
def list_attachments(conversation_id: int, request: Request):
    _own_conversation(request, conversation_id)
    rows = db.query_all(
        "SELECT * FROM attachments WHERE conversation_id = ? ORDER BY id",
        (conversation_id,),
    )
    return {"attachments": [_attachment_dict(r) for r in rows]}


def _own_attachment(conversation_id: int, attachment_id: int):
    row = db.query_one(
        "SELECT * FROM attachments WHERE id = ? AND conversation_id = ?",
        (attachment_id, conversation_id),
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Anexo não encontrado.")
    return row


@router.get("/conversations/{conversation_id}/attachments/{attachment_id}/download")
def download_attachment(conversation_id: int, attachment_id: int, request: Request):
    _own_conversation(request, conversation_id)
    row = _own_attachment(conversation_id, attachment_id)
    target = get_settings(request).storage_dir / row["storage_path"]
    if not target.is_file():
        raise HTTPException(status_code=410, detail="Anexo não está mais no storage.")
    ext = Path(row["filename"]).suffix.lower()
    return FileResponse(
        target,
        media_type=ATTACHMENT_CONTENT_TYPES.get(ext, "application/octet-stream"),
        filename=row["filename"],
        headers={"X-Content-Type-Options": "nosniff",
                 "Content-Security-Policy": "sandbox"},
    )


@router.delete("/conversations/{conversation_id}/attachments/{attachment_id}")
def delete_attachment(conversation_id: int, attachment_id: int, request: Request):
    _own_conversation(request, conversation_id)
    row = _own_attachment(conversation_id, attachment_id)
    (get_settings(request).storage_dir / row["storage_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM attachments WHERE id = ?", (attachment_id,))
    return {"ok": True}


def _read_attachment_bytes(settings, row) -> bytes | None:
    target = settings.storage_dir / row["storage_path"]
    try:
        return target.read_bytes() if target.is_file() else None
    except OSError:
        return None


def _transcribe_attachment_sync(settings, data: bytes, filename: str) -> dict:
    # Mesma fila adaptativa da rota /media/transcribe (teto próprio 2):
    # whisper é CPU-bound e roda fora do event loop (asyncio.to_thread).
    with governor.slot("media", settings.data_dir, timeout=300,
                       caller="media_transcribe_attachment", ceiling=2):
        return media_service.transcribe_audio(data, filename, lang="pt")


async def _pending_attachments(settings, user, conversation_id: int
                               ) -> tuple[str, list[dict], list[int]]:
    """Anexos pendentes → (contexto textual, partes de imagem, ids).

    * Texto/PDF: conteúdo extraído entra no texto, origem marcada.
    * Imagem: vira parte ``input_image`` da Responses API (data URL
      base64, detail auto) — só em memória nesta requisição; o base64
      nunca é persistido (mensagem salva é o texto original do usuário).
      Acima do teto por mensagem, a imagem fica pendente p/ a próxima.
    * Áudio: transcrito agora pelo whisper local, com a mesma cota
      ``media_transcribe`` da rota de mídia (reserva antes, reembolso
      em falha/indisponibilidade); a transcrição persiste em
      ``extracted_text`` para não cobrar de novo num reenvio. Sem
      whisper ou sem cota, entra nota honesta — nunca texto inventado.

    Os ids retornados são os consumidos se a resposta completar.
    """
    rows = db.query_all(
        "SELECT * FROM attachments WHERE conversation_id = ? AND consumed_at IS NULL"
        " ORDER BY id",
        (conversation_id,),
    )
    workspace_id = workspace_of(user)
    blocks: list[str] = []
    image_parts: list[dict] = []
    ids: list[int] = []
    vision_bytes = 0
    for row in rows:
        extension = Path(row["filename"]).suffix.lower()
        label = (f"{row['filename']} ({row['content_type']}, "
                 f"{row['size_bytes']} bytes)")
        if extension in IMAGE_ATTACHMENT_EXTENSIONS:
            if len(image_parts) >= VISION_MAX_IMAGES_PER_MESSAGE \
                    or vision_bytes + row["size_bytes"] > VISION_TOTAL_MAX_BYTES:
                blocks.append(
                    f"[Imagem anexada pelo usuário: {label} — ficou "
                    "pendente para a próxima mensagem pelo limite de "
                    "imagens por mensagem; ainda não foi analisada.]")
                continue  # não consome: vai na próxima mensagem
            data = _read_attachment_bytes(settings, row)
            ids.append(row["id"])
            if data is None or len(data) > VISION_IMAGE_MAX_BYTES \
                    or not _magic_matches(extension, data):
                blocks.append(
                    f"[Imagem anexada pelo usuário: {label} — não foi "
                    "enviada para análise visual (arquivo ausente, "
                    "inválido ou acima do limite); não afirme ter "
                    "analisado esta imagem.]")
                continue
            image_parts.append({
                "type": "input_image",
                "image_url": (
                    f"data:{row['content_type']};base64,"
                    + base64.b64encode(data).decode("ascii")),
                "detail": "auto",
            })
            vision_bytes += len(data)
            blocks.append(
                f"[Imagem anexada pelo usuário: {label} — enviada "
                "junto desta mensagem para análise visual.]")
            continue
        ids.append(row["id"])
        if extension in AUDIO_ATTACHMENT_EXTENSIONS:
            if row["extracted_text"] is not None:
                # Transcrição já feita (e já cobrada) num envio anterior.
                if row["extracted_text"].strip():
                    blocks.append(
                        f"[Áudio enviado pelo usuário: {label} — "
                        f"transcrição automática (whisper local)]\n"
                        f"{row['extracted_text']}")
                else:
                    blocks.append(
                        f"[Áudio enviado pelo usuário: {label} — a "
                        "transcrição automática não detectou fala; não "
                        "afirme ter ouvido este áudio.]")
                continue
            data = _read_attachment_bytes(settings, row)
            if data is None:
                blocks.append(
                    f"[Áudio enviado pelo usuário: {label} — o arquivo "
                    "não está mais no storage e não foi transcrito; "
                    "não afirme ter ouvido este áudio.]")
                continue
            try:
                reserve_daily_kind(
                    settings, user, workspace_id, "media_transcribe",
                    "transcrições",
                    {"conversation_id": conversation_id,
                     "attachment_id": row["id"],
                     "filename": row["filename"],
                     "size_bytes": row["size_bytes"]})
            except QuotaExceeded as exc:
                blocks.append(
                    f"[Áudio enviado pelo usuário: {label} — não foi "
                    f"transcrito: {exc.message} Não afirme ter ouvido "
                    "este áudio.]")
                continue
            try:
                result = await asyncio.to_thread(
                    _transcribe_attachment_sync, settings, data,
                    row["filename"])
            except (media_service.MediaUnavailable,
                    media_service.MediaError) as exc:
                record_usage(
                    user["id"], workspace_id, "media_transcribe_refund",
                    -1, {"conversation_id": conversation_id,
                         "attachment_id": row["id"],
                         "reason": str(exc)[:200]})
                reason = str(exc)[:300].rstrip()
                if reason and reason[-1] not in ".!?":
                    reason += "."
                blocks.append(
                    f"[Áudio enviado pelo usuário: {label} — não foi "
                    f"transcrito: {reason} Não afirme ter "
                    "ouvido este áudio.]")
                continue
            transcript = (result.get("text") or "").strip()
            truncated = len(transcript) > settings.attachment_text_chars
            transcript = transcript[: settings.attachment_text_chars]
            db.execute(
                "UPDATE attachments SET extracted_text = ?,"
                " extracted_truncated = ? WHERE id = ?",
                (transcript, 1 if truncated else 0, row["id"]),
            )
            if transcript:
                note = " (transcrição truncada)" if truncated else ""
                blocks.append(
                    f"[Áudio enviado pelo usuário: {label} — "
                    f"transcrição automática (whisper local){note}]\n"
                    f"{transcript}")
            else:
                blocks.append(
                    f"[Áudio enviado pelo usuário: {label} — a "
                    "transcrição automática não detectou fala; não "
                    "afirme ter ouvido este áudio.]")
            continue
        if extension == ".pdf":
            if row["extracted_text"]:
                note = " (conteúdo truncado)" if row["extracted_truncated"] else ""
                blocks.append(
                    f"[PDF enviado pelo usuário: {label} — texto "
                    f"extraído do documento{note}]\n"
                    f"{row['extracted_text']}")
            else:
                blocks.append(
                    f"[PDF enviado pelo usuário: {label} — não foi "
                    "possível extrair texto (documento digitalizado, "
                    "criptografado ou sem camada de texto); o conteúdo "
                    "não foi analisado, não afirme ter lido este PDF.]")
            continue
        if row["extracted_text"] is not None:
            note = " (conteúdo truncado)" if row["extracted_truncated"] else ""
            blocks.append(
                f"[Anexo enviado pelo usuário: {label}{note}]\n"
                f"{row['extracted_text']}")
        else:
            blocks.append(
                f"[Anexo enviado pelo usuário: {label} — o conteúdo "
                "binário não foi enviado ao modelo; não afirme ter "
                "analisado este arquivo.]")
    return "\n\n".join(blocks), image_parts, ids




# ---------------------------------------------------------------------------
# Feedback gostei/não gostei (David 2026-12-24)
# ---------------------------------------------------------------------------

def _own_message(conversation_id: int, message_id: int):
    row = db.query_one(
        "SELECT * FROM messages WHERE id = ? AND conversation_id = ?",
        (message_id, conversation_id),
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Mensagem não encontrada.")
    return row


@router.post("/conversations/{conversation_id}/messages/{message_id}/feedback")
def set_message_feedback(conversation_id: int, message_id: int,
                         payload: FeedbackIn, request: Request):
    """Salva/remove o voto do usuário numa resposta da IA.

    Um voto por usuário/mensagem (upsert); ``rating: null`` desfaz.
    O voto alimenta o painel admin/qualidade — sem cota, é só registro.
    """
    user, _ = _own_conversation(request, conversation_id)
    message = _own_message(conversation_id, message_id)
    if message["role"] != "assistant":
        raise HTTPException(
            status_code=422,
            detail="Feedback só se aplica a respostas da Pandora Astra.")
    if payload.rating is None:
        db.execute(
            "DELETE FROM message_feedback WHERE message_id = ? AND user_id = ?",
            (message_id, user["id"]),
        )
        return {"feedback": None, "message_id": message_id}
    now = now_iso()
    db.execute(
        "INSERT INTO message_feedback"
        " (message_id, conversation_id, user_id, rating, reason,"
        "  created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(message_id, user_id) DO UPDATE SET"
        "  rating = excluded.rating, reason = excluded.reason,"
        "  updated_at = excluded.updated_at",
        (message_id, conversation_id, user["id"], payload.rating,
         payload.reason.strip(), now, now),
    )
    return {"feedback": payload.rating, "reason": payload.reason.strip(),
            "message_id": message_id}


# ---------------------------------------------------------------------------
# Chat com streaming: enviar, regenerar, editar e reenviar, parar
# ---------------------------------------------------------------------------

def _reserve_or_429(settings, user, workspace_id: int, mode: str,
                    conversation_id: int, action: str) -> None:
    """Cota do plano reservada ANTES de qualquer mutação da conversa:
    regenerar/editar nunca apaga histórico para depois falhar na cota."""
    try:
        check_mode_allowed(user, mode)
        reserve_ai_quota(settings, user, workspace_id,
                         {"conversation_id": conversation_id,
                          "deployment": settings.azure_deployment,
                          "mode": mode, "action": action})
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc


def _refund_ai(user_id: int, workspace_id: int, conversation_id: int,
               reason: str) -> None:
    record_usage(user_id, workspace_id, "ai_message_refund", -1,
                 {"conversation_id": conversation_id, "reason": reason})


def _content_chars(content) -> int:
    """Tamanho p/ janela de histórico: texto real + custo nominal por
    imagem. O base64 NÃO conta (senão uma foto expulsaria todo o
    histórico da janela); a imagem já tem tetos próprios de visão."""
    if isinstance(content, str):
        return len(content)
    total = 0
    for part in content:
        if part.get("type") == "input_text":
            total += len(part.get("text") or "")
        elif part.get("type") == "input_image":
            total += 2000
    return total


async def _history_with_context(settings, user, conversation_id: int,
                                mode: str, *, with_attachments: bool
                                ) -> tuple[list[dict], list[int]]:
    history = [
        {"role": m["role"], "content": m["content"]}
        for m in db.query_all(
            "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id",
            (conversation_id,),
        )
    ]
    attachment_ids: list[int] = []
    if with_attachments and history:
        # Anexos pendentes entram como contexto desta mensagem (origem
        # marcada); a mensagem persistida do usuário é o texto original.
        # Com imagem, a última mensagem vira content parts da Responses
        # API (input_text + input_image); sem imagem, segue texto puro.
        attachment_context, image_parts, attachment_ids = \
            await _pending_attachments(settings, user, conversation_id)
        text = history[-1]["content"]
        if attachment_context:
            text = f"{text}\n\n{attachment_context}"
        if image_parts:
            history[-1] = {
                "role": "user",
                "content": [{"type": "input_text", "text": text},
                            *image_parts],
            }
        elif attachment_context:
            history[-1] = {"role": "user", "content": text}
    # Janela de histórico: últimas 40 mensagens e teto de caracteres,
    # para custo previsível (a conversa completa fica salva no banco).
    window: list[dict] = []
    total_chars = 0
    for item in reversed(history[-40:]):
        total_chars += _content_chars(item["content"])
        if window and total_chars > 60000:
            break
        window.append(item)
    history = list(reversed(window))
    history.insert(0, {
        "role": "system",
        "content": context_service.build_system_prompt(user["id"], mode),
    })
    return history, attachment_ids


async def _with_link_context(settings, user, workspace_id: int,
                             history: list[dict], text: str):
    """Sandbox interno: lê link público da mensagem (anti-SSRF, cota
    do plano) e injeta o conteúdo citado na última mensagem do usuário.
    A mensagem persistida continua sendo o texto original."""
    context, sources, failures = await link_fetch_service.user_link_context(
        settings, user, workspace_id, text)
    if context and history:
        content = history[-1]["content"]
        if isinstance(content, list):
            # Content parts (imagem anexada): o contexto do link entra
            # na parte de texto — nunca concatenar a lista (o repr
            # vazaria o base64 da imagem para dentro do texto).
            parts = [dict(part) for part in content]
            for part in parts:
                if part.get("type") == "input_text":
                    part["text"] = f"{part['text']}\n\n{context}"
                    break
            else:
                parts.insert(0, {"type": "input_text", "text": context})
            history[-1] = {"role": history[-1]["role"], "content": parts}
        else:
            history[-1] = {"role": history[-1]["role"],
                           "content": f"{content}\n\n{context}"}
    return sources, failures


def _stream_response(request: Request, user, conversation_id: int, mode: str,
                     history: list[dict], attachment_ids: list[int],
                     job_id: int, user_message_id: int | None,
                     action: str, link_sources: list[dict] | None = None,
                     link_failures: list[dict] | None = None
                     ) -> StreamingResponse:
    """SSE compartilhado por enviar/regenerar/editar.

    Parar geração: o cliente aborta o fetch; aqui o cancelamento (ou a
    desconexão detectada entre deltas) salva a resposta parcial já
    gerada, encerra o job como ``cancelled`` (sem alerta de falha) e
    reembolsa a cota só se nenhum texto chegou a ser gerado.
    """
    settings = get_settings(request)
    workspace_id = workspace_of(user)

    def _save_partial(parts: list[str]) -> int | None:
        answer = "".join(parts)
        if not answer.strip():
            return None
        return db.execute(
            "INSERT INTO messages (conversation_id, role, content, mode, created_at)"
            " VALUES (?, 'assistant', ?, ?, ?)",
            (conversation_id, answer, mode, now_iso()),
        )

    def _finish_cancelled(parts: list[str]) -> None:
        _save_partial(parts)
        if not parts:
            _refund_ai(user["id"], workspace_id, conversation_id,
                       "stopped_before_first_token")
        jobs_service.finish_job(
            job_id, "cancelled",
            f"Geração interrompida pelo usuário (conversa {conversation_id})")
        db.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now_iso(), conversation_id),
        )

    async def event_stream():
        yield _sse("response.started",
                   {"conversation_id": conversation_id, "mode": mode,
                    "action": action, "user_message_id": user_message_id})
        if link_sources or link_failures:
            yield _sse("response.sources",
                       {"sources": link_sources or [],
                        "failures": link_failures or []})
        parts: list[str] = []
        usage_box: dict = {"usage": None}

        def _on_usage(usage):
            usage_box["usage"] = usage

        try:
            async for delta in ai_service.stream_chat(
                settings, history, mode=mode, on_usage=_on_usage
            ):
                parts.append(delta)
                if await request.is_disconnected():
                    _finish_cancelled(parts)
                    return
                yield _sse("response.delta", {"delta": delta})
        except asyncio.CancelledError:
            _finish_cancelled(parts)
            raise
        except ai_service.ProviderError as exc:
            _refund_ai(user["id"], workspace_id, conversation_id,
                       "provider_error")
            jobs_service.finish_job(job_id, "failed", str(exc)[:300])
            yield _sse("response.failed", {"error": str(exc)})
            return
        answer = "".join(parts)
        usage = usage_box["usage"]
        # Usage real no ledger; sem usage do provedor, null — nunca inventado.
        record_usage(
            user["id"], workspace_id, "ai_usage",
            int(usage["total_tokens"]) if usage and usage.get("total_tokens") else 0,
            {"conversation_id": conversation_id,
             "deployment": settings.azure_deployment, "mode": mode,
             "action": action, "usage": usage},
        )
        message_id = db.execute(
            "INSERT INTO messages (conversation_id, role, content, mode, created_at)"
            " VALUES (?, 'assistant', ?, ?, ?)",
            (conversation_id, answer, mode, now_iso()),
        )
        for attachment_id in attachment_ids:
            db.execute(
                "UPDATE attachments SET consumed_at = ? WHERE id = ?",
                (now_iso(), attachment_id),
            )
        db.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now_iso(), conversation_id),
        )
        jobs_service.finish_job(job_id, "completed", f"Conversa {conversation_id}")
        yield _sse("response.completed",
                   {"content": answer, "mode": mode, "usage": usage,
                    "message_id": message_id,
                    "user_message_id": user_message_id})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _begin_generation(request: Request, user, conversation_id: int,
                      mode: str, action: str,
                      before_provider_check=None) -> tuple[int, int]:
    """Reserva cota + cria job + confere provedor.

    Regenerar/editar só mutam a conversa depois daqui (429/503 não
    apaga histórico). Enviar passa ``before_provider_check`` para
    salvar a mensagem do usuário mesmo com a IA não configurada
    (comportamento anterior: mensagem salva, resposta 503).
    """
    settings = get_settings(request)
    workspace_id = workspace_of(user)
    _reserve_or_429(settings, user, workspace_id, mode, conversation_id, action)
    if before_provider_check is not None:
        before_provider_check()
    job_id = jobs_service.create_job(
        user["id"], workspace_id, "ai_chat",
        detail=f"Conversa {conversation_id} ({action})")
    try:
        ai_service.ensure_configured(settings)
    except ai_service.ProviderNotConfigured as exc:
        _refund_ai(user["id"], workspace_id, conversation_id,
                   "provider_not_configured")
        jobs_service.finish_job(job_id, "failed", "IA não configurada")
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return job_id, workspace_id


@router.post("/chat/conversations/{conversation_id}/stream")
async def chat_stream(conversation_id: int, payload: MessageIn, request: Request):
    user, conv = _own_conversation(request, conversation_id)
    mode = _mode_or_422(payload.mode, conv["mode"])
    saved: dict = {}

    def _save_user_message() -> None:
        now = now_iso()
        saved["id"] = db.execute(
            "INSERT INTO messages (conversation_id, role, content, mode, created_at)"
            " VALUES (?, 'user', ?, ?, ?)",
            (conversation_id, payload.content, mode, now),
        )
        if conv["title"] == "Nova conversa":
            title = payload.content.strip()[:60]
            db.execute(
                "UPDATE conversations SET title = ?, mode = ?, updated_at = ?"
                " WHERE id = ?",
                (title, mode, now, conversation_id),
            )
        else:
            db.execute(
                "UPDATE conversations SET mode = ?, updated_at = ? WHERE id = ?",
                (mode, now, conversation_id),
            )

    job_id, workspace_id = _begin_generation(
        request, user, conversation_id, mode, "send",
        before_provider_check=_save_user_message)
    user_message_id = saved["id"]
    history, attachment_ids = await _history_with_context(
        get_settings(request), user, conversation_id, mode,
        with_attachments=True)
    link_sources, link_failures = await _with_link_context(
        get_settings(request), user, workspace_id, history, payload.content)
    return _stream_response(request, user, conversation_id, mode, history,
                            attachment_ids, job_id, user_message_id, "send",
                            link_sources, link_failures)


@router.post(
    "/chat/conversations/{conversation_id}/messages/{message_id}/regenerate/stream")
async def regenerate_stream(conversation_id: int, message_id: int,
                            payload: RegenerateIn, request: Request):
    """Regenera a ÚLTIMA resposta da IA (consome 1 mensagem da cota).

    Só a última: regenerar uma resposta do meio exigiria descartar o
    que veio depois — para isso o caminho é editar a mensagem do
    usuário correspondente. A resposta antiga (e seu feedback) só é
    removida depois de cota reservada e provedor confirmado.
    """
    user, conv = _own_conversation(request, conversation_id)
    message = _own_message(conversation_id, message_id)
    if message["role"] != "assistant":
        raise HTTPException(
            status_code=422,
            detail="Só respostas da Pandora Astra podem ser regeneradas.")
    last = db.query_one(
        "SELECT id FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT 1",
        (conversation_id,),
    )
    if last is None or last["id"] != message_id:
        raise HTTPException(
            status_code=422,
            detail="Só a última resposta pode ser regenerada. "
                   "Para refazer um trecho anterior, edite a sua mensagem.")
    mode = _mode_or_422(payload.mode, conv["mode"])
    job_id, _ = _begin_generation(
        request, user, conversation_id, mode, "regenerate")
    db.execute("DELETE FROM message_feedback WHERE message_id = ?", (message_id,))
    db.execute("DELETE FROM messages WHERE id = ?", (message_id,))
    db.execute(
        "UPDATE conversations SET mode = ?, updated_at = ? WHERE id = ?",
        (mode, now_iso(), conversation_id),
    )
    history, attachment_ids = await _history_with_context(
        get_settings(request), user, conversation_id, mode,
        with_attachments=False)
    return _stream_response(request, user, conversation_id, mode, history,
                            attachment_ids, job_id, None, "regenerate")


@router.post(
    "/chat/conversations/{conversation_id}/messages/{message_id}/edit/stream")
async def edit_message_stream(conversation_id: int, message_id: int,
                              payload: MessageIn, request: Request):
    """Edita uma mensagem do usuário e reenvia (consome 1 da cota).

    As mensagens seguintes à editada são removidas (a conversa segue
    a partir do novo texto) — a interface avisa antes quando há
    mensagens depois. Cota/provedor são conferidos antes de apagar.
    """
    user, conv = _own_conversation(request, conversation_id)
    message = _own_message(conversation_id, message_id)
    if message["role"] != "user":
        raise HTTPException(
            status_code=422,
            detail="Só as suas mensagens podem ser editadas.")
    mode = _mode_or_422(payload.mode, conv["mode"])
    job_id, workspace_id = _begin_generation(
        request, user, conversation_id, mode, "edit")
    now = now_iso()
    db.execute(
        "DELETE FROM message_feedback WHERE conversation_id = ?"
        " AND message_id IN (SELECT id FROM messages"
        "  WHERE conversation_id = ? AND id > ?)",
        (conversation_id, conversation_id, message_id),
    )
    db.execute(
        "DELETE FROM messages WHERE conversation_id = ? AND id > ?",
        (conversation_id, message_id),
    )
    db.execute(
        "UPDATE messages SET content = ?, mode = ?, edited_at = ? WHERE id = ?",
        (payload.content, mode, now, message_id),
    )
    db.execute(
        "UPDATE conversations SET mode = ?, updated_at = ? WHERE id = ?",
        (mode, now, conversation_id),
    )
    history, attachment_ids = await _history_with_context(
        get_settings(request), user, conversation_id, mode,
        with_attachments=True)
    link_sources, link_failures = await _with_link_context(
        get_settings(request), user, workspace_id, history, payload.content)
    return _stream_response(request, user, conversation_id, mode, history,
                            attachment_ids, job_id, message_id, "edit",
                            link_sources, link_failures)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
