# Status — Pandora Astra

Atualizado em 2026-12-23. **No ar em https://astra.lamayoai.com** (HTTPS válido,
`/` 200, `/health/live` e `/health/ready` 200 de fora).

## Produção (provado em 2026-12-23)

- VM Azure `vm-a10-david`, `F:\PandoraAstra`, bind `127.0.0.1:8810` atrás do
  Caddy existente (bloco aditivo `astra.lamayoai.com` → 8810, backup
  `Caddyfile.bak-20261223-110619`, reload sem reiniciar o processo;
  shezeni.com intacto 307/200, Gaia intacta).
- Tarefa agendada `PandoraAstraDavid` (SYSTEM, AtStartup) + watchdog no
  `run-pandora.ps1`: kill → health 200 em 15s provado. Ressalva registrada:
  o RestartCount sozinho não religou — quem religa é o watchdog.
- Banco de produção vazio provado (0 usuários): o 1º cadastro será o OWNER
  do David — pendente ele se cadastrar e homologar visualmente. Smoke foi
  feito em banco de teste separado (já removido): register/me/projeto/
  arquivo/conversa/usage ok.
- DNS: `astra.lamayoai.com` A `40.117.141.103` TTL 300 criado (zona
  `lamayoai.com` 16→17 registros, diff 1 novo/0 alterados/0 removidos,
  INSYNC, backup `~/workspace/pandora-astra/dns-backup-20261223T134210Z.json`;
  gaia/SPF/DMARC/NS intactos provados por DoH Google+Cloudflare).
  Custo novo: R$0.
- Repo: https://github.com/keday49c/pandora-astra **privado**, `main` commit
  `65ca6cf` (SHA idêntico ao local), 39 arquivos, scan de segredos limpo.

## IA real (provada em 2026-12-23)

- GPT-6.3 Astra, deployment `gpt-6.3-astra` em `pandora-astra-australiaeast`,
  via identidade gerenciada da VM (sem chave; nenhuma chave Gaia/Shezeni).
- `/providers/validate` 200; 1 chamada SSE respondeu "OK" em 2,2s, persistida
  + ledger. Custo: fração de centavo (preço oficial ainda não publicado).
- Gap conhecido: o adaptador ainda não captura usage/tokens da resposta
  (correção na v0.3, em construção).

## Pronto e testado (pytest, 14 testes passando na v0.1+v0.2)

- Auth completa (cadastro/login/logout, 1º usuário OWNER, workspace automático).
- Isolamento entre usuários (projetos/conversas/ZIP de outro usuário = 404).
- Projetos + arquivos + editor + upload (limite/duplicado) + ZIP real.
- Conversas persistentes após relogar; mensagem salva mesmo sem IA configurada.
- Chat SSE + ledger + cota diária bloqueando com 429 (provedor substituído
  **somente no teste**, dublê rotulado; em produção a IA real já respondeu,
  ver acima).
- Planos, billing desabilitado com erro claro, consumo real, jobs reais.
- Health live/ready, frontend servido, OpenAPI.

## Preços e billing (não ativado)

- Preços **propostos, não aprovados** pelo David: Starter R$19,90 /
  Creator R$49,90 / Pro R$99,90 / Ultra R$199,90 / Business R$499,90.
- Billing Mercado Pago/Stripe desabilitado, `prices_active: false`. Não ativar.

## Em construção / próximas etapas

- **v0.3 Creator** + restos da v0.2 (artefatos, checkpoints, histórico,
  anexos no chat, memória, modos, captura de usage/tokens) — **em
  construção**, ainda não pronto nem no ar.
- Depois: v0.4 Builder, conforme o plano
  `~/workspace/pandora-astra/PLANO-PANDORA-ASTRA-20261223.txt`.
- Imagem, vídeo, jogo, automação, agentes, colaboração, PWA — versões
  seguintes do plano (marcado "em breve" na UI).

## Pendências do David

- Cadastrar-se (1º cadastro = OWNER) em https://astra.lamayoai.com.
- Homologação visual.
- Aprovar (ou ajustar) os preços propostos.
- Credenciais próprias MP/Stripe quando for ativar o billing.

## Atualização 2026-12-23 13:00 -03 — login/reset v0.2.2 + Governor

