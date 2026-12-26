"""Configuração por variáveis de ambiente (sem segredos no código)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "sim"}


def _load_dotenv() -> None:
    """Carrega .env simples (KEY=VALUE) se existir, sem sobrescrever o ambiente."""
    env_path = Path(os.environ.get("PANDORA_ENV_FILE", ".env"))
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    data_dir: Path
    storage_dir: Path
    max_upload_bytes: int
    session_ttl_hours: int
    cookie_secure: bool
    azure_endpoint: str
    azure_deployment: str
    azure_api_key: str
    azure_use_managed_identity: bool
    azure_api_version: str
    mercadopago_token: str
    stripe_secret_key: str
    # Somente para testes/ajuste operacional: sobrescreve a cota diária de IA.
    daily_ai_override: int | None
    # Limite de caracteres extraídos de anexos de texto enviados ao modelo.
    attachment_text_chars: int = 20000
    # Billing Pandora Astra: segredos só via ambiente protegido da VM
    # (fora do repo). Sem segredo configurado, webhook é só dica registrada
    # e nenhum entitlement é aplicado sem confirmação por API/reconciliação.
    stripe_webhook_secret: str = ""
    mercadopago_webhook_secret: str = ""
    # Token interno da reconciliação (Muse confirma via conector e empurra
    # o fato confirmado). Vazio = endpoint aceita só sessão OWNER.
    billing_reconcile_token: str = ""
    public_base_url: str = "https://astra.lamayoai.com"
    # Search Console (gratuito): token da meta google-site-verification,
    # só via .env da VM. Vazio = nenhuma meta inventada.
    google_site_verification: str = ""
    # Deployment Azure de imagem (ainda NÃO provado/homologado: a rota de
    # imagem responde 503 honesto até existir prova real — ver builder).
    azure_image_deployment: str = ""
    # Agendador de automações (ligado em produção via env; testes desligam
    # porque constroem Settings direto, sem passar por load_settings).
    automation_scheduler: bool = False
    # E-mail transacional (Azure Communication Email, domínio verificado
    # mail.lamayoai.com) via identidade gerenciada da VM — sem chave.
    azure_email_endpoint: str = ""
    azure_email_sender: str = ""
    # Pasta do instalador Windows publicado p/ download (build na VM).
    downloads_dir: Path | None = None
    # Sandbox interno (frente B): leitura de link no chat com anti-SSRF
    # e execução isolada de código. Desligável por env sem deploy de código.
    link_fetch_enabled: bool = True
    sandbox_enabled: bool = True
    # Login com Google (OAuth): credenciais só via ambiente protegido.
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    # ------------------------------------------------------------------
    # Multi-modelo (backend): GPT-6.3 base (campos azure_* acima),
    # Grok 4.7 e Claude Opus 5.6 via Azure AI Foundry. Endpoint,
    # deployment, região, chave e preços SÓ por ambiente protegido —
    # nenhum segredo no repo. Preços em USD por 1M de tokens; GPT-6.3
    # sem preço oficial publicado => None (custo nunca inventado).
    # Grok: US$2 entrada / US$6 saída. Opus: US$4 / US$20.
    azure_region: str = ""
    gpt_price_input_usd_per_m: float | None = None
    gpt_price_output_usd_per_m: float | None = None
    # Deployment real (2026-12-24): grok-4.7 no recurso
    # pandora-astra-australiaeast (AustraliaEast, GlobalStandard,
    # capacidade 80, Succeeded). Endpoint presumido do recurso;
    # autenticação por identidade gerenciada ou chave por env.
    grok_endpoint: str = (
        "https://pandora-astra-australiaeast.services.ai.azure.com")
    grok_deployment: str = "grok-4.7"
    grok_api_key: str = ""
    grok_region: str = "australiaeast"
    grok_api_version: str = ""
    grok_price_input_usd_per_m: float | None = 2.0
    grok_price_output_usd_per_m: float | None = 6.0
    # Deployment tentado (2026-12-24): claude-opus-5-6 no recurso
    # pandora-astra-eastus (EastUS, formato Anthropic v1) terminou
    # em estado Failed — NÃO está ativo/provado. Por isso o gate
    # opus_enabled (AZURE_CLAUDE_OPUS_ENABLED) nasce DESLIGADO:
    # sem ele o Opus não conta como configurado, não aparece ativo
    # em /models, /capabilities ou /guest/status e nenhum
    # roteamento (builder/OpenHands inclusive) vai para ele — tudo
    # cai p/ o GPT-6.3 base. Só ligar (=1) depois de deployment
    # Succeeded + prova real de chamada. Rota quando ativo:
    # {endpoint}/anthropic/v1/messages.
    opus_enabled: bool = False
    opus_endpoint: str = (
        "https://pandora-astra-eastus.services.ai.azure.com")
    opus_deployment: str = "claude-opus-5.6"
    opus_api_key: str = ""
    opus_region: str = "eastus"
    # Versão do protocolo Anthropic Messages (header anthropic-version).
    opus_api_version: str = "2023-06-01"
    opus_price_input_usd_per_m: float | None = 4.0
    opus_price_output_usd_per_m: float | None = 20.0
    # Modelo padrão do chat quando o payload não escolhe ("" = gpt-6.3).
    default_model: str = ""
    # Roteamento por superfície sobrescrito por env
    # (PANDORA_MODEL_DIRECTOR/BUILDER/OPENHANDS/AUTOMATION/FLOW/
    # MARKETPLACE/CHAT); vazio = padrão inteligente de services/ai.py.
    model_routing: dict = field(default_factory=dict)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "pandora.db"

    def model_configured(self, model_id: str) -> bool:
        """Modelo utilizável: endpoint + deployment + autenticação
        (chave própria do modelo OU identidade gerenciada da VM).
        O Opus exige ainda o gate opus_enabled ligado (deployment
        EastUS Failed em 2026-12-24): endpoint/deployment/auth
        presentes NÃO bastam p/ ele contar como configurado."""
        if model_id == "gpt-6.3":
            return bool(self.azure_endpoint and self.azure_deployment
                        and (self.azure_api_key
                             or self.azure_use_managed_identity))
        if model_id == "grok-4.7":
            return bool(self.grok_endpoint and self.grok_deployment
                        and (self.grok_api_key
                             or self.azure_use_managed_identity))
        if model_id == "claude-opus-5.6":
            return bool(self.opus_enabled and self.opus_endpoint
                        and self.opus_deployment
                        and (self.opus_api_key
                             or self.azure_use_managed_identity))
        return False

    @property
    def ai_configured(self) -> bool:
        """Algum modelo configurado (o GPT-6.3 é a base/fallback)."""
        return any(self.model_configured(model_id) for model_id in
                   ("gpt-6.3", "grok-4.7", "claude-opus-5.6"))


def _env_price(name: str, default: float | None) -> float | None:
    """Preço USD/1M tokens por env; vazio = padrão, 'none' = sem preço."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    if raw.lower() in {"none", "null", "-"}:
        return None
    try:
        value = float(raw.replace(",", "."))
    except ValueError:
        return default
    return value if value >= 0 else default


