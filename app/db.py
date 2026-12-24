"""Banco SQLite (desvio temporário documentado em DECISIONS.md).

Acesso via sqlite3 da biblioteca padrão, sem ORM, para deploy simples e
idêntico em Linux e Windows Server. Migração futura para PostgreSQL:
o esquema usa apenas tipos portáveis e toda consulta passa por este módulo.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    daily_ai_messages INTEGER NOT NULL,
    max_projects INTEGER NOT NULL,
    storage_bytes INTEGER NOT NULL,
    price_brl_cents INTEGER
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'USER',
    plan_id TEXT NOT NULL DEFAULT 'free' REFERENCES plans(id),
    blocked INTEGER NOT NULL DEFAULT 0,
    blocked_reason TEXT NOT NULL DEFAULT '',
    terms_accepted_at TEXT,
    terms_version TEXT,
    bio TEXT NOT NULL DEFAULT '',
    avatar_path TEXT,
    pending_email TEXT,
    email_change_token_hash TEXT,
    email_change_expires_at TEXT,
    language TEXT NOT NULL DEFAULT 'pt-BR',
    theme TEXT NOT NULL DEFAULT 'dark',
    ai_tone TEXT NOT NULL DEFAULT 'amigavel',
    default_mode TEXT NOT NULL DEFAULT 'balanced',
    updated_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS marketing_optins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id),
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    interest TEXT NOT NULL DEFAULT 'geral',
    source TEXT NOT NULL DEFAULT 'cadastro',
    consented_at TEXT NOT NULL,
    unsubscribed_at TEXT,
    synced_at TEXT
);
CREATE TABLE IF NOT EXISTS workspaces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workspace_members (
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    role TEXT NOT NULL DEFAULT 'OWNER',
    PRIMARY KEY (workspace_id, user_id)
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS password_reset_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    owner_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    content TEXT,
    storage_path TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (project_id, path)
);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    owner_id INTEGER NOT NULL REFERENCES users(id),
    project_id INTEGER REFERENCES projects(id),
    title TEXT NOT NULL DEFAULT 'Nova conversa',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
-- Feedback gostei/não gostei por resposta da IA (David 2026-12-24):
-- um voto por usuário/mensagem, com motivo opcional; alimenta o
-- painel admin/qualidade. Apagar a mensagem/conversa apaga o voto.
CREATE TABLE IF NOT EXISTS message_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    rating TEXT NOT NULL CHECK (rating IN ('like', 'dislike')),
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (message_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_message_feedback_conv
    ON message_feedback(conversation_id, id);
CREATE INDEX IF NOT EXISTS idx_message_feedback_rating
    ON message_feedback(rating, created_at);
CREATE TABLE IF NOT EXISTS usage_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    workspace_id INTEGER REFERENCES workspaces(id),
    kind TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    workspace_id INTEGER REFERENCES workspaces(id),
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
-- Modo visitante (David 2026-12-23): chat direto na tela inicial sem
-- cadastro, sessão temporária isolada, limite pequeno backend-enforced.
-- Só hashes de token/IP/dispositivo — nenhum dado de usuário acessível.
CREATE TABLE IF NOT EXISTS guest_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    ip_hash TEXT NOT NULL,
    device_hash TEXT NOT NULL DEFAULT '',
    used INTEGER NOT NULL DEFAULT 0,
    link_used INTEGER NOT NULL DEFAULT 0,
    migrated_user_id INTEGER REFERENCES users(id),
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS guest_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guest_session_id INTEGER NOT NULL REFERENCES guest_sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS admin_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_user_id INTEGER NOT NULL REFERENCES users(id),
    action TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_admin_audit_created ON admin_audit(created_at);
CREATE TABLE IF NOT EXISTS support_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    protocol TEXT NOT NULL UNIQUE,
    user_id INTEGER REFERENCES users(id),
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    message TEXT NOT NULL,
    contact_email TEXT NOT NULL,
    contact_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'new',
    admin_reply TEXT NOT NULL DEFAULT '',
    email_notification_status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    replied_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_support_status ON support_messages(status, created_at);
CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    owner_id INTEGER NOT NULL REFERENCES users(id),
    project_id INTEGER REFERENCES projects(id),
    conversation_id INTEGER REFERENCES conversations(id),
    type TEXT NOT NULL DEFAULT 'document',
    name TEXT NOT NULL,
    content TEXT,
    storage_path TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS artifact_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    artifact_id INTEGER NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    content TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    storage_path TEXT NOT NULL,
    file_count INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER NOT NULL DEFAULT 0,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    manifest TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS file_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    file_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    content TEXT,
    storage_path TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    owner_id INTEGER NOT NULL REFERENCES users(id),
    filename TEXT NOT NULL,
    content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    storage_path TEXT NOT NULL,
    extracted_text TEXT,
    extracted_truncated INTEGER NOT NULL DEFAULT 0,
    consumed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    owner_id INTEGER NOT NULL REFERENCES users(id),
    content TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_projects_owner ON projects(owner_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_files_project ON project_files(project_id);
CREATE INDEX IF NOT EXISTS idx_conversations_owner ON conversations(owner_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, id);
CREATE INDEX IF NOT EXISTS idx_usage_user_day ON usage_ledger(user_id, kind, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_user ON jobs(user_id, id);
CREATE INDEX IF NOT EXISTS idx_artifacts_owner ON artifacts(owner_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_artifact_versions ON artifact_versions(artifact_id, version);
CREATE INDEX IF NOT EXISTS idx_checkpoints_project ON project_checkpoints(project_id, id);
CREATE INDEX IF NOT EXISTS idx_file_versions ON file_versions(project_id, file_id, id);
CREATE INDEX IF NOT EXISTS idx_attachments_conversation ON attachments(conversation_id, id);
CREATE INDEX IF NOT EXISTS idx_memories_owner ON memories(owner_id, enabled, id);
-- OpenHands (Frente C): painel de programação com sessões e chat
-- PRÓPRIOS, separados das conversas do chat principal. O motor de
-- geração continua sendo o Builder (services/builder.py); aqui só
-- ficam a sessão, as mensagens dela e o log seguro de eventos.
-- Excluir o projeto não apaga a sessão (project_id vira NULL);
-- excluir a sessão apaga mensagens/eventos dela, nunca o projeto.
CREATE TABLE IF NOT EXISTS openhands_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    owner_id INTEGER NOT NULL REFERENCES users(id),
    project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    title TEXT NOT NULL DEFAULT 'Nova sessão OpenHands',
    kind TEXT NOT NULL DEFAULT 'code',
    status TEXT NOT NULL DEFAULT 'idle',
    last_job_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS openhands_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES openhands_sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    job_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS openhands_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES openhands_sessions(id) ON DELETE CASCADE,
    job_id INTEGER,
    level TEXT NOT NULL DEFAULT 'info',
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_openhands_sessions_owner
    ON openhands_sessions(owner_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_openhands_messages_session
    ON openhands_messages(session_id, id);
CREATE INDEX IF NOT EXISTS idx_openhands_events_session
    ON openhands_events(session_id, id);
CREATE TABLE IF NOT EXISTS automations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    owner_id INTEGER NOT NULL REFERENCES users(id),
    project_id INTEGER REFERENCES projects(id),
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'document_summary',
    source_path TEXT,
    artifact_id INTEGER REFERENCES artifacts(id),
    instruction TEXT NOT NULL DEFAULT '',
    schedule TEXT NOT NULL DEFAULT 'manual',
    enabled INTEGER NOT NULL DEFAULT 1,
    next_run_at TEXT,
    last_run_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS automation_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    automation_id INTEGER NOT NULL REFERENCES automations(id) ON DELETE CASCADE,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    job_id INTEGER,
    status TEXT NOT NULL DEFAULT 'running',
    trigger TEXT NOT NULL DEFAULT 'manual',
    source TEXT NOT NULL DEFAULT 'extractive',
    result_text TEXT NOT NULL DEFAULT '',
    result_artifact_id INTEGER REFERENCES artifacts(id),
    error TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_automations_owner ON automations(owner_id, id);
CREATE INDEX IF NOT EXISTS idx_automations_due ON automations(enabled, next_run_at);
CREATE INDEX IF NOT EXISTS idx_automation_runs ON automation_runs(automation_id, id);
"""

