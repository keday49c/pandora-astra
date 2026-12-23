"""Produtividade/exportação (v0.8): DOCX, XLSX, PPTX, PDF e CSV reais.

Somente biblioteca padrão (zipfile + XML gerado por código): DOCX/XLSX/PPTX
são pacotes OOXML (zip de XML) montados aqui; o PDF é escrito à mão com
xref correto e texto paginado. Nenhuma dependência nova, nenhuma IA:
o resumo de CSV é estatística calculada dos dados.

Limites honestos (erro claro, nunca arquivo truncado em silêncio):
conteúdo até 2.000.000 de caracteres, tabelas até 50.000 linhas x 200
colunas, apresentações até 200 slides.
"""
from __future__ import annotations

import csv
import io
import re
import statistics
import zipfile
import zlib
from xml.sax.saxutils import escape as xml_escape

MAX_CONTENT_CHARS = 2_000_000
MAX_TABLE_ROWS = 50_000
MAX_TABLE_COLS = 200
MAX_SLIDES = 200

FORMATS = ("docx", "xlsx", "pptx", "pdf", "csv")
MEDIA_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument"
            ".wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument"
            ".spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument"
            ".presentationml.presentation",
    "pdf": "application/pdf",
    "csv": "text/csv; charset=utf-8",
}


class OfficeError(ValueError):
    """Entrada inválida para exportação/importação (vira HTTP 422)."""


def _check_content(content: str) -> str:
    if content is None or not str(content).strip():
        raise OfficeError("Conteúdo vazio: nada para exportar.")
    if len(content) > MAX_CONTENT_CHARS:
        raise OfficeError(
            f"Conteúdo acima do limite de {MAX_CONTENT_CHARS} caracteres.")
    return content


# --------------------------------------------------------------------------
# Markdown mínimo -> blocos (título, parágrafo, lista, citação, código, tabela)
# --------------------------------------------------------------------------
_INLINE_RE = re.compile(
    r"(\*\*.+?\*\*|__.+?__|\*[^*]+?\*|`[^`]+?`|\[[^\]]+?\]\([^)]+?\))")


def inline_runs(text: str) -> list[tuple[str, bool, bool, bool]]:
    """(texto, negrito, itálico, código) a partir do markdown inline."""
    runs: list[tuple[str, bool, bool, bool]] = []
    for part in _INLINE_RE.split(text):
        if not part:
            continue
        if (part.startswith("**") and part.endswith("**")) or (
                part.startswith("__") and part.endswith("__")):
            runs.append((part[2:-2], True, False, False))
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            runs.append((part[1:-1], False, True, False))
        elif part.startswith("`") and part.endswith("`"):
            runs.append((part[1:-1], False, False, True))
        elif part.startswith("["):
            runs.append((part[1:part.index("]")], False, False, False))
        else:
            runs.append((part, False, False, False))
    return runs or [("", False, False, False)]


def plain_text(text: str) -> str:
    return "".join(run[0] for run in inline_runs(text))


def _is_table_separator(line: str) -> bool:
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c) for c in cells)


def _split_table_row(line: str) -> list[str]:
    return [plain_text(c.strip())
            for c in line.strip().strip("|").split("|")]


def parse_blocks(content: str) -> list[dict]:
    """Blocos: heading/paragraph/bullet/numbered/quote/code/table/hr."""
    blocks: list[dict] = []
    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith("```"):
            code: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i].rstrip())
                i += 1
            i += 1  # fecha a cerca (ou fim do texto)
            blocks.append({"kind": "code", "text": "\n".join(code)})
            continue
        if (stripped.startswith("|") and i + 1 < len(lines)
                and _is_table_separator(lines[i + 1])):
            rows = [_split_table_row(line)]
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_split_table_row(lines[i]))
                i += 1
            blocks.append({"kind": "table", "rows": rows})
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            blocks.append({"kind": "heading",
                           "level": min(len(heading.group(1)), 3),
                           "text": heading.group(2).strip()})
        elif re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
            blocks.append({"kind": "hr", "text": ""})
        elif re.match(r"^[-*+]\s+", stripped):
            text = re.sub(r"^[-*+]\s+", "", stripped)
            text = re.sub(r"^\[ \]\s*", "☐ ", text)
            text = re.sub(r"^\[[xX]\]\s*", "☑ ", text)
            blocks.append({"kind": "bullet", "text": text})
        elif re.match(r"^\d+[.)]\s+", stripped):
            blocks.append({"kind": "numbered", "text": stripped})
        elif stripped.startswith(">"):
            blocks.append({"kind": "quote",
                           "text": stripped[1:].strip()})
        else:
            blocks.append({"kind": "paragraph", "text": stripped})
        i += 1
    return blocks


def _zip_bytes(parts: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in parts.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, text.encode("utf-8"))
    return buffer.getvalue()


_XML_DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def _core_props(title: str) -> str:
    return (
        _XML_DECL
        + '<cp:coreProperties'
          ' xmlns:cp="http://schemas.openxmlformats.org/package/2006/'
          'metadata/core-properties"'
          ' xmlns:dc="http://purl.org/dc/elements/1.1/">'
        + f"<dc:title>{xml_escape(title)}</dc:title>"
          "<dc:creator>Pandora Astra</dc:creator></cp:coreProperties>")


