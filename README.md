# Pandora Astra

Plataforma de criação com IA do David — fatia vertical **v0.1 (Foundation) + v0.2 (Intelligence)**,
conforme o plano `PLANO-PANDORA-ASTRA-20261223.txt` (seções 06–08, 25–26, 63–64, 67, 76, 82–84).

Projeto **separado** de Gaia/Shezeni: interface, dados e chaves próprios. **No ar em
https://astra.lamayoai.com** desde 2026-12-23 (VM Azure `vm-a10-david`,
`F:\PandoraAstra`, 127.0.0.1:8810 atrás do Caddy existente; banco de produção
vazio — 1º cadastro = OWNER do David, homologação visual pendente).
v0.3 Creator está **em construção** (ainda não pronto). Estado detalhado em
`STATUS.md` / `PROJECT_STATE.json`.

## O que funciona nesta entrega

- Cadastro/login/logout (PBKDF2, cookie HttpOnly, sessão revogável); 1º cadastro = **OWNER**.
- Workspace automático por usuário; isolamento total de dados entre usuários (testado).
- Home premium "O que vamos criar hoje?" com composer central, atalhos reais
  (Nova conversa / Criar projeto / Escrever documento) e módulos futuros marcados
  **"em breve"** desabilitados — nada fictício.
- Projetos: criar/listar/abrir/excluir, editor de arquivos com números de linha,
  upload com limite configurável, download ZIP real.
- Conversas persistentes com histórico após relogar.
- Chat IA via **Azure OpenAI Responses API** com streaming SSE, configurável por
  ambiente (chave ou identidade gerenciada/IMDS). Em produção: GPT-6.3 Astra
  (deployment `gpt-6.3-astra` em `pandora-astra-australiaeast`) via identidade
  gerenciada da VM, sem chave — chamada real provada em 2026-12-23 (gap: usage/
  tokens ainda não capturados, correção na v0.3 em construção). Sem configuração:
  status honesto "IA não configurada", mensagem salva, erro claro — **nunca
  resposta simulada**.
- Planos starter/creator/pro/ultra/business com cotas por usuário/plano aplicadas
  no backend (429 em PT-BR) e **usage_ledger**; painel Consumo com números reais.
  Preços **propostos, não aprovados nem ativados** (Starter R$19,90 / Creator
  R$49,90 / Pro R$99,90 / Ultra R$199,90 / Business R$499,90; `prices_active:
  false`); botões de assinatura desabilitados com nota "pagamento em
  configuração"; adaptadores Mercado Pago/Stripe prontos em
  `app/services/billing.py` (só agem com env + preço aprovados).
- Painel Tarefas com jobs reais (exportações ZIP, chamadas de IA).
- `/health/live`, `/health/ready`, API `/api/v1`, erros padronizados, OpenAPI em `/docs`.
- Tema escuro/claro persistido, sidebar recolhível, mobile com navegação inferior
  (Início/Conversas/Criar/Projetos/Perfil), sem rolagem horizontal.

## Observabilidade, governor e alertas externos

- **Governor** (`app/services/governor.py`): mede CPU/RAM/GPU/disco/filas
  reais e organiza os trabalhos pesados em filas adaptativas por tipo
  (chat/documents/media/render/indexing), com teto próprio por chamador
  quando já existia (Builder 6, vídeo 3, transcrição 2 etc.). Chamadores
  reais: chat/IA (`services/ai.py`), Builder, imagem SDXL, vídeo/TTS/
  transcrição, build de executável, música, Office, design, Estúdio 3D,
  pesquisa e Quality. Sem trava global: timeout de slot não bloqueia o
  trabalho (fica contabilizado em `slot_timeouts`) e as cotas por
  usuário/plano continuam aplicadas separadamente no backend.
- **Observabilidade** (`app/services/observability.py`): logs JSON
  sanitizados, métricas/latências/erros recentes em memória do processo,
  visíveis no Painel Admin (Visão geral/Sistema) e em
  `GET /api/v1/admin/observability`. `GET /api/v1/admin/health/detailed`
  (somente OWNER) detalha banco, disco, filas, governor, e-mail, IA,
  billing, manutenção e alertas — sem segredos. `/health/live` e
  `/health/ready` seguem públicos e mínimos.
- **Alertas externos** (`app/services/alerts.py`): erro repetido, job
  falhando (registrado em `jobs.finish_job`), jobs falhando repetidos,
  disco baixo, VRAM da GPU no teto e RAM crítica viram registro em
  `system_alerts` (deduplicado por causa, cooldown de e-mail de 1h) e,
  em severidade alta/crítica, e-mail para **usaesuporte@gmail.com** pela
  rota Azure Email existente (identidade gerenciada; nenhum segredo no
  corpo). Status honesto por alerta: `pending`/`sent`/`failed`/
  `not_configured`/`not_required`. O agendador avalia a cada minuto;
  o OWNER também pode usar `POST /api/v1/admin/alerts/check`,
  `GET /api/v1/admin/alerts` e resolver em
  `POST /api/v1/admin/alerts/{id}/resolve`.
- **Ledger de custos**: os tokens gravados são reais (usage do
  provedor). O preço oficial do GPT-6.3 Astra ainda não foi publicado,
  portanto **nenhum custo monetário é calculado**: API/Admin/UI mostram
  `not_estimated_no_official_price` com valor nulo. Qualquer conversão
  tokens→dinheiro seria apenas uma estimativa sem base oficial e não é
  apresentada como custo.

## Como rodar

Linux/macOS (teste local):

```bash
./start-local.sh            # http://127.0.0.1:8123
```

Windows Server 2025 (VM Azure, caminho padrão `F:\PandoraAstra` com o repo em `F:\PandoraAstra\repo`):

```powershell
.\infrastructure\windows\Install-Pandora.ps1   # venv + dependências (1ª vez)
.\infrastructure\windows\Start-Pandora.ps1     # idempotente
.\infrastructure\windows\Status-Pandora.ps1
.\infrastructure\windows\Stop-Pandora.ps1
```

## Configuração (variáveis de ambiente)

Veja `.env.example`. Principais: `PANDORA_HOST`, `PANDORA_PORT` (8123),
`PANDORA_DATA_DIR`, `PANDORA_STORAGE_DIR`, `PANDORA_MAX_UPLOAD_MB`,
`AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`, `AZURE_OPENAI_API_KEY`
**ou** `AZURE_USE_MANAGED_IDENTITY=1`, `MERCADOPAGO_ACCESS_TOKEN`,
`STRIPE_SECRET_KEY`. **Nenhum segredo no código ou no repositório.**

## Testes

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests/ -q
```

## Estrutura

```
app/            backend FastAPI (config, db, security, routers, services)
frontend/       SPA estática (HTML/CSS/JS vanilla, sem build step)
infrastructure/ scripts PowerShell para Windows
tests/          pytest (TestClient)
```
