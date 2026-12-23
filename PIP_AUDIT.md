# pip-audit + lockfile — Pandora Astra (2026-12-23)

## Lockfile

`requirements.lock.txt`: 28 pacotes (diretos + transitivos) com versões
exatas e hashes SHA-256 dos wheels Linux x86_64 e Windows amd64
(cp312). Instalação reproduzível:
`pip install --require-hashes -r requirements.lock.txt`
(uvloop só no Linux, com marcador de plataforma).

## Auditoria (pip-audit, antes → depois)

Antes (fastapi 0.115.12/starlette 0.46.2, Pillow 12.3.0,
cryptography 46.0.3): vulnerabilidades conhecidas em **starlette**
(7 avisos, correções até 1.3.1), **Pillow** (dezenas de CVEs, correção
13.0.0) e **cryptography** (6 avisos, correções até 50.0.0).

Atualizações aplicadas em `requirements.txt` e provadas pela suíte
completa verde no ambiente novo:
fastapi 0.115.12→0.168.4 (starlette 1.11.2), uvicorn 0.34.3→0.58.0,
pydantic 2.11.7→2.14.4, httpx 0.28.1→0.29.0, Pillow 12.3.0→13.0.0,
cryptography 46.0.3→51.0.1. python-multipart segue 0.0.37.

Depois: **1 vulnerabilidade conhecida restante** — Pillow 13.0.0
CVE-2026-137940, **sem versão corrigida publicada** na data da
auditoria. Mitigação: uploads de imagem validados por extensão/tamanho
e processados isolados; atualizar assim que sair a correção e rodar
`pip-audit -r requirements.lock.txt` a cada deploy.