# --------------------------------------------------------------------------
# DOCX
# --------------------------------------------------------------------------
def _docx_runs(text: str) -> str:
    out = []
    for value, bold, italic, code in inline_runs(text):
        props = ""
        if bold:
            props += "<w:b/>"
        if italic:
            props += "<w:i/>"
        if code:
            props += ('<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>'
                      '<w:sz w:val="20"/>')
        rpr = f"<w:rPr>{props}</w:rPr>" if props else ""
        out.append(
            f"<w:r>{rpr}<w:t xml:space=\"preserve\">"
            f"{xml_escape(value)}</w:t></w:r>")
    return "".join(out)


def _docx_paragraph(text: str, style: str | None = None,
                    size_half_points: int | None = None) -> str:
    ppr = ""
    if style:
        ppr += f'<w:pStyle w:val="{style}"/>'
    if size_half_points:
        ppr += (f'<w:rPr><w:sz w:val="{size_half_points}"/></w:rPr>')
    ppr_xml = f"<w:pPr>{ppr}</w:pPr>" if ppr else ""
    return f"<w:p>{ppr_xml}{_docx_runs(text)}</w:p>"


def _docx_table(rows: list[list[str]]) -> str:
    width = max((len(r) for r in rows), default=0)
    borders = "".join(
        f'<w:{edge} w:val="single" w:sz="4" w:space="0" w:color="B0B0B0"/>'
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"))
    out = [f"<w:tbl><w:tblPr><w:tblBorders>{borders}</w:tblBorders>"
           '<w:tblW w:w="0" w:type="auto"/></w:tblPr>']
    for index, row in enumerate(rows):
        out.append("<w:tr>")
        for col in range(width):
            cell = row[col] if col < len(row) else ""
            text = f"**{cell}**" if index == 0 and cell else cell
            shade = ('<w:shd w:fill="EDE9FF"/>' if index == 0 else "")
            out.append(
                f"<w:tc><w:tcPr>{shade}</w:tcPr>"
                f"{_docx_paragraph(text)}</w:tc>")
        out.append("</w:tr>")
    out.append("</w:tbl>")
    return "".join(out)


def make_docx(title: str, content: str) -> bytes:
    _check_content(content)
    body: list[str] = []
    if title.strip():
        body.append(_docx_paragraph(title.strip(), style="Title"))
    for block in parse_blocks(content):
        kind = block["kind"]
        if kind == "heading":
            body.append(_docx_paragraph(
                block["text"], style=f"Heading{block['level']}"))
        elif kind == "bullet":
            body.append(_docx_paragraph("•  " + block["text"]))
        elif kind == "quote":
            body.append(_docx_paragraph(block["text"], style="Quote"))
        elif kind == "code":
            for code_line in block["text"].split("\n"):
                body.append(_docx_paragraph(f"`{code_line}`"))
        elif kind == "table":
            body.append(_docx_table(block["rows"]))
            body.append(_docx_paragraph(""))
        elif kind == "hr":
            body.append(_docx_paragraph("─" * 40))
        else:
            body.append(_docx_paragraph(block["text"]))
    document = (
        _XML_DECL
        + '<w:document xmlns:w="http://schemas.openxmlformats.org/'
          'wordprocessingml/2006/main"><w:body>'
        + "".join(body)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
          '<w:pgMar w:top="1134" w:bottom="1134" w:left="1134"'
          ' w:right="1134"/></w:sectPr></w:body></w:document>')
    styles = (
        _XML_DECL
        + '<w:styles xmlns:w="http://schemas.openxmlformats.org/'
          'wordprocessingml/2006/main">'
          '<w:docDefaults><w:rPrDefault><w:rPr>'
          '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/>'
          '<w:sz w:val="22"/></w:rPr></w:rPrDefault></w:docDefaults>'
          '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
          '<w:name w:val="Normal"/></w:style>'
          '<w:style w:type="paragraph" w:styleId="Title">'
          '<w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:pPr>'
          '<w:spacing w:after="240"/></w:pPr><w:rPr><w:b/>'
          '<w:sz w:val="52"/><w:color w:val="2B1B69"/></w:rPr></w:style>'
        + "".join(
            f'<w:style w:type="paragraph" w:styleId="Heading{level}">'
            f'<w:name w:val="heading {level}"/>'
            '<w:basedOn w:val="Normal"/><w:pPr>'
            '<w:keepNext/><w:spacing w:before="280" w:after="120"/></w:pPr>'
            f'<w:rPr><w:b/><w:sz w:val="{size}"/>'
            '<w:color w:val="2B1B69"/></w:rPr></w:style>'
            for level, size in ((1, 36), (2, 30), (3, 26)))
        + '<w:style w:type="paragraph" w:styleId="Quote">'
          '<w:name w:val="Quote"/><w:basedOn w:val="Normal"/><w:pPr>'
          '<w:ind w:left="567"/></w:pPr><w:rPr><w:i/>'
          '<w:color w:val="555555"/></w:rPr></w:style></w:styles>')
    content_types = (
        _XML_DECL
        + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
          'content-types">'
          '<Default Extension="rels" ContentType="application/vnd.'
          'openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/word/document.xml" ContentType='
          '"application/vnd.openxmlformats-officedocument.'
          'wordprocessingml.document.main+xml"/>'
          '<Override PartName="/word/styles.xml" ContentType='
          '"application/vnd.openxmlformats-officedocument.'
          'wordprocessingml.styles+xml"/>'
          '<Override PartName="/docProps/core.xml" ContentType='
          '"application/vnd.openxmlformats-package.core-properties+xml"/>'
          '</Types>')
    rels = (
        _XML_DECL
        + '<Relationships xmlns="http://schemas.openxmlformats.org/'
          'package/2006/relationships">'
          '<Relationship Id="rId1" Type="http://schemas.openxmlformats.'
          'org/officeDocument/2006/relationships/officeDocument"'
          ' Target="word/document.xml"/>'
          '<Relationship Id="rId2" Type="http://schemas.openxmlformats.'
          'org/package/2006/relationships/metadata/core-properties"'
          ' Target="docProps/core.xml"/></Relationships>')
    doc_rels = (
        _XML_DECL
        + '<Relationships xmlns="http://schemas.openxmlformats.org/'
          'package/2006/relationships">'
          '<Relationship Id="rId1" Type="http://schemas.openxmlformats.'
          'org/officeDocument/2006/relationships/styles"'
          ' Target="styles.xml"/></Relationships>')
    return _zip_bytes({
        "[Content_Types].xml": content_types,
        "_rels/.rels": rels,
        "word/document.xml": document,
        "word/styles.xml": styles,
        "word/_rels/document.xml.rels": doc_rels,
        "docProps/core.xml": _core_props(title or "Documento"),
    })


# --------------------------------------------------------------------------
# Tabelas: CSV / tabela markdown -> linhas
# --------------------------------------------------------------------------
def detect_delimiter(sample: str) -> str:
    first = next((ln for ln in sample.splitlines() if ln.strip()), "")
    counts = {d: first.count(d) for d in (";", "\t", "|", ",")}
    best = max(counts, key=lambda d: counts[d])
    return best if counts[best] > 0 else ","


def parse_csv_text(text: str, delimiter: str | None = None) -> tuple[list[list[str]], str]:
    if text is None or not str(text).strip():
        raise OfficeError("CSV vazio.")
    if len(text) > MAX_CONTENT_CHARS:
        raise OfficeError(
            f"CSV acima do limite de {MAX_CONTENT_CHARS} caracteres.")
    delim = delimiter or detect_delimiter(text)
    if delim not in (",", ";", "\t", "|"):
        raise OfficeError("Delimitador inválido. Use , ; tab ou |.")
    try:
        rows = [row for row in csv.reader(io.StringIO(text), delimiter=delim)
                if any(cell.strip() for cell in row)]
    except csv.Error as exc:
        raise OfficeError(f"CSV inválido: {exc}") from exc
    if not rows:
        raise OfficeError("CSV sem linhas de dados.")
    if len(rows) > MAX_TABLE_ROWS:
        raise OfficeError(f"Tabela acima de {MAX_TABLE_ROWS} linhas.")
    width = max(len(r) for r in rows)
    if width > MAX_TABLE_COLS:
        raise OfficeError(f"Tabela acima de {MAX_TABLE_COLS} colunas.")
    rows = [row + [""] * (width - len(row)) for row in rows]
    return rows, delim


def parse_table(content: str) -> list[list[str]] | None:
    """Tabela markdown ou CSV embutido; None se o texto não é tabela."""
    for block in parse_blocks(content):
        if block["kind"] == "table":
            return block["rows"]
    lines = [ln for ln in content.splitlines() if ln.strip()]
    if len(lines) >= 2 and detect_delimiter(content) in lines[0]:
        try:
            rows, _ = parse_csv_text(content)
        except OfficeError:
            return None
        if rows and len(rows[0]) >= 2:
            return rows
    return None


def table_or_lines(content: str) -> list[list[str]]:
    """Tabela se houver; senão cada linha vira uma célula (coluna única)."""
    table = parse_table(content)
    if table:
        return table
    lines = [plain_text(ln.strip()) for ln in content.splitlines()
             if ln.strip()]
    return [["conteudo"]] + [[ln] for ln in lines]


def parse_number(value: str) -> float | None:
    """Número BR/US: 1.234,56 / 1234.56 / -42. Texto vira None."""
    text = value.strip().replace("R$", "").strip()
    if not re.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?|-?\d+([.,]\d+)?", text):
        return None
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


# --------------------------------------------------------------------------
# XLSX
# --------------------------------------------------------------------------
def _col_letter(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def make_xlsx(rows: list[list[str]], sheet_name: str = "Dados",
              title: str = "") -> bytes:
    if not rows:
        raise OfficeError("Tabela vazia: nada para exportar.")
    if len(rows) > MAX_TABLE_ROWS:
        raise OfficeError(f"Tabela acima de {MAX_TABLE_ROWS} linhas.")
    width = max(len(r) for r in rows)
    if width > MAX_TABLE_COLS:
        raise OfficeError(f"Tabela acima de {MAX_TABLE_COLS} colunas.")
    sheet = re.sub(r"[\[\]:*?/\\]", " ", sheet_name or "Dados").strip()[:31] \
        or "Dados"
    widths = []
    for col in range(width):
        longest = max((len(str(r[col])) if col < len(r) else 0)
                      for r in rows[:500])
        widths.append(min(max(longest + 2, 10), 48))
    cols_xml = "".join(
        f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>'
        for i, w in enumerate(widths))
    rows_xml = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx in range(width):
            value = str(row[c_idx]).strip() if c_idx < len(row) else ""
            ref = f"{_col_letter(c_idx)}{r_idx}"
            style = ' s="1"' if r_idx == 1 else ""
            number = parse_number(value) if r_idx > 1 else None
            if number is not None:
                cells.append(f'<c r="{ref}"{style}><v>{number!r}</v></c>')
            elif value:
                cells.append(
                    f'<c r="{ref}" t="inlineStr"{style}><is>'
                    f'<t xml:space="preserve">{xml_escape(value)}</t>'
                    "</is></c>")
            else:
                cells.append(f'<c r="{ref}"{style}/>')
        rows_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
    last_ref = f"{_col_letter(width - 1)}{len(rows)}"
    sheet_xml = (
        _XML_DECL
        + '<worksheet xmlns="http://schemas.openxmlformats.org/'
          'spreadsheetml/2006/main">'
          '<sheetViews><sheetView workbookViewId="0">'
          '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft"'
          ' state="frozen"/></sheetView></sheetViews>'
        + f"<cols>{cols_xml}</cols><sheetData>{''.join(rows_xml)}"
          f'</sheetData><autoFilter ref="A1:{last_ref}"/></worksheet>')
    workbook = (
        _XML_DECL
        + '<workbook xmlns="http://schemas.openxmlformats.org/'
          'spreadsheetml/2006/main"'
          ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/'
          '2006/relationships"><sheets>'
        + f'<sheet name="{xml_escape(sheet)}" sheetId="1" r:id="rId1"/>'
          "</sheets></workbook>")
    styles = (
        _XML_DECL
        + '<styleSheet xmlns="http://schemas.openxmlformats.org/'
          'spreadsheetml/2006/main">'
          '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
          '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/>'
          '<name val="Calibri"/></font></fonts>'
          '<fills count="3"><fill><patternFill patternType="none"/></fill>'
          '<fill><patternFill patternType="gray125"/></fill>'
          '<fill><patternFill patternType="solid">'
          '<fgColor rgb="FF2B1B69"/></patternFill></fill></fills>'
          '<borders count="1"><border/></borders>'
          '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0"'
          ' borderId="0"/></cellStyleXfs>'
          '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0"'
          ' borderId="0" xfId="0"/>'
          '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0"'
          ' applyFont="1" applyFill="1"/></cellXfs></styleSheet>')
    content_types = (
        _XML_DECL
        + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
          'content-types">'
          '<Default Extension="rels" ContentType="application/vnd.'
          'openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/xl/workbook.xml" ContentType='
          '"application/vnd.openxmlformats-officedocument.'
          'spreadsheetml.sheet.main+xml"/>'
          '<Override PartName="/xl/worksheets/sheet1.xml" ContentType='
          '"application/vnd.openxmlformats-officedocument.'
          'spreadsheetml.worksheet+xml"/>'
          '<Override PartName="/xl/styles.xml" ContentType='
          '"application/vnd.openxmlformats-officedocument.'
          'spreadsheetml.styles+xml"/>'
          '<Override PartName="/docProps/core.xml" ContentType='
          '"application/vnd.openxmlformats-package.core-properties+xml"/>'
          '</Types>')
    rels = (
        _XML_DECL
        + '<Relationships xmlns="http://schemas.openxmlformats.org/'
          'package/2006/relationships">'
          '<Relationship Id="rId1" Type="http://schemas.openxmlformats.'
          'org/officeDocument/2006/relationships/officeDocument"'
          ' Target="xl/workbook.xml"/>'
          '<Relationship Id="rId2" Type="http://schemas.openxmlformats.'
          'org/package/2006/relationships/metadata/core-properties"'
          ' Target="docProps/core.xml"/></Relationships>')
    wb_rels = (
        _XML_DECL
        + '<Relationships xmlns="http://schemas.openxmlformats.org/'
          'package/2006/relationships">'
          '<Relationship Id="rId1" Type="http://schemas.openxmlformats.'
          'org/officeDocument/2006/relationships/worksheet"'
          ' Target="worksheets/sheet1.xml"/>'
          '<Relationship Id="rId2" Type="http://schemas.openxmlformats.'
          'org/officeDocument/2006/relationships/styles"'
          ' Target="styles.xml"/></Relationships>')
    return _zip_bytes({
        "[Content_Types].xml": content_types,
        "_rels/.rels": rels,
        "xl/workbook.xml": workbook,
        "xl/_rels/workbook.xml.rels": wb_rels,
        "xl/worksheets/sheet1.xml": sheet_xml,
        "xl/styles.xml": styles,
        "docProps/core.xml": _core_props(title or sheet),
    })


def make_csv(rows: list[list[str]]) -> bytes:
    if not rows:
        raise OfficeError("Tabela vazia: nada para exportar.")
    buffer = io.StringIO()
    # utf-8-sig (BOM) p/ Excel abrir acentos corretamente; ; é o padrão
    # que o Excel pt-BR espera.
    buffer.write("\ufeff")
    csv.writer(buffer, delimiter=";", lineterminator="\r\n").writerows(rows)
    return buffer.getvalue().encode("utf-8")


# --------------------------------------------------------------------------
# Resumo estatístico de CSV (sem IA)
# --------------------------------------------------------------------------
def summarize_csv(text: str, *, has_header: bool = True,
                  delimiter: str | None = None) -> dict:
    rows, delim = parse_csv_text(text, delimiter)
    if has_header:
        header, data = rows[0], rows[1:]
    else:
        header = [f"coluna_{i + 1}" for i in range(len(rows[0]))]
        data = rows
    columns = []
    for col, name in enumerate(header):
        values = [row[col].strip() for row in data]
        non_empty = [v for v in values if v]
        numbers = [n for n in (parse_number(v) for v in non_empty)
                   if n is not None]
        column: dict = {
            "name": name.strip() or f"coluna_{col + 1}",
            "non_empty": len(non_empty),
            "empty": len(values) - len(non_empty),
            "distinct": len(set(non_empty)),
            "numeric_count": len(numbers),
            "examples": list(dict.fromkeys(non_empty))[:3],
        }
        if numbers:
            column.update({
                "sum": round(sum(numbers), 6),
                "mean": round(statistics.fmean(numbers), 6),
                "median": round(statistics.median(numbers), 6),
                "min": min(numbers),
                "max": max(numbers),
            })
            if len(numbers) > 1:
                column["stdev"] = round(statistics.stdev(numbers), 6)
        columns.append(column)
    return {
        "rows": len(data),
        "columns": len(header),
        "delimiter": delim,
        "has_header": has_header,
        "column_stats": columns,
    }


# --------------------------------------------------------------------------
# PPTX (slides a partir de markdown: #/## abre slide, --- separa)
# --------------------------------------------------------------------------
def split_slides(title: str, content: str) -> list[dict]:
    slides: list[dict] = []
    current: dict = {"title": title.strip() or "Apresentação", "lines": []}
    for block in parse_blocks(content):
        kind = block["kind"]
        if kind == "heading" and block["level"] <= 2:
            if current["lines"] or slides:
                slides.append(current)
            current = {"title": plain_text(block["text"]), "lines": []}
        elif kind == "hr":
            slides.append(current)
            current = {"title": title.strip() or "Apresentação",
                       "lines": []}
        elif kind == "heading":
            current["lines"].append((plain_text(block["text"]), 0, True))
        elif kind == "bullet":
            current["lines"].append((plain_text(block["text"]), 1, False))
        elif kind == "table":
            for row in block["rows"]:
                current["lines"].append((" | ".join(row), 1, False))
        elif kind == "code":
            for code_line in block["text"].split("\n"):
                current["lines"].append((code_line, 1, False))
        else:
            current["lines"].append((plain_text(block["text"]), 0, False))
    slides.append(current)
    # Slide de capa sem corpo e com próximo slide: mantém como capa.
    slides = [s for s in slides if s["lines"] or s["title"]] or [
        {"title": title.strip() or "Apresentação", "lines": []}]
    # Quebra slides cheios em continuações (estimativa de linhas visuais).
    paged: list[dict] = []
    for slide in slides:
        chunk: list = []
        used = 0
        for text, level, bold in slide["lines"]:
            cost = max(1, (len(text) // 72) + 1)
            if chunk and used + cost > 10:
                paged.append({"title": slide["title"], "lines": chunk})
                chunk, used = [], 0
            chunk.append((text, level, bold))
            used += cost
        paged.append({"title": slide["title"]
                      + (" (cont.)" if paged and paged[-1]["title"]
                         == slide["title"] and chunk else ""),
                      "lines": chunk})
    if len(paged) > MAX_SLIDES:
        raise OfficeError(
            f"Apresentação acima de {MAX_SLIDES} slides; divida o conteúdo.")
    return paged


def _pptx_text_box(shape_id: int, name: str, x: int, y: int, cx: int,
                   cy: int, paragraphs: list[str]) -> str:
    return (
        f"<p:sp><p:nvSpPr><p:cNvPr id=\"{shape_id}\" name=\"{name}\"/>"
        "<p:cNvSpPr><a:spLocks noGrp=\"1\"/></p:cNvSpPr><p:nvPr/></p:nvSpPr>"
        f"<p:spPr><a:xfrm><a:off x=\"{x}\" y=\"{y}\"/>"
        f"<a:ext cx=\"{cx}\" cy=\"{cy}\"/></a:xfrm>"
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        "<p:txBody><a:bodyPr wrap=\"square\"><a:normAutofit/></a:bodyPr>"
        f"<a:lstStyle/>{''.join(paragraphs)}</p:txBody></p:sp>")


def _pptx_paragraph(text: str, size: int, *, bold: bool = False,
                    color: str = "1A1A2E", level: int = 0,
                    bullet: bool = False) -> str:
    bullet_xml = "<a:buChar char=\"•\"/>" if bullet else "<a:buNone/>"
    return (
        f"<a:p><a:pPr lvl=\"{level}\" spcAft=\"600\">{bullet_xml}</a:pPr>"
        f"<a:r><a:rPr lang=\"pt-BR\" sz=\"{size}\""
        f"{' b=\"1\"' if bold else ''}>"
        f"<a:solidFill><a:srgbClr val=\"{color}\"/></a:solidFill>"
        '<a:latin typeface="Calibri"/></a:rPr>'
        f"<a:t>{xml_escape(text)}</a:t></a:r>"
        f"<a:endParaRPr lang=\"pt-BR\" sz=\"{size}\"/></a:p>")


def _pptx_slide(slide: dict, number: int, total: int) -> str:
    title_box = _pptx_text_box(
        2, "Title", 685800, 457200, 10820400, 1143000,
        [_pptx_paragraph(slide["title"], 3600, bold=True, color="2B1B69")])
    body_paras = [
        _pptx_paragraph(text, 2000, bold=bold, level=level,
                        bullet=(level == 1 and not bold))
        for text, level, bold in slide["lines"]
    ] or [_pptx_paragraph("", 2000)]
    body_box = _pptx_text_box(3, "Body", 685800, 1828800, 10820400, 4572000,
                              body_paras)
    footer = _pptx_text_box(
        4, "Footer", 10287000, 6400800, 914400, 342900,
        [_pptx_paragraph(f"{number}/{total}", 1200, color="888888")])
    return (
        _XML_DECL
        + '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/'
          '2006/main" xmlns:r="http://schemas.openxmlformats.org/'
          'officeDocument/2006/relationships"'
          ' xmlns:p="http://schemas.openxmlformats.org/presentationml/'
          '2006/main"><p:cSld><p:bg><p:bgPr><a:solidFill>'
          '<a:srgbClr val="FFFFFF"/></a:solidFill>'
          "<a:effectLst/></p:bgPr></p:bg><p:spTree>"
          '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/>'
          "<p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm>"
          '<a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
          '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm>'
          "</p:grpSpPr>"
        + title_box + body_box + footer
        + "</p:spTree></p:cSld></p:sld>")


_PPTX_THEME = (
    _XML_DECL
    + '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/'
      '2006/main" name="Pandora Astra"><a:themeElements>'
      '<a:clrScheme name="Pandora">'
      '<a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>'
      '<a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1>'
      '<a:dk2><a:srgbClr val="2B1B69"/></a:dk2>'
      '<a:lt2><a:srgbClr val="EDE9FF"/></a:lt2>'
      '<a:accent1><a:srgbClr val="8366FF"/></a:accent1>'
      '<a:accent2><a:srgbClr val="00B4A2"/></a:accent2>'
      '<a:accent3><a:srgbClr val="FF8A00"/></a:accent3>'
      '<a:accent4><a:srgbClr val="E5484D"/></a:accent4>'
      '<a:accent5><a:srgbClr val="3E63DD"/></a:accent5>'
      '<a:accent6><a:srgbClr val="30A46C"/></a:accent6>'
      '<a:hlink><a:srgbClr val="3E63DD"/></a:hlink>'
      '<a:folHlink><a:srgbClr val="8366FF"/></a:folHlink></a:clrScheme>'
      '<a:fontScheme name="Pandora"><a:majorFont>'
      '<a:latin typeface="Calibri"/></a:majorFont><a:minorFont>'
      '<a:latin typeface="Calibri"/></a:minorFont></a:fontScheme>'
      '<a:fmtScheme name="Pandora"><a:fillStyleLst>'
      '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
      '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
      '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
      '</a:fillStyleLst><a:lnStyleLst>'
      + ('<a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/>'
         '</a:solidFill></a:ln>') * 3
      + '</a:lnStyleLst><a:effectStyleLst>'
      + '<a:effectStyle><a:effectLst/></a:effectStyle>' * 3
      + '</a:effectStyleLst><a:bgFillStyleLst>'
      '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
      '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
      '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
      '</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>')

_PPTX_MASTER = (
    _XML_DECL
    + '<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/'
      'drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/'
      'officeDocument/2006/relationships"'
      ' xmlns:p="http://schemas.openxmlformats.org/presentationml/'
      '2006/main"><p:cSld><p:spTree>'
      '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/>'
      "<p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm>"
      '<a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
      '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm>'
      "</p:grpSpPr></p:spTree></p:cSld>"
      '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1"'
      ' accent2="accent2" accent3="accent3" accent4="accent4"'
      ' accent5="accent5" accent6="accent6" hlink="hlink"'
      ' folHlink="folHlink"/>'
      '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/>'
      "</p:sldLayoutIdLst></p:sldMaster>")

_PPTX_LAYOUT = (
    _XML_DECL
    + '<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/'
      'drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/'
      'officeDocument/2006/relationships"'
      ' xmlns:p="http://schemas.openxmlformats.org/presentationml/'
      '2006/main" type="blank"><p:cSld name="Em branco"><p:spTree>'
      '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/>'
      "<p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm>"
      '<a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
      '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm>'
      "</p:grpSpPr></p:spTree></p:cSld></p:sldLayout>")


def _rels_xml(items: list[tuple[str, str, str]]) -> str:
    body = "".join(
        f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.'
        f'org/officeDocument/2006/relationships/{rtype}"'
        f' Target="{target}"/>'
        for rid, rtype, target in items)
    return (_XML_DECL
            + '<Relationships xmlns="http://schemas.openxmlformats.org/'
              f'package/2006/relationships">{body}</Relationships>')


def make_pptx(title: str, content: str) -> bytes:
    _check_content(content)
    slides = split_slides(title, content)
    total = len(slides)
    overrides = [
        '<Override PartName="/ppt/presentation.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.presentationml.'
        'presentation.main+xml"/>',
        '<Override PartName="/ppt/slideMasters/slideMaster1.xml"'
        ' ContentType="application/vnd.openxmlformats-officedocument.'
        'presentationml.slideMaster+xml"/>',
        '<Override PartName="/ppt/slideLayouts/slideLayout1.xml"'
        ' ContentType="application/vnd.openxmlformats-officedocument.'
        'presentationml.slideLayout+xml"/>',
        '<Override PartName="/ppt/theme/theme1.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.theme+xml"/>',
        '<Override PartName="/docProps/core.xml" ContentType='
        '"application/vnd.openxmlformats-package.core-properties+xml"/>',
    ] + [
        f'<Override PartName="/ppt/slides/slide{i}.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.presentationml.'
        'slide+xml"/>'
        for i in range(1, total + 1)
    ]
    content_types = (
        _XML_DECL
        + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
          'content-types">'
          '<Default Extension="rels" ContentType="application/vnd.'
          'openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
        + "".join(overrides) + "</Types>")
    slide_ids = "".join(
        f'<p:sldId id="{255 + i}" r:id="rId{i}"/>'
        for i in range(1, total + 1))
    presentation = (
        _XML_DECL
        + '<p:presentation xmlns:a="http://schemas.openxmlformats.org/'
          'drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.'
          'org/officeDocument/2006/relationships"'
          ' xmlns:p="http://schemas.openxmlformats.org/presentationml/'
          '2006/main">'
          '<p:sldMasterIdLst><p:sldMasterId id="2147483648"'
          f' r:id="rId{total + 1}"/></p:sldMasterIdLst>'
          f"<p:sldIdLst>{slide_ids}</p:sldIdLst>"
          '<p:sldSz cx="12192000" cy="6858000"/>'
          '<p:notesSz cx="6858000" cy="9144000"/></p:presentation>')
    parts: dict[str, str] = {
        "[Content_Types].xml": content_types,
        "_rels/.rels": (
            _XML_DECL
            + '<Relationships xmlns="http://schemas.openxmlformats.org/'
              'package/2006/relationships">'
              '<Relationship Id="rId1" Type="http://schemas.'
              'openxmlformats.org/officeDocument/2006/relationships/'
              'officeDocument" Target="ppt/presentation.xml"/>'
              '<Relationship Id="rId2" Type="http://schemas.'
              'openxmlformats.org/package/2006/relationships/metadata/'
              'core-properties" Target="docProps/core.xml"/>'
              "</Relationships>"),
        "ppt/presentation.xml": presentation,
        "ppt/_rels/presentation.xml.rels": _rels_xml(
            [(f"rId{i}", "slide", f"slides/slide{i}.xml")
             for i in range(1, total + 1)]
            + [(f"rId{total + 1}", "slideMaster",
                "slideMasters/slideMaster1.xml"),
               (f"rId{total + 2}", "theme", "theme/theme1.xml")]),
        "ppt/slideMasters/slideMaster1.xml": _PPTX_MASTER,
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": _rels_xml([
            ("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml"),
            ("rId2", "theme", "../theme/theme1.xml")]),
        "ppt/slideLayouts/slideLayout1.xml": _PPTX_LAYOUT,
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": _rels_xml([
            ("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")]),
        "ppt/theme/theme1.xml": _PPTX_THEME,
        "docProps/core.xml": _core_props(title or "Apresentação"),
    }
    for i, slide in enumerate(slides, start=1):
        parts[f"ppt/slides/slide{i}.xml"] = _pptx_slide(slide, i, total)
        parts[f"ppt/slides/_rels/slide{i}.xml.rels"] = _rels_xml([
            ("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml")])
    return _zip_bytes(parts)


