"""Quality Engine + Performance Lab do Pandora Astra (seções 70 e 72).

**Quality Engine** avalia um projeto gerado (arquivos reais de
``project_files`` ou lista em memória) sem executar código do projeto:
estrutura HTML básica, links internos, acessibilidade (``alt``, ``lang``,
contraste simples), responsivo (meta viewport), tamanho e padrões
perigosos de segurança. Cada verificação devolve ``PASS``, ``FAIL``,
``WARNING`` ou ``NOT_RUN`` (sem objeto para avaliar — ex.: contraste sem
par cor/fundo declarado; ``NOT_RUN`` nunca infla a nota).

**Pontuação documentada** (pesos somam 100):

===========================  =====
verificação                  peso
===========================  =====
files_present                   5
entry_point                    10
html_structure                 15
internal_links                 15
accessibility_images_alt       10
accessibility_lang              5
accessibility_contrast         10
responsive_viewport            10
size_budget                     5
security_dangerous_patterns    10
security_external_resources     5
===========================  =====

``PASS`` vale 100% do peso, ``WARNING`` 50%, ``FAIL`` 0% e ``NOT_RUN``
sai do denominador. ``score = 100 * pontos / peso_avaliado`` (1 casa).
Faixas: ≥90 excelente, ≥75 bom, ≥60 regular, ≥40 fraco, <40 crítico.
Status geral: ``FAIL`` se qualquer verificação falhar; senão ``WARNING``
se houver aviso; senão ``PASS``; ``NOT_RUN`` se nada foi avaliado.

**Performance Lab** mede endpoints locais (health, lista de projetos,
capabilities) de forma sequencial com percentis, salva baseline
(JSON ou o ``PERFORMANCE_BASELINE.md`` com JSON embutido) e compara uma
medição nova contra o baseline com limiares documentados. É medição de
latência local, não teste de carga/concorrência nem de produção.
"""
from __future__ import annotations

import json
import platform
import posixpath
import re
import statistics
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import unquote, urlsplit

from .observability import latency_stats, percentile, sanitize_text

PASS, FAIL, WARNING, NOT_RUN = "PASS", "FAIL", "WARNING", "NOT_RUN"
SCHEMA_VERSION = 1

CHECK_WEIGHTS: dict[str, int] = {
    "files_present": 5,
    "entry_point": 10,
    "html_structure": 15,
    "internal_links": 15,
    "accessibility_images_alt": 10,
    "accessibility_lang": 5,
    "accessibility_contrast": 10,
    "responsive_viewport": 10,
    "size_budget": 5,
    "security_dangerous_patterns": 10,
    "security_external_resources": 5,
}

CHECK_CATALOG: list[dict] = [
    {"id": "files_present", "category": "arquivos", "weight": 5,
     "title": "Arquivos do projeto",
     "description": "Projeto tem arquivos, sem caminho duplicado ou inseguro (../, absoluto)."},
    {"id": "entry_point", "category": "arquivos", "weight": 10,
     "title": "Página de entrada (index.html)",
     "description": "index.html na raiz (PASS), HTML fora da raiz (WARNING) ou nenhum HTML (FAIL)."},
    {"id": "html_structure", "category": "html", "weight": 15,
     "title": "Estrutura HTML básica",
     "description": "DOCTYPE, html/head/body/title/charset, tags fechadas e ids únicos (parser da stdlib, sem executar JS)."},
    {"id": "internal_links", "category": "links", "weight": 15,
     "title": "Links e referências internas",
     "description": "href/src/action/poster e url() do CSS apontando para arquivo existente no projeto."},
    {"id": "accessibility_images_alt", "category": "acessibilidade", "weight": 10,
     "title": "Texto alternativo das imagens",
     "description": "Toda <img> com alt; alt ausente é FAIL, alt vazio (decorativa?) é WARNING."},
    {"id": "accessibility_lang", "category": "acessibilidade", "weight": 5,
     "title": "Idioma da página (lang)",
     "description": "<html lang=\"pt-BR\"> presente e em formato válido."},
    {"id": "accessibility_contrast", "category": "acessibilidade", "weight": 10,
     "title": "Contraste de cores (simples)",
     "description": "Pares color/background declarados no mesmo bloco CSS ou style inline; razão WCAG ≥4.5 PASS, 3–4.5 WARNING, <3 FAIL. Sem par declarado: NOT_RUN (cascata não é inferida)."},
    {"id": "responsive_viewport", "category": "responsivo", "weight": 10,
     "title": "Meta viewport responsiva",
     "description": "meta viewport com width=device-width; presença de @media no CSS é informada."},
    {"id": "size_budget", "category": "tamanho", "weight": 5,
     "title": "Orçamento de tamanho",
     "description": "Total, maior arquivo e HTML dentro dos limiares documentados; arquivo vazio é WARNING."},
    {"id": "security_dangerous_patterns", "category": "segurança", "weight": 10,
     "title": "Padrões perigosos",
     "description": "eval/new Function/document.write, javascript:, segredo embutido, shell=True, pickle, innerHTML, handlers inline etc. Trechos são sanitizados — segredo nunca é ecoado."},
    {"id": "security_external_resources", "category": "segurança", "weight": 5,
     "title": "Recursos externos",
     "description": "Script/CSS externo sem integrity é WARNING; script via http:// (mixed content) é FAIL."},
]

_TEXT_EXTENSIONS = {
    ".html", ".htm", ".css", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".json",
    ".md", ".txt", ".py", ".xml", ".svg", ".csv", ".yml", ".yaml", ".toml",
    ".php", ".rb", ".java", ".cs", ".go", ".sh", ".sql", ".webmanifest",
}
_CODE_EXTENSIONS = {
    ".html", ".htm", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".py", ".php",
    ".rb", ".java", ".cs", ".go", ".sh",
}
_HTML_EXTENSIONS = {".html", ".htm"}
_MAX_DETAILS = 20
_MAX_SCAN_CHARS_PER_FILE = 1_000_000
_MAX_SCAN_FILES = 500


@dataclass(frozen=True)
class QualityThresholds:
    """Limiares do orçamento de tamanho (bytes) e da contagem de arquivos."""
    total_warn_bytes: int = 2 * 1024 * 1024      # 2 MiB
    total_fail_bytes: int = 8 * 1024 * 1024      # 8 MiB
    file_warn_bytes: int = 1 * 1024 * 1024       # 1 MiB
    file_fail_bytes: int = 4 * 1024 * 1024       # 4 MiB
    html_warn_bytes: int = 512 * 1024            # 512 KiB
    max_files_warn: int = 500


@dataclass
class _ProjectFile:
    path: str
    content: str | None          # texto decodificado (None = binário/sem leitura)
    size_bytes: int
    truncated: bool = False

    @property
    def extension(self) -> str:
        return Path(self.path).suffix.lower()


def _normalize_input_files(files: Iterable[Any]) -> list[_ProjectFile]:
    """Aceita dicts {path, content, size_bytes}, tuplas (path, content)
    ou objetos com atributos equivalentes. Conteúdo bytes é decodificado
    como UTF-8 quando plausível; binário vira ``content=None``."""
    normalized: list[_ProjectFile] = []
    for item in files:
        if isinstance(item, Mapping):
            path = str(item.get("path") or "")
            content = item.get("content")
            size = item.get("size_bytes")
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            path, content, size = str(item[0]), item[1], None
        else:
            path = str(getattr(item, "path", "") or "")
            content = getattr(item, "content", None)
            size = getattr(item, "size_bytes", None)
        path = path.strip().replace("\\", "/") if path else path
        while path.startswith("./"):
            path = path[2:]
        # "../" e "/" inicial são preservados de propósito: a verificação
        # files_present os reprova como caminho inseguro.
        text: str | None = None
        truncated = False
        if isinstance(content, bytes):
            if size is None:
                size = len(content)
            if b"\x00" not in content[:8192]:
                try:
                    text = content.decode("utf-8")
                except UnicodeDecodeError:
                    text = None
        elif isinstance(content, str):
            text = content
            if size is None:
                size = len(content.encode("utf-8"))
        if text is not None and len(text) > _MAX_SCAN_CHARS_PER_FILE:
            text = text[:_MAX_SCAN_CHARS_PER_FILE]
            truncated = True
        normalized.append(_ProjectFile(
            path=path, content=text,
            size_bytes=int(size) if size is not None else 0,
            truncated=truncated))
    return normalized


