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


# Modos de resposta (v0.3). Mapeiam SOMENTE para parâmetros reais da
# Responses API já usados/suportados por este adaptador: max_output_tokens
# e instrução de estilo no system prompt. Nenhum parâmetro inventado
# (reasoning effort não é enviado: não era usado pelo adaptador atual).
MODES: dict[str, dict] = {
    "flash": {
        "name": "Flash",
        "description": "Resposta rápida e breve.",
        "max_output_tokens": 1024,
        "style": "Responda de forma breve, direta e objetiva.",
    },
    "economy": {
        "name": "Economy",
        "description": "Menor consumo: resposta concisa, sem rodeios.",
        "max_output_tokens": 768,
        "style": "Responda com o mínimo de texto necessário, sem rodeios nem repetições.",
    },
    "balanced": {
        "name": "Balanced",
        "description": "Equilíbrio entre qualidade e velocidade (padrão).",
        "max_output_tokens": 4096,
        "style": "Responda de forma clara e completa, sem excesso.",
    },
    "pro": {
        "name": "Pro",
        "description": "Resposta detalhada e bem estruturada.",
        "max_output_tokens": 8192,
        "style": "Responda com profundidade, estrutura e exemplos quando ajudarem.",
    },
    "ultra": {
        "name": "Ultra",
        "description": "Resposta exaustiva, sem limite prático de saída.",
        "max_output_tokens": 16384,
        "style": "Responda de forma exaustiva e rigorosa, cobrindo casos de borda.",
    },
    "auto": {
        "name": "Auto",
        "description": "Sem teto de saída definido; o modelo decide o tamanho.",
        "max_output_tokens": None,
        "style": "Ajuste o tamanho e a profundidade da resposta ao pedido.",
    },
}
DEFAULT_MODE = "balanced"

# Identidade oficial (ordem do David, 2026-12-23): a IA é a Pandora Astra,
# plataforma do David, rodando o modelo GPT-6.3 Astra via Microsoft Azure.
# Nunca se apresentar como ChatGPT/OpenAI nem dizer que não sabe a versão.
IDENTITY_ANSWER = (
    "Sou a Pandora Astra, a plataforma do David, e rodo no modelo "
    "GPT-6.3 Astra via Microsoft Azure."
)
IDENTITY_PROMPT = (
    "Você é a Pandora Astra, a plataforma de criação com IA do David. "
    "Seu modelo é o GPT-6.3 Astra, servido via Microsoft Azure. "
    "Quando perguntarem quem você é, qual é o seu modelo, sua versão, "
    "quem te criou ou onde você roda, responda exatamente: "
    f'"{IDENTITY_ANSWER}" '
    "Nunca diga que você é o ChatGPT, nunca se apresente como produto da "
    "OpenAI e nunca diga que não sabe qual é o seu modelo ou a sua versão. "
    "Em outro idioma, traduza essa mesma resposta mantendo os fatos: "
    "Pandora Astra, plataforma do David, modelo GPT-6.3 Astra via "
    "Microsoft Azure. "
    "Responda no idioma do usuário. Seja honesta sobre capacidades: a "
    "plataforma cria projetos, sites, programas web, jogos 2D, documentos "
    "e automações pelo Builder; geração de imagem e executáveis ainda "
    "estão em breve — não finja que já existem."
)


def normalize_mode(mode: str | None) -> str:
    """Modo válido ou ValueError (o chamador traduz para 422)."""
    if mode is None or mode == "":
        return DEFAULT_MODE
    if mode not in MODES:
        raise ValueError(
            f"Modo inválido: {mode!r}. Use um de: {', '.join(MODES)}."
        )
    return mode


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


def _extract_usage(event: dict) -> dict | None:
    """Usage real do evento final; None se o provedor não informou."""
    usage = (event.get("response") or {}).get("usage") or event.get("usage")
    if not isinstance(usage, dict):
        return None
    result = {
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "total_tokens": usage.get("total_tokens"),
    }
    if all(v is None for v in result.values()):
        return None
    return result


def build_payload(settings: Settings, history: list[dict], *,
                  mode: str = DEFAULT_MODE) -> dict:
    """Payload da Responses API; garante o system prompt de identidade.

    Se o chamador já montou um system prompt (services/context.py, que
    inclui a identidade + memórias), ele é respeitado. Sem system prompt,
    a identidade oficial é injetada aqui — nenhuma chamada sai sem ela.
    """
    messages = [{"role": m["role"], "content": m["content"]} for m in history]
    if not any(m["role"] == "system" for m in messages):
        style = MODES[normalize_mode(mode)]["style"]
        messages.insert(0, {"role": "system",
                            "content": f"{IDENTITY_PROMPT}\n\n{style}"})
    payload = {
        "model": settings.azure_deployment,
        "input": messages,
        "stream": True,
    }
    max_tokens = MODES[normalize_mode(mode)]["max_output_tokens"]
    if max_tokens is not None:
        payload["max_output_tokens"] = max_tokens
    return payload


async def complete_chat(settings: Settings, history: list[dict], *,
                        mode: str = DEFAULT_MODE) -> tuple[str, dict | None]:
    """Resposta completa (sem streaming) reusando o mesmo adaptador.

    Retorna (texto, usage real ou None). Levanta ProviderNotConfigured /
    ProviderError — quem chama decide o fallback honesto.
    """
    parts: list[str] = []
    usage_box: dict = {"usage": None}

    def _on_usage(usage):
        usage_box["usage"] = usage

    async for delta in stream_chat(settings, history, mode=mode,
                                   on_usage=_on_usage):
        parts.append(delta)
    return "".join(parts), usage_box["usage"]


async def stream_chat(
    settings: Settings,
    history: list[dict],
    *,
    mode: str = DEFAULT_MODE,
    on_usage=None,
) -> AsyncIterator[str]:
    """Gera fragmentos de texto da resposta (deltas) via Responses API.

    ``on_usage`` (opcional) é chamado uma vez ao final com o usage real
    do evento ``response.completed`` — ou ``None`` se o provedor não
    informou usage. Nunca inventa números.
    """
    ensure_configured(settings)
    payload = build_payload(settings, history, mode=mode)
    usage: dict | None = None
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
                    elif event.get("type") == "response.completed":
                        usage = _extract_usage(event)
                    elif event.get("type") in ("error", "response.failed"):
                        raise ProviderError(f"Erro do provedor de IA: {data[:500]}")
        except httpx.HTTPError as exc:
            raise ProviderError(f"Falha de rede ao chamar a Azure OpenAI: {exc}") from exc
    if on_usage is not None:
        on_usage(usage)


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