# --------------------------------------------------------------------------
# PDF simples (texto paginado, A4, Helvetica, WinAnsi)
# --------------------------------------------------------------------------
_PAGE_W, _PAGE_H, _MARGIN = 595.28, 841.89, 56.0


def _pdf_escape(text: str) -> bytes:
    raw = text.encode("cp1252", errors="replace")
    return (raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(")
            .replace(b")", b"\\)"))


def _wrap(text: str, max_chars: int) -> list[str]:
    words, lines, current = text.split(), [], ""
    for word in words:
        while len(word) > max_chars:
            if current:
                lines.append(current)
                current = ""
            lines.append(word[:max_chars])
            word = word[max_chars:]
        candidate = f"{current} {word}".strip()
        if len(candidate) <= max_chars:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current or not lines:
        lines.append(current)
    return lines


def _pdf_lines(title: str, content: str) -> list[tuple[str, int, int, float]]:
    """(texto, fonte 1=normal 2=negrito, tamanho, espaço antes)."""
    out: list[tuple[str, int, int, float]] = []
    if title.strip():
        for line in _wrap(title.strip(), 48):
            out.append((line, 2, 20, 6))
        out.append(("", 1, 11, 10))
    for block in parse_blocks(content):
        kind = block["kind"]
        if kind == "heading":
            size = {1: 16, 2: 14, 3: 12}[block["level"]]
            for line in _wrap(plain_text(block["text"]), 62):
                out.append((line, 2, size, 12))
        elif kind == "bullet":
            wrapped = _wrap(plain_text(block["text"]), 88)
            out.append((f"-  {wrapped[0]}", 1, 11, 3))
            out.extend((f"    {ln}", 1, 11, 0) for ln in wrapped[1:])
        elif kind == "table":
            for row in block["rows"]:
                for line in _wrap(" | ".join(row), 92):
                    out.append((line, 1, 10, 2))
        elif kind == "code":
            for code_line in block["text"].split("\n"):
                for line in _wrap(code_line, 92) or [""]:
                    out.append((line, 1, 10, 0))
        elif kind == "hr":
            out.append(("-" * 72, 1, 11, 8))
        elif kind == "quote":
            for line in _wrap(plain_text(block["text"]), 86):
                out.append((f"    {line}", 1, 11, 4))
        else:
            for line in _wrap(plain_text(block["text"]), 92):
                out.append((line, 1, 11, 4))
    return out


def make_pdf(title: str, content: str) -> bytes:
    _check_content(content)
    lines = _pdf_lines(title, content)
    # Pagina: altura útil entre margem superior e rodapé.
    pages: list[list[tuple[str, int, int, float]]] = []
    page: list = []
    y = _PAGE_H - _MARGIN
    for text, font, size, space_before in lines:
        needed = space_before + size * 1.45
        if page and y - needed < _MARGIN + 24:
            pages.append(page)
            page, y = [], _PAGE_H - _MARGIN
        y -= needed
        page.append((text, font, size, y))
    if page or not pages:
        pages.append(page)
    total = len(pages)

    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)  # número do objeto (1-based)

    font_regular = add(b"<< /Type /Font /Subtype /Type1"
                       b" /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    font_bold = add(b"<< /Type /Font /Subtype /Type1"
                    b" /BaseFont /Helvetica-Bold"
                    b" /Encoding /WinAnsiEncoding >>")
    pages_id = add(b"")  # preenchido depois (referencia as páginas)
    page_ids = []
    for number, page_lines in enumerate(pages, start=1):
        stream = io.BytesIO()
        for text, font, size, baseline in page_lines:
            if not text:
                continue
            stream.write(
                b"BT /F%d %d Tf %.2f %.2f Td (" % (
                    font, size, _MARGIN, baseline)
                + _pdf_escape(text) + b") Tj ET\n")
        footer = f"Página {number} de {total} - Pandora Astra"
        stream.write(
            b"BT /F1 9 Tf %.2f %.2f Td (" % (_MARGIN, _MARGIN - 18)
            + _pdf_escape(footer) + b") Tj ET\n")
        data = zlib.compress(stream.getvalue())
        content_id = add(b"<< /Length %d /Filter /FlateDecode >>\nstream\n"
                         % len(data) + data + b"\nendstream")
        page_id = add(
            b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %.2f %.2f]"
            b" /Resources << /Font << /F1 %d 0 R /F2 %d 0 R >> >>"
            b" /Contents %d 0 R >>"
            % (pages_id, _PAGE_W, _PAGE_H, font_regular, font_bold,
               content_id))
        page_ids.append(page_id)
    kids = b" ".join(b"%d 0 R" % pid for pid in page_ids)
    objects[pages_id - 1] = (b"<< /Type /Pages /Kids [" + kids
                             + b"] /Count %d >>" % total)
    info_id = add(b"<< /Title (" + _pdf_escape(title or "Documento")
                  + b") /Creator (Pandora Astra) >>")
    catalog_id = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for index, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % index + body + b"\nendobj\n")
    xref_at = out.tell()
    out.write(b"xref\n0 %d\n" % (len(objects) + 1))
    out.write(b"0000000000 65535 f \n")
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\n"
              b"startxref\n%d\n%%%%EOF\n"
              % (len(objects) + 1, catalog_id, info_id, xref_at))
    return out.getvalue()


# --------------------------------------------------------------------------
# Despachante
# --------------------------------------------------------------------------
def export_document(title: str, content: str, fmt: str,
                    sheet_name: str = "Dados") -> tuple[bytes, str, str]:
    """Retorna (bytes, media_type, extensão). fmt em FORMATS."""
    fmt = (fmt or "").strip().lower().lstrip(".")
    if fmt not in FORMATS:
        raise OfficeError(
            "Formato inválido. Use docx, xlsx, pptx, pdf ou csv.")
    _check_content(content)
    if fmt == "docx":
        data = make_docx(title, content)
    elif fmt == "pptx":
        data = make_pptx(title, content)
    elif fmt == "pdf":
        data = make_pdf(title, content)
    elif fmt == "xlsx":
        data = make_xlsx(table_or_lines(content), sheet_name, title)
    else:
        data = make_csv(table_or_lines(content))
    return data, MEDIA_TYPES[fmt], fmt
