# Handoff — Pandora Astra

## Estado em 2026-12-23: v0.6.1 no código (deploy serializado na VM é frente separada)

- Produção: https://astra.lamayoai.com, VM Azure `vm-a10-david`,
  `F:\PandoraAstra`, `127.0.0.1:8810` atrás do Caddy; tarefa
  `PandoraAstraDavid` + watchdog. Deploy: backup antes em
  `F:\PandoraAstra\backups`, pacote com hash, kill só do PID da porta
  8810, health externo da nova versão, usuários/sessões preservados,
  Shezeni/Gaia 200 conferidos.
- Repo privado `keday49c/pandora-astra` (main). Scan de segredos antes
  de cada push; segredos só no `.env` da VM/vault, nunca no repo.
- IA: GPT-6.3 Astra via identidade gerenciada da VM (sem chave, nenhuma
  chave Gaia/Shezeni). Modos com reasoning.effort real; Builder interno
  teto ultra + effort xhigh (decisão em STATUS.md/DECISIONS.md).
- Estúdios ligados e visíveis: imagem SDXL, vídeo ffmpeg, voz SAPI,
  Canvas/Design, música procedural, Estúdio 3D, pesquisa documental,
  Flow/Agentes, biblioteca de prompts, Office, notificações+PWA,
  executável Windows/Android/macOS (macOS indisponível sem Mac).
  Capabilities sem `coming_soon`: available/unavailable + motivo/etapa.
- Billing: preços aprovados 2026-12-23, MP BRL real + webhook validado,
  nenhuma cobrança real sem palavra do David. Cotas por plano em tudo.

## Próximos passos

1. David homologar visualmente (Estúdios, projeto/executável, sino).
2. Fila em STATUS.md: whisper na VM, toolchain APK, editor visual de
   flows, marketplace público, alertas externos, instalador, CNPJ nos
   termos, ativação MFA pelo David, destino externo do backup, 1ª
   transação real controlada.
