# Matriz de funcionalidades — Pandora Astra (estado real, sem inflar)

Atualizado em 2026-12-23: v0.1+v0.2 **no ar** em https://astra.lamayoai.com
(VM Azure `vm-a10-david`, `F:\PandoraAstra`, 127.0.0.1:8810 atrás do Caddy).
Banco de produção vazio (0 usuários) — 1º cadastro = OWNER do David,
homologação visual pendente. v0.3 Creator está **em construção** (não pronto).

| ID | Módulo | Funcionalidade | Prioridade | Estado | Dependências | Testes |
|----|--------|----------------|-----------|--------|--------------|--------|
| F01 | Foundation | Cadastro/login/logout, 1º usuário OWNER | P0 | pronto, no ar | — | sim |
| F02 | Foundation | Workspace automático + isolamento | P0 | pronto, no ar | F01 | sim |
| F03 | Foundation | Design System, tema escuro/claro, logo SVG | P0 | pronto, no ar | — | manual |
| F04 | Foundation | Home "O que vamos criar hoje?" + composer | P0 | pronto, no ar | F01 | manual |
| F05 | Foundation | Sidebar recolhível + nav inferior mobile | P0 | pronto, no ar | F03 | manual |
| F06 | Foundation | Busca global (projetos/conversas) | P1 | pronto, no ar | F02 | manual |
| F07 | Intelligence | Conversas persistentes | P0 | pronto, no ar | F01 | sim |
| F08 | Intelligence | Chat GPT-6.3 Astra (deployment `gpt-6.3-astra`, identidade gerenciada, sem chave) + SSE | P0 | pronto, IA real provada 2026-12-23 (SSE "OK" em 2,2s + ledger); gap: usage/tokens ainda não capturados (v0.3 em construção) | Azure `pandora-astra-australiaeast` | sim (dublê) + chamada real |
| F09 | Intelligence | Status/validação do provedor (`/providers/validate` 200) | P0 | pronto, provado em produção | F08 | sim + produção |
| F10 | Creator | Projetos CRUD | P0 | pronto, no ar | F02 | sim |
| F11 | Creator | Editor de arquivos c/ números de linha | P0 | pronto, no ar | F10 | sim (API) |
| F12 | Creator | Upload com limite configurável | P0 | pronto, no ar | F10 | sim |
| F13 | Creator | Exportação ZIP | P0 | pronto, no ar | F10 | sim |
| F14 | SaaS | Planos + cotas backend + ledger | P0 | pronto, no ar | F01 | sim |
| F15 | SaaS | Painel Consumo (números reais) | P1 | pronto, no ar | F14 | sim (API) |
| F16 | SaaS | Página Planos (preços propostos não aprovados: 19,90/49,90/99,90/199,90/499,90) | P1 | pronto, no ar; preços não ativados | F14 | sim (API) |
| F17 | SaaS | Adaptadores MP/Stripe | P1 | desabilitado (`prices_active: false`); aguarda aprovação de preços + credenciais próprias | env + preços | sim (desabilitado) |
| F18 | Ops | Painel Tarefas (jobs reais) | P1 | pronto, no ar | — | sim |
| F19 | Ops | /health/live e /health/ready | P0 | pronto, 200 de fora provado | — | sim + produção |
| F20 | Ops | Deploy VM: tarefa `PandoraAstraDavid` (SYSTEM, AtStartup) + watchdog `run-pandora.ps1` + Caddy aditivo + DNS `astra.lamayoai.com` | P0 | pronto, provado (kill→health 200 em 15s; RestartCount sozinho não religou) | PowerShell/Caddy/DNS | produção |
| F21 | Creator | v0.3: artefatos/checkpoints/histórico/anexos no chat/memória/modos/usage | P0 | **em construção** (não pronto, não no ar) | F07/F08 | — |
| F22 | Builder | v0.4 Builder | P1 | planejado (após v0.3) | F21 | — |
| F23 | Visual | Gerar imagem | P2 | em breve (desabilitado na UI) | v0.6 | — |
| F24 | Media | Criar vídeo | P2 | em breve (desabilitado na UI) | v0.7 | — |
| F25 | Game | Criar jogo | P2 | em breve (desabilitado na UI) | v0.5 | — |
| F26 | Automation | Automações/agentes | P2 | em breve (desabilitado na UI) | v0.9 | — |