- Bug do reset: CSS `.auth-view{display:flex}` anulava o atributo `hidden`
  (sem regra `[hidden]`), empilhando auth e reset; David interagiu na tela
  de auth e o autofill criou conta acidental (neutralizada: senha aleatória
  + sessões apagadas; OWNER intacto, token antigo não consumido).
- v0.2.2 NO AR: login `/entrar`, cadastro `/cadastro`, recuperação
  `/recuperar-senha` e redefinição `/redefinir-senha` em telas separadas,
  sem abas; `[hidden]{display:none!important}`; `Cache-Control: no-store`
  na SPA; timeout de 20s no fetch. Provas: 22/22 testes locais, 21/21 em
  instância isolada na VM (fluxo completo do reset), health externo 0.2.2,
  Shezeni 200. Branch `fix/login-reset-20261223` pushada (15d2c68), sem merge.
- Novo link de redefinição do OWNER gerado (uso único, check 200 sem
  consumir); aguardando David entrar e homologar para subir a v0.3.
- Resource Governor (v0.3, local): medição real CPU/RAM/GPU/disco/filas,
  tetos adaptativos por tipo de tarefa, painel admin OWNER em
  Configurações, endpoint `/api/v1/admin/resources`. Baseline medido na VM:
  18 lógicos/10 núcleos, RAM 879,9 GB (845 livres), GPU A10-24Q 24.512 MiB
  (1.979 usados, 2%), F: 1.974 GB livres, app ~52 MB RAM. Suíte v0.3: 40/40.

## Atualização 2026-12-23 ~14:00 -03 — v0.4.0 NO AR

- Deploy v0.4 concluído: health interno e externo `0.4.0`, `/`, `/entrar`,
  `/cadastro` 200 de fora; `/planos` responde 404 (não é rota da SPA — planos
  ficam na UI e em `/api/v1/billing/plans`, 200, preços aprovados pelo David
  em 2026-12-23 13:27 -03, `prices_active: true`). Commit `fb256dc` na
  `main` do repo privado (SHA idêntico local/remoto, fast-forward, 52
  arquivos, scan de segredos limpo; pytest local 64/64, `node --check` OK).
  Requirements inalterado — nenhuma dependência instalada na VM.
- Backup pré-deploy em `F:\PandoraAstra\backups\pre-v040-20261223-135551`
  (repo v0.2.2 sem `.venv`, data/banco+storage, `.env`, `run-pandora.ps1` e
  cópia consistente do banco via sqlite3 backup; 45 arquivos, 969.264 bytes
  antes do swap). Banco/sessões preservados: 4 usuários e 3 sessões antes e
  depois (David seguiu logado, usando durante o deploy).
- `PANDORA_BILLING_RECONCILE_TOKEN` gerado na própria VM e gravado só no
  `F:\PandoraAstra\.env` (fora do repo; valor nunca reportado). Cron de
  reconciliação NÃO criado nesta etapa — decisão do pai. Webhook Stripe segue
  bloqueado pelo limite de 16 endpoints da conta e Mercado Pago aguarda
  aplicação própria do David; nada de outros projetos foi apagado/criado.
- Prova ponta a ponta pós-deploy com usuário temporário (removido ao final;
  conta do David intacta): capabilities 200 (IA configurada, deployment
  `gpt-6.3-astra`; chat/programming/site/game/document/automation
  available, image/executable/video coming_soon), Builder `kind=code` 201
  via IA real em 76,8s (4 arquivos, 22.514 bytes, usage 399/7.462 tokens),
  preview 200, ZIP 200 íntegro (7.960 bytes, 4 arquivos), chat de identidade
  respondeu "Sou a Pandora Astra, a plataforma do David, e rodo no modelo
  GPT-6.3 Astra via Microsoft Azure.", checkout Stripe starter 200 com URL
  `buy.stripe.com` (não aberta/paga). Usuários/projetos de teste limpos
  (voltou a 4 usuários/3 sessões).
- Ressalvas: (1) a geração do Builder leva ~77s e a chamada externa via
  proxy caiu por timeout embora o servidor tenha concluído com 201 — a prova
  completa foi feita via localhost na VM; avaliar job assíncrono/streaming
  de progresso. (2) Durante o restart, o kill por padrão `uvicorn app.main`
  atingiu também o uvicorn da Shezeni (porta 8790); Shezeni ficou 502 por
  poucos minutos e foi restaurada pela tarefa `Operacao24x7David` (200
  confirmado). Gaia não foi tocada (200). Próximos deploys devem matar só o
  processo da porta 8810.
