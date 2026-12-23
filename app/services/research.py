"""Pesquisa documental (seção 21) sobre o conteúdo do próprio usuário.

Modo documental (sempre disponível, sem custo de IA): busca textual
insensível a acento/caixa em projetos (nome, descrição e arquivos),
artefatos e memórias DO USUÁRIO, com trechos e fonte citada por
resultado; comparação extrativa entre dois documentos; relatório em
Markdown montado só com trechos encontrados e citações — nada é
inventado nem resumido por modelo.

Modo web: só funciona com provedor configurado por ambiente
(``PANDORA_WEB_SEARCH_PROVIDER`` = brave|tavily e
``PANDORA_WEB_SEARCH_API_KEY``). Sem provedor, ``web_status`` diz isso
honestamente e a busca web responde erro claro; o modo documental
continua funcionando. Nenhuma chave fica no código/repo.
"""
from __future__ import annotations

import os
import re
import unicodedata
from collections import Counter
from datetime import datetime, timezone

from .. import db

SOURCES = ("projects", "artifacts", "memories")
_MAX_DOCS_PER_SOURCE = 1000
_MAX_CONTENT_CHARS = 200_000     # teto de leitura por documento
_MAX_RESULTS = 50
_SNIPPET_RADIUS = 140
_STOPWORDS = {
    "a", "ao", "aos", "as", "com", "como", "da", "das", "de", "do", "dos",
    "e", "em", "foi", "for", "in", "is", "na", "nas", "no", "nos", "o",
    "of", "os", "para", "por", "que", "se", "the", "to", "um", "uma",
}


def _normalize(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in folded if not unicodedata.combining(c)).lower()


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]{2,}", _normalize(text))
            if t not in _STOPWORDS]


def _documents(user_id: int, sources: tuple[str, ...]) -> list[dict]:
    """Documentos do usuário: {source_type, source_id, title, text, extra}."""
    docs: list[dict] = []
    if "projects" in sources:
        for row in db.query_all(
                "SELECT id, name, description FROM projects"
                " WHERE owner_id = ? ORDER BY updated_at DESC LIMIT ?",
                (user_id, _MAX_DOCS_PER_SOURCE)):
            docs.append({
                "source_type": "project", "source_id": row["id"],
                "title": row["name"],
                "text": f"{row['name']}\n{row['description'] or ''}",
                "project_id": row["id"], "path": None})
        for row in db.query_all(
                "SELECT f.id, f.project_id, f.path, f.content, p.name AS pname"
                " FROM project_files f JOIN projects p ON p.id = f.project_id"
                " WHERE p.owner_id = ? AND f.content IS NOT NULL"
                " ORDER BY f.updated_at DESC LIMIT ?",
                (user_id, _MAX_DOCS_PER_SOURCE)):
            docs.append({
                "source_type": "project_file", "source_id": row["id"],
                "title": f"{row['pname']} / {row['path']}",
                "text": (row["content"] or "")[:_MAX_CONTENT_CHARS],
                "project_id": row["project_id"], "path": row["path"]})
    if "artifacts" in sources:
        for row in db.query_all(
                "SELECT id, name, type, content, project_id FROM artifacts"
                " WHERE owner_id = ? ORDER BY updated_at DESC LIMIT ?",
                (user_id, _MAX_DOCS_PER_SOURCE)):
            docs.append({
                "source_type": "artifact", "source_id": row["id"],
                "title": row["name"],
                "text": f"{row['name']}\n{(row['content'] or '')[:_MAX_CONTENT_CHARS]}",
                "project_id": row["project_id"], "path": None,
                "artifact_type": row["type"]})
    if "memories" in sources:
        for row in db.query_all(
                "SELECT id, content FROM memories WHERE owner_id = ?"
                " ORDER BY updated_at DESC LIMIT ?",
                (user_id, _MAX_DOCS_PER_SOURCE)):
            docs.append({
                "source_type": "memory", "source_id": row["id"],
                "title": "Memória", "text": row["content"] or "",
                "project_id": None, "path": None})
    return docs


