"""Adaptador multi-modelo da Pandora Astra (backend).

Três modelos, um contrato (``complete_chat``/``stream_chat``):

- ``gpt-6.3`` (BASE/fallback): Azure OpenAI Responses API, streaming SSE.
  Config: AZURE_OPENAI_ENDPOINT/DEPLOYMENT/API_KEY ou identidade
  gerenciada (IMDS). Sem preço oficial publicado => custo ``None``.
- ``grok-4.7``: Azure AI Foundry, Chat Completions com streaming.
  Config: AZURE_GROK_ENDPOINT/DEPLOYMENT/API_KEY/REGION. Preço real
  US$2 entrada / US$6 saída por 1M tokens (sobrescrevível por env).
- ``claude-opus-5.6``: Azure AI Foundry, Anthropic Messages com
  streaming. Config: AZURE_CLAUDE_OPUS_ENDPOINT/DEPLOYMENT/API_KEY/
  REGION. Preço real US$4 entrada / US$20 saída por 1M tokens.
  GATE: o deployment EastUS terminou Failed (2026-12-24), então
  AZURE_CLAUDE_OPUS_ENABLED nasce desligado — sem ele o Opus não
  conta como configurado/ativo e nenhum roteamento (builder/
  OpenHands inclusive) vai para ele; só ligar após deployment
  Succeeded + prova real de chamada.

Regras: sem configuração nada é simulado (ProviderNotConfigured);
modelo escolhido indisponível/falho ANTES do primeiro token cai para
o GPT-6.3 base (fallback anotado no usage); depois do primeiro token
o erro é do chamador (nunca troca de modelo no meio da resposta).
Usage real do provedor, anotado com model/provider/deployment/region
e cost_usd calculado dos preços configurados (None sem preço/tokens).
Identidade dinâmica e honesta: a Pandora Astra diz o modelo efetivo
daquela chamada. Quotas são de quantidade e iguais p/ qualquer modelo
(services/quotas.py) — modelo não é trava nem degrada qualidade.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx

from ..config import Settings
from . import governor, i18n

IMDS_TOKEN_URL = (
    "http://169.254.169.254/metadata/identity/oauth2/token"
    "?api-version=2018-02-01&resource=https://cognitiveservices.azure.com"
)

_token_cache: dict = {"value": None, "expires_at": 0.0}


class ProviderNotConfigured(Exception):
    pass


class ProviderError(Exception):
    pass


# Modos de resposta. Mesmo modelo escolhido; o que muda de verdade por
# modo são parâmetros reais: reasoning.effort (só GPT-6.3), teto de
# saída (max_output_tokens/max_tokens) e a instrução de estilo.
#
# Reasoning effort PROVADO no deployment gpt-6.3-astra em 2026-12-23
# (chamadas reais na VM Azure, identidade gerenciada): aceitos
# low/medium/high/xhigh/max (HTTP 200, effort ecoado na resposta);
# "minimal" é recusado (HTTP 400 unsupported_value); sem enviar, o
# modelo usa "medium" (ecoado). Por isso economy/flash usam "low"
# (o menor aceito) e ultra usa "max" (o maior aceito).
# Atenção: max_output_tokens inclui os reasoning tokens.
MODES: dict[str, dict] = {
    "flash": {
        "name": "Flash",
        "description": "Rápida e breve: esforço de raciocínio baixo (low), saída até 1.024 tokens.",
        "reasoning_effort": "low",
        "max_output_tokens": 1024,
        "style": "Responda de forma breve, direta e objetiva.",
        "style_en": "Reply briefly, directly, and to the point.",
    },
    "economy": {
        "name": "Economy",
        "description": "Menor consumo: esforço baixo (low), saída até 768 tokens, resposta concisa.",
        "reasoning_effort": "low",
        "max_output_tokens": 768,
        "style": "Responda com o mínimo de texto necessário, sem rodeios nem repetições.",
        "style_en": "Reply with the minimum text needed, with no filler or repetition.",
    },
    "balanced": {
        "name": "Balanced",
        "description": "Equilíbrio entre qualidade e velocidade (padrão): esforço médio (medium), saída até 4.096 tokens.",
        "reasoning_effort": "medium",
        "max_output_tokens": 4096,
        "style": "Responda de forma clara e completa, sem excesso.",
        "style_en": "Reply clearly and completely, without excess.",
    },
    "pro": {
        "name": "Pro",
        "description": "Detalhada e bem estruturada: esforço alto (high), saída até 8.192 tokens.",
        "reasoning_effort": "high",
        "max_output_tokens": 8192,
        "style": "Responda com profundidade, estrutura e exemplos quando ajudarem.",
        "style_en": "Reply in depth, with structure and examples when they help.",
    },
    "ultra": {
        "name": "Ultra",
        "description": "Exaustiva: esforço máximo (max), saída até 16.384 tokens. Mais lenta e mais cara.",
        "reasoning_effort": "max",
        "max_output_tokens": 16384,
        "style": "Responda de forma exaustiva e rigorosa, cobrindo casos de borda.",
        "style_en": "Reply exhaustively and rigorously, covering edge cases.",
    },
    "auto": {
        "name": "Auto",
        "description": "O modelo decide: sem esforço nem teto de saída definidos (padrão do modelo).",
        "reasoning_effort": None,
        "max_output_tokens": None,
        "style": "Ajuste o tamanho e a profundidade da resposta ao pedido.",
        "style_en": "Match the length and depth of the reply to the request.",
    },
}
DEFAULT_MODE = "balanced"


# ---------------------------------------------------------------------------
# Registry de modelos
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ModelSpec:
    """Modelo do registry resolvido contra as Settings (env)."""
    id: str
    name: str               # nome público honesto (identidade/UI)
    provider: str           # azure_openai | azure_foundry_grok | azure_foundry_anthropic
    protocol: str           # responses | chat_completions | anthropic_messages
    endpoint: str
    deployment: str
    api_key: str
    region: str
    api_version: str
    price_input_usd_per_m: float | None
    price_output_usd_per_m: float | None
    configured: bool
    description: str
    # Gate de ativação (só o Opus tem: AZURE_CLAUDE_OPUS_ENABLED,
    # padrão desligado). Interno — o catálogo público expõe só
    # configured/status/reason, sem este booleano.
    enabled: bool = True


# id canônico -> (nome, provider, protocol, descrição)
_MODEL_CATALOG: dict[str, tuple[str, str, str, str]] = {
    "gpt-6.3": (
        "GPT-6.3 Astra", "azure_openai", "responses",
        "Modelo base da Pandora Astra (Azure OpenAI Responses): chat, "
        "direção das ferramentas e fallback de todos os outros."),
    "grok-4.7": (
        "Grok 4.7", "azure_foundry_grok", "chat_completions",
        "Azure AI Foundry (Chat Completions): rápido e econômico para "
        "volume — automações, fluxos e recomendações."),
    "claude-opus-5.6": (
        "Claude Opus 5.6", "azure_foundry_anthropic",
        "anthropic_messages",
        "Azure AI Foundry (Anthropic Messages): código e projetos "
        "complexos — Builder e OpenHands."),
}
MODEL_IDS = tuple(_MODEL_CATALOG)
DEFAULT_MODEL = "gpt-6.3"
FALLBACK_MODEL = "gpt-6.3"
_MODEL_ALIASES = {
    "gpt-6.3-astra": "gpt-6.3", "gpt6.3": "gpt-6.3", "gpt": "gpt-6.3",
    "astra": "gpt-6.3", "grok": "grok-4.7", "grok4.7": "grok-4.7",
    "opus": "claude-opus-5.6", "claude-opus": "claude-opus-5.6",
    "opus-5.6": "claude-opus-5.6", "claude": "claude-opus-5.6",
}

# Roteamento inteligente por superfície (padrão; env PANDORA_MODEL_*
# sobrescreve, payload explícito vence). Modelo não configurado ou
# falho antes do 1º token cai p/ o GPT-6.3 — nada quebra sem env nova.
# Opus é exceção dura: builder/OpenHands só roteiam p/ ele com o gate
# AZURE_CLAUDE_OPUS_ENABLED ligado E configurado (ver resolve_model);
# até a prova do deployment, essas superfícies rodam no GPT-6.3.
SURFACE_DEFAULT_MODELS: dict[str, str] = {
    "chat": "gpt-6.3",          # base; usuário escolhe no payload
    "guest": "gpt-6.3",         # amostra do potencial, mesma qualidade
    "director": "gpt-6.3",      # coluna de direção das ferramentas
    "builder": "claude-opus-5.6",     # código/projeto complexo
    "openhands": "claude-opus-5.6",   # idem, sessão de programação
    "automation": "grok-4.7",   # resumo/relatório em volume
    "flow": "grok-4.7",         # nós de IA em volume
    "marketplace": "grok-4.7",  # recomendação curta e barata
}


def normalize_model(model: str | None) -> str:
    """Modelo canônico ou ValueError (o chamador traduz para 422)."""
    if model is None or str(model).strip() == "":
        return DEFAULT_MODEL
    key = str(model).strip().lower()
    key = _MODEL_ALIASES.get(key, key)
    if key not in _MODEL_CATALOG:
        raise ValueError(
            f"Modelo inválido: {model!r}. Use um de: {', '.join(MODEL_IDS)}.")
    return key


def model_spec(settings: Settings, model: str | None) -> ModelSpec:
    model_id = normalize_model(model)
    name, provider, protocol, description = _MODEL_CATALOG[model_id]
    if model_id == "gpt-6.3":
        endpoint, deployment = settings.azure_endpoint, settings.azure_deployment
        api_key, region = settings.azure_api_key, settings.azure_region
        api_version = settings.azure_api_version
        price_in = settings.gpt_price_input_usd_per_m
        price_out = settings.gpt_price_output_usd_per_m
    elif model_id == "grok-4.7":
        endpoint, deployment = settings.grok_endpoint, settings.grok_deployment
        api_key, region = settings.grok_api_key, settings.grok_region
        api_version = settings.grok_api_version
        price_in = settings.grok_price_input_usd_per_m
        price_out = settings.grok_price_output_usd_per_m
    else:
        endpoint, deployment = settings.opus_endpoint, settings.opus_deployment
        api_key, region = settings.opus_api_key, settings.opus_region
        api_version = settings.opus_api_version
        price_in = settings.opus_price_input_usd_per_m
        price_out = settings.opus_price_output_usd_per_m
    return ModelSpec(
        id=model_id, name=name, provider=provider, protocol=protocol,
        endpoint=(endpoint or "").rstrip("/"), deployment=deployment or "",
        api_key=api_key or "", region=region or "",
        api_version=api_version or "",
        price_input_usd_per_m=price_in, price_output_usd_per_m=price_out,
        configured=settings.model_configured(model_id),
        description=description,
        enabled=(settings.opus_enabled
                 if model_id == "claude-opus-5.6" else True))


def resolve_model(settings: Settings, model: str | None = None,
                  surface: str | None = None) -> str:
    """Seleção: payload explícito > env da superfície > padrão da
    superfície > PANDORA_DEFAULT_MODEL > GPT-6.3 base.

    Gate honesto do Opus: ele só é o modelo resolvido com
    AZURE_CLAUDE_OPUS_ENABLED ligado E configurado
    (endpoint/deployment/auth) — model_configured já embute o
    gate. Sem isso, qualquer caminho que apontaria p/ o Opus
    (padrão builder/OpenHands, env PANDORA_MODEL_*, default ou
    payload explícito) resolve p/ o GPT-6.3 base, sem nem tentar
    chamar o deployment Failed."""
    if model is not None and str(model).strip() != "":
        selected = normalize_model(model)
    elif surface and (settings.model_routing or {}).get(surface):
        selected = normalize_model(settings.model_routing[surface])
    elif surface in SURFACE_DEFAULT_MODELS:
        selected = SURFACE_DEFAULT_MODELS[surface]
    elif settings.default_model:
        selected = normalize_model(settings.default_model)
    else:
        selected = DEFAULT_MODEL
    if selected == "claude-opus-5.6" and not settings.model_configured(
            selected):
        return FALLBACK_MODEL
    return selected


def public_models(settings: Settings) -> list[dict]:
    """Catálogo público (sem segredo): id, nome, provedor, região,
    preços e se está configurado/ativo neste servidor.

    ``configured`` é a verdade pública por modelo (o Opus só é
    True com o gate AZURE_CLAUDE_OPUS_ENABLED ligado E
    endpoint/deployment/auth presentes); ``status``/``reason``
    dizem o mesmo em texto honesto, sem expor chave nem o
    booleano interno do gate."""
    result = []
    for model_id in MODEL_IDS:
        spec = model_spec(settings, model_id)
        if spec.configured:
            reason = None
        elif spec.id == "claude-opus-5.6" and not spec.enabled:
            reason = ("Ativação pendente: deployment ainda não "
                      "provado neste servidor; o GPT-6.3 base "
                      "responde no lugar.")
        else:
            reason = ("Não configurado neste servidor; o GPT-6.3 "
                      "base responde no lugar."
                      if spec.id != FALLBACK_MODEL else
                      "Não configurado neste servidor.")
        result.append({
            "id": spec.id, "name": spec.name, "provider": spec.provider,
            "protocol": spec.protocol, "deployment": spec.deployment or None,
            "region": spec.region or None, "configured": spec.configured,
            "status": ("configured" if spec.configured
                       else "not_configured"),
            "reason": reason,
            "is_default": spec.id == DEFAULT_MODEL,
            "is_fallback": spec.id == FALLBACK_MODEL,
            "price_input_usd_per_m": spec.price_input_usd_per_m,
            "price_output_usd_per_m": spec.price_output_usd_per_m,
            "description": spec.description,
        })
    return result


def surface_routing(settings: Settings) -> dict:
    """Modelo efetivamente roteado por superfície (p/ admin/UI)."""
    return {surface: resolve_model(settings, surface=surface)
            for surface in SURFACE_DEFAULT_MODELS}


# ---------------------------------------------------------------------------
# Identidade dinâmica e honesta
# ---------------------------------------------------------------------------

# Identidade oficial (ordens de David Ferreira Magalhães, 2026-12-23/24):
# TODOS os chats atuais e futuros — visitante, logado, voz, OpenHands,
# automação/Flow, marketplace e qualquer modelo/modo — usam esta fonte
# única. Nunca se apresentar como ChatGPT/OpenAI, nunca dizer que não sabe
# a versão e nunca chamar o criador apenas de "David" ao responder quem
# criou/é dono da plataforma.
CREATOR_NAME = "David Ferreira Magalhães"
PLATFORM_NAME = "Pandora Astra"
MODEL_IDENTITIES: dict[str, dict[str, str]] = {
    "gpt-6.3": {
        "label": "GPT-6.3 Astra",
        "provider": "Microsoft Azure",
    },
    "grok-4.7": {
        "label": "Grok 4.7",
        "provider": "Microsoft Azure",
    },
    "claude-opus-5.6": {
        "label": "Claude Opus 5.6",
        "provider": "Microsoft Azure",
    },
}
DEFAULT_MODEL_ID = "gpt-6.3"


def normalize_model_id(model_id: str | None) -> str:
    """ID canônico do modelo; aliases de deployment/UI caem no mesmo item."""
    raw = str(model_id or "").strip().lower().replace("_", "-")
    if not raw:
        return DEFAULT_MODEL_ID
    if "grok" in raw:
        return "grok-4.7"
    if "claude" in raw or "opus" in raw:
        return "claude-opus-5.6"
    if "gpt" in raw or "astra" in raw or "6.3" in raw or "6-3" in raw:
        return "gpt-6.3"
    return raw if raw in MODEL_IDENTITIES else DEFAULT_MODEL_ID


def identity_answer(model_id: str | None = None,
                    lang: str | None = "pt") -> str:
    """Resposta oficial de identidade p/ o modelo vigente, no idioma."""
    spec = MODEL_IDENTITIES[normalize_model_id(model_id)]
    if i18n.normalize_lang(lang) == "en":
        return (
            f"I am {PLATFORM_NAME}, a platform created by {CREATOR_NAME}, "
            f"and I run on the {spec['label']} model via {spec['provider']}."
        )
    return (
        f"Sou a {PLATFORM_NAME}, plataforma criada por {CREATOR_NAME}, "
        f"e rodo no modelo {spec['label']} via {spec['provider']}."
    )


def identity_prompt(model_id: str | None = None,
                    lang: str | None = "pt") -> str:
    """System prompt oficial centralizado, válido p/ todo chat/modelo.

    ``lang="en"``: prompt inteiro em inglês (resposta em inglês,
    criador sempre David Ferreira Magalhães). PT é o texto histórico,
    byte a byte, para nada mudar para quem já usa em português.
    """
    canonical = normalize_model_id(model_id)
    spec = MODEL_IDENTITIES[canonical]
    if i18n.normalize_lang(lang) == "en":
        answer = identity_answer(canonical, "en")
        return (
            f"You are {PLATFORM_NAME}, the AI creation platform created "
            f"by {CREATOR_NAME}. The creator and owner of the platform is "
            f"{CREATOR_NAME}. In this conversation, your current model is "
            f"{spec['label']}, served via {spec['provider']}. When asked "
            "who you are, what your model or version is, who created you, "
            "who created the platform, who owns it, or where you run, "
            f'reply exactly: "{answer}" '
            "When referring to the creator/owner, always use the full "
            f"name {CREATOR_NAME}; never reply with just \"David\" in "
            "that identification. This identity applies to every "
            "Pandora Astra chat, mode, and model, including guest, "
            "voice, OpenHands, automation, and marketplace agents. Never "
            "say you are ChatGPT, never present yourself as an OpenAI "
            "product, and never say you do not know your model or "
            "version. Always reply in English, unless the user writes "
            "in another language, in which case reply in the user's "
            "language. Be honest about capabilities: the platform "
            "creates projects, websites, web programs, 2D and 3D games, "
            "documents, and automations through the Builder, and also "
            "generates images (local SDXL), MP4 video, WAV voice, "
            "procedural music, designs, 3D scenes, document research, "
            "flows, and a Windows executable of the project. If a "
            "capability is unavailable on the server (for example, a "
            "macOS .app without a Mac, or transcription without "
            "whisper), say the real reason instead of pretending it works."
        )
    answer = identity_answer(canonical)
    return (
        f"Você é a {PLATFORM_NAME}, a plataforma de criação com IA criada "
        f"por {CREATOR_NAME}. O criador e proprietário da plataforma é "
        f"{CREATOR_NAME}. Nesta conversa, seu modelo vigente é "
        f"{spec['label']}, servido via {spec['provider']}. Quando "
        "perguntarem quem você é, qual é o seu modelo, sua versão, quem te "
        "criou, quem criou a plataforma, quem é o dono ou onde você roda, "
        f'responda exatamente: "{answer}" '
        f"Ao falar do criador/proprietário, use sempre o nome completo "
        f"{CREATOR_NAME}; nunca responda apenas \"David\" nessa "
        "identificação. Esta identidade vale para todos os chats, modos e "
        "modelos da Pandora Astra, inclusive visitante, voz, OpenHands, "
        "automação e agentes do marketplace. Nunca diga que você é o "
        "ChatGPT, nunca se apresente como produto da OpenAI e nunca diga "
        "que não sabe qual é o seu modelo ou a sua versão. Em outro idioma, "
        "traduza essa mesma resposta mantendo os fatos e o nome completo: "
        f"{PLATFORM_NAME}, plataforma criada por {CREATOR_NAME}, modelo "
        f"{spec['label']} via {spec['provider']}. "
        "Responda no idioma do usuário. Seja honesta sobre capacidades: a "
        "plataforma cria projetos, sites, programas web, jogos 2D e 3D, "
        "documentos e automações pelo Builder, e também gera imagem (SDXL "
        "local), vídeo MP4, voz WAV, música procedural, designs, cenas 3D, "
        "pesquisa documental, fluxos e executável Windows do projeto. Se "
        "alguma capacidade estiver indisponível no servidor (ex.: macOS "
        ".app sem Mac, transcrição sem whisper), diga o motivo real em vez "
        "de fingir que funciona."
    )


# Compatibilidade: GPT-6.3 é a base atual; novos adaptadores devem chamar
# identity_prompt(model_id)/ensure_identity_messages(..., model_id=...).
IDENTITY_ANSWER = identity_answer(DEFAULT_MODEL_ID)
IDENTITY_PROMPT = identity_prompt(DEFAULT_MODEL_ID)

def normalize_mode(mode: str | None) -> str:
    """Modo válido ou ValueError (o chamador traduz para 422)."""
    if mode is None or mode == "":
        return DEFAULT_MODE
    if mode not in MODES:
        raise ValueError(
            f"Modo inválido: {mode!r}. Use um de: {', '.join(MODES)}."
        )
    return mode


def detect_prompt_lang(messages: list[dict]) -> str | None:
    """Idioma embutido no system pelo contexto do usuário, se houver.

    services/context.py grava a preferência do perfil no system
    ("Respond in English." / "Responda em português brasileiro.");
    é assim que o idioma salvo do usuário chega à IA sem cada
    chamador precisar repassar ``lang=``.
    """
    for message in messages:
        content = message.get("content")
        if message.get("role") != "system" or not isinstance(content, str):
            continue
        if "Respond in English" in content:
            return "en"
        if "Responda em português" in content:
            return "pt"
    return None


def ensure_identity_messages(messages: list[dict],
                             model_id: str | None = None,
                             lang: str | None = None) -> list[dict]:
    """Garante identidade do modelo EFETIVO no idioma do usuário.

    Chamadores montam system com a identidade GPT-6.3 (contexto,
    builder, diretor...) ou só com a instrução da ferramenta
    (design, Studio 3D...). Para outro modelo — e para o fallback
    GPT depois de um pedido Opus/Grok — o bloco de identidade é
    trocado/prefixado pelo do modelo que realmente vai responder,
    no idioma resolvido (``lang=`` explícito > preferência gravada
    no system > PT); o estilo do modo acompanha o idioma e o resto
    do system (memórias, ferramenta) é preservado, sem duplicar a
    identidade."""
    model_id = normalize_model(model_id)
    lang = i18n.normalize_lang(lang) or detect_prompt_lang(messages) or "pt"
    prompt = identity_prompt(model_id, lang)
    result: list[dict] = []
    handled = False
    for message in messages:
        content = message.get("content")
        if message.get("role") == "system" and isinstance(content, str):
            new = content
            found = False
            for other_id in MODEL_IDS:
                for other_lang in ("pt", "en"):
                    other_prompt = identity_prompt(other_id, other_lang)
                    if other_prompt in new:
                        new = new.replace(other_prompt, prompt)
                        found = True
                    other_answer = identity_answer(other_id, other_lang)
                    if other_answer in new and (
                            other_id != model_id or other_lang != lang):
                        new = new.replace(
                            other_answer, identity_answer(model_id, lang))
                        found = True
            # Estilo do modo no mesmo idioma da resposta.
            for spec in MODES.values():
                if lang == "en" and spec["style"] in new:
                    new = new.replace(spec["style"], spec["style_en"])
                elif lang == "pt" and spec["style_en"] in new:
                    new = new.replace(spec["style_en"], spec["style"])
            if not found and not handled:
                new = f"{prompt}\n\n{new}" if new.strip() else prompt
            handled = True
            result.append({**message, "content": new})
        else:
            result.append(dict(message))
    if not handled:
        result.insert(0, {"role": "system", "content": prompt})
    return result


# Nome interno histórico.
_apply_identity = ensure_identity_messages


# ---------------------------------------------------------------------------
# Autenticação e URLs por provedor
# ---------------------------------------------------------------------------

def _responses_url(spec: ModelSpec) -> str:
    if spec.api_version:
        return (
            f"{spec.endpoint}/openai/deployments/{spec.deployment}/responses"
            f"?api-version={spec.api_version}"
        )
    return f"{spec.endpoint}/openai/v1/responses"


def _chat_completions_url(spec: ModelSpec) -> str:
    """Azure AI Foundry (modelos parceiros): /models/chat/completions.
    Endpoint já apontando p/ chat/completions é respeitado como veio."""
    endpoint = spec.endpoint
    if endpoint.endswith("/chat/completions"):
        url = endpoint
    elif endpoint.endswith("/models"):
        url = f"{endpoint}/chat/completions"
    else:
        url = f"{endpoint}/models/chat/completions"
    if spec.api_version:
        url = f"{url}?api-version={spec.api_version}"
    return url


def _anthropic_messages_url(spec: ModelSpec) -> str:
    """Azure AI Foundry (Claude): {endpoint}/anthropic/v1/messages.
    Endpoint já em /v1/messages ou /anthropic é respeitado."""
    endpoint = spec.endpoint
    if endpoint.endswith("/v1/messages"):
        return endpoint
    if endpoint.endswith("/anthropic"):
        return f"{endpoint}/v1/messages"
    if endpoint.endswith("/v1"):
        return f"{endpoint}/messages"
    return f"{endpoint}/anthropic/v1/messages"


async def _managed_identity_token(client: httpx.AsyncClient) -> str:
    if _token_cache["value"] and time.time() < _token_cache["expires_at"] - 60:
        return _token_cache["value"]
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
    return _token_cache["value"]


async def _auth_headers(settings: Settings, spec: ModelSpec,
                        client: httpx.AsyncClient) -> dict:
    if spec.api_key:
        # Anthropic Messages usa x-api-key; Azure OpenAI/Foundry, api-key.
        if spec.protocol == "anthropic_messages":
            return {"x-api-key": spec.api_key,
                    "anthropic-version": spec.api_version or "2023-06-01"}
        return {"api-key": spec.api_key}
    if settings.azure_use_managed_identity:
        headers = {"Authorization":
                   f"Bearer {await _managed_identity_token(client)}"}
        if spec.protocol == "anthropic_messages":
            headers["anthropic-version"] = spec.api_version or "2023-06-01"
        return headers
    raise ProviderNotConfigured(
        f"Modelo {spec.name} não configurado: falta chave ou identidade "
        "gerenciada.")


async def warm_auth(settings: Settings) -> None:
    """Pré-aquece o token IMDS no startup: a 1ª mensagem após restart
    não paga a obtenção do token (cold start) no caminho do usuário."""
    if not settings.azure_use_managed_identity:
        return
    async with httpx.AsyncClient(timeout=10.0) as client:
        await _managed_identity_token(client)


def ensure_configured(settings: Settings, model: str | None = None,
                      surface: str | None = None) -> str:
    """Modelo resolvido utilizável (ele ou o fallback GPT-6.3).

    Levanta ProviderNotConfigured só quando NENHUM dos dois está
    configurado — modelo escolhido sem env cai p/ a base, não quebra."""
    model_id = resolve_model(settings, model, surface)
    if settings.model_configured(model_id) or settings.model_configured(
            FALLBACK_MODEL):
        return model_id
    spec = model_spec(settings, model_id)
    raise ProviderNotConfigured(
        f"IA não configurada. Configure o modelo {spec.name} "
        f"(endpoint/deployment/autenticação) ou a base GPT-6.3 "
        "(AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_DEPLOYMENT e chave ou "
        "identidade gerenciada).")


# ---------------------------------------------------------------------------
# Usage e custo
# ---------------------------------------------------------------------------

def _extract_usage(event: dict) -> dict | None:
    """Usage real do evento final da Responses API; None se ausente."""
    usage = (event.get("response") or {}).get("usage") or event.get("usage")
    if not isinstance(usage, dict):
        return None
    details = usage.get("output_tokens_details") or {}
    result = {
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "total_tokens": usage.get("total_tokens"),
        # Tokens de raciocínio reais (dentro de output_tokens); None se
        # o provedor não informou. É a prova de custo do effort por modo.
        "reasoning_tokens": details.get("reasoning_tokens"),
    }
    if all(v is None for v in result.values()):
        return None
    return result


def compute_cost_usd(spec: ModelSpec, usage: dict | None) -> float | None:
    """Custo real dos preços configurados; None sem preço ou sem
    tokens de entrada/saída informados (nunca estimado/inventado)."""
    if not usage:
        return None
    if spec.price_input_usd_per_m is None or spec.price_output_usd_per_m is None:
        return None
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    if input_tokens is None or output_tokens is None:
        return None
    return round(
        (int(input_tokens) * spec.price_input_usd_per_m
         + int(output_tokens) * spec.price_output_usd_per_m) / 1_000_000,
        6)


def annotate_usage(usage: dict | None, spec: ModelSpec, *,
                   requested_model: str,
                   fallback_from: str | None = None,
                   fallback_reason: str | None = None) -> dict | None:
    """Usage anotado p/ ledger/admin: modelo efetivo, provedor,
    deployment, região e custo. Sem usage do provedor segue None
    (nunca inventa tokens); a anotação de modelo vai no metadata do
    ledger pelo chamador a partir daqui quando há usage."""
    if usage is None:
        return None
    annotated = dict(usage)
    annotated.update({
        "model": spec.id,
        "model_name": spec.name,
        "provider": spec.provider,
        "deployment": spec.deployment or None,
        "region": spec.region or None,
        "requested_model": requested_model,
        "fallback_from": fallback_from,
        "fallback_reason": fallback_reason,
        "cost_usd": compute_cost_usd(spec, usage),
        "price_input_usd_per_m": spec.price_input_usd_per_m,
        "price_output_usd_per_m": spec.price_output_usd_per_m,
    })
    return annotated


def usage_metadata(usage: dict | None, *, requested_model: str,
                   settings: Settings) -> dict:
    """Metadata de modelo/custo p/ o ledger (mesmo sem usage: registra
    o modelo pedido; efetivo/custo só quando o provedor informou)."""
    usage = usage or {}
    return {
        "model": usage.get("model") or requested_model,
        "requested_model": usage.get("requested_model") or requested_model,
        "provider": usage.get("provider"),
        "deployment": usage.get("deployment"),
        "region": usage.get("region"),
        "fallback_from": usage.get("fallback_from"),
        "cost_usd": usage.get("cost_usd"),
    }


# ---------------------------------------------------------------------------
# Payloads por protocolo
# ---------------------------------------------------------------------------

def _max_output_tokens(mode: str) -> int | None:
    return MODES[normalize_mode(mode)]["max_output_tokens"]


def build_payload(settings: Settings, history: list[dict], *,
                  mode: str = DEFAULT_MODE,
                  reasoning_effort: str | None = None,
                  max_output_tokens: int | None = None,
                  model: str | None = None,
                  surface: str | None = None,
                  lang: str | None = None) -> dict:
    """Payload do modelo resolvido (Responses p/ GPT-6.3 — contrato
    histórico; Chat Completions p/ Grok; Anthropic Messages p/ Opus).

    Garante o system prompt de identidade do modelo efetivo: se o
    chamador já montou system (services/context.py), ele é respeitado
    com a identidade trocada p/ o modelo certo; sem system, injeta
    identidade + estilo do modo."""
    model_id = resolve_model(settings, model, surface)
    spec = model_spec(settings, model_id)
    messages = [{"role": m["role"], "content": m["content"]} for m in history]
    lang = i18n.normalize_lang(lang) or detect_prompt_lang(messages) or "pt"
    if not any(m["role"] == "system" for m in messages):
        spec_mode = MODES[normalize_mode(mode)]
        style = spec_mode["style_en"] if lang == "en" else spec_mode["style"]
        messages.insert(0, {"role": "system",
                            "content": f"{identity_prompt(model_id, lang)}\n\n{style}"})
    else:
        messages = _apply_identity(messages, model_id, lang)
    if spec.protocol == "chat_completions":
        return _chat_completions_payload(
            spec, messages, mode=mode,
            max_output_tokens=max_output_tokens)
    if spec.protocol == "anthropic_messages":
        return _anthropic_payload(
            spec, messages, mode=mode,
            max_output_tokens=max_output_tokens)
    payload = {
        "model": spec.deployment,
        "input": messages,
        "stream": True,
    }
    spec_mode = MODES[normalize_mode(mode)]
    cap = max_output_tokens or spec_mode["max_output_tokens"]
    if cap is not None:
        payload["max_output_tokens"] = cap
    # reasoning.effort real por modo; auto (None) não envia e o modelo
    # decide (padrão provado: medium). Valores aceitos pelo deployment:
    # low/medium/high/xhigh/max — nunca "minimal" (HTTP 400).
    # Override interno (Builder): teto de saída do modo, effort próprio.
    # Decisão 2026-12-23: Builder usa xhigh (não max) — o teto de
    # max_output_tokens inclui os reasoning tokens e o JSON de arquivos
    # precisa caber; modos do chat seguem intactos (ultra = max).
    effort = reasoning_effort or spec_mode["reasoning_effort"]
    if effort is not None:
        payload["reasoning"] = {"effort": effort}
    return payload


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for part in content or []:
        if isinstance(part, dict) and part.get("type") in (
                "input_text", "text"):
            parts.append(part.get("text") or "")
    return "\n".join(p for p in parts if p)


def _chat_completions_content(content):
    """Content parts Responses -> Chat Completions (texto + imagem)."""
    if isinstance(content, str):
        return content
    converted = []
    for part in content or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") in ("input_text", "text"):
            converted.append({"type": "text", "text": part.get("text") or ""})
        elif part.get("type") in ("input_image", "image_url"):
            url = part.get("image_url") or part.get("url") or ""
            if isinstance(url, dict):
                url = url.get("url") or ""
            if url:
                converted.append({"type": "image_url",
                                  "image_url": {"url": url}})
    return converted or _text_of(content)


def _chat_completions_payload(spec: ModelSpec, messages: list[dict], *,
                              mode: str,
                              max_output_tokens: int | None = None) -> dict:
    payload = {
        "model": spec.deployment,
        "messages": [{"role": m["role"],
                      "content": _chat_completions_content(m["content"])}
                     for m in messages],
        "stream": True,
        # Usage real no chunk final do streaming.
        "stream_options": {"include_usage": True},
    }
    max_tokens = max_output_tokens or _max_output_tokens(mode)
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    return payload


def _anthropic_content(content):
    """Content parts Responses -> Anthropic (texto + imagem base64/url)."""
    if isinstance(content, str):
        return content
    converted = []
    for part in content or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") in ("input_text", "text"):
            converted.append({"type": "text", "text": part.get("text") or ""})
        elif part.get("type") in ("input_image", "image_url"):
            url = part.get("image_url") or part.get("url") or ""
            if isinstance(url, dict):
                url = url.get("url") or ""
            if url.startswith("data:") and ";base64," in url:
                media_type, _, data = url[5:].partition(";base64,")
                converted.append({"type": "image", "source": {
                    "type": "base64",
                    "media_type": media_type or "image/png", "data": data}})
            elif url:
                converted.append({"type": "image", "source": {
                    "type": "url", "url": url}})
    return converted or _text_of(content)


# Anthropic Messages exige max_tokens; modo auto (sem teto) usa o teto
# do ultra p/ não truncar projeto do Builder nem travar o chat.
ANTHROPIC_AUTO_MAX_TOKENS = 16384


def _anthropic_payload(spec: ModelSpec, messages: list[dict], *,
                       mode: str,
                       max_output_tokens: int | None = None) -> dict:
    system_parts = [_text_of(m["content"]) for m in messages
                    if m["role"] == "system"]
    turns = [{"role": m["role"],
              "content": _anthropic_content(m["content"])}
             for m in messages if m["role"] in ("user", "assistant")]
    if not turns:
        turns = [{"role": "user", "content": ""}]
    payload = {
        "model": spec.deployment,
        "max_tokens": (max_output_tokens or _max_output_tokens(mode)
                       or ANTHROPIC_AUTO_MAX_TOKENS),
        "messages": turns,
        "stream": True,
    }
    system = "\n\n".join(p for p in system_parts if p)
    if system:
        payload["system"] = system
    return payload


# ---------------------------------------------------------------------------
# Streaming por protocolo (um modelo, sem fallback)
# ---------------------------------------------------------------------------

async def _stream_one(settings: Settings, spec: ModelSpec,
                      history: list[dict], *, mode: str,
                      reasoning_effort: str | None,
                      usage_box: dict,
                      max_output_tokens: int | None = None,
                      lang: str | None = None) -> AsyncIterator[str]:
    """Deltas de UM modelo. usage_box['usage'] = usage bruto ou None."""
    if not spec.configured:
        raise ProviderNotConfigured(
            f"Modelo {spec.name} não ativado neste servidor "
            "(deployment ainda não provado)."
            if not spec.enabled else
            f"Modelo {spec.name} não configurado neste servidor "
            "(endpoint/deployment/autenticação por ambiente).")
    payload = build_payload(settings, history, mode=mode,
                            reasoning_effort=reasoning_effort,
                            max_output_tokens=max_output_tokens,
                            model=spec.id, lang=lang)
    url = (_responses_url(spec) if spec.protocol == "responses"
           else _chat_completions_url(spec)
           if spec.protocol == "chat_completions"
           else _anthropic_messages_url(spec))
    # Ultra (reasoning max) pode pensar minutos antes do 1º token de
    # texto: read curto matava a resposta no meio do raciocínio.
    # 600 s entre chunks; connect/write continuam curtos.
    async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=15.0, read=600.0,
                                  write=60.0, pool=15.0)) as client:
        headers = await _auth_headers(settings, spec, client)
        headers["Content-Type"] = "application/json"
        try:
            async with client.stream("POST", url, json=payload,
                                     headers=headers) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode(
                        "utf-8", "replace")[:500]
                    raise ProviderError(
                        f"{spec.name} respondeu HTTP {resp.status_code}: {body}")
                if spec.protocol == "responses":
                    async for delta in _parse_responses(resp, usage_box):
                        yield delta
                elif spec.protocol == "chat_completions":
                    async for delta in _parse_chat_completions(resp, usage_box):
                        yield delta
                else:
                    async for delta in _parse_anthropic(resp, usage_box):
                        yield delta
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Falha de rede ao chamar {spec.name}: {exc}") from exc


async def _sse_events(resp) -> AsyncIterator[dict]:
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
        if isinstance(event, dict):
            yield event


def _responses_final_text(event: dict) -> str:
    """Texto final do objeto response (quando nenhum delta chegou)."""
    response = event.get("response") or {}
    parts = []
    for item in response.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if isinstance(part, dict) and part.get("type") in (
                    "output_text", "text"):
                parts.append(part.get("text") or "")
    return "".join(parts)


async def _parse_responses(resp, usage_box: dict) -> AsyncIterator[str]:
    async for event in _sse_events(resp):
        if event.get("type") == "response.output_text.delta":
            delta = event.get("delta", "")
            if delta:
                yield delta
        elif event.get("type") == "response.output_text.done":
            if event.get("text"):
                usage_box["final_text"] = event["text"]
        elif event.get("type") in ("response.completed",
                                   "response.incomplete"):
            usage_box["usage"] = _extract_usage(event)
            final = _responses_final_text(event)
            if final:
                usage_box["final_text"] = final
            response = event.get("response") or {}
            details = response.get("incomplete_details") or {}
            if event.get("type") == "response.incomplete" \
                    or response.get("status") == "incomplete":
                # Ex.: reasoning max consumiu max_output_tokens inteiro
                # (reason=max_output_tokens) e nenhum texto saiu.
                usage_box["incomplete_reason"] = (
                    details.get("reason") or "incomplete")
        elif event.get("type") in ("error", "response.failed"):
            raise ProviderError(
                f"Erro do provedor de IA: {json.dumps(event)[:500]}")


async def _parse_chat_completions(resp, usage_box: dict) -> AsyncIterator[str]:
    async for event in _sse_events(resp):
        if event.get("error"):
            raise ProviderError(
                f"Erro do provedor de IA: {json.dumps(event['error'])[:500]}")
        for choice in event.get("choices") or []:
            delta = (choice.get("delta") or {}).get("content") or ""
            if delta:
                yield delta
            if choice.get("finish_reason") == "length":
                usage_box["incomplete_reason"] = "max_output_tokens"
        usage = event.get("usage")
        if isinstance(usage, dict) and usage:
            input_tokens = usage.get("prompt_tokens")
            output_tokens = usage.get("completion_tokens")
            total = usage.get("total_tokens")
            if total is None and input_tokens is not None \
                    and output_tokens is not None:
                total = int(input_tokens) + int(output_tokens)
            details = usage.get("completion_tokens_details") or {}
            usage_box["usage"] = {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": total,
                "reasoning_tokens": details.get("reasoning_tokens"),
            }


async def _parse_anthropic(resp, usage_box: dict) -> AsyncIterator[str]:
    input_tokens = None
    output_tokens = None
    async for event in _sse_events(resp):
        event_type = event.get("type")
        if event_type == "message_start":
            usage = (event.get("message") or {}).get("usage") or {}
            input_tokens = usage.get("input_tokens")
            if usage.get("output_tokens") is not None:
                output_tokens = usage.get("output_tokens")
        elif event_type == "content_block_delta":
            delta = event.get("delta") or {}
            if delta.get("type") == "text_delta" and delta.get("text"):
                yield delta["text"]
        elif event_type == "message_delta":
            if (event.get("delta") or {}).get("stop_reason") == "max_tokens":
                usage_box["incomplete_reason"] = "max_output_tokens"
            usage = event.get("usage") or {}
            if usage.get("output_tokens") is not None:
                output_tokens = usage.get("output_tokens")
            if usage.get("input_tokens") is not None:
                input_tokens = usage.get("input_tokens")
        elif event_type == "error":
            raise ProviderError(
                f"Erro do provedor de IA: "
                f"{json.dumps(event.get('error') or event)[:500]}")
    if input_tokens is not None or output_tokens is not None:
        total = None
        if input_tokens is not None and output_tokens is not None:
            total = int(input_tokens) + int(output_tokens)
        usage_box["usage"] = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total,
            "reasoning_tokens": None,
        }


# ---------------------------------------------------------------------------
# Contrato público: complete/stream com seleção + fallback p/ a base
# ---------------------------------------------------------------------------

async def complete_chat(settings: Settings, history: list[dict], *,
                        mode: str = DEFAULT_MODE,
                        reasoning_effort: str | None = None,
                        governor_caller: str = "ai_complete",
                        model: str | None = None,
                        surface: str | None = None,
                        lang: str | None = None
                        ) -> tuple[str, dict | None]:
    """Resposta completa (sem streaming) reusando o mesmo adaptador.

    Retorna (texto, usage real anotado ou None). ``model`` explícito
    vence; sem ele vale o roteamento da ``surface`` (padrão GPT-6.3).
    Levanta ProviderNotConfigured / ProviderError — quem chama decide
    o fallback honesto da ferramenta."""
    parts: list[str] = []
    usage_box: dict = {"usage": None}

    def _on_usage(usage):
        usage_box["usage"] = usage

    async for delta in stream_chat(settings, history, mode=mode,
                                   reasoning_effort=reasoning_effort,
                                   on_usage=_on_usage,
                                   governor_caller=governor_caller,
                                   model=model, surface=surface, lang=lang):
        parts.append(delta)
    return "".join(parts), usage_box["usage"]


async def stream_chat(
    settings: Settings,
    history: list[dict],
    *,
    mode: str = DEFAULT_MODE,
    reasoning_effort: str | None = None,
    on_usage=None,
    governor_caller: str = "chat_stream",
    model: str | None = None,
    surface: str | None = None,
    lang: str | None = None,
) -> AsyncIterator[str]:
    """Gera fragmentos de texto (deltas) do modelo selecionado.

    Fallback: modelo escolhido não configurado ou falho ANTES do
    primeiro token => tenta o GPT-6.3 base (identidade e payload
    remontados p/ a base; usage anota fallback_from/motivo). Depois
    do primeiro token, erro propaga — nunca troca no meio.
    ``on_usage`` é chamado uma vez ao final com o usage real anotado
    (model/provider/deployment/region/cost_usd) ou None."""
    requested = ensure_configured(settings, model, surface)
    # Tentativas: (modelo, effort_override, max_override, retry_vazio).
    # Resposta VAZIA (ex.: Ultra reasoning max consumiu o teto inteiro
    # sem emitir texto — David 2026-12-24, balão vazio cobrando cota)
    # ganha 1 retry no mesmo modelo com esforço menor e teto dobrado;
    # vazia de novo vira ProviderError p/ o chamador reembolsar a cota.
    attempts: list[tuple] = [(requested, reasoning_effort, None, False)]
    if requested != FALLBACK_MODEL:
        attempts.append((FALLBACK_MODEL, reasoning_effort, None, False))
    # Governor: fila adaptativa do interativo (P1). Timeout curto e sem
    # trava: se não houver slot, a chamada segue e o timeout é contado.
    acquired = await asyncio.to_thread(
        governor.acquire_slot, "chat", settings.data_dir, 10.0,
        caller=governor_caller)
    usage: dict | None = None
    try:
        last_error: Exception | None = None
        index = 0
        while index < len(attempts):
            model_id, effort, max_cap, is_retry = attempts[index]
            spec = model_spec(settings, model_id)
            usage_box: dict = {"usage": None}
            emitted = False
            text_seen = False
            try:
                async for delta in _stream_one(
                        settings, spec, history, mode=mode,
                        reasoning_effort=effort,
                        max_output_tokens=max_cap,
                        usage_box=usage_box, lang=lang):
                    emitted = True
                    if delta.strip():
                        text_seen = True
                    yield delta
            except (ProviderNotConfigured, ProviderError) as exc:
                last_error = exc
                if emitted or index == len(attempts) - 1:
                    raise
                index += 1
                continue
            if not text_seen:
                final_text = (usage_box.get("final_text") or "").strip()
                if final_text:
                    yield usage_box["final_text"]
                    text_seen = True
            if not text_seen:
                reason = usage_box.get("incomplete_reason") or "empty"
                if not is_retry:
                    downgrade = {"max": "medium", "xhigh": "medium",
                                 "high": "medium", "medium": "low"}
                    base_effort = effort or MODES[
                        normalize_mode(mode)]["reasoning_effort"]
                    cap = _max_output_tokens(mode) or 16384
                    attempts.insert(index + 1, (
                        model_id, downgrade.get(base_effort, "low"),
                        min(max(cap * 2, 8192), 32768), True))
                    last_error = ProviderError(
                        f"Resposta vazia do modelo ({reason}); "
                        "tentando de novo com esforço menor.")
                    index += 1
                    continue
                raise ProviderError(
                    "O modelo pensou mas não devolveu texto "
                    f"({reason}). Tente de novo — esta tentativa "
                    "não conta na sua cota.")
            usage = annotate_usage(
                usage_box["usage"], spec, requested_model=requested,
                fallback_from=(requested
                               if model_id != requested else None),
                fallback_reason=(str(last_error)[:300]
                                 if last_error else None))
            if is_retry and usage is not None:
                usage["empty_retry"] = True
            break
    finally:
        if acquired:
            governor.release_slot("chat", governor_caller)
    if on_usage is not None:
        on_usage(usage)


async def validate_provider(settings: Settings,
                            model: str | None = None) -> dict:
    """Validação real e leve do modelo (padrão: base GPT-6.3).

    GPT-6.3: lista modelos do endpoint. Grok/Opus: só confere
    configuração (sem chamada paga de geração p/ validar)."""
    model_id = normalize_model(model) if model else DEFAULT_MODEL
    spec = model_spec(settings, model_id)
    if not spec.configured:
        raise ProviderNotConfigured(
            f"Modelo {spec.name} não ativado neste servidor "
            "(deployment ainda não provado)."
            if not spec.enabled else
            f"Modelo {spec.name} não configurado neste servidor.")
    if model_id != "gpt-6.3":
        return {"ok": True, "model": spec.id, "provider": spec.provider,
                "configured": True,
                "note": "Configuração presente; validação sem geração "
                        "(nenhuma cobrança)."}
    url = f"{spec.endpoint}/openai/v1/models"
    async with httpx.AsyncClient(timeout=15.0) as client:
        headers = await _auth_headers(settings, spec, client)
        try:
            resp = await client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise ProviderError(f"Falha de rede ao validar o provedor: {exc}") from exc
    if resp.status_code >= 400:
        raise ProviderError(
            f"Validação falhou: Azure OpenAI respondeu HTTP {resp.status_code}."
        )
    return {"ok": True, "http_status": resp.status_code, "model": spec.id,
            "provider": spec.provider}
