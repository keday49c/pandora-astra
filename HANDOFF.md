# Handoff — Pandora Astra

## Estado em 2026-12-23: NO AR

- https://astra.lamayoai.com (HTTPS válido, `/` 200, `/health/live` e
  `/health/ready` 200 de fora). VM Azure `vm-a10-david`, `F:\PandoraAstra`,
  bind `127.0.0.1:8810` atrás do Caddy existente (bloco aditivo
  `astra.lamayoai.com` → 8810, backup `Caddyfile.bak-20261223-110619`,
  reload sem reiniciar o processo; shezeni.com intacto 307/200, Gaia intacta).
- Tarefa agendada `PandoraAstraDavid` (SYSTEM, AtStartup) + watchdog no
  `run-pandora.ps1` (kill → health 200 em 15s provado; ressalva: o
  RestartCount sozinho não religou — quem religa é o watchdog).
- Banco de produção vazio provado (0 usuários). Smoke em banco de teste
  separado (removido): register/me/projeto/arquivo/conversa/usage ok.
- IA real provada: GPT-6.3 Astra, deployment `gpt-6.3-astra` em
  `pandora-astra-australiaeast`, via identidade gerenciada da VM (sem chave,
  nenhuma chave Gaia/Shezeni); `/providers/validate` 200; 1 chamada SSE
  respondeu "OK" em 2,2s, persistida + ledger. Gap: adaptador ainda não
  captura usage/tokens (correção na v0.3, em construção). Custo fração de
  centavo; preço oficial não publicado.
- DNS: `astra.lamayoai.com` A `40.117.141.103` TTL 300 (zona 16→17
  registros, diff 1 novo/0 alterados/0 removidos, INSYNC, backup
  `~/workspace/pandora-astra/dns-backup-20261223T134210Z.json`;
  gaia/SPF/DMARC/NS intactos por DoH Google+Cloudflare). Custo novo R$0.
- Repo privado https://github.com/keday49c/pandora-astra, `main` `65ca6cf`
  (SHA idêntico ao local), 39 arquivos, scan de segredos limpo.
- Testes: 14 pytest passando na v0.1+v0.2.

## Próximos passos

1. **David:** cadastrar-se em https://astra.lamayoai.com — o 1º cadastro
   vira OWNER — e homologar visualmente.
2. **v0.3 Creator** + restos da v0.2 (artefatos, checkpoints, histórico,
   anexos no chat, memória, modos, captura de usage/tokens) está **em
   construção** em frentes paralelas — não está pronto nem no ar. Depois,
   v0.4 Builder conforme `~/workspace/pandora-astra/PLANO-PANDORA-ASTRA-20261223.txt`.
3. Preços propostos **não aprovados** (Starter R$19,90 / Creator R$49,90 /
   Pro R$99,90 / Ultra R$199,90 / Business R$499,90): billing MP/Stripe
   desabilitado, `prices_active: false`. Não ativar sem aprovação do David
   e credenciais próprias MP/Stripe.

## Regras que continuam valendo

- Projeto separado de Gaia/Shezeni: nunca usar chaves de Gaia/Shezeni;
  IA via identidade gerenciada da VM (sem chave).
- `.env` de produção fora do repo (`F:\PandoraAstra\.env`, detectado via
  `PANDORA_ENV_FILE`); atrás de HTTPS, `PANDORA_COOKIE_SECURE=1`.
- Não tocar em outros registros DNS da zona nem nos blocos existentes do
  Caddy (shezeni.com/Gaia intactos).
- Migração futura SQLite → PostgreSQL (ver DECISIONS.md).
