# Status — Pandora Astra

Atualizado em 2026-12-23 (v0.6.1, fechamento da auditoria; deploy na VM é frente separada). Produção:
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

Testes: suíte completa `pytest` verde na integração (274) + suíte de
fechamento `tests/test_pendencias_fechamento.py` (prova real das
ferramentas, cotas atômicas sob concorrência, nenhum `coming_soon`/
"em breve" em app/frontend).

## v0.6.1 — fechamento das pendências da auditoria

- Cotas atômicas (reserva sob lock) em TODOS os serviços cobrados:
  chat, Builder, imagem (teto próprio GPU), vídeo/voz/transcrição,
  Flow, pesquisa, música, exportações 3D/Office/Design (Office/Design
  com teto 10× o diário do plano), convites, executável, automações,
  IA local e extensões; reembolso em falha.
- Governor governa jobs pesados: slot adaptativo em imagem (render),
  vídeo ffmpeg e build de executável (media); semáforo acompanha o
  teto medido quando ocioso.
- Melhoria automática (§73): plano priorizado a partir do Quality
  Engine com ganho estimado e score projetado (API + UI); alertas de
  observabilidade internos (taxa 5xx, p95, erros recentes) no painel
  do OWNER; status de backup criptografado (OWNER, sem segredo).
- UI dos Estúdios completa: instalar/ativar/remover extensões, chat
  com IA local, avaliar projeto/plano de melhoria/performance/
  alertas/backup, preferências de notificação e onboarding de
  primeiro acesso na home.
- IA local: cliente HTTP sem proxy do ambiente (local-only de
  verdade; proxy malformado derrubava a chamada).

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
3. Editor visual de flows; marketplace público de extensões.
4. Alertas externos (e-mail/webhook, canal do David), instalador.
5. CNPJ/razão social/endereço nos termos (David fornece, nunca inventar),
   ativação do MFA pelo David, destino externo do backup agendado,
   1ª transação real controlada (David autoriza o valor), homologação
   visual do David por tela.