# Colunas adicionadas em versões posteriores a tabelas já existentes em
# produção: migração aditiva e idempotente (nunca remove nem altera dados).
_ADDED_COLUMNS = {
    "conversations": [
        ("archived", "INTEGER NOT NULL DEFAULT 0"),
        ("mode", "TEXT NOT NULL DEFAULT 'balanced'"),
    ],
    "messages": [
        ("mode", "TEXT"),
        # Edição de mensagem do usuário (editar e reenviar, 2026-12-24).
        ("edited_at", "TEXT"),
    ],
    "users": [
        ("blocked", "INTEGER NOT NULL DEFAULT 0"),
        ("blocked_reason", "TEXT NOT NULL DEFAULT ''"),
        ("terms_accepted_at", "TEXT"),
        ("terms_version", "TEXT"),
        ("bio", "TEXT NOT NULL DEFAULT ''"),
        ("avatar_path", "TEXT"),
        ("pending_email", "TEXT"),
        ("email_change_token_hash", "TEXT"),
        ("email_change_expires_at", "TEXT"),
        ("language", "TEXT NOT NULL DEFAULT 'pt-BR'"),
        ("theme", "TEXT NOT NULL DEFAULT 'dark'"),
        ("ai_tone", "TEXT NOT NULL DEFAULT 'amigavel'"),
        ("default_mode", "TEXT NOT NULL DEFAULT 'balanced'"),
        ("updated_at", "TEXT"),
    ],
    "plans": [
        ("price_usd_cents", "INTEGER"),
    ],
    "guest_sessions": [
        # Leitura de link no chat visitante (sandbox interno, frente B).
        ("link_used", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "projects": [
        ("kind", "TEXT NOT NULL DEFAULT 'project'"),
        ("generation_source", "TEXT"),
    ],
    # Builder assíncrono v0.4.1: progresso por marcos reais, resultado e
    # payload persistidos (polling/SSE e recuperação após restart).
    "jobs": [
        ("progress", "INTEGER NOT NULL DEFAULT 0"),
        ("stage", "TEXT NOT NULL DEFAULT ''"),
        ("result", "TEXT"),
        ("error", "TEXT"),
        ("payload", "TEXT"),
        ("project_id", "INTEGER"),
    ],
}


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in _ADDED_COLUMNS.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, definition in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

# Planos e cotas (preços aprovados pelo David em 2026-12-23).
# REGRA ABSOLUTA: plano pago só libera com pagamento confirmado por API
# (MP/Stripe). Cadastro novo e quem não pagou/cancelou fica no FREE,
# com cota bem limitada só para teste: 5 mensagens de IA/dia (chat e
# gerações contam na mesma cota), 1 projeto, 20 MB.
PLANS = [
    ("free", "Pandora Free", 5, 1, 20 * 1024 * 1024, 0, 0),
    ("starter", "Pandora Starter", 20, 3, 100 * 1024 * 1024, 1990, 490),
    ("creator", "Pandora Creator", 100, 15, 1024 * 1024 * 1024, 4990, 990),
    ("pro", "Pandora Pro", 300, 50, 5 * 1024 * 1024 * 1024, 9990, 1990),
    ("ultra", "Pandora Ultra", 1000, 200, 25 * 1024 * 1024 * 1024, 19990, 3990),
    ("business", "Pandora Business", 3000, 1000, 100 * 1024 * 1024 * 1024, 49990, 9990),
]


def init_db(db_path: Path) -> sqlite3.Connection:
    global _conn
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    # Seed sem sobrescrever: preços/cotas editados no painel admin persistem.
    conn.executemany(
        "INSERT OR IGNORE INTO plans"
        " (id, name, daily_ai_messages, max_projects, storage_bytes,"
        "  price_brl_cents, price_usd_cents)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        PLANS,
    )
    for plan in PLANS:
        conn.execute(
            "UPDATE plans SET price_usd_cents=? WHERE id=? AND price_usd_cents IS NULL",
            (plan[6], plan[0]),
        )
    # Migração Free: quem não tem assinatura paga CONFIRMADA (status ativo
    # na tabela subscriptions, gravada só após confirmação por API) volta
    # para o Free, sem perder projetos/conversas. OWNER mantém o papel
    # administrativo; o plano exibido é honesto (Free se não pagou).
    has_subs = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='subscriptions'"
    ).fetchone()
    if has_subs:
        conn.execute(
            "UPDATE users SET plan_id='free' WHERE plan_id != 'free' AND id NOT IN"
            " (SELECT user_id FROM subscriptions WHERE status IN"
            "  ('active','trialing','authorized','approved','paid'))"
        )
    else:
        conn.execute("UPDATE users SET plan_id='free' WHERE plan_id != 'free'")
    conn.commit()
    with _lock:
        _conn = conn
    return conn


def get_conn() -> sqlite3.Connection:
    if _conn is None:
        raise RuntimeError("Banco não inicializado")
    return _conn


def query_one(sql: str, params: tuple = ()) -> sqlite3.Row | None:
    with _lock:
        return get_conn().execute(sql, params).fetchone()


def query_all(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    with _lock:
        return get_conn().execute(sql, params).fetchall()


def execute(sql: str, params: tuple = ()) -> int:
    """Executa escrita com commit; retorna lastrowid."""
    with _lock:
        conn = get_conn()
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.lastrowid


def execute_count(sql: str, params: tuple = ()) -> int:
    """Executa escrita com commit; retorna linhas afetadas (reserva atômica)."""
    with _lock:
        conn = get_conn()
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.rowcount
