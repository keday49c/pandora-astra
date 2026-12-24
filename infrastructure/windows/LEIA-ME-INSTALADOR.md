# Pandora Astra — instalador Windows

Aplicativo desktop do Pandora Astra (o mesmo app web, rodando local em
`127.0.0.1`, janela própria via Edge `--app` ou navegador padrão).

## Para quem vai instalar

1. Baixe em **https://astra.lamayoai.com/baixar** e confira o **SHA-256**
   publicado na página:
   ```powershell
   Get-FileHash .\PandoraAstra-Setup-*.exe -Algorithm SHA256
   ```
2. Execute o instalador. É **por usuário, sem administrador**: instala em
   `%LOCALAPPDATA%\Programs\PandoraAstra`, cria atalho no Menu Iniciar
   (e opcionalmente na Área de Trabalho) e desinstalador próprio.
   - Pacote ZIP (fallback): extraia tudo e rode `.\install.ps1`
     (desinstalar: `uninstall.ps1` na pasta instalada).
3. Abra **Pandora Astra** pelo atalho. Fechar a janela do aplicativo
   encerra o servidor local. Se a porta 8123 estiver ocupada, ele usa
   outra porta livre automaticamente.

**Dados:** `%LOCALAPPDATA%\PandoraAstra\data` — desinstalar/atualizar
**não** apaga projetos (apague a pasta manualmente se quiser).

**Avisos honestos:**

- O instalador **ainda não tem assinatura de código**: o Windows
  SmartScreen pode avisar na primeira abertura ("Mais informações" →
  "Executar assim mesmo"). Por isso o SHA-256 na página de download —
  só execute se conferir.
- Nenhum segredo vai no pacote. Sem provedor de IA configurado no seu
  computador (variáveis `AZURE_*`), a IA aparece como "não configurada",
  igual ao app web sem provedor. A versão completa continua na web.

## Para gerar o instalador (VM Windows)

Pré-requisitos: Python 3.12 (o da toolchain, `C:\Python312`) e,
opcionalmente, **Inno Setup 6** para o `.exe` de instalação — sem ele,
o build gera o ZIP instalável (`install.ps1`), sem fingir que é `.exe`.

```powershell
cd F:\PandoraAstra\repo
.\infrastructure\windows\build-installer.ps1 -PublishTo F:\PandoraAstra\data\downloads
```

O script: cria venv de build própria, instala `requirements.txt` +
PyInstaller fixado (6.22.3, o provado na VM), gera o ícone do próprio
código, empacota com `pandora-astra.spec` (onedir), faz **smoke test**
real (`PandoraAstra.exe` sobe e responde `/health/live`), gera o
instalador Inno (`pandora-astra.iss`) ou o ZIP, calcula tamanho +
SHA-256, escreve `dist\windows\release-manifest.json` e, com
`-PublishTo`, publica na pasta que o endpoint serve.

Download no app: página **`/baixar`** + `GET /api/v1/downloads/windows`
(versão/tamanho/SHA-256 do arquivo real) e
`GET /api/v1/downloads/windows/file`. A pasta servida é
`PANDORA_DOWNLOADS_DIR` ou `<data_dir>\downloads`. Sem artefato
publicado, a página diz isso honestamente — nunca link quebrado.

> PyInstaller não faz cross-compile: o `.exe` só nasce no Windows.
> Neste repo (Linux) ficam spec/scripts/testes prontos para a VM.
