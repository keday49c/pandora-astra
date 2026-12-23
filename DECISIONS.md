# Decisões — Pandora Astra

## 2026-12-23 — Stack da fatia vertical v0.1+v0.2 (decisão do coordenador)

- **Backend:** Python + FastAPI + uvicorn. API versionada em `/api/v1`, OpenAPI automático.
- **Banco:** SQLite (arquivo em `PANDORA_DATA_DIR`) como **desvio temporário** do
  PostgreSQL previsto no plano. Motivo: deploy confiável e idêntico em Linux e
  Windows Server 2025 sem serviço adicional nesta etapa. O esquema usa tipos
  portáveis e todo o acesso passa por `app/db.py`, para migração futura a
  PostgreSQL sem reescrever rotas. WAL + foreign keys ligados.
- **Frontend:** SPA estática (HTML/CSS/JS vanilla) servida pelo próprio backend,
  **sem build step e sem CDN** — funciona offline na VM e elimina falha de build
  no deploy Windows. Editor = textarea estilizada com números de linha (sem
  CodeMirror/Monaco nesta etapa).
- **Senhas:** PBKDF2-HMAC-SHA256 (600 mil iterações) via `hashlib`, sem
  dependência pesada. Sessões opacas guardadas no banco (hash do token),
  cookie HttpOnly + SameSite=Lax (Secure atrás de HTTPS via `PANDORA_COOKIE_SECURE=1`).
- **IA:** adaptador Azure OpenAI **Responses API** (`/openai/v1/responses`, ou
  caminho legado com `AZURE_OPENAI_API_VERSION`), streaming SSE com eventos
  tipados (`response.started/delta/completed/failed`). Autenticação por chave
  via env **ou** identidade gerenciada (IMDS). Sem configuração, nada é simulado.
- **Cotas:** por usuário/plano, aplicadas no backend, com `usage_ledger`
  (inclui estorno em falha do provedor). Sem travas globais.
- **Preços:** não ativados (NULL no banco, "a definir" na UI). Adaptadores
  Mercado Pago/Stripe existem, mas só agem com token + preço via env.
- **Caminhos:** tudo configurável por env; padrão Windows `F:\PandoraAstra`
  (repo em `F:\PandoraAstra\repo`, dados em `F:\PandoraAstra\data`).
- **Porta padrão:** 8123, bind `127.0.0.1` (exposição pública via proxy/DNS é
  etapa posterior do coordenador; domínio `astra.lamayoai.com` confirmado
  pelo dono em 2026-12-23).

## 2026-12-23 — Integração v0.6.0 (sem "em breve")

- **Builder interno xhigh:** o Builder usa o teto de saída do modo Ultra
  (16.384 tokens, que inclui os reasoning tokens) com
  `reasoning.effort=xhigh` via parâmetro próprio de `complete_chat`/
  `build_payload`. Motivo: effort `max` gastava o teto raciocinando e
  truncava o JSON de arquivos. Modos do chat intactos (Ultra = `max`).
- **Capabilities honestas:** `/api/v1/capabilities` só usa
  `available`/`unavailable` com motivo e etapa da fila; nada de
  `coming_soon`. Indisponível de verdade (macOS sem Mac, transcrição sem
  whisper, imagem sem modelo/torch) declara o motivo exato.
- **Estúdios visíveis:** painel único no frontend chamando as APIs reais
  (imagem/vídeo/voz/design/música/3D/pesquisa/flow/prompts/Office),
  sino de notificações e seletor de executável na tela do projeto.
