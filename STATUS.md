# Status — Pandora Astra

Atualizado em 2026-12-23 (construção da fatia vertical v0.1+v0.2 nesta máquina Linux;
deploy na VM Azure é etapa seguinte do coordenador).

## Pronto e testado (pytest, 14 testes passando)

- Auth completa (cadastro/login/logout, 1º usuário OWNER, workspace automático).
- Isolamento entre usuários (projetos/conversas/ZIP de outro usuário = 404).
- Projetos + arquivos + editor + upload (limite/duplicado) + ZIP real.
- Conversas persistentes após relogar; mensagem salva mesmo sem IA configurada.
- Chat SSE + ledger + cota diária bloqueando com 429 (provedor substituído
  **somente no teste**, dublê rotulado; em produção sem configuração = 503 honesto).
- Planos sem preço, billing desabilitado com erro claro, consumo real, jobs reais.
- Health live/ready, frontend servido, OpenAPI.

## Parcial / aguardando configuração (não é defeito de código)

- **IA real:** depende de `AZURE_OPENAI_ENDPOINT` + `AZURE_OPENAI_DEPLOYMENT` +
  autenticação (chave própria do Pandora Astra ou identidade gerenciada com
  permissão no recurso Azure). Nunca usar chaves de Gaia/Shezeni.
- **Pagamentos:** adaptadores prontos; faltam preços definidos pelo dono e
  credenciais próprias (MP/Stripe) em modo teste.
- **Deploy:** scripts PowerShell prontos; falta executar na VM, proxy HTTPS e
  registro DNS `astra.lamayoai.com` (coordenador).
- **Homologação visual do David:** pendente.

## Fora desta etapa (marcado "em breve" na UI)

Imagem, vídeo, jogo, automação, agentes, colaboração, PWA — versões 0.3+ do plano.
