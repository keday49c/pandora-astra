# Matriz de funcionalidades — Pandora Astra (estado real, sem inflar)

| ID | Módulo | Funcionalidade | Prioridade | Estado | Dependências | Testes |
|----|--------|----------------|-----------|--------|--------------|--------|
| F01 | Foundation | Cadastro/login/logout, 1º usuário OWNER | P0 | pronto | — | sim |
| F02 | Foundation | Workspace automático + isolamento | P0 | pronto | F01 | sim |
| F03 | Foundation | Design System, tema escuro/claro, logo SVG | P0 | pronto | — | manual |
| F04 | Foundation | Home "O que vamos criar hoje?" + composer | P0 | pronto | F01 | manual |
| F05 | Foundation | Sidebar recolhível + nav inferior mobile | P0 | pronto | F03 | manual |
| F06 | Foundation | Busca global (projetos/conversas) | P1 | pronto | F02 | manual |
| F07 | Intelligence | Conversas persistentes | P0 | pronto | F01 | sim |
| F08 | Intelligence | Chat Azure OpenAI Responses API + SSE | P0 | pronto (aguarda config) | env Azure | sim (dublê) |
| F09 | Intelligence | Status/validação do provedor | P0 | pronto | F08 | sim |
| F10 | Creator | Projetos CRUD | P0 | pronto | F02 | sim |
| F11 | Creator | Editor de arquivos c/ números de linha | P0 | pronto | F10 | sim (API) |
| F12 | Creator | Upload com limite configurável | P0 | pronto | F10 | sim |
| F13 | Creator | Exportação ZIP | P0 | pronto | F10 | sim |
| F14 | SaaS | Planos + cotas backend + ledger | P0 | pronto | F01 | sim |
| F15 | SaaS | Painel Consumo (números reais) | P1 | pronto | F14 | sim (API) |
| F16 | SaaS | Página Planos, preço "a definir" | P1 | pronto | F14 | sim (API) |
| F17 | SaaS | Adaptadores MP/Stripe (modo teste) | P1 | pronto (aguarda config) | env + preços | sim (desabilitado) |
| F18 | Ops | Painel Tarefas (jobs reais) | P1 | pronto | — | sim |
| F19 | Ops | /health/live e /health/ready | P0 | pronto | — | sim |
| F20 | Ops | Scripts Windows Start/Stop/Status/Install | P0 | pronto (não executado na VM) | PowerShell | não |
| F21 | Visual | Gerar imagem | P2 | em breve (desabilitado na UI) | v0.6 | — |
| F22 | Media | Criar vídeo | P2 | em breve (desabilitado na UI) | v0.7 | — |
| F23 | Game | Criar jogo | P2 | em breve (desabilitado na UI) | v0.5 | — |
| F24 | Automation | Automações/agentes | P2 | em breve (desabilitado na UI) | v0.9 | — |
