"""Envio de e-mail transacional via Azure Communication Services (Email).

Rota real já existente da conta (domínio mail.lamayoai.com verificado),
autenticada pela identidade gerenciada da VM (IMDS) — nenhuma chave de
outro projeto é copiada e nenhum segredo fica no código/repo/log.
Sem endpoint/remetente configurados, levanta EmailNotConfigured (nada é
simulado).
"""
from __future__ import annotations

import time

import httpx

from ..config import Settings

IMDS_TOKEN_URL = (
    "http://169.254.169.254/metadata/identity/oauth2/token"
    "?api-version=2018-02-01&resource=https://communication.azure.com"
)
API_VERSION = "2023-03-31"

_token_cache: dict = {"value": None, "expires_at": 0.0}


class EmailNotConfigured(Exception):
    pass


class EmailError(Exception):
    pass


def _managed_identity_token(client: httpx.Client) -> str:
    if _token_cache["value"] and time.time() < _token_cache["expires_at"] - 60:
        return _token_cache["value"]
    try:
        resp = client.get(IMDS_TOKEN_URL, headers={"Metadata": "true"}, timeout=5.0)
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise EmailError("token da identidade gerenciada indisponível") from exc
    _token_cache["value"] = data["access_token"]
    _token_cache["expires_at"] = float(data.get("expires_on", time.time() + 3000))
    return _token_cache["value"]


def send_email(settings: Settings, to: str, subject: str,
               plain_text: str, html: str) -> str:
    """Envia e devolve o id da operação. Nunca registra conteúdo/segredo."""
    if not settings.azure_email_endpoint or not settings.azure_email_sender:
        raise EmailNotConfigured("e-mail não configurado")
    payload = {
        "senderAddress": settings.azure_email_sender,
        "recipients": {"to": [{"address": to}]},
        "content": {"subject": subject, "plainText": plain_text, "html": html},
    }
    with httpx.Client(timeout=20.0) as client:
        token = _managed_identity_token(client)
        try:
            resp = client.post(
                f"{settings.azure_email_endpoint}/emails:send"
                f"?api-version={API_VERSION}",
                json=payload,
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise EmailError("falha de rede ao enviar e-mail") from exc
    if resp.status_code not in (200, 202):
        # Sem corpo da resposta no erro/log: pode ecoar dados da requisição.
        raise EmailError(f"Azure Email respondeu HTTP {resp.status_code}")
    try:
        return str(resp.json().get("id", ""))
    except ValueError:
        return ""


def send_password_reset_email(settings: Settings, to: str, name: str,
                              reset_url: str) -> str:
    subject = "Pandora Astra — link para redefinir sua senha"
    plain = (
        f"Olá, {name}.\n\n"
        "Recebemos um pedido para redefinir a senha da sua conta no "
        "Pandora Astra.\n\n"
        f"Abra este link para definir uma nova senha (vale por 60 minutos "
        f"e só funciona uma vez):\n{reset_url}\n\n"
        "Se não foi você, ignore este e-mail — sua senha continua a mesma.\n\n"
        "Pandora Astra — https://astra.lamayoai.com\n"
    )
    html = (
        "<div style=\"font-family:Arial,sans-serif;max-width:520px;margin:auto\">"
        "<h2>Pandora Astra</h2>"
        f"<p>Olá, {name}.</p>"
        "<p>Recebemos um pedido para redefinir a senha da sua conta.</p>"
        f"<p><a href=\"{reset_url}\" style=\"display:inline-block;padding:12px 20px;"
        "background:#8366FF;color:#fff;border-radius:10px;text-decoration:none\">"
        "Definir nova senha</a></p>"
        "<p>O link vale por 60 minutos e só funciona uma vez. "
        "Se não foi você, ignore este e-mail.</p>"
        f"<p style=\"color:#666;font-size:12px\">{reset_url}</p></div>"
    )
    return send_email(settings, to, subject, plain, html)
