[English](README.md) · [Português (Brasil)](README.pt-BR.md)

<p align="center"><img src="frontend/assets/logo.svg" alt="Pandora Astra logo" width="96"></p>

# Pandora Astra

**A self-hosted AI creation platform you can run on your own machine — chat, projects, documents, media and automation in one FastAPI + PWA codebase, with a ready-made Windows desktop build pipeline.**

Created by **David Ferreira Magalhães** (Brazil). This repository is a portfolio / starting-point codebase for other developers: clone it, run the shell locally in one command, plug in your own AI provider key, and build on top of it.

<!-- Demo screenshot/GIF: see docs/demo-placeholder.md — a real capture is pending homologation; no fake image is shown here. -->

> **Honest status:** prepared for homologation (visual approval by the author is pending). The hosted demo that used to run at `astra.lamayoai.com` is offline since 2026-12-26 (the Azure subscription behind it was disabled), so there is no live demo link today — run it locally instead, it takes one command.

## What it does

- **Accounts & workspaces** — sign-up/login/logout (PBKDF2, HttpOnly cookie, revocable sessions), first account becomes OWNER, per-user data isolation, automatic workspace per user.
- **AI chat** — persistent conversations with streaming (SSE) against the **Azure OpenAI Responses API**, configured by environment variables. Without a provider configured it says so honestly ("AI not configured") and never fakes a reply.
- **Projects & editor** — create/list/open/delete projects, file editor with line numbers, uploads with configurable limits, real ZIP export.
- **Creation modules** — routers/services/workers for images, voice, music, design, office documents, research, automations, flow editor, 3D studio and more (`app/routers/`, `app/services/`, `app/image_worker.py`, `app/voice_worker.py`).
- **Plans, quotas & billing scaffolding** — per-user/per-plan quotas enforced in the backend with a usage ledger; Mercado Pago / Stripe adapters exist but only act when environment + approved prices are configured.
- **Operations built in** — `/health/live`, `/health/ready`, OpenAPI at `/docs`, sanitized JSON logs, observability metrics, a resource "governor" with adaptive queues, and external alerts.
- **Tests** — 41 test files under `tests/` (43 files total), including executable/installer tests.

## Run it in one command (local shell, no key needed)

```bash
git clone https://github.com/keday49c/pandora-astra.git
cd pandora-astra
./start-local.sh
# → http://127.0.0.1:8123
```

`start-local.sh` creates `.venv`, installs `requirements.txt` (7 light dependencies) and starts Uvicorn on `127.0.0.1:8123`. Sign-up, projects, conversations and the editor work with **no API key at all**.

### Enabling the AI chat (your own key)

The AI chat needs **your own Azure OpenAI resource** — there is no shared/demo key in this repo. Copy `.env.example` to `.env` and set at minimum:

```bash
AZURE_OPENAI_ENDPOINT=https://<your-resource>.openai.azure.com
AZURE_OPENAI_DEPLOYMENT=<your-deployment-name>
AZURE_OPENAI_API_KEY=<your-key>
```

Optional integrations (image deployment, web search, Google OAuth, Mercado Pago, Stripe, Grok, Claude Opus) are listed in `.env.example` (~40 variables) and stay off until configured.

## Where it runs

| Target | How |
|---|---|
| **Local (Linux/macOS)** | `./start-local.sh` → `http://127.0.0.1:8123` |
| **Local (Windows)** | `infrastructure/windows/Start-Pandora.ps1` |
| **Server** | Any host that runs Python + Uvicorn (`uvicorn app.main:app`); put it behind your reverse proxy of choice |
| **Windows desktop app** | PyInstaller onedir build + Inno Setup installer — see below |

## Windows executable / installer

> **Status:** there is no ready-to-download installer yet — no Release has been published. The first release will be published here after the first build (the build factory below is already in place; you can also build it yourself on Windows with the script). Until then, run it from source as shown above.

The full factory is in `infrastructure/windows/`:

- `pandora-astra.spec` — PyInstaller spec (onedir, bundles `frontend/`, entry `desktop_launcher.py`)
- `pandora-astra.iss` — Inno Setup script (per-user install, no admin; user data in `%LOCALAPPDATA%\PandoraAstra\data`, kept on uninstall)
- `build-installer.ps1` — reproducible build: venv + pinned PyInstaller, generated icon, smoke test (`/health/live`), installer (or installable ZIP if Inno Setup is absent), `release-manifest.json` + SHA-256 file

```powershell
.\infrastructure\windows\build-installer.ps1
# → dist\windows\PandoraAstra-Setup-<version>.exe (+ .sha256)
```

A GitHub Actions workflow (`.github/workflows/build-windows.yml`, `windows-latest`, manual dispatch or `v*` tags) builds the same installer and publishes it as a GitHub Release with its SHA-256. **Note:** the installer is not code-signed, so Windows SmartScreen may warn on first run — verify the published SHA-256. And as above: the executable is the shell; AI chat still needs your own Azure OpenAI key.

## Architecture

```
app/
  main.py            FastAPI app, health endpoints, version
  config.py db.py security.py deps.py
  routers/           30 API routers (auth, conversations, projects, images,
                     voice/media, billing, admin, builder, flow, studio3d, …)
  services/          business logic (ai, quotas, billing, governor,
                     observability, quality/secret-scanning, …)
  image_worker.py voice_worker.py
frontend/            own HTML/CSS/JS PWA (service worker, i18n, voice mode,
                     canvas editor, 3D studio, download page)
infrastructure/windows/  PyInstaller + Inno Setup desktop build
tests/               41 test files
```

## Stack

Python · FastAPI · Uvicorn · Pydantic · httpx · Pillow · cryptography · vanilla JS PWA · PyInstaller · Inno Setup · Azure OpenAI (Responses API, bring your own key)

## Author

**David Ferreira Magalhães** — programmer, developer and creator (São Gonçalo, Rio de Janeiro, Brazil). Pandora Astra is one of his portfolio projects, published as a starting point for other developers.

## License

[MIT](LICENSE) © 2026 David Ferreira Magalhães. Use it, fork it, build on it — keep the copyright notice.
