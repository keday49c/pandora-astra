# Status — Pandora Astra

Atualizado em 2026-12-23 (integração v0.6.0). Produção:
https://astra.lamayoai.com — VM Azure `vm-a10-david`, `F:\PandoraAstra`,
bind `127.0.0.1:8810` atrás do Caddy existente. Gaia e Shezeni são
projetos separados e intocados por este deploy.

## v0.6.0 — integração sem "em breve"

Todos os routers antes mortos/WIP estão ligados no `app/main.py`:
images (SDXL local), office (+ biblioteca de prompts), media (voz/vídeo/
transcrição), flow, design (Canvas/brand kit), executable (.exe/.apk),
music (procedural), notifications (+ PWA) e studio3d (+ colaboração).
Lifespan retoma jobs de imagem/vídeo/flow/executável; o agendador roda
automações e `run_due_flows`. PWA: `/manifest.webmanifest`, `/sw.js`,
`/offline.html` (isentos do modo manutenção).

`GET /api/v1/capabilities` reflete o estado real: `available`/
`unavailable` com motivo e etapa — nenhum `coming_soon`. Imagem depende
do modelo SDXL + python torch na VM; vídeo de ffmpeg; executável
Windows de PyInstaller na VM, Android da toolchain, macOS indisponível
sem Mac (motivo explícito). Transcrição indisponível até whisper local
ser instalado/provado (503 honesto, sem cobrar cota).

Frontend: painel **Estúdios** (imagem, vídeo, voz/transcrição, Canvas,
música, Estúdio 3D, pesquisa, Flow, prompts, Office) com polling e
download reais; sino de notificações com contador; tela do projeto com
seletor de executável Windows/Android/macOS (motivo visível), progresso,
download com hash e download por arquivo; artefatos com exportação
Office (DOCX/XLSX/PPTX/PDF/CSV).

Modos do chat (Flash/Economy/Balanced/Pro/Ultra/Auto) com
`reasoning.effort` real provado no deployment `gpt-6.3-astra`
(low/medium/high/xhigh/max). Builder interno usa teto ultra (16.384
tokens, inclui reasoning) com effort **xhigh** via parâmetro próprio —
decisão registrada para o JSON de arquivos caber no teto; o modo Ultra
do chat segue `max`.

Testes: suíte completa `pytest` verde (215 testes) na integração.

## Preços e billing

Preços aprovados pelo David em 2026-12-23: Starter R$19,90 / Creator
R$49,90 / Pro R$99,90 / Ultra R$199,90 / Business R$499,90 por mês
(EN US$4,90/9,90/19,90/39,90/99,90), plano Free limitado. Mercado Pago
BRL real com webhook de produção validado (v0.4.3); nenhuma cobrança
real feita nesta integração. Cotas por usuário/plano backend-enforced
em todos os serviços, com ledger e reembolso em falha.

## Fila restante (honesta, com etapa)

1. Transcrição: instalar/provar whisper local na VM.
2. APK: toolchain Android (JDK 17 + SDK) na VM, se o David aprovar o
   espaço; .app macOS: exige Mac — indisponível até lá.
3. Multi-workspace, editor visual de flows, command palette (⌘K).
4. IA local (LLM na VM), extensões/marketplace.
5. Quality/performance lab, melhoria automática, observabilidade
   (OTel/alertas), backup de produto com restore testado, instalador.
6. CNPJ/razão social/endereço nos termos (David fornece, nunca inventar),
   MFA do OWNER, 1ª transação real controlada (David autoriza o valor),
   homologação visual do David por tela.