- Pendente: homologação visual do David da v0.4; cron de reconciliação;
  webhook Stripe (limite de endpoints) e aplicação MP própria.

## Atualização 2026-12-23 ~14:45 -03 — v0.4.1 NO AR (Builder assíncrono + reconciliação)

- Builder assíncrono: POST /builder/generate e /edit respondem 202 em
  ~0,4s com job persistido; progresso por marcos reais (0 fila, 10
  preparando, 20 gerando, 80 validando, 90 gravando, 100 concluído),
  polling GET /builder/jobs/{id}, SSE /builder/jobs/{id}/stream, lista
  /builder/jobs; frontend com barra de progresso (etapa + %). Cota
  reservada ao enfileirar e reembolsada uma única vez em falha
  (builder_generation_refund); restart retoma queued e encerra running
  órfão com reembolso. Builder usa modo ultra (16k) e retenta enxuto se
  o JSON truncar (pro/8k truncava e caía no template).
- Provas: pytest 71/71 local; deploy com backup
  F:\PandoraAstra\backups\pre-v041-20261223-141955, hash do pacote
  conferido, kill só do PID da porta 8810, health externo 0.4.1,
  usuários/sessões 4/3 preservados, Shezeni 200, Gaia 200. Ponta a ponta
  externo com usuário temporário (removido depois): 202 em 0,41s,
  job running 20% → completed 100% em 92,7s, source=ai
  gpt-6.3-astra, usage 378/8.555 tokens, 4 arquivos, preview 200,
  ZIP íntegro. Repo privado main d56ddbd (54 arquivos).
- Reconciliação: endpoint GET /billing/reconcile/state (token/OWNER) +
  script infrastructure/windows/Reconcile-Apply.ps1 (-CheckOnly/-State/
  -PayloadFile; token lido do .env da VM, nunca sai dela). Prova na VM:
  "OK token aceito; assinaturas conhecidas=0 eventos pendentes=0".
  Cron Muse pandora-astra-assinaturas-reconciliacao-15min criado
  (15 min, próximo ~15:01 -03) e execução de prova disparada; reporta
  só mudança real. MP segue aguardando aplicação própria do David;
  Stripe webhook: leitura mostrou 12 endpoints live (não 16) — tentar
  criar sem apagar nada; candidatos disabled listados no relatório.
- Imagem: SDXL local na A10 PROVADO (F:\PandoraAstra\image-probe,
  1024x1024, load 7,3s + geração 9,4s, pico VRAM 10,73 GB, custo
  marginal ~R$0); Azure sem deployment de imagem (FLUX/DALL·E
  ~R$0,23-0,25/img exigiriam gasto novo). Botão segue "em breve" até
  David mandar ativar a via local. Cron de prova executou com sucesso:
  0 assinaturas no app e 0 nos preços Astra no Stripe, nada aplicado.

## Atualização 2026-12-23 ~16:40 -03 — MP BRL real + Free + webhook produção (v0.4.3)

- Mercado Pago aplicação própria "Pandora Astra" (ID público
  7320665855057893): 5 planos de assinatura BRL ativos criados via API
  (Starter R$19,90 22accff9e91a46b29d2ddb645455594e, Creator R$49,90
  a1fe1190e87a46c4a2473ef910e01c53, Pro R$99,90
  cbe1e9d8d703468f9bc1400c864d7e38, Ultra R$199,90
  c67b7dbcec324f72a1170cbda73bc8f7, Business R$499,90
  db419220908d46a2806ee20ebb553665; back_url /planos). Checkout BRL =
  init_point público, SEM token na VM (Access Token só no cofre Muse,
  conector custom.mercadopago-pandora-astra). Cron de reconciliação
  15 min estendido para MP via conector (só os 5 planos Astra;
  authorized libera, cancelled/paused rebaixa, pending não libera).