def _check(check_id: str, status: str, message: str,
           details: list[str] | None = None,
           metrics: dict | None = None) -> dict:
    weight = CHECK_WEIGHTS[check_id]
    earned = {PASS: float(weight), WARNING: weight / 2.0,
              FAIL: 0.0, NOT_RUN: None}[status]
    catalog = next(c for c in CHECK_CATALOG if c["id"] == check_id)
    return {
        "id": check_id, "title": catalog["title"],
        "category": catalog["category"], "status": status,
        "weight": weight, "earned_points": earned,
        "message": message,
        "details": (details or [])[:_MAX_DETAILS],
        "metrics": metrics or {},
    }


# ---------------------------------------------------------------------------
# Parser HTML (stdlib; não executa nada)
# ---------------------------------------------------------------------------

_VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}
_OPTIONAL_CLOSE = {
    "p", "li", "dt", "dd", "tr", "td", "th", "thead", "tbody", "option",
    "head", "body", "html",
}
_LINK_ATTRS = {"href", "src", "action", "poster", "data", "background"}


class _HtmlAudit(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.doctype = False
        self.tags: dict[str, int] = {}
        self.stack: list[str] = []
        self.structure_issues: list[str] = []
        self.html_attrs: dict[str, str] = {}
        self.title_parts: list[str] = []
        self.metas: list[dict[str, str]] = []
        self.images: list[dict[str, str]] = []
        self.links: list[tuple[str, str, str]] = []  # (tag, attr, valor)
        self.inline_handlers: list[str] = []
        self.inline_styles: list[str] = []
        self.style_blocks: list[str] = []
        self.external: list[dict] = []  # script/link/img externos
        self.blank_targets: list[str] = []
        self._ids: dict[str, int] = {}
        self._in_title = False
        self._in_style = False

    # -- helpers ---------------------------------------------------------
    def _record(self, tag: str, attrs: list) -> dict[str, str]:
        attr = {name.lower(): (value or "") for name, value in attrs}
        self.tags[tag] = self.tags.get(tag, 0) + 1
        line = self.getpos()[0]
        if tag == "html" and not self.html_attrs:
            self.html_attrs = attr
        if tag == "meta":
            self.metas.append(attr)
        if tag == "img":
            self.images.append(attr)
        for name, value in attr.items():
            if name in _LINK_ATTRS and value:
                self.links.append((tag, name, value))
            if name.startswith("on") and len(name) > 2:
                self.inline_handlers.append(
                    f"<{tag} {name}=...> linha {line}")
            if name == "style" and value:
                self.inline_styles.append(value)
        if attr.get("id"):
            self._ids[attr["id"]] = self._ids.get(attr["id"], 0) + 1
        if tag in {"script", "link", "img"}:
            url = attr.get("src") or attr.get("href") or ""
            if re.match(r"(?i)^(https?:)?//", url):
                self.external.append({
                    "tag": tag, "url": sanitize_text(url, max_len=160),
                    "integrity": bool(attr.get("integrity")),
                    "rel": attr.get("rel", ""), "line": line})
        if tag == "a" and attr.get("target", "").lower() == "_blank":
            rel = attr.get("rel", "").lower()
            if "noopener" not in rel and "noreferrer" not in rel:
                self.blank_targets.append(
                    f"<a target=_blank> sem rel=noopener linha {line}")
        return attr

    # -- eventos ---------------------------------------------------------
    def handle_decl(self, decl: str) -> None:
        if decl.strip().lower().startswith("doctype"):
            self.doctype = True

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self._record(tag, attrs)
        if tag == "title":
            self._in_title = True
        if tag == "style":
            self._in_style = True
        if tag not in _VOID_TAGS:
            self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        self._record(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag == "style":
            self._in_style = False
        if tag in _VOID_TAGS:
            return
        if tag in self.stack:
            while self.stack and self.stack[-1] != tag:
                unclosed = self.stack.pop()
                if unclosed not in _OPTIONAL_CLOSE:
                    self.structure_issues.append(
                        f"<{unclosed}> não fechada antes de </{tag}>")
            if self.stack:
                self.stack.pop()
        elif tag not in _OPTIONAL_CLOSE:
            self.structure_issues.append(f"</{tag}> sem abertura correspondente")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if self._in_style:
            self.style_blocks.append(data)

    def finish(self) -> None:
        for tag in self.stack:
            if tag not in _OPTIONAL_CLOSE:
                self.structure_issues.append(f"<{tag}> não fechada no fim do arquivo")
        self.stack = []

    @property
    def title(self) -> str:
        return "".join(self.title_parts).strip()

    @property
    def duplicate_ids(self) -> list[str]:
        return sorted(i for i, n in self._ids.items() if n > 1)

    def meta_content(self, name: str) -> str | None:
        for meta in self.metas:
            if meta.get("name", "").lower() == name:
                return meta.get("content", "")
        return None

    @property
    def has_charset(self) -> bool:
        return any("charset" in m or "charset=" in m.get("content", "").lower()
                   for m in self.metas)


def _parse_html(text: str) -> _HtmlAudit:
    audit = _HtmlAudit()
    try:
        audit.feed(text)
        audit.close()
    except Exception as exc:  # parser tolerante; registra e segue
        audit.structure_issues.append(
            f"erro de parse: {sanitize_text(str(exc), max_len=120)}")
    audit.finish()
    return audit


# ---------------------------------------------------------------------------
# Contraste simples (WCAG)
# ---------------------------------------------------------------------------

_NAMED_COLORS = {
    "black": (0, 0, 0), "white": (255, 255, 255), "red": (255, 0, 0),
    "green": (0, 128, 0), "blue": (0, 0, 255), "yellow": (255, 255, 0),
    "gray": (128, 128, 128), "grey": (128, 128, 128),
    "silver": (192, 192, 192), "maroon": (128, 0, 0),
    "purple": (128, 0, 128), "fuchsia": (255, 0, 255),
    "lime": (0, 255, 0), "olive": (128, 128, 0), "navy": (0, 0, 128),
    "teal": (0, 128, 128), "aqua": (0, 255, 255),
    "orange": (255, 165, 0), "pink": (255, 192, 203),
    "brown": (165, 42, 42), "gold": (255, 215, 0),
}


def _parse_color(value: str) -> tuple[int, int, int] | None:
    text = value.strip().lower().removesuffix("!important").strip()
    if text in _NAMED_COLORS:
        return _NAMED_COLORS[text]
    match = re.fullmatch(r"#([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})", text)
    if match:
        hexpart = match.group(1)
        if len(hexpart) == 3:
            hexpart = "".join(c * 2 for c in hexpart)
        if len(hexpart) == 8 and hexpart[6:] not in {"ff"}:
            return None  # translúcido: fundo real desconhecido
        return tuple(int(hexpart[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
    match = re.fullmatch(
        r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})"
        r"(?:\s*,\s*(0|1|0?\.\d+))?\s*\)", text)
    if match:
        if match.group(4) is not None and float(match.group(4)) < 1:
            return None
        return tuple(min(255, int(match.group(i))) for i in (1, 2, 3))  # type: ignore[return-value]
    return None


def _contrast_ratio(fg: tuple, bg: tuple) -> float:
    def luminance(rgb: tuple) -> float:
        channels = []
        for value in rgb:
            c = value / 255.0
            channels.append(c / 12.92 if c <= 0.03928
                            else ((c + 0.055) / 1.055) ** 2.4)
        return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

    light, dark = sorted((luminance(fg), luminance(bg)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def _declarations(block: str) -> dict[str, str]:
    decls: dict[str, str] = {}
    for part in block.split(";"):
        if ":" in part:
            name, _, value = part.partition(":")
            decls[name.strip().lower()] = value.strip()
    return decls


def _contrast_pairs(css_texts: Iterable[str],
                    inline_styles: Iterable[str]) -> list[dict]:
    """Pares (cor, fundo) declarados juntos — sem inferir cascata/herança."""
    pairs: list[dict] = []

    def consider(block: str, origin: str) -> None:
        decls = _declarations(block)
        fg = _parse_color(decls["color"]) if "color" in decls else None
        bg_value = decls.get("background-color") or decls.get("background")
        bg = _parse_color(bg_value) if bg_value else None
        if fg and bg:
            pairs.append({"origin": origin,
                          "foreground": decls["color"],
                          "background": bg_value,
                          "ratio": round(_contrast_ratio(fg, bg), 2)})

    for css in css_texts:
        without_comments = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        for selector, block in re.findall(r"([^{}]+)\{([^{}]*)\}",
                                          without_comments):
            consider(block, f"CSS {selector.strip()[:60]}")
    for style in inline_styles:
        consider(style, "style inline")
    return pairs


# ---------------------------------------------------------------------------
# Padrões perigosos de segurança
# ---------------------------------------------------------------------------

_PLACEHOLDER_RE = re.compile(
    r"(?i)(example|exemplo|your[_-]?|seu[_-]|sua[_-]|xxx+|changeme|"
    r"placeholder|dummy|test[_-]?key|\$\{|process\.env|os\.environ|"
    r"import\.meta\.env|<[^>]+>)")

# (id, severidade, regex, descrição, só-código?)
_DANGEROUS_PATTERNS: list[tuple[str, str, re.Pattern, str, bool]] = [
    ("private_key", FAIL,
     re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
     "chave privada embutida no projeto", False),
    ("aws_access_key", FAIL, re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
     "chave de acesso AWS embutida", False),
    ("api_key_literal", FAIL,
     re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{16,}\b"),
     "chave de API (sk-...) embutida", False),
    ("github_token", FAIL,
     re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|"
                r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
     "token do GitHub embutido", False),
    ("hardcoded_secret", FAIL,
     re.compile(r"(?i)\b(api[_-]?key|secret|password|passwd|access[_-]?token)"
                r"\b\s*[:=]\s*['\"][^'\"]{8,}['\"]"),
     "segredo/senha literal no código", True),
    ("javascript_url", FAIL, re.compile(r"(?i)(?:href|src)\s*=\s*['\"]\s*javascript:"),
     "URL javascript: executável", True),
    ("eval", FAIL, re.compile(r"\beval\s*\("),
     "eval() executa texto como código", True),
    ("new_function", FAIL, re.compile(r"\bnew\s+Function\s*\("),
     "new Function() executa texto como código", True),
    ("document_write", FAIL, re.compile(r"\bdocument\.write\s*\("),
     "document.write() pode injetar HTML", True),
    ("shell_true", FAIL, re.compile(r"shell\s*=\s*True"),
     "subprocess com shell=True (injeção de comando)", True),
    ("os_system", FAIL, re.compile(r"\bos\.system\s*\("),
     "os.system() executa comando do sistema", True),
    ("pickle_loads", FAIL, re.compile(r"\bpickle\.loads?\s*\("),
     "pickle desserializa objetos arbitrários", True),
    ("yaml_load_unsafe", FAIL,
     re.compile(r"\byaml\.load\s*\((?![^)]*SafeLoader)"),
     "yaml.load sem SafeLoader", True),
    ("inner_html", WARNING,
     re.compile(r"\.(?:innerHTML|outerHTML)\s*\+?="),
     "atribuição a innerHTML/outerHTML (risco de XSS se vier de entrada)", True),
    ("insert_adjacent_html", WARNING,
     re.compile(r"\binsertAdjacentHTML\s*\("),
     "insertAdjacentHTML (risco de XSS se vier de entrada)", True),
    ("dangerously_set_inner_html", WARNING,
     re.compile(r"dangerouslySetInnerHTML"),
     "dangerouslySetInnerHTML (risco de XSS se vier de entrada)", True),
    ("sql_string_format", WARNING,
     re.compile(r"(?i)\b(?:execute|query)\s*\(\s*(?:f['\"]|['\"][^'\"]*['\"]\s*(?:%|\+|\.format))"),
     "SQL montado por concatenação/formatação (risco de injeção)", True),
    ("token_in_local_storage", WARNING,
     re.compile(r"localStorage\.setItem\s*\(\s*['\"][^'\"]*(?:token|senha|password)",
                re.I),
     "token/senha guardado em localStorage", True),
]


def _security_findings(files: list[_ProjectFile],
                       audits: dict[str, _HtmlAudit]) -> list[dict]:
    findings: list[dict] = []
    for project_file in files[:_MAX_SCAN_FILES]:
        if project_file.content is None:
            continue
        is_code = project_file.extension in _CODE_EXTENSIONS
        for line_number, line in enumerate(
                project_file.content.splitlines(), start=1):
            for pattern_id, severity, regex, description, code_only in \
                    _DANGEROUS_PATTERNS:
                if code_only and not is_code:
                    continue
                if not regex.search(line):
                    continue
                if pattern_id == "hardcoded_secret" and \
                        _PLACEHOLDER_RE.search(line):
                    continue
                findings.append({
                    "pattern": pattern_id, "severity": severity,
                    "file": project_file.path, "line": line_number,
                    "description": description,
                    # Trecho sanitizado: o valor do segredo nunca é ecoado.
                    "snippet": sanitize_text(line.strip(), max_len=160),
                })
                if len(findings) >= 100:
                    return findings
    for path, audit in audits.items():
        for handler in audit.inline_handlers[:10]:
            findings.append({
                "pattern": "inline_event_handler", "severity": WARNING,
                "file": path, "line": None,
                "description": "handler inline (onclick etc.) mistura "
                               "comportamento e marcação e exige CSP fraca",
                "snippet": sanitize_text(handler, max_len=160)})
        for blank in audit.blank_targets[:10]:
            findings.append({
                "pattern": "target_blank_no_noopener", "severity": WARNING,
                "file": path, "line": None,
                "description": "target=_blank sem rel=noopener",
                "snippet": sanitize_text(blank, max_len=160)})
    return findings


# ---------------------------------------------------------------------------
# Avaliação do projeto
# ---------------------------------------------------------------------------

def _is_internal_reference(value: str) -> bool:
    text = value.strip()
    if not text or text.startswith(("#", "mailto:", "tel:", "sms:", "data:",
                                    "blob:", "javascript:", "//")):
        return False
    scheme = urlsplit(text).scheme.lower()
    return scheme in {"", "file"} and not re.match(r"(?i)^https?://", text)


def _resolve_reference(source_path: str, value: str) -> str | None:
    target = unquote(urlsplit(value.strip()).path)
    if not target:
        return None
    if target.startswith("/"):
        resolved = posixpath.normpath(target.lstrip("/"))
    else:
        base = posixpath.dirname(source_path)
        resolved = posixpath.normpath(posixpath.join(base, target))
    return resolved


def evaluate_project(files: Iterable[Any], *, project_id: int | None = None,
                     require_entry: bool = True,
                     thresholds: QualityThresholds | None = None) -> dict:
    """Avalia os arquivos de um projeto gerado e devolve o relatório.

    ``files``: iterável de ``{path, content, size_bytes}`` (content str,
    bytes ou None para binário/upload) ou tuplas ``(path, content)``.
    Nenhum código do projeto é executado e nenhum conteúdo é ecoado no
    relatório além de trechos sanitizados de achados de segurança.
    """
    started = time.perf_counter()
    limits = thresholds or QualityThresholds()
    project_files = _normalize_input_files(files)
    checks: list[dict] = []

    paths = [f.path for f in project_files]
    path_set = set(paths)
    total_bytes = sum(f.size_bytes for f in project_files)

    # 1. Arquivos presentes / caminhos sãos --------------------------------
    duplicates = sorted({p for p in paths if paths.count(p) > 1})
    unsafe = [p for p in paths
              if not p or p.startswith("/") or ".." in p.split("/")]
    if not project_files:
        checks.append(_check("files_present", FAIL,
                             "O projeto não tem nenhum arquivo.",
                             metrics={"file_count": 0}))
    elif duplicates or unsafe:
        details = [f"caminho duplicado: {p}" for p in duplicates]
        details += [f"caminho inseguro: {p or '(vazio)'}" for p in unsafe]
        checks.append(_check(
            "files_present", FAIL,
            "Há caminhos duplicados ou inseguros no projeto.", details,
            {"file_count": len(project_files)}))
    else:
        checks.append(_check(
            "files_present", PASS,
            f"{len(project_files)} arquivo(s) no projeto.",
            metrics={"file_count": len(project_files),
                     "total_bytes": total_bytes}))

    # Parse de todos os HTML com conteúdo legível.
    audits: dict[str, _HtmlAudit] = {}
    for project_file in project_files:
        if project_file.extension in _HTML_EXTENSIONS and \
                project_file.content is not None:
            audits[project_file.path] = _parse_html(project_file.content)
    html_paths = [f.path for f in project_files
                  if f.extension in _HTML_EXTENSIONS]
    entry_path = "index.html" if "index.html" in path_set else (
        html_paths[0] if html_paths else None)
    entry_audit = audits.get(entry_path) if entry_path else None

    # 2. Ponto de entrada ---------------------------------------------------
    if not require_entry:
        checks.append(_check("entry_point", NOT_RUN,
                             "Ponto de entrada não exigido nesta avaliação."))
    elif "index.html" in path_set:
        checks.append(_check("entry_point", PASS,
                             "index.html presente na raiz do projeto."))
    elif html_paths:
        checks.append(_check(
            "entry_point", WARNING,
            "Há HTML, mas não index.html na raiz; o preview pode não abrir "
            "na página certa.", [f"HTML encontrado: {p}" for p in html_paths]))
    else:
        checks.append(_check("entry_point", FAIL,
                             "Nenhum arquivo HTML no projeto."))

    # 3. Estrutura HTML ------------------------------------------------------
    if entry_audit is None:
        reason = ("Nenhum HTML legível para analisar." if html_paths
                  else "Sem HTML: estrutura não avaliada.")
        checks.append(_check("html_structure", NOT_RUN, reason))
    else:
        issues: list[str] = []
        warnings: list[str] = []
        if not entry_audit.doctype:
            warnings.append("sem <!DOCTYPE html>")
        for tag in ("html", "head", "body"):
            if not entry_audit.tags.get(tag):
                issues.append(f"sem <{tag}>")
        if not entry_audit.title:
            warnings.append("sem <title> com texto")
        if not entry_audit.has_charset:
            warnings.append("sem meta charset")
        warnings.extend(entry_audit.structure_issues[:10])
        if entry_audit.duplicate_ids:
            warnings.append("ids duplicados: "
                            + ", ".join(entry_audit.duplicate_ids[:10]))
        if issues:
            checks.append(_check(
                "html_structure", FAIL,
                "Estrutura HTML incompleta.", issues + warnings,
                {"file": entry_path, "title": entry_audit.title or None}))
        elif warnings:
            checks.append(_check(
                "html_structure", WARNING,
                "HTML abre, mas com problemas de estrutura.", warnings,
                {"file": entry_path, "title": entry_audit.title or None}))
        else:
            checks.append(_check(
                "html_structure", PASS,
                "DOCTYPE, html/head/body, title e charset presentes; "
                "tags balanceadas e ids únicos.",
                metrics={"file": entry_path, "title": entry_audit.title}))

    # 4. Links internos -------------------------------------------------------
    references: list[tuple[str, str]] = []  # (arquivo origem, referência)
    for path, audit in audits.items():
        for _tag, _attr, value in audit.links:
            if _is_internal_reference(value):
                references.append((path, value))
    for project_file in project_files:
        if project_file.extension == ".css" and project_file.content:
            for value in re.findall(r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)",
                                    project_file.content):
                if _is_internal_reference(value):
                    references.append((project_file.path, value))
    if not audits and not any(f.extension == ".css" and f.content
                              for f in project_files):
        checks.append(_check("internal_links", NOT_RUN,
                             "Sem HTML/CSS legível: links não avaliados."))
    elif not references:
        checks.append(_check(
            "internal_links", NOT_RUN,
            "Nenhuma referência interna encontrada para verificar.",
            metrics={"checked": 0}))
    else:
        broken: list[str] = []
        for source, value in references:
            resolved = _resolve_reference(source, value)
            if resolved is None:
                continue
            candidates = {resolved, f"{resolved}/index.html"}
            if resolved in {".", ""}:
                candidates.add("index.html")
            if not candidates & path_set:
                broken.append(f"{source} → {sanitize_text(value, max_len=120)}"
                              f" (resolve para {resolved}, inexistente)")
        if broken:
            checks.append(_check(
                "internal_links", FAIL,
                f"{len(broken)} de {len(references)} referência(s) interna(s) "
                "aponta(m) para arquivo inexistente.", broken,
                {"checked": len(references), "broken": len(broken)}))
        else:
            checks.append(_check(
                "internal_links", PASS,
                f"Todas as {len(references)} referência(s) interna(s) "
                "apontam para arquivos do projeto.",
                metrics={"checked": len(references), "broken": 0}))

    # 5. Acessibilidade: alt ---------------------------------------------------
    all_images = [(path, img) for path, audit in audits.items()
                  for img in audit.images]
    if not audits:
        checks.append(_check("accessibility_images_alt", NOT_RUN,
                             "Sem HTML legível: imagens não avaliadas."))
    elif not all_images:
        checks.append(_check("accessibility_images_alt", NOT_RUN,
                             "Nenhuma imagem <img> na página.",
                             metrics={"images": 0}))
    else:
        missing = [f"{path}: <img src={sanitize_text(img.get('src', ''), max_len=80)}>"
                   for path, img in all_images if "alt" not in img]
        empty = [path for path, img in all_images
                 if "alt" in img and not img["alt"].strip()]
        if missing:
            checks.append(_check(
                "accessibility_images_alt", FAIL,
                f"{len(missing)} de {len(all_images)} imagem(ns) sem atributo alt.",
                missing, {"images": len(all_images),
                          "missing_alt": len(missing),
                          "empty_alt": len(empty)}))
        elif empty:
            checks.append(_check(
                "accessibility_images_alt", WARNING,
                f"{len(empty)} imagem(ns) com alt vazio — correto só se "
                "forem decorativas.", [],
                {"images": len(all_images), "missing_alt": 0,
                 "empty_alt": len(empty)}))
        else:
            checks.append(_check(
                "accessibility_images_alt", PASS,
                f"Todas as {len(all_images)} imagem(ns) têm texto alternativo.",
                metrics={"images": len(all_images)}))

    # 6. Acessibilidade: lang --------------------------------------------------
    if entry_audit is None:
        checks.append(_check("accessibility_lang", NOT_RUN,
                             "Sem HTML legível: idioma não avaliado."))
    else:
        lang = entry_audit.html_attrs.get("lang", "").strip()
        if not lang:
            checks.append(_check(
                "accessibility_lang", FAIL,
                "<html> sem atributo lang (leitores de tela não sabem o idioma)."))
        elif not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*", lang):
            checks.append(_check(
                "accessibility_lang", WARNING,
                f"lang=\"{sanitize_text(lang, max_len=30)}\" em formato incomum.",
                metrics={"lang": lang}))
        else:
            checks.append(_check(
                "accessibility_lang", PASS,
                f"Idioma declarado: lang=\"{lang}\".", metrics={"lang": lang}))

    # 7. Acessibilidade: contraste simples -------------------------------------
    css_texts = [f.content for f in project_files
                 if f.extension == ".css" and f.content]
    for audit in audits.values():
        css_texts.extend(audit.style_blocks)
    inline_styles = [style for audit in audits.values()
                     for style in audit.inline_styles]
    pairs = _contrast_pairs(css_texts, inline_styles)
    if not pairs:
        checks.append(_check(
            "accessibility_contrast", NOT_RUN,
            "Nenhum par color/background declarado no mesmo bloco; "
            "contraste real depende da cascata e não foi inferido.",
            metrics={"pairs_checked": 0}))
    else:
        worst = min(pairs, key=lambda p: p["ratio"])
        details = [f"{p['origin']}: {p['foreground']} sobre "
                   f"{p['background']} = {p['ratio']}:1"
                   for p in sorted(pairs, key=lambda p: p["ratio"])[:10]]
        metrics = {"pairs_checked": len(pairs), "worst_ratio": worst["ratio"]}
        if worst["ratio"] < 3.0:
            checks.append(_check(
                "accessibility_contrast", FAIL,
                f"Contraste insuficiente: pior par {worst['ratio']}:1 "
                "(mínimo WCAG AA para texto normal é 4.5:1).",
                details, metrics))
        elif worst["ratio"] < 4.5:
            checks.append(_check(
                "accessibility_contrast", WARNING,
                f"Contraste abaixo do WCAG AA: pior par {worst['ratio']}:1 "
                "(meta 4.5:1 para texto normal).", details, metrics))
        else:
            checks.append(_check(
                "accessibility_contrast", PASS,
                f"Todos os {len(pairs)} par(es) declarado(s) com contraste "
                f"≥4.5:1 (pior: {worst['ratio']}:1).", details, metrics))

    # 8. Responsivo: viewport ---------------------------------------------------
    has_media = any("@media" in (f.content or "") for f in project_files
                    if f.extension == ".css") or any(
        "@media" in block for audit in audits.values()
        for block in audit.style_blocks)
    if entry_audit is None:
        checks.append(_check("responsive_viewport", NOT_RUN,
                             "Sem HTML legível: viewport não avaliado."))
    else:
        viewport = entry_audit.meta_content("viewport")
        if viewport is None:
            checks.append(_check(
                "responsive_viewport", FAIL,
                "Sem meta viewport: no celular a página abre reduzida, "
                "como desktop encolhido.",
                metrics={"has_media_queries": has_media}))
        elif "width=device-width" not in viewport.replace(" ", ""):
            checks.append(_check(
                "responsive_viewport", WARNING,
                "Meta viewport presente, mas sem width=device-width.",
                [f"viewport: {sanitize_text(viewport, max_len=120)}"],
                {"has_media_queries": has_media}))
        else:
            note = ("CSS com @media presente." if has_media else
                    "Sem @media no CSS (layout fluido ainda pode funcionar).")
            checks.append(_check(
                "responsive_viewport", PASS,
                f"Meta viewport responsiva presente. {note}",
                metrics={"has_media_queries": has_media}))

    # 9. Tamanho -----------------------------------------------------------------
    if not project_files:
        checks.append(_check("size_budget", NOT_RUN,
                             "Sem arquivos: tamanho não avaliado."))
    else:
        largest = max(project_files, key=lambda f: f.size_bytes)
        empty_files = [f.path for f in project_files if f.size_bytes == 0]
        problems: list[str] = []
        warnings: list[str] = []
        if total_bytes > limits.total_fail_bytes:
            problems.append(f"total {total_bytes} bytes acima do teto de "
                            f"{limits.total_fail_bytes}")
        elif total_bytes > limits.total_warn_bytes:
            warnings.append(f"total {total_bytes} bytes acima de "
                            f"{limits.total_warn_bytes}")
        if largest.size_bytes > limits.file_fail_bytes:
            problems.append(f"maior arquivo {largest.path} com "
                            f"{largest.size_bytes} bytes")
        elif largest.size_bytes > limits.file_warn_bytes:
            warnings.append(f"maior arquivo {largest.path} com "
                            f"{largest.size_bytes} bytes")
        for project_file in project_files:
            if project_file.extension in _HTML_EXTENSIONS and \
                    project_file.size_bytes > limits.html_warn_bytes:
                warnings.append(f"HTML {project_file.path} com "
                                f"{project_file.size_bytes} bytes")
        if empty_files:
            warnings.append("arquivo(s) vazio(s): " + ", ".join(empty_files[:10]))
        if len(project_files) > limits.max_files_warn:
            warnings.append(f"{len(project_files)} arquivos no projeto")
        metrics = {"total_bytes": total_bytes,
                   "largest_file": largest.path,
                   "largest_bytes": largest.size_bytes,
                   "empty_files": len(empty_files)}
        if problems:
            checks.append(_check("size_budget", FAIL,
                                 "Projeto acima do orçamento de tamanho.",
                                 problems + warnings, metrics))
        elif warnings:
            checks.append(_check("size_budget", WARNING,
                                 "Tamanho merece atenção.", warnings, metrics))
        else:
            checks.append(_check(
                "size_budget", PASS,
                f"Total de {total_bytes} bytes em {len(project_files)} "
                "arquivo(s), dentro do orçamento.", metrics=metrics))

    # 10. Segurança: padrões perigosos --------------------------------------------
    text_files = [f for f in project_files if f.content is not None]
    findings = _security_findings(project_files, audits)
    if not text_files:
        checks.append(_check("security_dangerous_patterns", NOT_RUN,
                             "Nenhum arquivo de texto legível para varrer."))
    elif any(f["severity"] == FAIL for f in findings):
        checks.append(_check(
            "security_dangerous_patterns", FAIL,
            f"{sum(1 for f in findings if f['severity'] == FAIL)} padrão(ões) "
            "perigoso(s) grave(s) encontrado(s).",
            [f"{f['file']}:{f['line'] or '-'} [{f['pattern']}] "
             f"{f['description']}" for f in findings],
            {"findings": findings[:_MAX_DETAILS],
             "files_scanned": len(text_files)}))
    elif findings:
        checks.append(_check(
            "security_dangerous_patterns", WARNING,
            f"{len(findings)} padrão(ões) que merece(m) revisão de segurança.",
            [f"{f['file']}:{f['line'] or '-'} [{f['pattern']}] "
             f"{f['description']}" for f in findings],
            {"findings": findings[:_MAX_DETAILS],
             "files_scanned": len(text_files)}))
    else:
        checks.append(_check(
            "security_dangerous_patterns", PASS,
            f"Nenhum padrão perigoso nos {len(text_files)} arquivo(s) de "
            "texto varrido(s).",
            metrics={"findings": [], "files_scanned": len(text_files)}))

    # 11. Segurança: recursos externos ---------------------------------------------
    external = [item for audit in audits.values() for item in audit.external]
    if not audits:
        checks.append(_check("security_external_resources", NOT_RUN,
                             "Sem HTML legível: recursos externos não avaliados."))
    elif not external:
        checks.append(_check(
            "security_external_resources", PASS,
            "Nenhum recurso externo (script/CSS/imagem de outro domínio).",
            metrics={"external_resources": 0}))
    else:
        http_scripts = [e for e in external
                        if e["tag"] == "script"
                        and e["url"].lower().startswith("http://")]
        without_integrity = [
            e for e in external
            if (e["tag"] == "script"
                or (e["tag"] == "link" and "stylesheet" in e["rel"]))
            and not e["integrity"]]
        http_others = [e for e in external
                       if e["tag"] != "script"
                       and e["url"].lower().startswith("http://")]
        details = [f"{e['tag']} externo: {e['url']}" for e in external]
        metrics = {"external_resources": len(external),
                   "without_integrity": len(without_integrity),
                   "http_resources": len(http_scripts) + len(http_others)}
        if http_scripts:
            checks.append(_check(
                "security_external_resources", FAIL,
                "Script carregado via http:// (mixed content: o navegador "
                "bloqueia e a rede pode adulterar).", details, metrics))
        elif without_integrity or http_others:
            reasons = []
            if without_integrity:
                reasons.append(f"{len(without_integrity)} script/CSS externo "
                               "sem integrity (SRI)")
            if http_others:
                reasons.append(f"{len(http_others)} recurso(s) via http://")
            checks.append(_check(
                "security_external_resources", WARNING,
                "Recursos externos: " + "; ".join(reasons) + ".",
                details, metrics))
        else:
            checks.append(_check(
                "security_external_resources", PASS,
                f"{len(external)} recurso(s) externo(s) via HTTPS com "
                "integrity onde aplicável.", details, metrics))

    # Pontuação ---------------------------------------------------------------------
    summary = {status: sum(1 for c in checks if c["status"] == status)
               for status in (PASS, FAIL, WARNING, NOT_RUN)}
    evaluated_weight = sum(c["weight"] for c in checks
                           if c["status"] != NOT_RUN)
    earned = sum(c["earned_points"] or 0 for c in checks)
    score = round(100.0 * earned / evaluated_weight, 1) \
        if evaluated_weight else None
    if score is None:
        grade = "não avaliado"
    elif score >= 90:
        grade = "excelente"
    elif score >= 75:
        grade = "bom"
    elif score >= 60:
        grade = "regular"
    elif score >= 40:
        grade = "fraco"
    else:
        grade = "crítico"
    if summary[FAIL]:
        overall = FAIL
    elif summary[WARNING]:
        overall = WARNING
    elif summary[PASS]:
        overall = PASS
    else:
        overall = NOT_RUN

    by_extension: dict[str, int] = {}
    for project_file in project_files:
        ext = project_file.extension or "(sem extensão)"
        by_extension[ext] = by_extension.get(ext, 0) + 1

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "duration_ms": round((time.perf_counter() - started) * 1000, 3),
        "project_id": project_id,
        "overall_status": overall,
        "score": score,
        "grade": grade,
        "summary": summary,
        "checks": checks,
        "files": {
            "count": len(project_files),
            "total_bytes": total_bytes,
            "by_extension": dict(sorted(by_extension.items())),
            "largest": [
                {"path": f.path, "size_bytes": f.size_bytes}
                for f in sorted(project_files,
                                key=lambda f: f.size_bytes, reverse=True)[:5]
            ],
            "truncated_scan": [f.path for f in project_files if f.truncated],
        },
        "scoring": {
            "weights": dict(CHECK_WEIGHTS),
            "rules": ("PASS=100% do peso, WARNING=50%, FAIL=0%, "
                      "NOT_RUN fora do denominador; "
                      "score=100*pontos/peso_avaliado."),
            "bands": {"excelente": ">=90", "bom": ">=75", "regular": ">=60",
                      "fraco": ">=40", "crítico": "<40"},
            "evaluated_weight": evaluated_weight,
            "earned_points": earned,
        },
        "limitations": [
            "Análise estática: nenhum JavaScript do projeto é executado.",
            "Contraste só avalia pares color/background declarados juntos; "
            "herança/cascata e imagens de fundo não são inferidas.",
            "Links externos não são acessados (sem rede); só a forma "
            "(http/integrity) é avaliada.",
        ],
    }


def evaluate_project_from_db(project_id: int, *,
                             storage_dir: str | Path | None = None,
                             require_entry: bool = True) -> dict:
    """Avalia um projeto real de ``project_files`` (texto no banco;
    uploads lidos do storage somente se forem texto e couberem na varredura,
    com proteção contra path traversal)."""
    from .. import db

    rows = db.query_all(
        "SELECT path, content, storage_path, size_bytes FROM project_files"
        " WHERE project_id = ? ORDER BY path", (project_id,))
    files: list[dict] = []
    storage_root = Path(storage_dir).resolve() if storage_dir else None
    for row in rows:
        content: Any = row["content"]
        if content is None and row["storage_path"] and storage_root is not None:
            candidate = (storage_root / row["storage_path"]).resolve()
            extension = Path(row["path"]).suffix.lower()
            if storage_root in candidate.parents and candidate.is_file() \
                    and extension in _TEXT_EXTENSIONS \
                    and int(row["size_bytes"] or 0) <= 2 * 1024 * 1024:
                content = candidate.read_bytes()
        files.append({"path": row["path"], "content": content,
                      "size_bytes": row["size_bytes"]})
    return evaluate_project(files, project_id=project_id,
                            require_entry=require_entry)


def quality_checks_catalog() -> dict:
    """Catálogo documentado das verificações e da pontuação (para a UI)."""
    return {
        "checks": CHECK_CATALOG,
        "weights_total": sum(CHECK_WEIGHTS.values()),
        "scoring": ("PASS=100% do peso, WARNING=50%, FAIL=0%, NOT_RUN fora "
                    "do denominador; score=100*pontos/peso_avaliado."),
        "statuses": [PASS, FAIL, WARNING, NOT_RUN],
    }


# ---------------------------------------------------------------------------
# Performance Lab (seção 72): medição local, baseline e comparação
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class EndpointSpec:
    name: str
    method: str
    path: str
    expected_statuses: tuple[int, ...] = (200,)


#: Endpoints locais padrão: health, lista de projetos e capabilities.
DEFAULT_ENDPOINTS: tuple[EndpointSpec, ...] = (
    EndpointSpec("health_live", "GET", "/health/live"),
    EndpointSpec("projects_list", "GET", "/api/v1/projects"),
    EndpointSpec("capabilities", "GET", "/api/v1/capabilities"),
)


def _timing_stats(samples_ms: list[float], errors: int) -> dict:
    stats = latency_stats(samples_ms)
    stats["stdev_ms"] = round(statistics.pstdev(samples_ms), 3) \
        if len(samples_ms) > 1 else (0.0 if samples_ms else None)
    stats["errors"] = errors
    total = len(samples_ms) + errors
    stats["error_rate"] = round(errors / total, 4) if total else None
    return stats


def measure_callable(fn: Callable[[], Any], *, iterations: int = 30,
                     warmup: int = 5) -> dict:
    """Mede um callable síncrono (sequencial) com percentis e erros."""
    for _ in range(max(0, warmup)):
        try:
            fn()
        except Exception:
            pass
    samples: list[float] = []
    errors = 0
    first_error: str | None = None
    for _ in range(max(1, iterations)):
        started = time.perf_counter()
        try:
            fn()
        except Exception as exc:
            errors += 1
            first_error = first_error or sanitize_text(
                f"{type(exc).__name__}: {exc}", max_len=300)
        else:
            samples.append((time.perf_counter() - started) * 1000.0)
    result = _timing_stats(samples, errors)
    result["first_error"] = first_error
    return result


async def measure_async_callable(fn: Callable[[], Any], *,
                                 iterations: int = 30,
                                 warmup: int = 5) -> dict:
    """Versão assíncrona de :func:`measure_callable` (``fn`` é coroutine)."""
    for _ in range(max(0, warmup)):
        try:
            await fn()
        except Exception:
            pass
    samples: list[float] = []
    errors = 0
    first_error: str | None = None
    for _ in range(max(1, iterations)):
        started = time.perf_counter()
        try:
            await fn()
        except Exception as exc:
            errors += 1
            first_error = first_error or sanitize_text(
                f"{type(exc).__name__}: {exc}", max_len=300)
        else:
            samples.append((time.perf_counter() - started) * 1000.0)
    result = _timing_stats(samples, errors)
    result["first_error"] = first_error
    return result


def _endpoint_report(spec: EndpointSpec, samples: list[float], errors: int,
                     status_counts: dict[str, int], sizes: list[int],
                     first_error: str | None) -> dict:
    result = _timing_stats(samples, errors)
    result.update({
        "name": spec.name, "method": spec.method, "path": spec.path,
        "expected_statuses": list(spec.expected_statuses),
        "status_counts": dict(sorted(status_counts.items())),
        "avg_response_bytes": round(sum(sizes) / len(sizes), 1) if sizes else None,
        "first_error": first_error,
    })
    return result


def _performance_report(endpoints: dict[str, dict], *, iterations: int,
                        warmup: int, environment_label: str) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "label": environment_label,
            "python": sys.version.split()[0],
            "platform": f"{platform.system()} {platform.release()} "
                        f"({platform.machine()})",
        },
        "method": ("medições sequenciais locais (sem concorrência, sem "
                   "rede externa); warmup descartado"),
        "iterations": iterations,
        "warmup": warmup,
        "endpoints": endpoints,
    }


def measure_endpoints(client: Any, *,
                      endpoints: Iterable[EndpointSpec] = DEFAULT_ENDPOINTS,
                      iterations: int = 30, warmup: int = 5,
                      headers: dict | None = None,
                      environment_label: str = "local (TestClient/ASGI, sem rede)"
                      ) -> dict:
    """Mede endpoints com um cliente síncrono (TestClient/httpx.Client).

    Resposta com status fora do esperado conta como erro (a latência dela
    não entra nos percentis). O cliente precisa estar autenticado para
    ``projects_list``/``capabilities`` responderem 200.
    """
    results: dict[str, dict] = {}
    for spec in endpoints:
        def call(spec=spec):
            return client.request(spec.method, spec.path, headers=headers)

        for _ in range(max(0, warmup)):
            try:
                call()
            except Exception:
                pass
        samples: list[float] = []
        sizes: list[int] = []
        status_counts: dict[str, int] = {}
        errors = 0
        first_error: str | None = None
        for _ in range(max(1, iterations)):
            started = time.perf_counter()
            try:
                response = call()
            except Exception as exc:
                errors += 1
                first_error = first_error or sanitize_text(
                    f"{type(exc).__name__}: {exc}", max_len=300)
                continue
            elapsed = (time.perf_counter() - started) * 1000.0
            status = int(response.status_code)
            status_counts[str(status)] = status_counts.get(str(status), 0) + 1
            if status in spec.expected_statuses:
                samples.append(elapsed)
                try:
                    sizes.append(len(response.content))
                except Exception:
                    pass
            else:
                errors += 1
                first_error = first_error or f"HTTP {status} inesperado"
        results[spec.name] = _endpoint_report(
            spec, samples, errors, status_counts, sizes, first_error)
    return _performance_report(results, iterations=iterations,
                               warmup=warmup,
                               environment_label=environment_label)


async def measure_endpoints_async(
        client: Any, *,
        endpoints: Iterable[EndpointSpec] = DEFAULT_ENDPOINTS,
        iterations: int = 30, warmup: int = 5,
        headers: dict | None = None,
        environment_label: str = "local (ASGI em processo, sem rede)") -> dict:
    """Versão assíncrona (httpx.AsyncClient) de :func:`measure_endpoints`."""
    results: dict[str, dict] = {}
    for spec in endpoints:
        async def call(spec=spec):
            return await client.request(spec.method, spec.path,
                                        headers=headers)

        for _ in range(max(0, warmup)):
            try:
                await call()
            except Exception:
                pass
        samples: list[float] = []
        sizes: list[int] = []
        status_counts: dict[str, int] = {}
        errors = 0
        first_error: str | None = None
        for _ in range(max(1, iterations)):
            started = time.perf_counter()
            try:
                response = await call()
            except Exception as exc:
                errors += 1
                first_error = first_error or sanitize_text(
                    f"{type(exc).__name__}: {exc}", max_len=300)
                continue
            elapsed = (time.perf_counter() - started) * 1000.0
            status = int(response.status_code)
            status_counts[str(status)] = status_counts.get(str(status), 0) + 1
            if status in spec.expected_statuses:
                samples.append(elapsed)
                try:
                    sizes.append(len(response.content))
                except Exception:
                    pass
            else:
                errors += 1
                first_error = first_error or f"HTTP {status} inesperado"
        results[spec.name] = _endpoint_report(
            spec, samples, errors, status_counts, sizes, first_error)
    return _performance_report(results, iterations=iterations,
                               warmup=warmup,
                               environment_label=environment_label)


# -- baseline: salvar, carregar, comparar, renderizar -----------------------

def save_baseline(report: Mapping, path: str | Path) -> Path:
    """Salva o baseline em JSON (escrita atômica via arquivo temporário)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    temporary.replace(target)
    return target


def load_baseline(path: str | Path) -> dict:
    """Carrega baseline de ``.json`` ou de ``.md`` com bloco ```json embutido
    (formato do ``PERFORMANCE_BASELINE.md`` da raiz do repo)."""
    source = Path(path)
    text = source.read_text(encoding="utf-8")
    if source.suffix.lower() == ".md":
        for block in re.findall(r"```json\s*\n(.*?)```", text, flags=re.S):
            try:
                data = json.loads(block)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and "endpoints" in data:
                return data
        raise ValueError(
            f"Nenhum bloco JSON de baseline encontrado em {source.name}.")
    data = json.loads(text)
    if not isinstance(data, dict) or "endpoints" not in data:
        raise ValueError(f"Baseline inválido em {source.name}: sem 'endpoints'.")
    return data


def compare_to_baseline(current: Mapping, baseline: Mapping, *,
                        warn_pct: float = 20.0, warn_ms: float = 2.0,
                        fail_pct: float = 50.0, fail_ms: float = 10.0) -> dict:
    """Compara p50/p95 atuais com o baseline.

    Regressão só conta quando é relativa **e** absoluta (evita alarme em
    endpoint de 0,2 ms que vira 0,3 ms): ``WARNING`` se p95 piorar mais de
    ``warn_pct``% e mais de ``warn_ms`` ms; ``FAIL`` acima de
    ``fail_pct``%/``fail_ms`` ms. Erro novo (error_rate > 0 com baseline
    limpo) também é ``FAIL``. Endpoint ausente de um dos lados: ``NOT_RUN``.
    """
    current_eps = current.get("endpoints", {}) if isinstance(current, Mapping) else {}
    baseline_eps = baseline.get("endpoints", {}) if isinstance(baseline, Mapping) else {}
    names = sorted(set(current_eps) | set(baseline_eps))
    compared: dict[str, dict] = {}
    for name in names:
        cur = current_eps.get(name)
        base = baseline_eps.get(name)
        if not cur or not base or cur.get("p95_ms") is None \
                or base.get("p95_ms") is None:
            compared[name] = {
                "status": NOT_RUN,
                "message": "Sem medição comparável nos dois lados.",
                "current_p95_ms": (cur or {}).get("p95_ms"),
                "baseline_p95_ms": (base or {}).get("p95_ms"),
            }
            continue

        def delta(key: str) -> dict:
            cur_value, base_value = cur.get(key), base.get(key)
            if cur_value is None or base_value is None:
                return {"current_ms": cur_value, "baseline_ms": base_value,
                        "delta_ms": None, "delta_pct": None}
            diff = cur_value - base_value
            pct = (100.0 * diff / base_value) if base_value else None
            return {"current_ms": cur_value, "baseline_ms": base_value,
                    "delta_ms": round(diff, 3),
                    "delta_pct": round(pct, 1) if pct is not None else None}

        p95 = delta("p95_ms")
        new_errors = (cur.get("error_rate") or 0) > 0 and \
            not (base.get("error_rate") or 0)
        if new_errors or (p95["delta_ms"] is not None
                          and p95["delta_ms"] > fail_ms
                          and (p95["delta_pct"] or 0) > fail_pct):
            status = FAIL
            message = ("Erros novos em relação ao baseline." if new_errors
                       else f"p95 regrediu {p95['delta_pct']}% "
                            f"(+{p95['delta_ms']} ms).")
        elif p95["delta_ms"] is not None and p95["delta_ms"] > warn_ms \
                and (p95["delta_pct"] or 0) > warn_pct:
            status = WARNING
            message = (f"p95 piorou {p95['delta_pct']}% "
                       f"(+{p95['delta_ms']} ms).")
        elif p95["delta_ms"] is not None and p95["delta_ms"] < -warn_ms \
                and (p95["delta_pct"] or 0) < -warn_pct:
            status = PASS
            message = (f"p95 melhorou {abs(p95['delta_pct'])}% "
                       f"({p95['delta_ms']} ms).")
        else:
            status = PASS
            message = "p95 dentro da tolerância do baseline."
        compared[name] = {
            "status": status, "message": message,
            "p50": delta("p50_ms"), "p95": p95,
            "error_rate": {"current": cur.get("error_rate"),
                           "baseline": base.get("error_rate")},
        }

    statuses = [entry["status"] for entry in compared.values()]
    if FAIL in statuses:
        overall = FAIL
    elif WARNING in statuses:
        overall = WARNING
    elif PASS in statuses:
        overall = PASS
    else:
        overall = NOT_RUN
    return {
        "overall_status": overall,
        "thresholds": {"warn_pct": warn_pct, "warn_ms": warn_ms,
                       "fail_pct": fail_pct, "fail_ms": fail_ms},
        "baseline_generated_at": baseline.get("generated_at")
        if isinstance(baseline, Mapping) else None,
        "endpoints": compared,
    }


def render_baseline_markdown(report: Mapping,
                             comparison: Mapping | None = None, *,
                             title: str = "Performance Baseline — Pandora Astra",
                             notes: Iterable[str] = ()) -> str:
    """Markdown legível + JSON embutido (legível por ``load_baseline``)."""
    env = report.get("environment", {})
    lines = [
        f"# {title}",
        "",
        f"- Gerado em: `{report.get('generated_at')}`",
        f"- Ambiente: {env.get('label', 'local')} · Python "
        f"{env.get('python', '?')} · {env.get('platform', '?')}",
        f"- Método: {report.get('method', '')} "
        f"({report.get('iterations')} iterações, "
        f"warmup de {report.get('warmup')} descartado por endpoint).",
        "- Percentis por interpolação linear sobre as amostras sequenciais.",
        "",
        "| Endpoint | Método | Rota | n | Erros | p50 (ms) | p90 (ms) | "
        "p95 (ms) | p99 (ms) | Média (ms) | Máx (ms) | Resp. média (bytes) |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, entry in report.get("endpoints", {}).items():
        def fmt(key: str) -> str:
            value = entry.get(key)
            return "—" if value is None else f"{value:g}"

        lines.append(
            f"| {name} | {entry.get('method')} | `{entry.get('path')}` | "
            f"{entry.get('count', 0)} | {entry.get('errors', 0)} | "
            f"{fmt('p50_ms')} | {fmt('p90_ms')} | {fmt('p95_ms')} | "
            f"{fmt('p99_ms')} | {fmt('mean_ms')} | {fmt('max_ms')} | "
            f"{fmt('avg_response_bytes')} |")
    lines += ["", "## Como comparar uma medição nova", "",
              "```python",
              "from app.services.quality import (compare_to_baseline,",
              "                                  load_baseline, measure_endpoints)",
              "",
              "baseline = load_baseline('PERFORMANCE_BASELINE.md')",
              "atual = measure_endpoints(client_autenticado, iterations=50)",
              "print(compare_to_baseline(atual, baseline))",
              "```",
              "",
              "Regressão: `WARNING` se o p95 piorar >20% **e** >2 ms; "
              "`FAIL` se piorar >50% **e** >10 ms ou se surgirem erros "
              "novos. Endpoint sem medição comparável: `NOT_RUN`.",
              ""]
    if comparison:
        lines += [f"Comparação registrada: **{comparison.get('overall_status')}**",
                  ""]
        for name, entry in comparison.get("endpoints", {}).items():
            lines.append(f"- `{name}`: {entry.get('status')} — "
                         f"{entry.get('message')}")
        lines.append("")
    for note in notes:
        lines.append(f"> {note}")
    if notes:
        lines.append("")
    lines += ["## Baseline em JSON (lido por `load_baseline`)",
              "", "```json",
              json.dumps(report, ensure_ascii=False, indent=2),
              "```", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Melhoria automática (seção 73): plano priorizado a partir do relatório
# ---------------------------------------------------------------------------

#: Ação corretiva determinística por verificação (nunca aplica código
#: sozinho: devolve o plano para o usuário/Builder executar e reavaliar).
IMPROVEMENT_ACTIONS = {
    "files_present": "Remover caminhos duplicados/inseguros e garantir "
                     "ao menos um arquivo no projeto.",
    "entry_point": "Criar index.html na raiz como página de entrada.",
    "html_structure": "Completar DOCTYPE, html/head/body, title e "
                      "meta charset; corrigir tags e ids duplicados.",
    "internal_links": "Corrigir referências internas quebradas para "
                      "arquivos existentes do projeto.",
    "accessibility_images_alt": "Adicionar alt descritivo em todas "
                                "as imagens.",
    "accessibility_lang": "Declarar lang no html (ex.: pt-BR).",
    "accessibility_contrast": "Ajustar pares cor/fundo para contraste "
                              "WCAG AA (>= 4.5:1 texto normal).",
    "responsive_viewport": "Adicionar meta viewport e regras "
                           "responsivas (media queries/unidades fluidas).",
    "size_budget": "Reduzir o peso dos arquivos grandes do projeto.",
    "security_dangerous_patterns": "Remover segredos/placeholder do "
                                   "código e padrões perigosos (eval, "
                                   "handlers inline); segredo nunca vai "
                                   "no frontend.",
    "security_external_resources": "Usar https e integrity (SRI) nos "
                                   "recursos externos.",
}


def improvement_plan(report: Mapping) -> dict:
    """Plano de melhoria priorizado (FAIL antes de WARNING, maior peso
    primeiro) com ganho de score estimado por ação e score projetado.

    Determinístico e honesto: estima pontos pela regra de pontuação do
    próprio relatório; não altera nenhum arquivo."""
    checks = list(report.get("checks") or [])
    scoring = report.get("scoring") or {}
    evaluated = float(scoring.get("evaluated_weight") or 0)
    earned = float(scoring.get("earned_points") or 0)
    rank = {FAIL: 0, WARNING: 1}
    pending = [c for c in checks if c.get("status") in rank]
    pending.sort(key=lambda c: (rank[c["status"]],
                                -float(c.get("weight") or 0)))
    actions = []
    projected_earned = earned
    for order, check in enumerate(pending, start=1):
        weight = float(check.get("weight") or 0)
        current = float(check.get("earned_points") or 0)
        gain_points = max(0.0, weight - current)
        projected_earned += gain_points
        actions.append({
            "order": order,
            "check_id": check.get("id"),
            "title": check.get("title"),
            "status": check.get("status"),
            "priority": "alta" if check.get("status") == FAIL else "média",
            "action": IMPROVEMENT_ACTIONS.get(
                check.get("id"),
                f"Corrigir: {check.get('message') or check.get('title')}"),
            "details": list(check.get("details") or [])[:5],
            "gain_points": gain_points,
            "gain_score": (round(100.0 * gain_points / evaluated, 2)
                           if evaluated else 0.0),
        })
    projected_score = (round(100.0 * projected_earned / evaluated, 2)
                       if evaluated else report.get("score"))
    return {
        "project_id": report.get("project_id"),
        "current_score": report.get("score"),
        "overall_status": report.get("overall_status"),
        "projected_score_if_all_fixed": projected_score,
        "actions": actions,
        "next_action": actions[0] if actions else None,
        "note": ("Plano gerado automaticamente do relatório de qualidade; "
                 "nenhum arquivo é alterado sem o usuário/Builder "
                 "executar e reavaliar."),
    }
