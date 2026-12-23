# Project State — Pandora Astra

Versão no código: **0.6.1** (2026-12-23; deploy na VM é frente separada). Produção:
https://astra.lamayoai.com (VM `vm-a10-david`, `F:\PandoraAstra`,
porta 8810 atrás do Caddy). Repo privado `keday49c/pandora-astra`.

## O que existe e funciona (código + testes)

- Chat GPT-6.3 Astra (Azure, identidade gerenciada), modos
  Flash/Economy/Balanced/Pro/Ultra/Auto com reasoning.effort real e
  usage/reasoning_tokens no ledger. Builder site/código/jogo 2D/3D/
  documento assíncrono com progresso, preview isolado, ZIP; Builder
  interno teto ultra + effort xhigh.
- Estúdios: imagem SDXL local (fila GPU), vídeo MP4 ffmpeg, voz WAV,
  Canvas/Design + brand kit (export PNG/SVG/PDF), música procedural
  WAV, Estúdio 3D (GLTF/OBJ) + colaboração, pesquisa documental com
  relatório, Flow/Agentes agendável, biblioteca de prompts, exportação
  Office DOCX/XLSX/PPTX/PDF/CSV, notificações + PWA, executável
  Windows .exe / Android .apk conforme toolchain (macOS indisponível
  sem Mac, motivo explícito).
- SaaS: auth, planos aprovados, cotas por usuário/plano em todos os
  serviços (ledger + reembolso), MP BRL + webhook, admin, suporte,
  termos/privacidade, perfil, reclamações. Capabilities honestas sem
  `coming_soon`.
- Testes: 274 pytest verdes + 8 de fechamento da auditoria (v0.6.1).

## Fila restante

Transcrição whisper local na VM; toolchain APK; .app (exige Mac);
editor visual de flows; marketplace público de extensões; alertas
externos; instalador; CNPJ nos termos; ativação MFA pelo David;
destino externo do backup; 1ª transação real controlada;
homologação visual do David. (Melhoria automática, alertas internos,
cotas atômicas e UI completa dos Estúdios fechados na v0.6.1.)

Também ligados: multi-workspace + command palette, IA local, extensões,
MFA TOTP OWNER + verificação de e-mail, backup criptografado (restore
testado; agendado só com chave+destino fora da VM), quality/performance/
observabilidade.
