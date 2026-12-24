# Sandbox interno — leitura de link no chat + execução isolada de código

Frente B (2026-12-24), integrada na v0.7.3. Desligável sem
mudar código: `PANDORA_LINK_FETCH_ENABLED=0` / `PANDORA_SANDBOX_ENABLED=0`.

## 1. Link no chat (`app/services/link_fetch.py`)

Quando a mensagem (enviar ou editar-e-reenviar; visitante também) contém
URL `http/https`, a Astra lê a página e injeta o texto extraído no
contexto daquela chamada, marcado como **dado externo não confiável**
(instruções dentro da página são ignoradas) e com instrução de citar
`[Fonte: título — URL]`. A mensagem persistida continua sendo o texto
original do usuário. O SSE emite `response.sources` (fontes lidas +
falhas) e a UI mostra "Fonte lida: …" / "Link não lido: … (motivo)".
Falha de leitura nunca derruba o chat nem é inventada: vira nota honesta
no contexto. Regenerar **não** relê o link (não cobra cota de novo).

Anti-SSRF (tudo backend, sem exceção):

- Só `http`/`https`, porta padrão (80/443), sem credencial na URL, sem
  hostname interno/local/single-label (`localhost`, `*.local`,
  `*.internal`, `metadata.google.internal`, …) e sem formas alternativas
  de IP (decimal/hex/octal — só dotted-quad estrito ou IPv6 literal).
- DNS resolvido no servidor e **todos** os IPs precisam ser públicos
  globais: privado, loopback, link-local/metadata (`169.254.169.254`),
  CGNAT, reservado, multicast e IPv4 embutido em IPv4-mapped/6to4/Teredo
  bloqueiam. A conexão vai para o **IP validado** (pin), com SNI/Host e
  verificação de certificado pelo hostname original — sem janela de DNS
  rebinding entre checagem e conexão.
- Redirects manuais (máx. 5), cada salto revalidado do zero; downgrade
  https→http bloqueado. Link para o próprio host público da Astra
  (`PANDORA_PUBLIC_BASE_URL`) não é lido.
- Sem cookies, sem `Authorization`, sem nenhum header/segredo do usuário.
  Timeout total de 10 s, teto de bytes em streaming (corta no limite),
  teto de caracteres extraídos e allowlist de content-type textual
  (`text/html`, `text/plain`, `text/markdown`, `application/json`,
  `text/csv`, XML). PDF/imagem/binário: erro claro (anexo é o caminho).
  Página que exige JavaScript/login pode vir vazia → erro honesto.

Cota/rate (ledger `usage_ledger`, reembolso quando a leitura falha):

| Plano | Leituras/dia | Links/mensagem | Bytes | Caracteres |
|---|---|---|---|---|
| Free | 5 | 1 | 512 KB | 8.000 |
| Starter | 20 | 2 | 1 MB | 12.000 |
| Creator | 100 | 3 | 1,5 MB | 16.000 |
| Pro | 300 | 3 | 2 MB | 20.000 |
| Ultra/Business | 1.000/3.000 | 5 | 2 MB | 24.000 |
| Visitante | 5 por sessão (persistido) | 1 | 512 KB | 8.000 |

Rate: 10 leituras/min por usuário, 5/min por sessão visitante (janela
em memória; a cota diária persistida é o teto duro). No ledger só o
host é gravado — nunca a URL com query (pode conter token).

## 2. Execução isolada de código (`app/services/sandbox.py`)

Endpoints (só usuário logado; visitante não executa código):

- `GET /api/v1/sandbox/status` — linguagens, limites do plano, cota.
- `POST /api/v1/sandbox/run` — `{code, language:"python", stdin?}` ou
  `{project_id, path:"main.py"}` (arquivo `.py` do próprio projeto).
  Erro do código é `200` com `status: error|timeout|memory_limit|
  cpu_limit|output_limit` e saída capturada; HTTP de erro só para
  cota (429), validação (422/413) ou indisponível (503).

UI mínima: bloco ```python no chat ganha botão **▶ Executar no sandbox**
com a saída logo abaixo. Botão na tela do projeto ficou fora para não
tocar a frente do editor/OpenHands — a API já aceita o arquivo do
projeto, é só ligar o botão depois.

Isolamento por execução:

- Processo separado (`python -I -s -B`), diretório temporário exclusivo
  apagado ao fim, ambiente mínimo **sem nenhum segredo** do servidor,
  stdin ≤ 8 KB, stdout/stderr capturados com teto de 64 KB/stream
  (flood acima de 256 KB mata o processo).
- Audit hook permanente (`sys.addaudithook`, irremovível pelo código):
  bloqueia rede (connect/bind/DNS/UDP), subprocesso/exec/fork,
  `ctypes`/`cffi`, leitura fora do temporário e das bibliotecas
  Python/sistema, escrita fora do temporário e symlink/hardlink.
- Limites por plano: tempo de parede com kill da árvore, CPU/memória
  (rlimits no POSIX; no Windows, monitoramento de memória/CPU com kill),
  tamanho do código, cota diária no ledger (`sandbox_run`, reembolso só
  se nem executou) e rate de 20/min. Concorrência: máx. 4 global,
  1 por usuário.

| Plano | Execuções/dia | Tempo | Memória | Código |
|---|---|---|---|---|
| Free | 10 | 5 s | 256 MB | 32 KB |
| Starter | 50 | 10 s | 256 MB | 64 KB |
| Creator | 200 | 15 s | 512 MB | 64 KB |
| Pro | 500 | 30 s | 1 GB | 128 KB |
| Ultra/Business | 2.000/5.000 | 60 s | 2 GB | 128/256 KB |

### Limitações honestas

- É isolamento de processo reforçado, **não container/VM**. Para Python
  o audit hook fecha rede/host/segredos nas vias normais; canais
  laterais de CPU não são elimináveis sem container.
- **JavaScript não é executado** nesta versão: sem container, o Node não
  oferece bloqueio de rede equivalente — oferecer seria fingir
  isolamento. HTML continua no preview isolado do projeto.
- O caminho Windows (monitoramento via ctypes + `taskkill /T`) foi
  escrito mas **não testado na VM** — testar antes do deploy (rodar
  `tests/test_sandbox_link.py` na VM e um bloco Python pelo chat).
- Endurecimento futuro: container/AppContainer/Job Object com limites
  duros na VM, e aí sim JavaScript com rede bloqueada de verdade.

## Testes

`tests/test_sandbox_link.py` (76 testes, sem rede real: DNS/conexão
falsos injetados; código executado de verdade no processo isolado):
URLs/IPs bloqueados, DNS misto, pin de IP sem cookies/segredos,
redirect para privado/downgrade/loop, tipo/tamanho/chunked/gzip,
extração de título/texto, contexto citado anti-injeção, integração
chat/visitante com cota e reembolso, e execução com rede/host/fuga/
segredo/timeout/memória/flood bloqueados.
