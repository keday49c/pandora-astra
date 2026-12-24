"""Configuração por variáveis de ambiente (sem segredos no código)."""
from __future__ import annotations

import os
from dataclasses import dataclass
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

    @property
    def db_path(self) -> Path:
        return self.data_dir / "pandora.db"

    @property
    def ai_configured(self) -> bool:
        return bool(
            self.azure_endpoint
            and self.azure_deployment
            and (self.azure_api_key or self.azure_use_managed_identity)
        )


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
    )
