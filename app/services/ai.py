"""Adaptador Azure OpenAI — Responses API com streaming SSE.

Configuração exclusivamente por variáveis de ambiente:
  AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_DEPLOYMENT e
  AZURE_OPENAI_API_KEY  OU  AZURE_USE_MANAGED_IDENTITY=1 (IMDS na VM Azure).
Sem configuração, nada é simulado: o chamador recebe ProviderNotConfigured.
"""
from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator

import httpx

from ..config import Settings

IMDS_TOKEN_URL = (
    "http://169.254.169.254/metadata/identity/oauth2/token"
    "?api-version=2018-02-01&resource=https://cognitiveservices.azure.com"
)

_token_cache: dict = {"value": None, "expires_at": 0.0}


class ProviderNotConfigured(Exception):
    pass


class ProviderError(Exception):
    pass


def _responses_url(settings: Settings) -> str:
    if settings.azure_api_version:
        return (
            f"{settings.azure_endpoint}/openai/deployments/"
            f"{settings.azure_deployment}/responses"
            f"?api-version={settings.azure_api_version}"
        )
    return f"{settings.azure_endpoint}/openai/v1/responses"


async def _auth_headers(settings: Settings, client: httpx.AsyncClient) -> dict:
    if settings.azure_api_key:
        return {"api-key": settings.azure_api_key}
    if settings.azure_use_managed_identity:
        if _token_cache["value"] and time.time() < _token_cache["expires_at"] - 60:
            return {"Authorization": f"Bearer {_token_cache['value']}"}
        try:
            resp = await client.get(IMDS_TOKEN_URL, headers={"Metadata": "true"},
                                    timeout=5.0)
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(
                "Não foi possível obter token da identidade gerenciada (IMDS)."
            ) from exc
        _token_cache["value"] = data["access_token"]
        _token_cache["expires_at"] = float(data.get("expires_on", time.time() + 3000))
        return {"Authorization": f"Bearer {_token_cache['value']}"}
    raise ProviderNotConfigured("IA não configurada: falta chave ou identidade gerenciada.")


def ensure_configured(settings: Settings) -> None:
    if not settings.ai_configured:
        raise ProviderNotConfigured(
            "IA não configurada. Defina AZURE_OPENAI_ENDPOINT, "
            "AZURE_OPENAI_DEPLOYMENT e a autenticação (chave ou identidade gerenciada)."
        )


async def stream_chat(settings: Settings, history: list[dict]) -> AsyncIterator[str]:
    """Gera fragmentos de texto da resposta (deltas) via Responses API."""
    ensure_configured(settings)
    payload = {
        "model": settings.azure_deployment,
        "input": [
            {"role": m["role"], "content": m["content"]} for m in history
        ],
        "stream": True,
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0)) as client:
        headers = await _auth_headers(settings, client)
        headers["Content-Type"] = "application/json"
        try:
            async with client.stream(
                "POST", _responses_url(settings), json=payload, headers=headers
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")[:500]
                    raise ProviderError(
                        f"Azure OpenAI respondeu HTTP {resp.status_code}: {body}"
                    )
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        event = json.loads(data)
                    except ValueError:
                        continue
                    if event.get("type") == "response.output_text.delta":
                        delta = event.get("delta", "")
                        if delta:
                            yield delta
                    elif event.get("type") in ("error", "response.failed"):
                        raise ProviderError(f"Erro do provedor de IA: {data[:500]}")
        except httpx.HTTPError as exc:
            raise ProviderError(f"Falha de rede ao chamar a Azure OpenAI: {exc}") from exc


async def validate_provider(settings: Settings) -> dict:
    """Validação real e leve: lista modelos do endpoint configurado."""
    ensure_configured(settings)
    url = f"{settings.azure_endpoint}/openai/v1/models"
    async with httpx.AsyncClient(timeout=15.0) as client:
        headers = await _auth_headers(settings, client)
        try:
            resp = await client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise ProviderError(f"Falha de rede ao validar o provedor: {exc}") from exc
    if resp.status_code >= 400:
        raise ProviderError(
            f"Validação falhou: Azure OpenAI respondeu HTTP {resp.status_code}."
        )
    return {"ok": True, "http_status": resp.status_code}