def _env_model_routing() -> dict:
    routing = {}
    for surface in ("chat", "director", "builder", "openhands",
                    "automation", "flow", "marketplace"):
        value = os.environ.get(f"PANDORA_MODEL_{surface.upper()}",
                               "").strip()
        if value:
            routing[surface] = value
    return routing


def load_settings() -> Settings:
    _load_dotenv()
    data_dir = Path(os.environ.get("PANDORA_DATA_DIR", "./data")).expanduser()
    storage_dir = Path(
        os.environ.get("PANDORA_STORAGE_DIR", str(data_dir / "storage"))
    ).expanduser()
    override_raw = os.environ.get("PANDORA_DAILY_AI_OVERRIDE", "").strip()
    return Settings(
        host=os.environ.get("PANDORA_HOST", "127.0.0.1"),
        port=int(os.environ.get("PANDORA_PORT", "8123")),
        data_dir=data_dir,
        storage_dir=storage_dir,
        max_upload_bytes=int(os.environ.get("PANDORA_MAX_UPLOAD_MB", "25")) * 1024 * 1024,
        session_ttl_hours=int(os.environ.get("PANDORA_SESSION_TTL_HOURS", "720")),
        cookie_secure=_env_bool("PANDORA_COOKIE_SECURE"),
        azure_endpoint=os.environ.get("AZURE_OPENAI_ENDPOINT", "").strip().rstrip("/"),
        azure_deployment=os.environ.get("AZURE_OPENAI_DEPLOYMENT", "").strip(),
        azure_api_key=os.environ.get("AZURE_OPENAI_API_KEY", "").strip(),
        azure_use_managed_identity=_env_bool("AZURE_USE_MANAGED_IDENTITY"),
        azure_api_version=os.environ.get("AZURE_OPENAI_API_VERSION", "").strip(),
        mercadopago_token=os.environ.get("MERCADOPAGO_ACCESS_TOKEN", "").strip(),
        stripe_secret_key=os.environ.get("STRIPE_SECRET_KEY", "").strip(),
        daily_ai_override=int(override_raw) if override_raw else None,
        attachment_text_chars=int(
            os.environ.get("PANDORA_ATTACHMENT_TEXT_CHARS", "20000")
        ),
        azure_image_deployment=os.environ.get(
            "AZURE_IMAGE_DEPLOYMENT", ""
        ).strip(),
        automation_scheduler=_env_bool("PANDORA_AUTOMATION_SCHEDULER", True),
        stripe_webhook_secret=os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip(),
        mercadopago_webhook_secret=os.environ.get(
            "MERCADOPAGO_WEBHOOK_SECRET", ""
        ).strip(),
        billing_reconcile_token=os.environ.get(
            "PANDORA_BILLING_RECONCILE_TOKEN", ""
        ).strip(),
        public_base_url=os.environ.get(
            "PANDORA_PUBLIC_BASE_URL", "https://astra.lamayoai.com"
        ).strip().rstrip("/"),
        google_site_verification=os.environ.get(
            "GOOGLE_SITE_VERIFICATION", "").strip(),
        azure_email_endpoint=os.environ.get(
            "AZURE_EMAIL_ENDPOINT", ""
        ).strip().rstrip("/"),
        azure_email_sender=os.environ.get("AZURE_EMAIL_SENDER", "").strip(),
        downloads_dir=(Path(os.environ["PANDORA_DOWNLOADS_DIR"]).expanduser()
                       if os.environ.get("PANDORA_DOWNLOADS_DIR") else None),
        link_fetch_enabled=_env_bool("PANDORA_LINK_FETCH_ENABLED", True),
        sandbox_enabled=_env_bool("PANDORA_SANDBOX_ENABLED", True),
        google_oauth_client_id=os.environ.get(
            "GOOGLE_OAUTH_CLIENT_ID", "").strip(),
        google_oauth_client_secret=os.environ.get(
            "GOOGLE_OAUTH_CLIENT_SECRET", "").strip(),
        azure_region=os.environ.get("AZURE_OPENAI_REGION", "").strip(),
        gpt_price_input_usd_per_m=_env_price(
            "AZURE_GPT63_PRICE_INPUT_USD_PER_M", None),
        gpt_price_output_usd_per_m=_env_price(
            "AZURE_GPT63_PRICE_OUTPUT_USD_PER_M", None),
        grok_endpoint=os.environ.get(
            "AZURE_GROK_ENDPOINT",
            "https://pandora-astra-australiaeast.services.ai.azure.com"
        ).strip().rstrip("/"),
        grok_deployment=os.environ.get(
            "AZURE_GROK_DEPLOYMENT", "grok-4.7").strip(),
        grok_api_key=os.environ.get("AZURE_GROK_API_KEY", "").strip(),
        grok_region=os.environ.get(
            "AZURE_GROK_REGION", "australiaeast").strip(),
        grok_api_version=os.environ.get(
            "AZURE_GROK_API_VERSION", "").strip(),
        grok_price_input_usd_per_m=_env_price(
            "AZURE_GROK_PRICE_INPUT_USD_PER_M", 2.0),
        grok_price_output_usd_per_m=_env_price(
            "AZURE_GROK_PRICE_OUTPUT_USD_PER_M", 6.0),
        # Gate do Opus: padrão DESLIGADO (deployment EastUS Failed);
        # só =1 após deployment Succeeded + prova real de chamada.
        opus_enabled=_env_bool("AZURE_CLAUDE_OPUS_ENABLED"),
        opus_endpoint=os.environ.get(
            "AZURE_CLAUDE_OPUS_ENDPOINT",
            "https://pandora-astra-eastus.services.ai.azure.com"
        ).strip().rstrip("/"),
        opus_deployment=os.environ.get(
            "AZURE_CLAUDE_OPUS_DEPLOYMENT", "claude-opus-5.6").strip(),
        opus_api_key=os.environ.get(
            "AZURE_CLAUDE_OPUS_API_KEY", "").strip(),
        opus_region=os.environ.get(
            "AZURE_CLAUDE_OPUS_REGION", "eastus").strip(),
        opus_api_version=os.environ.get(
            "AZURE_CLAUDE_OPUS_API_VERSION", "2023-06-01").strip()
        or "2023-06-01",
        opus_price_input_usd_per_m=_env_price(
            "AZURE_CLAUDE_OPUS_PRICE_INPUT_USD_PER_M", 4.0),
        opus_price_output_usd_per_m=_env_price(
            "AZURE_CLAUDE_OPUS_PRICE_OUTPUT_USD_PER_M", 20.0),
        default_model=os.environ.get("PANDORA_DEFAULT_MODEL", "").strip(),
        model_routing=_env_model_routing(),
    )
