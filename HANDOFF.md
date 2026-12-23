# Handoff — Pandora Astra v0.1+v0.2

Para o coordenador que fará o deploy na VM Azure (`F:\PandoraAstra`):

1. Copiar este repo para `F:\PandoraAstra\repo` (sem `.venv`, `data/`, `.env`).
2. Rodar `infrastructure\windows\Install-Pandora.ps1` (Python 3.12+ no PATH).
3. Criar `F:\PandoraAstra\.env` **fora do repo** com as variáveis de `.env.example`
   (o Start-Pandora.ps1 detecta esse arquivo via `PANDORA_ENV_FILE`).
   - IA: endpoint/deployment próprios do Pandora Astra; preferir
     `AZURE_USE_MANAGED_IDENTITY=1` se a identidade da VM tiver permissão no
     recurso Azure OpenAI; senão chave própria via env. **Nunca** chaves Gaia/Shezeni.
   - Atrás de HTTPS: `PANDORA_COOKIE_SECURE=1`.
4. `Start-Pandora.ps1` → conferir `Status-Pandora.ps1` e `http://127.0.0.1:8123/health/ready`.
5. Proxy HTTPS + DNS `astra.lamayoai.com` (registro novo apenas; não tocar em
   outros registros da zona).
6. Primeiro cadastro na interface vira OWNER — fazer com a conta do David.
7. Em Configurações, "Validar conexão" confirma o provedor de IA de verdade.
8. Homologação visual do David antes de considerar pronto.

Pendências conhecidas: preços dos planos (decisão do dono), credenciais MP/Stripe
próprias em modo teste, migração futura SQLite → PostgreSQL (ver DECISIONS.md).
