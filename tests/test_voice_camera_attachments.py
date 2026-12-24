"""Anexos multimodais do chat: imagem (visão), PDF (texto) e áudio
(transcrição whisper local).

Provedor de IA e whisper substituídos SOMENTE aqui por dublês
rotulados — o dublê de IA captura o payload real da Responses API
(montado por ``ai_service.build_payload``) para provar o formato
input_text/input_image; nenhum teste chama IA ou whisper de verdade.
"""
import base64
import io
import json
import struct
import wave
import zlib

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from app.routers import conversations as conversations_router
from app.services import ai as ai_service
from app.services import media as media_service
from app.services.quotas import record_usage
from tests.conftest import make_settings, register


def _ai_client(tmp_path, monkeypatch, capture, **settings_overrides):
    """Cliente com provedor DUBLÊ que captura o payload Responses."""

    async def fake_stream(settings, history, *, mode="balanced",
                          on_usage=None, **kwargs):
        capture.setdefault("payloads", []).append(
            ai_service.build_payload(settings, history, mode=mode))
        capture["history"] = history
        if capture.get("fail_provider"):
            raise ai_service.ProviderError("falha do dublê de teste")
        yield "Resposta do dublê."
        if on_usage is not None:
            on_usage(None)

    monkeypatch.setattr(ai_service, "stream_chat", fake_stream)
    settings = make_settings(
        tmp_path,
        azure_endpoint="https://exemplo.openai.azure.com",
        azure_deployment="deployment-teste", azure_api_key="chave-teste",
        **settings_overrides,
    )
    client = TestClient(create_app(settings),
                        headers={"X-Requested-With": "PandoraAstra"})
    register(client)
    return client


def _conversation(client):
    resp = client.post("/api/v1/conversations", json={})
    assert resp.status_code == 201, resp.text
    return resp.json()["conversation"]


def _upload(client, conv_id, filename, data, content_type):
    return client.post(
        f"/api/v1/conversations/{conv_id}/attachments",
        files={"file": (filename, data, content_type)})


def _send(client, conv_id, content):
    resp = client.post(f"/api/v1/chat/conversations/{conv_id}/stream",
                       json={"content": content})
    assert resp.status_code == 200, resp.text
    return resp


def _last_user_content(capture):
    return capture["payloads"][-1]["input"][-1]["content"]


def _ledger(kind):
    return db.query_all(
        "SELECT * FROM usage_ledger WHERE kind = ? ORDER BY id", (kind,))


