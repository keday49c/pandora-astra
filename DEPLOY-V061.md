# Deploy v0.6.1 — handoff para a frente de deploy (serializado)

Estado em 2026-12-23 19:07 -03: código completo e testado localmente
(282+ testes), repo privado `keday49c/pandora-astra` main atualizado.
Produção ainda na versão anterior até este deploy. **Uma frente por
vez na VM** (run_command é serial e disputado).

## Pacote

- Gerar do HEAD: `git archive --format=tar HEAD app frontend
  infrastructure requirements.txt requirements.lock.txt STATUS.md
  HANDOFF.md PROJECT_STATE.md FEATURE_MATRIX.md DECISIONS.md
  PERFORMANCE_BASELINE.md PIP_AUDIT.md | xz -9`
- Referência gerada pela integração: SHA-256
  `9e65537c703e0e1e2bb5033133082cfc8957d349afd046438a604ffa1c55d6cd`
  (commit d0dfbdc; regenerar se o HEAD mudar e conferir o hash).
- Transferência provada: base64 em chunks de **6000 chars** via
  run_command (scripts maiores = "invalid script"), arquivo único
  `F:\PandoraAstra\deploy-v061-integracao.b64` (não reutilizar
  `deploy-v060.b64`: outra frente já usou esse nome e mistura chunks).
  Conferir `LEN` após cada chunk; resultado cruzado de outra frente
  pode voltar — em divergência, consultar o comprimento real e retomar.

## Deploy (ordem)

1. Backup antes: `F:\PandoraAstra\backups\pre-v061-<stamp>` com repo
   (sem .venv), `data`, `.env` e `run-pandora.ps1`.
2. Conferir SHA-256 do pacote na VM = hash acima.
3. `pip install --require-hashes -r requirements.lock.txt` no venv
   (Pillow 13.0.0 + cryptography 51.0.1 incluídos; ver PIP_AUDIT.md).
4. Copiar código para `F:\PandoraAstra\repo` preservando `.venv` e
   `data` (usuários/sessões preservados; conferir contagem antes/depois).
5. Env no `F:\PandoraAstra\.env` (append se ausente, nunca imprimir):
   `PANDORA_IMAGE_PYTHON=C:\Python312\python.exe` (torch/diffusers/
   PyInstaller provados nesse Python), `PANDORA_IMAGE_MODEL_DIR=
   F:\GaiaModels\SDXL-base-1.0`, `PANDORA_BUILD_PYTHON=
   C:\Python312\python.exe`, `PANDORA_MFA_ENCRYPTION_KEY` e
   `PANDORA_BACKUP_KEY` (chaves geradas em 2026-12-23; cópia registrada
   fora do repo para o pai entregar ao David — sem a chave de backup o
   backup não abre).
6. Backup agendado: **não** agendar sem destino fora da VM
   (`PANDORA_BACKUP_DIR`/S3) configurado; sem destino, capabilities
   declara backup unavailable com motivo (honesto).
7. Kill **só** do PID da porta 8810; watchdog religa. Health externo
   `https://astra.lamayoai.com/health/live` = 0.6.1, Shezeni/Gaia 200.

## Provas em produção (usuário temporário, removido depois)

Imagem PNG SDXL real, TTS WAV SAPI, vídeo MP4 ffmpeg, office DOCX,
design export PNG, música WAV, cena 3D GLTF, research relatório,
notificação, flow executado, executável .exe build+download (hash),
modo ultra com reasoning_tokens no ledger (plano do usuário temporário
precisa permitir ultra), MFA status, workspace/palette, backup
create+restore-test. O que falhar: motivo exato, sem declarar pronto.
Sem cobrança real, sem gasto novo, Gaia/Shezeni intocadas.