def _citation(doc: dict) -> dict:
    labels = {"project": "Projeto", "project_file": "Arquivo de projeto",
              "artifact": "Artefato", "memory": "Memória"}
    return {
        "source_type": doc["source_type"], "source_id": doc["source_id"],
        "project_id": doc.get("project_id"), "path": doc.get("path"),
        "title": doc["title"],
        "label": f"{labels.get(doc['source_type'], doc['source_type'])}"
                 f" #{doc['source_id']}: {doc['title']}",
    }


def _snippets(text: str, terms: list[str], max_snippets: int = 3) -> list[str]:
    normalized = _normalize(text)
    hits: list[int] = []
    for term in terms:
        start = 0
        while True:
            idx = normalized.find(term, start)
            if idx < 0:
                break
            hits.append(idx)
            start = idx + len(term)
    snippets: list[str] = []
    for idx in sorted(hits):
        lo = max(0, idx - _SNIPPET_RADIUS)
        hi = min(len(text), idx + _SNIPPET_RADIUS)
        snippet = " ".join(text[lo:hi].split())
        if lo > 0:
            snippet = "…" + snippet
        if hi < len(text):
            snippet += "…"
        if any(snippet[:60] in s or s[:60] in snippet for s in snippets):
            continue
        snippets.append(snippet)
        if len(snippets) >= max_snippets:
            break
    return snippets


def search(user_id: int, query: str,
           sources: tuple[str, ...] = SOURCES,
           limit: int = 20) -> dict:
    """Busca documental: todos os termos contam; ranking por ocorrências."""
    terms = _tokens(query)
    if not terms:
        raise ValueError("Informe termos de busca com pelo menos 2 letras.")
    chosen = tuple(s for s in sources if s in SOURCES) or SOURCES
    results = []
    docs = _documents(user_id, chosen)
    for doc in docs:
        normalized = _normalize(doc["text"])
        counts = {t: normalized.count(t) for t in terms}
        matched = [t for t, c in counts.items() if c > 0]
        if not matched:
            continue
        score = sum(counts.values()) + 5 * len(matched)
        results.append({
            "score": score, "matched_terms": matched,
            "occurrences": sum(counts.values()),
            "snippets": _snippets(doc["text"], matched),
            "source": _citation(doc),
        })
    results.sort(key=lambda r: (-r["score"], r["source"]["source_id"]))
    limit = max(1, min(limit, _MAX_RESULTS))
    return {
        "query": query, "terms": terms, "mode": "documental",
        "sources_searched": list(chosen),
        "documents_scanned": len(docs),
        "total_matches": len(results),
        "results": results[:limit],
    }


def get_document(user_id: int, source_type: str, source_id: int) -> dict | None:
    """Um documento do usuário por referência (isolamento por owner)."""
    for doc in _documents(user_id, SOURCES):
        if doc["source_type"] == source_type and doc["source_id"] == source_id:
            return doc
    return None


def compare(user_id: int, a_type: str, a_id: int,
            b_type: str, b_id: int) -> dict | None:
    """Comparação extrativa: termos comuns/exclusivos e similaridade."""
    doc_a = get_document(user_id, a_type, a_id)
    doc_b = get_document(user_id, b_type, b_id)
    if doc_a is None or doc_b is None:
        return None
    tokens_a, tokens_b = _tokens(doc_a["text"]), _tokens(doc_b["text"])
    set_a, set_b = set(tokens_a), set(tokens_b)
    common = set_a & set_b
    union = set_a | set_b
    count_a, count_b = Counter(tokens_a), Counter(tokens_b)
    top = lambda counter, keep: [  # noqa: E731
        {"term": t, "occurrences": c}
        for t, c in counter.most_common(200) if t in keep][:15]
    return {
        "a": {**_citation(doc_a), "characters": len(doc_a["text"]),
              "words": len(tokens_a), "unique_terms": len(set_a)},
        "b": {**_citation(doc_b), "characters": len(doc_b["text"]),
              "words": len(tokens_b), "unique_terms": len(set_b)},
        "similarity_jaccard": round(len(common) / len(union), 4) if union else 0.0,
        "common_terms_count": len(common),
        "common_terms": top(count_a + count_b, common),
        "only_in_a": top(count_a, set_a - set_b),
        "only_in_b": top(count_b, set_b - set_a),
        "method": "Comparação extrativa de vocabulário (sem IA): "
                  "similaridade de Jaccard sobre os termos dos dois textos.",
    }