def _png_bytes(width=2, height=2):
    """PNG válido gerado via stdlib (zlib+struct), sem base64 decorado."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    scanlines = b"".join(b"\x00" + b"\xff\x00\x00\xff" * width
                         for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(scanlines))
            + chunk(b"IEND", b""))


def _wav_bytes(seconds=0.25, rate=16000):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x00" * int(rate * seconds))
    return buffer.getvalue()


def _pdf_bytes(content_ops: bytes, *, compress=True):
    """PDF mínimo com um stream de conteúdo (FlateDecode ou cru)."""
    stream = zlib.compress(content_ops) if compress else content_ops
    filter_decl = b" /Filter /FlateDecode" if compress else b""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>",
        (b"<< /Length " + str(len(stream)).encode() + filter_decl
         + b" >>\nstream\n" + stream + b"\nendstream"),
    ]
    out = bytearray(b"%PDF-1.4\n")
    for index, body in enumerate(objects, start=1):
        out += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    out += b"trailer << /Root 1 0 R >>\n%%EOF\n"
    return bytes(out)


_PDF_OPS = (
    b"BT /F1 24 Tf 72 720 Td (Relatorio Gaia) Tj T* "
    b"[(Vendas) -250 (42 unidades)] TJ T* "
    b"(Total \\(liquido\\): R$ 1.000) Tj ET"
)


# ---------------------------------------------------------------------------
# Magic bytes: extensão não prova formato
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("filename,content_type", [
    ("foto.png", "image/png"), ("foto.jpg", "image/jpeg"),
    ("foto.gif", "image/gif"), ("foto.webp", "image/webp"),
    ("doc.pdf", "application/pdf"), ("audio.mp3", "audio/mpeg"),
    ("audio.wav", "audio/wav"), ("audio.ogg", "audio/ogg"),
    ("audio.m4a", "audio/mp4"), ("audio.webm", "audio/webm"),
])
def test_magic_bytes_invalido_recusado_422(tmp_path, monkeypatch,
                                           filename, content_type):
    client = _ai_client(tmp_path, monkeypatch, {})
    conv = _conversation(client)
    resp = _upload(client, conv["id"], filename,
                   b"isto nao e o formato declarado", content_type)
    assert resp.status_code == 422, resp.text
    # Nada foi persistido.
    listing = client.get(
        f"/api/v1/conversations/{conv['id']}/attachments").json()
    assert listing["attachments"] == []


def test_magic_bytes_formato_trocado_recusado(tmp_path, monkeypatch):
    client = _ai_client(tmp_path, monkeypatch, {})
    conv = _conversation(client)
    # PNG de verdade renomeado .jpg, e PDF renomeado .png: recusados.
    assert _upload(client, conv["id"], "foto.jpg", _png_bytes(),
                   "image/jpeg").status_code == 422
    assert _upload(client, conv["id"], "foto.png", _pdf_bytes(_PDF_OPS),
                   "image/png").status_code == 422
    assert _upload(client, conv["id"], "audio.wav", b"ID3\x03\x00audio",
                   "audio/wav").status_code == 422


def test_magic_bytes_validos_aceitos(tmp_path, monkeypatch):
    client = _ai_client(tmp_path, monkeypatch, {})
    conv = _conversation(client)
    validos = [
        ("foto.png", _png_bytes(), "image/png"),
        ("foto.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 32, "image/jpeg"),
        ("foto.gif", b"GIF89a" + b"\x00" * 32, "image/gif"),
        ("foto.webp", b"RIFF\x20\x00\x00\x00WEBP" + b"\x00" * 16,
         "image/webp"),
        ("doc.pdf", _pdf_bytes(_PDF_OPS), "application/pdf"),
        ("audio.mp3", b"ID3\x03\x00" + b"\x00" * 32, "audio/mpeg"),
        ("audio2.mp3", b"\xff\xfb\x90\x00" + b"\x00" * 32, "audio/mpeg"),
        ("audio.wav", _wav_bytes(), "audio/wav"),
        ("audio.ogg", b"OggS" + b"\x00" * 32, "audio/ogg"),
        ("audio.m4a", b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 16,
         "audio/mp4"),
        ("audio.webm", b"\x1a\x45\xdf\xa3" + b"\x00" * 32, "audio/webm"),
    ]
    for filename, data, content_type in validos:
        resp = _upload(client, conv["id"], filename, data, content_type)
        assert resp.status_code == 201, (filename, resp.text)


def test_imagem_acima_do_teto_de_visao_413(tmp_path, monkeypatch):
    client = _ai_client(tmp_path, monkeypatch, {})
    conv = _conversation(client)
    monkeypatch.setattr(conversations_router, "VISION_IMAGE_MAX_BYTES", 10)
    resp = _upload(client, conv["id"], "foto.png", _png_bytes(),
                   "image/png")
    assert resp.status_code == 413, resp.text
    assert "análise visual" in resp.text


# ---------------------------------------------------------------------------
# Imagem: content parts input_text + input_image, sem persistir base64
# ---------------------------------------------------------------------------

def test_imagem_vira_input_image_no_payload(tmp_path, monkeypatch):
    capture = {}
    client = _ai_client(tmp_path, monkeypatch, capture)
    conv = _conversation(client)
    _send(client, conv["id"], "Primeira mensagem de contexto")

    png = _png_bytes()
    up = _upload(client, conv["id"], "foto.png", png, "image/png")
    assert up.status_code == 201, up.text
    assert up.json()["attachment"]["has_extracted_text"] is False

    _send(client, conv["id"], "O que tem nesta foto?")
    payload = capture["payloads"][-1]
    # Histórico anterior preservado na janela mesmo com content list.
    roles = [m["role"] for m in payload["input"]]
    assert roles == ["system", "user", "assistant", "user"]
    assert payload["input"][1]["content"] == \
        "Primeira mensagem de contexto"

    content = _last_user_content(capture)
    assert isinstance(content, list)
    assert content[0]["type"] == "input_text"
    assert "O que tem nesta foto?" in content[0]["text"]
    assert "foto.png" in content[0]["text"]
    assert "análise visual" in content[0]["text"]
    image_part = content[1]
    assert image_part["type"] == "input_image"
    assert image_part["detail"] == "auto"
    prefix, _, encoded = image_part["image_url"].partition(",")
    assert prefix == "data:image/png;base64"
    assert base64.b64decode(encoded) == png

    # Base64 nunca persistido: mensagem salva é o texto original e o
    # anexo não guarda texto extraído.
    detail = client.get(f"/api/v1/conversations/{conv['id']}").json()
    assert detail["messages"][-2]["content"] == "O que tem nesta foto?"
    assert encoded not in json.dumps(detail)
    assert detail["attachments"][0]["consumed_at"] is not None
    row = db.query_one("SELECT extracted_text FROM attachments")
    assert row["extracted_text"] is None

    # Anexo consumido não repete na próxima mensagem.
    _send(client, conv["id"], "E agora?")
    assert isinstance(_last_user_content(capture), str)


def test_limite_imagens_por_mensagem_adia_excedente(tmp_path, monkeypatch):
    capture = {}
    client = _ai_client(tmp_path, monkeypatch, capture)
    conv = _conversation(client)
    monkeypatch.setattr(
        conversations_router, "VISION_MAX_IMAGES_PER_MESSAGE", 1)
    _upload(client, conv["id"], "um.png", _png_bytes(), "image/png")
    _upload(client, conv["id"], "dois.png", _png_bytes(3, 3), "image/png")

    _send(client, conv["id"], "Veja as fotos")
    content = _last_user_content(capture)
    images = [p for p in content if p["type"] == "input_image"]
    assert len(images) == 1
    assert "ficou pendente para a próxima mensagem" in content[0]["text"]
    detail = client.get(f"/api/v1/conversations/{conv['id']}").json()
    consumed = [a["consumed_at"] is not None
                for a in detail["attachments"]]
    assert consumed == [True, False]

    # A excedente vai na mensagem seguinte, sem re-upload.
    _send(client, conv["id"], "E a outra?")
    content = _last_user_content(capture)
    images = [p for p in content if p["type"] == "input_image"]
    assert len(images) == 1
    assert "dois.png" in content[0]["text"]


# ---------------------------------------------------------------------------
# PDF: texto extraído entra no contexto; sem texto, nota honesta
# ---------------------------------------------------------------------------

def test_pdf_texto_extraido_entra_no_contexto(tmp_path, monkeypatch):
    capture = {}
    client = _ai_client(tmp_path, monkeypatch, capture)
    conv = _conversation(client)
    up = _upload(client, conv["id"], "relatorio.pdf",
                 _pdf_bytes(_PDF_OPS), "application/pdf")
    assert up.status_code == 201, up.text
    assert up.json()["attachment"]["has_extracted_text"] is True

    _send(client, conv["id"], "Resuma o PDF")
    sent = _last_user_content(capture)
    assert isinstance(sent, str)
    assert "Resuma o PDF" in sent
    assert "texto extraído do documento" in sent
    assert "Relatorio Gaia" in sent
    assert "Vendas 42 unidades" in sent  # espaço do ajuste TJ
    assert "Total (liquido): R$ 1.000" in sent  # parênteses escapados


def test_pdf_sem_texto_extraivel_nota_honesta(tmp_path, monkeypatch):
    capture = {}
    client = _ai_client(tmp_path, monkeypatch, capture)
    conv = _conversation(client)
    # PDF só com desenho (digitalizado): nenhum operador de texto.
    scanned = _pdf_bytes(b"q 100 0 0 100 0 0 cm /Im1 Do Q")
    up = _upload(client, conv["id"], "scan.pdf", scanned,
                 "application/pdf")
    assert up.status_code == 201, up.text
    assert up.json()["attachment"]["has_extracted_text"] is False

    _send(client, conv["id"], "Leia o PDF")
    sent = _last_user_content(capture)
    assert "não foi possível extrair texto" in sent
    assert "não afirme ter lido este PDF" in sent


def test_extrator_pdf_stdlib_variantes():
    extract = conversations_router._extract_pdf_text
    # Stream cru (sem FlateDecode) + string hexadecimal.
    text, truncated = extract(
        _pdf_bytes(b"BT <48656C6C6F20504446> Tj ET", compress=False),
        20000)
    assert text == "Hello PDF" and truncated is False
    # Truncamento respeita o teto e sinaliza.
    text, truncated = extract(_pdf_bytes(_PDF_OPS), 10)
    assert len(text) == 10 and truncated is True
    # Criptografado: nada extraído, sem fingir leitura.
    encrypted = _pdf_bytes(_PDF_OPS).replace(
        b"trailer", b"trailer << /Encrypt 5 0 R >>")
    assert extract(encrypted, 20000) == ("", False)


# ---------------------------------------------------------------------------
# Áudio: transcrição whisper local com cota media_transcribe + refund
# ---------------------------------------------------------------------------

def test_audio_transcrito_entra_no_contexto_com_cota(tmp_path, monkeypatch):
    capture = {}
    client = _ai_client(tmp_path, monkeypatch, capture)
    conv = _conversation(client)
    calls = []

    def fake_transcribe(data, filename, lang="pt"):
        calls.append((filename, lang, len(data)))
        return {"text": "reunião marcada para amanhã às dez",
                "provider": "duble-teste", "local": True,
                "language": lang}

    monkeypatch.setattr(media_service, "transcribe_audio", fake_transcribe)
    up = _upload(client, conv["id"], "nota.wav", _wav_bytes(),
                 "audio/wav")
    assert up.status_code == 201, up.text

    _send(client, conv["id"], "O que eu falei no áudio?")
    sent = _last_user_content(capture)
    assert "transcrição automática (whisper local)" in sent
    assert "reunião marcada para amanhã às dez" in sent
    assert calls and calls[0][0] == "nota.wav"
    # Cota reservada uma vez, sem reembolso (transcrição entregue).
    assert len(_ledger("media_transcribe")) == 1
    assert len(_ledger("media_transcribe_refund")) == 0
    # Transcrição persistida no anexo (não cobra de novo em reenvio).
    detail = client.get(f"/api/v1/conversations/{conv['id']}").json()
    assert detail["attachments"][0]["has_extracted_text"] is True
    assert detail["attachments"][0]["consumed_at"] is not None


def test_audio_transcricao_reusada_se_provedor_falhar(tmp_path,
                                                      monkeypatch):
    capture = {"fail_provider": True}
    client = _ai_client(tmp_path, monkeypatch, capture)
    conv = _conversation(client)
    calls = []

    def fake_transcribe(data, filename, lang="pt"):
        calls.append(filename)
        return {"text": "texto do áudio de teste",
                "provider": "duble-teste", "local": True,
                "language": lang}

    monkeypatch.setattr(media_service, "transcribe_audio", fake_transcribe)
    _upload(client, conv["id"], "nota.wav", _wav_bytes(), "audio/wav")

    # Provedor falha: anexo não é consumido, mas a transcrição já
    # feita (e cobrada) fica salva.
    resp = _send(client, conv["id"], "Transcreva e resuma")
    assert "response.failed" in resp.text
    detail = client.get(f"/api/v1/conversations/{conv['id']}").json()
    assert detail["attachments"][0]["consumed_at"] is None
    assert detail["attachments"][0]["has_extracted_text"] is True

    capture["fail_provider"] = False
    _send(client, conv["id"], "Tenta de novo")
    sent = _last_user_content(capture)
    assert "texto do áudio de teste" in sent
    # Sem nova transcrição nem nova cobrança de cota.
    assert calls == ["nota.wav"]
    assert len(_ledger("media_transcribe")) == 1
    assert len(_ledger("media_transcribe_refund")) == 0


def test_audio_indisponivel_nota_honesta_e_refund(tmp_path, monkeypatch):
    capture = {}
    client = _ai_client(tmp_path, monkeypatch, capture)
    conv = _conversation(client)

    def fake_transcribe(data, filename, lang="pt"):
        raise media_service.MediaUnavailable(
            "whisper ausente neste servidor (dublê de teste)")

    monkeypatch.setattr(media_service, "transcribe_audio", fake_transcribe)
    _upload(client, conv["id"], "nota.wav", _wav_bytes(), "audio/wav")

    # Chat continua (200) com nota honesta em vez de texto inventado.
    _send(client, conv["id"], "O que tem no áudio?")
    sent = _last_user_content(capture)
    assert "não foi transcrito" in sent
    assert "whisper ausente neste servidor" in sent
    assert "Não afirme ter ouvido este áudio" in sent
    # Reserva + reembolso: saldo da cota volta a zero.
    assert len(_ledger("media_transcribe")) == 1
    assert len(_ledger("media_transcribe_refund")) == 1


def test_audio_cota_transcricao_esgotada_nota_honesta(tmp_path,
                                                      monkeypatch):
    capture = {}
    # Teto diário de 1 (override de teste): 1 transcrição já usada
    # esgota a cota, sem depender do plano efetivo do usuário.
    client = _ai_client(tmp_path, monkeypatch, capture,
                        daily_ai_override=1)
    conv = _conversation(client)
    user_id = db.query_one("SELECT id FROM users")["id"]
    record_usage(user_id, conv["workspace_id"], "media_transcribe", 1,
                 {"origem": "teste"})

    def fake_transcribe(data, filename, lang="pt"):
        raise AssertionError("transcrição não deveria ser chamada")

    monkeypatch.setattr(media_service, "transcribe_audio", fake_transcribe)
    _upload(client, conv["id"], "nota.wav", _wav_bytes(), "audio/wav")

    _send(client, conv["id"], "O que tem no áudio?")
    sent = _last_user_content(capture)
    assert "não foi transcrito" in sent
    assert "Cota diária de transcrições atingida" in sent
    # Nenhuma reserva nova nem reembolso: só a pré-existente.
    assert len(_ledger("media_transcribe")) == 1
    assert len(_ledger("media_transcribe_refund")) == 0
