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
