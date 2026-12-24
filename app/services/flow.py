"""Agentes/Flow (v0.9): motor de fluxo sequencial real.

Um fluxo é uma lista ordenada de nós executada em job assíncrono, com
registro por etapa (status, saída, artefato, erro, horários), cota
diária do plano (``flow_run``, reservada ao enfileirar e reembolsada em
falha) e progresso por marcos reais (etapas concluídas/total).

Nós reais:
* ``ai_prompt`` — prompt na IA existente (``app/services/ai.py``).
  Consome também a cota ``ai_message`` do plano (com ledger de usage);
  IA não configurada = etapa falha com motivo honesto, sem simulação.
* ``document`` — cria artefato de documento com template renderizado.
* ``automation`` — executa uma automação existente do usuário
  (``app/services/automations.py``, com a cota própria dela).
* ``condition_contains`` — testa se um texto contém um trecho;
  falso → para o fluxo (``on_false=stop``, padrão) ou pula o próximo
  nó (``on_false=skip_next``). Etapas não executadas ficam ``skipped``
  com o motivo — nunca marcadas como concluídas.
* ``wait`` — espera real de ``seconds`` (0–3600) no job em background.
  Agendamento do fluxo inteiro: ``schedule`` manual|daily|weekly na
  definição + ``POST /api/v1/flows/run-due`` (ver router).

Templates: ``{{input}}`` (entrada do run), ``{{previous}}`` (saída da
etapa anterior) e ``{{steps.N}}`` (saída da etapa N, 1-based).
Variável desconhecida fica literal no texto (visível, não some).

Persistência sem mudar o schema: definição = artefato ``type='flow'``
com JSON em ``content``; execução = job ``kind='flow_run'`` com o
resultado completo (etapas) em ``result``.

Editor visual: cada nó pode trazer ``id`` estável e posição ``x``/``y``
no canvas, e a definição pode trazer ``edges`` ([{from, to}] por id).
As conexões são reais, não decorativas: definem a ordem de execução
(ordenação topológica estável; ciclo é rejeitado na validação). Sem
``edges`` (fluxos antigos), vale a ordem da lista ``nodes``. Não há
ramificação verdadeiro/falso nem execução paralela: o motor continua
sequencial e a condição só para o fluxo ou pula o próximo nó.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone

from .. import db
from ..config import Settings
from ..security import now_iso
from . import ai as ai_service
from . import automations as automations_service
from . import jobs as jobs_service
from .quotas import (QuotaExceeded, check_ai_quota, record_usage)

NODE_TYPES = ("ai_prompt", "document", "automation",
              "condition_contains", "wait")
SCHEDULES = ("manual", "daily", "weekly")
MAX_NODES = 50
MAX_WAIT_SECONDS = 3600
OUTPUT_PREVIEW_CHARS = 4000
MAX_CANVAS_COORD = 10000
_NODE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class FlowError(Exception):
    """Erro real de validação/execução do fluxo."""


def _canvas_coord(node: dict, key: str, index: int) -> float | None:
    value = node.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not 0 <= float(value) <= MAX_CANVAS_COORD:
        raise FlowError(
            f"Nó {index}: '{key}' deve ser número entre 0 e "
            f"{MAX_CANVAS_COORD} (posição no editor visual).")
    return round(float(value), 1)


def _validate_edges(raw_edges, node_ids: list[str]) -> list[dict]:
    """Valida conexões do editor; ids existentes, sem auto/duplicada."""
    if raw_edges is None:
        return []
    if not isinstance(raw_edges, list):
        raise FlowError("'edges' deve ser uma lista de conexões "
                        "{from, to}.")
    if len(raw_edges) > MAX_NODES * 4:
        raise FlowError(f"Máximo de {MAX_NODES * 4} conexões por fluxo.")
    known = set(node_ids)
    edges, seen = [], set()
    for position, edge in enumerate(raw_edges, start=1):
        if not isinstance(edge, dict):
            raise FlowError(f"Conexão {position} deve ser um objeto "
                            "{from, to}.")
        source, target = edge.get("from"), edge.get("to")
        if source not in known or target not in known:
            raise FlowError(
                f"Conexão {position}: 'from'/'to' devem ser ids de "
                "nós existentes no fluxo.")
        if source == target:
            raise FlowError(
                f"Conexão {position}: um nó não pode ligar nele mesmo.")
        if (source, target) in seen:
            raise FlowError(f"Conexão {position}: duplicada "
                            f"({source} → {target}).")
        seen.add((source, target))
        edges.append({"from": source, "to": target})
    return edges


def order_nodes(nodes: list[dict], edges: list[dict]) -> list[dict]:
    """Ordem de execução: topológica estável pelas conexões.

    Sem conexões, mantém a ordem da lista. Com conexões, um nó só
    entra depois de todos os seus antecessores; empate resolve pela
    ordem original da lista (nós soltos mantêm a posição relativa).
    Ciclo → FlowError (o motor sequencial não executa ciclo).
    """
    if not edges:
        return list(nodes)
    predecessors = {node["id"]: set() for node in nodes}
    for edge in edges:
        predecessors[edge["to"]].add(edge["from"])
    ordered, done, pending = [], set(), list(nodes)
    while pending:
        ready = [node for node in pending
                 if predecessors[node["id"]] <= done]
        if not ready:
            raise FlowError(
                "As conexões formam um ciclo; remova a ligação que "
                "volta para uma etapa anterior.")
        node = ready[0]
        ordered.append(node)
        done.add(node["id"])
        pending.remove(node)
    return ordered


def validate_definition(definition) -> dict:
    """Valida e normaliza a definição; FlowError com motivo claro."""
    if not isinstance(definition, dict):
        raise FlowError("Definição do fluxo deve ser um objeto JSON.")
    nodes = definition.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise FlowError("O fluxo precisa de ao menos um nó em 'nodes'.")
    if len(nodes) > MAX_NODES:
        raise FlowError(f"Máximo de {MAX_NODES} nós por fluxo.")
    schedule = definition.get("schedule") or "manual"
    if schedule not in SCHEDULES:
        raise FlowError(f"schedule inválido: {schedule!r} "
                        f"(use {', '.join(SCHEDULES)}).")
    # Ids do editor: estáveis e únicos; ausentes ganham n<posição>
    # sem colidir com os informados (fluxos antigos seguem válidos).
    provided_ids = [str(node.get("id")) for node in nodes
                    if isinstance(node, dict) and node.get("id")]
    normalized = []
    used_ids: set[str] = set()
    for index, node in enumerate(nodes, start=1):
        if not isinstance(node, dict):
            raise FlowError(f"Nó {index} deve ser um objeto.")
        kind = node.get("type")
        if kind not in NODE_TYPES:
            raise FlowError(
                f"Nó {index}: type inválido {kind!r} "
                f"(use {', '.join(NODE_TYPES)}).")
        node_id = node.get("id")
        if node_id is None or node_id == "":
            candidate = f"n{index}"
            suffix = 1
            while candidate in used_ids or candidate in provided_ids:
                suffix += 1
                candidate = f"n{index}_{suffix}"
            node_id = candidate
        elif not isinstance(node_id, str) or not _NODE_ID_RE.match(node_id):
            raise FlowError(
                f"Nó {index}: 'id' deve ter 1–64 caracteres "
                "(letras, números, '-' ou '_').")
        if node_id in used_ids:
            raise FlowError(f"Nó {index}: 'id' duplicado {node_id!r}.")
        used_ids.add(node_id)
        clean = {"id": node_id, "type": kind,
                 "name": str(node.get("name") or f"Etapa {index}")[:120]}
        for axis in ("x", "y"):
            coord = _canvas_coord(node, axis, index)
            if coord is not None:
                clean[axis] = coord
        if kind == "ai_prompt":
            prompt = str(node.get("prompt") or "").strip()
            if not prompt:
                raise FlowError(f"Nó {index} (ai_prompt): 'prompt' vazio.")
            clean["prompt"] = prompt[:8000]
            mode = node.get("mode") or ai_service.DEFAULT_MODE
            try:
                clean["mode"] = ai_service.normalize_mode(mode)
            except ValueError as exc:
                raise FlowError(f"Nó {index}: {exc}") from exc
        elif kind == "document":
            template = str(node.get("template") or "").strip()
            if not template:
                raise FlowError(f"Nó {index} (document): 'template' vazio.")
            clean["title"] = str(node.get("title") or clean["name"])[:160]
            clean["template"] = template[:50000]
        elif kind == "automation":
            automation_id = node.get("automation_id")
            if isinstance(automation_id, bool) \
                    or not isinstance(automation_id, int) \
                    or automation_id < 1:
                raise FlowError(
                    f"Nó {index} (automation): 'automation_id' deve ser "
                    "o id numérico de uma automação sua.")
            clean["automation_id"] = automation_id
        elif kind == "condition_contains":
            contains = str(node.get("contains") or "")
            if not contains:
                raise FlowError(
                    f"Nó {index} (condition_contains): 'contains' vazio.")
            clean["contains"] = contains[:500]
            clean["text"] = str(node.get("text") or "{{previous}}")[:8000]
            clean["case_sensitive"] = bool(node.get("case_sensitive"))
            on_false = node.get("on_false") or "stop"
            if on_false not in ("stop", "skip_next"):
                raise FlowError(
                    f"Nó {index}: on_false deve ser 'stop' ou 'skip_next'.")
            clean["on_false"] = on_false
        elif kind == "wait":
            seconds = node.get("seconds")
            if not isinstance(seconds, (int, float)) \
                    or not 0 <= float(seconds) <= MAX_WAIT_SECONDS:
                raise FlowError(
                    f"Nó {index} (wait): 'seconds' entre 0 e "
                    f"{MAX_WAIT_SECONDS}.")
            clean["seconds"] = float(seconds)
        normalized.append(clean)
    edges = _validate_edges(definition.get("edges"),
                            [node["id"] for node in normalized])
    # Nós gravados já na ordem de execução definida pelas conexões:
    # {{steps.N}}, etapas do job e selos do editor falam a mesma ordem.
    return {
        "nodes": order_nodes(normalized, edges),
        "edges": edges,
        "schedule": schedule,
        "next_run_at": definition.get("next_run_at"),
        "last_run_at": definition.get("last_run_at"),
    }


def next_run_at(schedule: str, from_dt: datetime | None = None) -> str | None:
    if schedule == "manual":
        return None
    base = from_dt or datetime.now(timezone.utc)
    delta = timedelta(days=1) if schedule == "daily" else timedelta(days=7)
    return (base + delta).isoformat(timespec="seconds")


def render_template(template: str, *, input_text: str,
                    outputs: list[str]) -> str:
    previous = outputs[-1] if outputs else ""

    def replace(match: re.Match) -> str:
        key = match.group(1).strip()
        if key == "input":
            return input_text
        if key == "previous":
            return previous
        step = re.fullmatch(r"steps\.(\d+)", key)
        if step:
            position = int(step.group(1)) - 1
            if 0 <= position < len(outputs):
                return outputs[position]
        return match.group(0)  # desconhecida: fica literal, visível

    return re.sub(r"\{\{\s*([^{}]+?)\s*\}\}", replace, template)


async def _run_node(settings: Settings, user, workspace_id: int,
                    node: dict, *, input_text: str,
                    outputs: list[str]) -> dict:
    """Executa um nó. Retorna {output, artifact_id?, detail?}."""
    kind = node["type"]
    if kind == "ai_prompt":
        # Cota de IA do plano vale também dentro do fluxo.
        check_ai_quota(settings, user)
        prompt = render_template(node["prompt"], input_text=input_text,
                                 outputs=outputs)
        try:
            answer, usage = await ai_service.complete_chat(
                settings,
                [{"role": "system", "content": ai_service.IDENTITY_PROMPT},
                 {"role": "user", "content": prompt}],
                mode=node.get("mode") or ai_service.DEFAULT_MODE)
        except ai_service.ProviderNotConfigured as exc:
            raise FlowError(
                f"IA não configurada neste servidor: {exc}") from exc
        except ai_service.ProviderError as exc:
            raise FlowError(f"Provedor de IA falhou: {exc}") from exc
        if not answer.strip():
            raise FlowError("A IA respondeu vazio.")
        record_usage(user["id"], workspace_id, "ai_message", 1,
                     {"source": "flow", "mode": node.get("mode")})
        record_usage(
            user["id"], workspace_id, "ai_usage",
            int((usage or {}).get("total_tokens") or 0),
            {"source": "flow", "usage": usage})
        return {"output": answer.strip(),
                "detail": {"usage": usage, "mode": node.get("mode")}}
    if kind == "document":
        content = render_template(node["template"], input_text=input_text,
                                  outputs=outputs)
        now = now_iso()
        artifact_id = db.execute(
            "INSERT INTO artifacts"
            " (workspace_id, owner_id, project_id, conversation_id, type,"
            "  name, content, storage_path, version, created_at, updated_at)"
            " VALUES (?, ?, NULL, NULL, 'document', ?, ?, NULL, 1, ?, ?)",
            (workspace_id, user["id"], node["title"], content, now, now))
        return {"output": content, "artifact_id": artifact_id}
    if kind == "automation":
        automation = db.query_one(
            "SELECT * FROM automations WHERE id = ? AND owner_id = ?",
            (node["automation_id"], user["id"]))
        if automation is None:
            raise FlowError(
                f"Automação {node['automation_id']} não encontrada "
                "(ou não é sua).")
        try:
            run = await automations_service.run_automation(
                settings, automation, user, trigger="flow")
        except QuotaExceeded:
            raise
        except Exception as exc:
            raise FlowError(f"Automação falhou: {exc}") from exc
        return {"output": run["result_text"],
                "artifact_id": run["result_artifact_id"],
                "detail": {"automation_run_id": run["id"],
                           "source": run["source"]}}
    if kind == "condition_contains":
        text = render_template(node["text"], input_text=input_text,
                               outputs=outputs)
        needle = node["contains"]
        haystack, target = (text, needle) if node["case_sensitive"] \
            else (text.lower(), needle.lower())
        matched = target in haystack
        return {"output": "true" if matched else "false",
                "detail": {"matched": matched, "contains": needle}}
    if kind == "wait":
        await asyncio.sleep(node["seconds"])
        return {"output": f"Aguardou {node['seconds']:g}s.",
                "detail": {"seconds": node["seconds"]}}
    raise FlowError(f"Tipo de nó desconhecido: {kind!r}")  # inalcançável


async def execute_flow(settings: Settings, job_id: int,
                       payload: dict) -> None:
    """Executa o fluxo inteiro (thread do router). Reembolsa em falha.

    Reembolso: só o ``flow_run``. Nós de IA/automação que já concluíram
    consumiram provedor/cota de verdade e ficam no ledger — documentado
    no resultado (``quota_note``).
    """
    user_id = payload["user_id"]
    workspace_id = payload["workspace_id"]
    definition = payload["definition"]
    input_text = payload.get("input") or ""
    nodes = definition["nodes"]
    steps: list[dict] = []
    outputs: list[str] = []
    skip_next = False
    stopped_reason: str | None = None
    try:
        user = db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))
        if user is None:
            raise FlowError("Usuário do job não existe mais.")
        for index, node in enumerate(nodes, start=1):
            base = {"index": index, "type": node["type"],
                    "name": node["name"]}
            if stopped_reason is not None or skip_next:
                reason = stopped_reason or "Pulada por condição anterior."
                steps.append({**base, "status": "skipped",
                              "output": None, "artifact_id": None,
                              "error": reason, "started_at": None,
                              "finished_at": None})
                outputs.append("")
                skip_next = False
                continue
            jobs_service.update_job(
                job_id, status="running",
                progress=int(90 * (index - 1) / len(nodes)),
                stage=f"Etapa {index}/{len(nodes)}: {node['name']}")
            started = now_iso()
            try:
                outcome = await _run_node(
                    settings, user, workspace_id, node,
                    input_text=input_text, outputs=outputs)
            except QuotaExceeded as exc:
                steps.append({**base, "status": "failed", "output": None,
                              "artifact_id": None, "error": exc.message,
                              "started_at": started,
                              "finished_at": now_iso()})
                raise FlowError(exc.message) from exc
            except Exception as exc:
                steps.append({**base, "status": "failed", "output": None,
                              "artifact_id": None,
                              "error": str(exc)[:500],
                              "started_at": started,
                              "finished_at": now_iso()})
                raise
            outputs.append(outcome["output"])
            steps.append({
                **base, "status": "completed",
                "output": outcome["output"][:OUTPUT_PREVIEW_CHARS],
                "output_truncated":
                    len(outcome["output"]) > OUTPUT_PREVIEW_CHARS,
                "artifact_id": outcome.get("artifact_id"),
                "detail": outcome.get("detail"),
                "error": None, "started_at": started,
                "finished_at": now_iso(),
            })
            if node["type"] == "condition_contains" \
                    and outcome["output"] == "false":
                if node["on_false"] == "skip_next":
                    skip_next = True
                else:
                    stopped_reason = (
                        f"Condição da etapa {index} não atendida "
                        f"(texto não contém {node['contains']!r}); "
                        "fluxo encerrado aqui.")
        result = {
            "flow_id": payload.get("flow_id"),
            "flow_name": payload.get("flow_name"),
            "input": input_text[:1000],
            "steps": steps,
            "output": next(
                (s["output"] for s in reversed(steps)
                 if s["status"] == "completed"), None),
            "stopped_reason": stopped_reason,
            "quota_note": (
                "1 flow_run consumido. Nós de IA/automação concluídos "
                "consomem a cota própria deles (ledger separado)."),
        }
        if jobs_service.finish_job(
                job_id, "completed",
                f"Fluxo concluído ({len(steps)} etapas)",
                result=result):
            record_usage(user_id, workspace_id, "flow_run_done", 0,
                         {"job_id": job_id,
                          "flow_id": payload.get("flow_id"),
                          "steps_completed": sum(
                              1 for s in steps
                              if s["status"] == "completed"),
                          "steps_skipped": sum(
                              1 for s in steps
                              if s["status"] == "skipped")})
    except Exception as exc:
        result = {
            "flow_id": payload.get("flow_id"),
            "flow_name": payload.get("flow_name"),
            "steps": steps,
            "quota_note": (
                "flow_run reembolsado. Nós de IA/automação já concluídos "
                "antes da falha mantêm o consumo real deles no ledger."),
        }
        if jobs_service.finish_job(job_id, "failed", str(exc)[:300],
                                   result=result, error=str(exc)[:500]):
            record_usage(user_id, workspace_id, "flow_run_refund", -1,
                         {"job_id": job_id, "reason": str(exc)[:200]})
