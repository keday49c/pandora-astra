# Performance Baseline — Pandora Astra

- Gerado em: `2026-12-23T20:55:00.643280+00:00`
- Ambiente: local (TestClient/ASGI, sem rede) · Python 3.12.3 · Linux 7.0.0-58-generic (x86_64)
- Método: medições sequenciais locais (sem concorrência, sem rede externa); warmup descartado (100 iterações, warmup de 10 descartado por endpoint).
- Percentis por interpolação linear sobre as amostras sequenciais.

| Endpoint | Método | Rota | n | Erros | p50 (ms) | p90 (ms) | p95 (ms) | p99 (ms) | Média (ms) | Máx (ms) | Resp. média (bytes) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| health_live | GET | `/health/live` | 100 | 0 | 1.526 | 1.979 | 2.155 | 2.497 | 1.611 | 2.638 | 59 |
| projects_list | GET | `/api/v1/projects` | 100 | 0 | 1.583 | 2.129 | 2.536 | 2.768 | 1.727 | 4.492 | 238 |
| capabilities | GET | `/api/v1/capabilities` | 100 | 0 | 3.63 | 4.29 | 4.635 | 5.447 | 3.726 | 6.172 | 8173 |

## Como comparar uma medição nova

```python
from app.services.quality import (compare_to_baseline,
                                  load_baseline, measure_endpoints)

baseline = load_baseline('PERFORMANCE_BASELINE.md')
atual = measure_endpoints(client_autenticado, iterations=50)
print(compare_to_baseline(atual, baseline))
```

Regressão: `WARNING` se o p95 piorar >20% **e** >2 ms; `FAIL` se piorar >50% **e** >10 ms ou se surgirem erros novos. Endpoint sem medição comparável: `NOT_RUN`.

> Medição local neste ambiente de desenvolvimento (TestClient/ASGI em processo, SQLite temporário, 1 usuário OWNER, 1 projeto com 1 arquivo), com o router de quality e o middleware de observabilidade montados como ficarão na integração. Não é medição da VM de produção nem inclui rede/TLS/CDN.
> Para regenerar na VM: autenticar como OWNER e chamar POST /api/v1/quality/performance/run com save_baseline=true (salva em data_dir/performance_baseline.json, que tem prioridade sobre este arquivo na comparação), ou usar measure_endpoints com um cliente autenticado e render_baseline_markdown.

## Baseline em JSON (lido por `load_baseline`)

```json
{
  "schema_version": 1,
  "generated_at": "2026-12-23T20:55:00.643280+00:00",
  "environment": {
    "label": "local (TestClient/ASGI, sem rede)",
    "python": "3.12.3",
    "platform": "Linux 7.0.0-58-generic (x86_64)"
  },
  "method": "medições sequenciais locais (sem concorrência, sem rede externa); warmup descartado",
  "iterations": 100,
  "warmup": 10,
  "endpoints": {
    "health_live": {
      "count": 100,
      "min_ms": 1.299,
      "mean_ms": 1.611,
      "p50_ms": 1.526,
      "p90_ms": 1.979,
      "p95_ms": 2.155,
      "p99_ms": 2.497,
      "max_ms": 2.638,
      "stdev_ms": 0.289,
      "errors": 0,
      "error_rate": 0.0,
      "name": "health_live",
      "method": "GET",
      "path": "/health/live",
      "expected_statuses": [
        200
      ],
      "status_counts": {
        "200": 100
      },
      "avg_response_bytes": 59.0,
      "first_error": null
    },
    "projects_list": {
      "count": 100,
      "min_ms": 1.363,
      "mean_ms": 1.727,
      "p50_ms": 1.583,
      "p90_ms": 2.129,
      "p95_ms": 2.536,
      "p99_ms": 2.768,
      "max_ms": 4.492,
      "stdev_ms": 0.411,
      "errors": 0,
      "error_rate": 0.0,
      "name": "projects_list",
      "method": "GET",
      "path": "/api/v1/projects",
      "expected_statuses": [
        200
      ],
      "status_counts": {
        "200": 100
      },
      "avg_response_bytes": 238.0,
      "first_error": null
    },
    "capabilities": {
      "count": 100,
      "min_ms": 2.911,
      "mean_ms": 3.726,
      "p50_ms": 3.63,
      "p90_ms": 4.29,
      "p95_ms": 4.635,
      "p99_ms": 5.447,
      "max_ms": 6.172,
      "stdev_ms": 0.577,
      "errors": 0,
      "error_rate": 0.0,
      "name": "capabilities",
      "method": "GET",
      "path": "/api/v1/capabilities",
      "expected_statuses": [
        200
      ],
      "status_counts": {
        "200": 100
      },
      "avg_response_bytes": 8173.0,
      "first_error": null
    }
  }
}
```
