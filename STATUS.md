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
sem Mac (motivo explícito). Transcrição local ligada e provada em
produção em 2026-12-23: whisper.cpp CPU x64 (b5907) + modelo
`ggml-small-q5_1.bin` (190.085.487 bytes) em
`F:\PandoraAstra\toolchain\whisper` (descoberta automática + env
`PANDORA_WHISPER_PATH`/`PANDORA_WHISPER_MODEL`); áudio TTS SAPI de
8,043 s transcrito em ~3 s com o texto exato. Toolchain Android
provada no mesmo dia: Temurin JDK 17.0.14+7 + Android SDK
`platforms;android-34`/`build-tools;34.0.0` em
`F:\PandoraAstra\toolchain` — APK WebView assinado (debug) gerado
pelo serviço, baixado e conferido por SHA-256. Toolchain total após
remover os zips instaladores: 926.709.679 bytes. Sem toolchain, os
dois serviços seguem respondendo 503 honesto antes de cobrar cota.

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

## Observabilidade, governor e alertas (repo, sem deploy nesta frente)

Governor com chamadores reais nos jobs/serviços pesados (chat/IA,
Builder, imagem, vídeo/TTS/transcrição, executável, música, Office,
design, 3D, pesquisa, Quality), filas adaptativas com espera/timeout
visíveis no Admin e sem trava global (cotas intactas). Painel Admin
mostra métricas/latências/erros recentes reais, health detalhado
OWNER (`/api/v1/admin/health/detailed`) e alertas. Alertas críticos
(erro repetido, job falhando, disco/GPU/RAM) são registrados em
`system_alerts`, deduplicados por causa (cooldown 1h) e enviados para
usaesuporte@gmail.com pela rota Azure Email existente, com status
honesto sent/failed/not_configured e sem segredo no e-mail; avaliação
a cada minuto pelo agendador e sob demanda no Admin. Ledger: tokens
reais, custo monetário **não estimado** — preço oficial do GPT-6.3
ainda não publicado; conversão seria só estimativa sem base oficial.

## Preços e billing

Preços aprovados pelo David em 2026-12-23: Starter R$19,90 / Creator
R$49,90 / Pro R$99,90 / Ultra R$199,90 / Business R$499,90 por mês
(EN US$4,90/9,90/19,90/39,90/99,90), plano Free limitado. Mercado Pago
BRL real com webhook de produção validado (v0.4.3); nenhuma cobrança
real feita nesta integração. Cotas por usuário/plano backend-enforced
em todos os serviços, com ledger e reembolso em falha.

## Fila restante (honesta, com etapa)

1. .app macOS: exige Mac — indisponível até lá (motivo explícito na
   API/UI; nunca PWA/ZIP disfarçado). Transcrição whisper e APK
   Android: instalados e provados em produção em 2026-12-23.
2. Editor visual de flows; marketplace público de extensões.
3. Instalador. (Alertas externos por e-mail implementados no repo —
   registro deduplicado + usaesuporte@gmail.com via Azure Email,
   status sent/failed/not_configured; deploy é frente separada.)
4. CNPJ/razão social/endereço nos termos (David fornece, nunca inventar),
   ativação do MFA pelo David, destino externo do backup agendado,
   1ª transação real controlada (David autoriza o valor), homologação
   visual do David por tela.

## v0.7.1 — Baixar para Windows na lateral (2026-12-23)
- Item visível “Baixar para Windows” no menu lateral (desktop e menu mobile), levando a /baixar.

## v0.7.0 — flows visual, marketplace, alertas, instalador (2026-12-23)
Editor visual de flows (arrastar-soltar, nós/conexões, salvar/executar,
cotas), marketplace declarativo de extensões/agentes (13 itens,
instalar/remover por usuário, cotas por plano), alertas externos +
observabilidade no Admin, Governor slot() com chamadores reais sem
trava global, ledger de custos sem preço oficial GPT-6.3 (não
estimado), instalador Windows (build na VM, página /baixar com
SHA-256). Modo visitante, Free/pago só após pagamento confirmado,
admin OWNER davidcruner@gmail.com. Pendente David: homologação
visual, MFA, 1ª transação real.

## v0.7.3 — botões do chat, sandbox interno, OpenHands (2026-12-24)
Chat: gostei/não gostei com motivo (painel admin de qualidade), copiar,
compartilhar, ouvir (TTS com cota), regenerar, editar e reenviar, parar
(parcial salvo, job cancelled); visitante com copiar/compartilhar/parar.
Sandbox: leitura de link público no chat com anti-SSRF completo e fonte
citada (visitante com teto próprio) + execução isolada de Python com
cota/rate por plano (detalhe em SANDBOX.md). OpenHands: painel próprio
com sessões/chat, arquivos/árvore, preview isolado, ZIP, checkpoint +
edição por prompt, terminal somente leitura, seletor de executável
(.exe/.apk; .app exige Mac) sobre o motor/cota do Builder. OWNER com
entitlement Business sem cobrança/assinatura falsa; usuário comum segue
o plano pago confirmado. Login com Google preparado (honesto sem
credencial OAuth) e modo voz/câmera/anexos integrados.