def build_report(user_id: int, query: str,
                 sources: tuple[str, ...] = SOURCES,
                 title: str | None = None) -> tuple[str, str, dict]:
    """Relatório Markdown só com trechos encontrados + citações.

    Retorna (título, markdown, resultado_da_busca). O chamador salva
    como artefato (com cota de armazenamento) se quiser persistir.
    """
    found = search(user_id, query, sources, limit=_MAX_RESULTS)
    report_title = (title or f"Pesquisa: {query}").strip()[:200]
    today = datetime.now(timezone.utc).date().isoformat()
    lines = [
        f"# {report_title}", "",
        f"- **Consulta:** {query}",
        f"- **Data:** {today} (UTC)",
        "- **Modo:** pesquisa documental nos seus projetos, artefatos e "
        "memórias (trechos literais, sem resumo por IA)",
        f"- **Documentos examinados:** {found['documents_scanned']}",
        f"- **Documentos com ocorrência:** {found['total_matches']}",
        "",
    ]
    if not found["results"]:
        lines += ["Nenhum documento seu contém os termos buscados. "
                  "Nada foi inventado para preencher este relatório.", ""]
    for i, result in enumerate(found["results"], 1):
        src = result["source"]
        lines += [f"## {i}. {src['title']}", "",
                  f"Fonte: [{src['label']}] · termos encontrados: "
                  f"{', '.join(result['matched_terms'])} · "
                  f"{result['occurrences']} ocorrência(s)", ""]
        for snippet in result["snippets"]:
            lines += [f"> {snippet}", ""]
    lines += ["---",
              "Relatório gerado pela pesquisa documental do Pandora Astra. "
              "Cada trecho acima foi copiado da fonte citada."]
    return report_title, "\n".join(lines), found


# --- Pesquisa web (só com provedor configurado) ---

def web_status() -> dict:
    provider = os.environ.get("PANDORA_WEB_SEARCH_PROVIDER", "").strip().lower()
    has_key = bool(os.environ.get("PANDORA_WEB_SEARCH_API_KEY", "").strip())
    configured = provider in ("brave", "tavily") and has_key
    return {
        "configured": configured,
        "provider": provider if configured else None,
        "message": ("Pesquisa web ativa via provedor configurado."
                    if configured else
                    "Pesquisa web não configurada neste servidor (sem "
                    "provedor/chave). A pesquisa documental nos seus "
                    "projetos, artefatos e memórias funciona normalmente."),
    }


async def web_search(query: str, limit: int = 10) -> list[dict]:
    """Chama o provedor configurado. Levanta RuntimeError sem provedor."""
    import httpx

    status = web_status()
    if not status["configured"]:
        raise RuntimeError(status["message"])
    key = os.environ["PANDORA_WEB_SEARCH_API_KEY"].strip()
    limit = max(1, min(limit, 20))
    async with httpx.AsyncClient(timeout=20.0) as client:
        if status["provider"] == "brave":
            resp = await client.get(
                "https://api.search.brave.com/res/v1/web/search",
                params={"q": query, "count": limit},
                headers={"X-Subscription-Token": key,
                         "Accept": "application/json"})
            resp.raise_for_status()
            items = (resp.json().get("web") or {}).get("results") or []
            return [{"title": i.get("title", ""), "url": i.get("url", ""),
                     "snippet": i.get("description", "")} for i in items]
        resp = await client.post(
            "https://api.tavily.com/search",
            json={"api_key": key, "query": query, "max_results": limit})
        resp.raise_for_status()
        items = resp.json().get("results") or []
        return [{"title": i.get("title", ""), "url": i.get("url", ""),
                 "snippet": i.get("content", "")} for i in items]