- Plano FREE R$0 (ordem do David): cadastro novo nasce Free, cota de
  teste 5 mensagens IA/dia, 1 projeto, 20 MB. Cotas pagas: Starter
  20/3/100MB, Creator 100/15/1GB, Pro 300/50/5GB, Ultra 1000/200/25GB,
  Business 3000/1000/100GB. REGRA: só libera quando pagar — plano pago
  só após confirmação por API (MP/Stripe); clique/checkout/webhook sem
  confirmação não libera nada. Migração: todos os usuários sem
  assinatura paga confirmada foram para Free (OWNER id 1 = Free,
  papel administrativo mantido), 0 assinaturas, projetos intactos.
- Webhook MP só produção: chave secreta entregue do cofre
  (custom.mercadopago-pandora-astra-webhook) ao endpoint admin do app e
  gravada no .env da VM sem passar pelo chat/log; validação de
  assinatura ativa e persistente após restart (só porta 8810);
  assinatura inválida = 400 provado. Webhook é dica: entitlement só
  após confirmação API/reconciliação.
- Deploy v0.4.3 com backup pre-v043-20261223-164019, hash conferido,
  health externo 0.4.3, /planos 200, billing plans MP configurado,
  checkout Creator BRL 200 com init_point correto, página MP de
  assinatura abre, reconciliação MP executou com 0 assinaturas Astra,
  Shezeni/Gaia 200, nenhuma cobrança.

## Atualização 2026-12-23 ~16:50 -03 — v0.5.0 suporte, termos, admin, reclamações e perfil

- Suporte oficial **usaesuporte@gmail.com** (correção do David; nenhuma
  ocorrência do endereço errado no app) no rodapé, Planos, Configurações/
  Ajuda, recuperação de senha, Termos e Privacidade, sempre mailto clicável.
- /termos (15 seções) e /privacidade (11 seções) em PT-BR claro: objeto,
  conta, Free limitado, planos/cotas, pagamento/renovação/cancelamento,
  arrependimento CDC art. 49 + Decreto 7.962/2013 (7 dias, devolução
  imediata atualizada, mesmo canal, confirmação), uso aceitável, IA e
  responsabilidade, PI do usuário, LGPD (bases, direitos art. 18, prazo
  15 dias, retenção, Marco Civil 6 meses), disponibilidade, suspensão,
  alterações com aviso, foro brasileiro. Cadastro exige checkbox de aceite
  (versão/data gravadas). CNPJ/razão social/endereço: pendentes de
  confirmação do David, não inventados.
- Painel Admin completo só OWNER (menu lateral Admin + /admin + botão em
  Configurações): visão geral com gráficos, usuários (busca, plano, uso,
  bloquear/desbloquear, troca manual auditada, reset por link),
  assinaturas/webhooks MP/Stripe + reconciliação de pendentes, consumo/
  tokens/ledger por usuário/plano/serviço, projetos/conversas/jobs com
  reembolso de cota, Governor CPU/RAM/GPU/disco/filas ao vivo, saúde/
  versão/erros/webhooks/auditoria, preços/cotas editáveis com efeito no
  backend (links externos MP/Stripe já criados mantêm valor até atualizar
  no provedor) e modo manutenção honesto. Atualiza a cada 30s.
- Reclamações e Sugestões: canal visível (rodapé, Ajuda, Configurações,
  perfil, telas de acesso) para logado e visitante, tipos
  reclamação/sugestão/elogio/dúvida, protocolo ASTRA-AAAAMMDD-XXXXXX,
  grava no banco, caixa de entrada no Admin (responder/arquivar/status),
  notificação para usaesuporte@gmail.com via Azure Email com status real
  registrado (sent/not_configured/failed), honeypot + rate limit.
- Perfil configurável (/perfil, clique no nome/avatar ou menu Meu perfil):
  foto com upload validado, nome, bio, e-mail com confirmação por link,
  senha, idioma, tema, tom e modo padrão da IA (aplicados no chat),
  plano/cotas com upgrade, sessões/sair de outros/todos, exportar dados
  ZIP, excluir conta com senha + EXCLUIR (OWNER protegido). Nome/avatar
  refletem na sidebar na hora.
- Testes: suíte completa 133 passaram + 5 falhas transitórias de frentes
  paralelas que passaram na reexecução individual (builder x2, flow,
  media x2); testes novos admin/legal/suporte 4/4 e perfil 2/2.
  Screenshots locais em ~/workspace/pandora-astra/provas-admin-perfil/.
