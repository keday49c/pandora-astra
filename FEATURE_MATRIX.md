# Matriz de funcionalidades — Pandora Astra (estado real, sem inflar)

Atualizado em 2026-12-23: **v0.6.1** (todos os estúdios ligados,
sem `coming_soon`) em https://astra.lamayoai.com (VM Azure `vm-a10-david`,
`F:\PandoraAstra`, 127.0.0.1:8810 atrás do Caddy). Homologação visual do
David pendente. Estado detalhado em STATUS.md/PROJECT_STATE.md.

| ID | Módulo | Funcionalidade | Prioridade | Estado | Dependências | Testes |
|----|--------|----------------|-----------|--------|--------------|--------|
| F01 | Foundation | Cadastro/login/logout, 1º usuário OWNER | P0 | pronto, no ar | — | sim |
| F02 | Foundation | Workspace automático + isolamento | P0 | pronto, no ar | F01 | sim |
| F03 | Foundation | Design System, tema escuro/claro, logo SVG | P0 | pronto, no ar | — | manual |
| F04 | Foundation | Home "O que vamos criar hoje?" + composer | P0 | pronto, no ar | F01 | manual |
| F05 | Foundation | Sidebar recolhível + nav inferior mobile | P0 | pronto, no ar | F03 | manual |
| F06 | Foundation | Busca global (projetos/conversas) | P1 | pronto, no ar | F02 | manual |
| F07 | Intelligence | Conversas persistentes | P0 | pronto, no ar | F01 | sim |
| F08 | Intelligence | Chat GPT-6.3 Astra (deployment `gpt-6.3-astra`, identidade gerenciada, sem chave) + SSE, modos Flash/Economy/Balanced/Pro/Ultra/Auto | P0 | pronto, IA real provada 2026-12-23; usage/reasoning_tokens no ledger; 1ª mensagem sem delay/perda (regressão testada) | Azure `pandora-astra-australiaeast` | sim (dublê) + chamada real |
| F09 | Intelligence | Status/validação do provedor (`/providers/validate` 200) | P0 | pronto, provado em produção | F08 | sim + produção |
| F10 | Creator | Projetos CRUD | P0 | pronto, no ar | F02 | sim |
| F11 | Creator | Editor de arquivos c/ números de linha | P0 | pronto, no ar | F10 | sim (API) |
| F12 | Creator | Upload com limite configurável | P0 | pronto, no ar | F10 | sim |
| F13 | Creator | Exportação ZIP | P0 | pronto, no ar | F10 | sim |
| F14 | SaaS | Planos + cotas backend + ledger | P0 | pronto, no ar | F01 | sim |
| F15 | SaaS | Painel Consumo (números reais) | P1 | pronto, no ar | F14 | sim (API) |
| F16 | SaaS | Página Planos (preços aprovados pelo David 2026-12-23: Free teste, Starter R$19,90, Creator R$49,90, Pro R$99,90, Ultra R$199,90, Business R$499,90; EN US$4,90/9,90/19,90/39,90/99,90) | P1 | pronto; plano pago só libera após pagamento confirmado | F14 | sim (API) |
| F17 | SaaS | MP BRL + Stripe USD próprios, webhook assinado/idempotente, entitlement só por confirmação API/reconciliação | P1 | pronto no código; 1ª transação real controlada aguarda autorização do David | credenciais próprias no vault | sim |
| F18 | Ops | Painel Tarefas (jobs reais) | P1 | pronto, no ar | — | sim |
| F19 | Ops | /health/live e /health/ready | P0 | pronto, 200 de fora provado | — | sim + produção |
| F20 | Ops | Deploy VM: tarefa `PandoraAstraDavid` (SYSTEM, AtStartup) + watchdog `run-pandora.ps1` + Caddy aditivo + DNS `astra.lamayoai.com` | P0 | pronto, provado (kill→health 200 em 15s; RestartCount sozinho não religou) | PowerShell/Caddy/DNS | produção |
| F21 | Creator | Artefatos/checkpoints/anexos/memória/modos/usage | P0 | pronto (v0.3+) | F07/F08 | sim |
| F22 | Builder | Site/código/jogo 2D/3D/documento assíncrono + preview + ZIP | P0 | pronto | F21 | sim |
| F23 | Visual | Gerar imagem SDXL local (fila, PNG) | P1 | ligado v0.6; available conforme modelo/torch na VM | GPU VM | sim |
| F24 | Media | Vídeo MP4 ffmpeg + voz WAV; transcrição | P1 | vídeo/voz/transcrição ligados e provados em produção 2026-12-23 (whisper.cpp small-q5_1 local) | ffmpeg/SAPI/whisper.cpp | sim |
| F25 | Design/3D | Canvas/brand kit, Estúdio 3D GLTF/OBJ, música procedural | P1 | ligado v0.6 | Pillow | sim |
| F26 | Automation | Flow/Agentes + automações agendadas | P1 | ligado v0.6 | F08 | sim |
| F27 | Office/Pesquisa | Export DOCX/XLSX/PPTX/PDF/CSV, prompts, pesquisa documental | P1 | ligado v0.6 | — | sim |
| F28 | Executável | Windows .exe / Android .apk / macOS .app | P1 | ligado v0.6; APK provado em produção 2026-12-23 (JDK17+SDK34 na toolchain); macOS unavailable sem Mac | PyInstaller/SDK | sim |
| F29 | Produto | Notificações + PWA (manifest/SW/offline) | P1 | ligado v0.6 | — | sim |
| F30 | Plataforma | Multi-workspace + command palette Ctrl+K | P1 | ligado v0.6 | — | sim |
| F31 | Plataforma | IA local (endpoint do usuário) + extensões declarativas | P1 | ligado v0.6 | servidor do usuário | sim |
| F32 | Segurança | MFA TOTP OWNER + verificação de e-mail | P0 | ligado v0.6; ativação é do David | chave env VM | sim |
| F33 | Ops | Backup criptografado + restore testado | P0 | ligado; agendado só com chave+destino fora da VM | chave/destino | sim |
| F34 | Qualidade | Quality Engine + melhoria automática (§73, plano priorizado) + Performance Lab + observabilidade com alertas internos (OWNER) | P1 | ligado v0.6.1, UI nos Estúdios | — | sim |
| F35 | Fila | Editor visual de flows, marketplace de extensões (13 itens), alertas/observabilidade, instalador Windows (/baixar) | P2 | ligado v0.7.0 em produção 2026-12-23; ZIP instalável (sem Inno na VM), sem assinatura | — | sim |
| F36 | Fila | Alertas externos (e-mail/webhook), .app macOS (exige Mac), assinatura de código do instalador | P2 | pendente com etapa; whisper/APK concluídos 2026-12-23 | Mac/certificado | — |
