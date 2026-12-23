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
