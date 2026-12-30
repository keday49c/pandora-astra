[English](README.md) · [Português (Brasil)](README.pt-BR.md)

<p align="center"><img src="frontend/assets/logo.svg" alt="Logo Pandora Astra" width="96"></p>

# Pandora Astra

**Uma plataforma de criação com IA que você roda na sua própria máquina — chat, projetos, documentos, mídia e automação em um único código FastAPI + PWA, com pipeline pronto de aplicativo desktop Windows.**

Criado por **David Ferreira Magalhães** (Brasil). Este repositório é portfólio e pontapé inicial para outros programadores: clone, rode a casca localmente com um comando, conecte a sua própria chave de IA e construa em cima.

<!-- Screenshot/GIF de demonstração: veja docs/demo-placeholder.md — captura real pendente de homologação; nenhuma imagem falsa é exibida aqui. -->

> **Estado honesto:** preparado para homologação (aprovação visual do autor pendente). A demonstração hospedada que rodava em `astra.lamayoai.com` está fora do ar desde 26/12/2026 (a assinatura Azure por trás dela foi desabilitada), então hoje não há link de demo ao vivo — rode localmente, é um comando só.

## O que faz

- **Contas e workspaces** — cadastro/login/logout (PBKDF2, cookie HttpOnly, sessão revogável), 1º cadastro vira OWNER, isolamento total de dados entre usuários, workspace automático por usuário.
- **Chat com IA** — conversas persistentes com streaming (SSE) contra a **Azure OpenAI Responses API**, configurável por variáveis de ambiente. Sem provedor configurado, avisa honestamente ("IA não configurada") e nunca simula resposta.
- **Projetos e editor** — criar/listar/abrir/excluir projetos, editor de arquivos com números de linha, upload com limite configurável, exportação ZIP real.
- **Módulos de criação** — routers/services/workers de imagem, voz, música, design, documentos office, pesquisa, automações, editor de fluxo, estúdio 3D e mais (`app/routers/`, `app/services/`, `app/image_worker.py`, `app/voice_worker.py`).
- **Planos, cotas e base de cobrança** — cotas por usuário/plano aplicadas no backend com ledger de consumo; adaptadores Mercado Pago / Stripe existem, mas só agem com ambiente + preços aprovados configurados.
- **Operação embutida** — `/health/live`, `/health/ready`, OpenAPI em `/docs`, logs JSON sanitizados, métricas de observabilidade, "governor" de recursos com filas adaptativas e alertas externos.
- **Testes** — 41 arquivos de teste em `tests/` (43 arquivos no total), incluindo testes de executável/instalador.

## Rode com um comando (casca local, sem chave)

```bash
git clone https://github.com/keday49c/pandora-astra.git
cd pandora-astra
./start-local.sh
# → http://127.0.0.1:8123
```

O `start-local.sh` cria a `.venv`, instala o `requirements.txt` (7 dependências leves) e sobe o Uvicorn em `127.0.0.1:8123`. Cadastro, projetos, conversas e editor funcionam **sem chave nenhuma**.

### Ativando o chat de IA (sua própria chave)

O chat de IA exige **o seu próprio recurso Azure OpenAI** — não há chave compartilhada/de demonstração neste repo. Copie `.env.example` para `.env` e defina no mínimo:

```bash
AZURE_OPENAI_ENDPOINT=https://<seu-recurso>.openai.azure.com
AZURE_OPENAI_DEPLOYMENT=<nome-do-seu-deployment>
AZURE_OPENAI_API_KEY=<sua-chave>
```

Integrações opcionais (deployment de imagem, busca web, Google OAuth, Mercado Pago, Stripe, Grok, Claude Opus) estão listadas no `.env.example` (~40 variáveis) e ficam desligadas até serem configuradas.

## Onde roda

| Destino | Como |
|---|---|
| **Local (Linux/macOS)** | `./start-local.sh` → `http://127.0.0.1:8123` |
| **Local (Windows)** | `infrastructure/windows/Start-Pandora.ps1` |
| **Servidor** | Qualquer host com Python + Uvicorn (`uvicorn app.main:app`), atrás do proxy reverso da sua escolha |
| **Aplicativo desktop Windows** | Build PyInstaller onedir + instalador Inno Setup — veja abaixo |

## Executável / instalador Windows

> **Status:** ainda não há instalador pronto para baixar — nenhuma Release foi publicada. A primeira release será publicada aqui após o primeiro build (a fábrica abaixo já está pronta; você também pode gerar no seu Windows com o script). Até lá, rode a partir do código-fonte como mostrado acima.

A fábrica completa está em `infrastructure/windows/`:

- `pandora-astra.spec` — spec do PyInstaller (onedir, empacota `frontend/`, entrada `desktop_launcher.py`)
- `pandora-astra.iss` — script Inno Setup (instalação por usuário, sem administrador; dados em `%LOCALAPPDATA%\PandoraAstra\data`, preservados na desinstalação)
- `build-installer.ps1` — build reproduzível: venv + PyInstaller fixado, ícone gerado, smoke test (`/health/live`), instalador (ou ZIP instalável se o Inno Setup não existir), `release-manifest.json` + arquivo SHA-256

```powershell
.\infrastructure\windows\build-installer.ps1
# → dist\windows\PandoraAstra-Setup-<versão>.exe (+ .sha256)
```

Um workflow do GitHub Actions (`.github/workflows/build-windows.yml`, `windows-latest`, disparo manual ou tags `v*`) gera o mesmo instalador e publica como GitHub Release com o SHA-256. **Atenção:** o instalador não tem assinatura de código, então o Windows SmartScreen pode avisar na primeira abertura — confira o SHA-256 publicado. E como acima: o executável é a casca; o chat de IA continua exigindo a sua própria chave Azure OpenAI.

## Arquitetura

```
app/
  main.py            app FastAPI, endpoints de saúde, versão
  config.py db.py security.py deps.py
  routers/           30 routers de API (auth, conversas, projetos, imagens,
                     voz/mídia, billing, admin, builder, flow, studio3d, …)
  services/          lógica de negócio (ai, quotas, billing, governor,
                     observability, quality/scanner de segredos, …)
  image_worker.py voice_worker.py
frontend/            PWA próprio HTML/CSS/JS (service worker, i18n, modo voz,
                     editor canvas, estúdio 3D, página de download)
infrastructure/windows/  build desktop PyInstaller + Inno Setup
tests/               41 arquivos de teste
```

## Stack

Python · FastAPI · Uvicorn · Pydantic · httpx · Pillow · cryptography · PWA em JS puro · PyInstaller · Inno Setup · Azure OpenAI (Responses API, traga sua própria chave)

## Autor

**David Ferreira Magalhães** — programador, desenvolvedor e idealizador (São Gonçalo, Rio de Janeiro, Brasil). Pandora Astra é um dos projetos de portfólio dele, publicado como pontapé inicial para outros programadores.

## Licença

[MIT](LICENSE) © 2026 David Ferreira Magalhães. Use, faça fork, construa em cima — mantenha o aviso de copyright.
