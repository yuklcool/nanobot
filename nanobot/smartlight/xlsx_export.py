"""In-memory Excel ``.xlsx`` workbook builder with stdlib OOXML fallback.

Uses ``openpyxl`` when installed for styled municipal O&M workbooks, and
provides a zero-dependency stdlib ``zipfile`` OOXML ``.xlsx`` writer so valid
Excel exports work in every Python environment.
"""

from __future__ import annotations

import base64
import io
import re
import zipfile
from collections.abc import Mapping, Sequence
from typing import Any
from xml.sax.saxutils import escape as xml_escape

XLSX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_SHEET_INVALID_CHARS_RE = re.compile(r"[:\\/?*\[\]]")
_FORMULA_PREFIXES = ("=", "+", "@", "\t", "\r")


def _clean_sheet_title(title: str) -> str:
    cleaned = _SHEET_INVALID_CHARS_RE.sub("_", title.strip())
    return (cleaned or "Sheet1")[:31]


def _normalize_cell(value: Any) -> str | int | float:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return ""
        return round(value, 3)
    text = _ILLEGAL_XML_CHARS_RE.sub("", str(value)).strip()
    if text.startswith(_FORMULA_PREFIXES) or (text.startswith("-") and not _looks_numeric(text)):
        text = f"'{text}"
    return text


def _looks_numeric(text: str) -> bool:
    try:
        float(text.rstrip("%"))
        return True
    except ValueError:
        return False


def _display_width(value: Any) -> int:
    text = str(value)
    width = 0
    for ch in text:
        width += 2 if ord(ch) > 127 else 1
    return width


def _col_letter(col_idx_1based: int) -> str:
    letters: list[str] = []
    n = col_idx_1based
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(ord("A") + rem))
    return "".join(reversed(letters))


def _normalize_rows(
    columns: Sequence[str],
    rows: Sequence[Sequence[Any] | Mapping[str, Any]],
) -> list[list[str | int | float]]:
    matrix: list[list[str | int | float]] = []
    for row in rows:
        if isinstance(row, Mapping):
            matrix.append([_normalize_cell(row.get(col)) for col in columns])
        else:
            vals = list(row)
            padded = [
                _normalize_cell(vals[idx] if idx < len(vals) else None)
                for idx in range(len(columns))
            ]
            matrix.append(padded)
    return matrix


def _build_with_openpyxl(
    sheet_title: str,
    columns: Sequence[str],
    matrix: list[list[str | int | float]],
) -> bytes:
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = _clean_sheet_title(sheet_title)

    header_fill = PatternFill(fill_type="solid", fgColor="1E293B")
    header_font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
    body_font = Font(name="Microsoft YaHei", size=10)
    thin = Side(border_style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws.append([_normalize_cell(col) for col in columns])
    for col_idx in range(1, len(columns) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border

    for r_idx, row_vals in enumerate(matrix, start=2):
        ws.append(row_vals)
        for col_idx in range(1, len(columns) + 1):
            cell = ws.cell(row=r_idx, column=col_idx)
            cell.font = body_font
            cell.border = border
            cell.alignment = Alignment(vertical="center", wrap_text=False)

    ws.freeze_panes = "A2"

    for col_idx, col_name in enumerate(columns, start=1):
        max_w = _display_width(col_name) + 4
        for row_vals in matrix[:200]:
            max_w = max(max_w, _display_width(row_vals[col_idx - 1]) + 3)
        ws.column_dimensions[get_column_letter(col_idx)].width = max(12, min(48, max_w))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_with_stdlib_ooxml(
    sheet_title: str,
    columns: Sequence[str],
    matrix: list[list[str | int | float]],
) -> bytes:
    """Minimal spec-compliant OOXML ``.xlsx`` writer using stdlib ``zipfile``."""
    safe_title = xml_escape(_clean_sheet_title(sheet_title), {'"': "&quot;"})
    all_rows: list[list[str | int | float]] = [[_normalize_cell(c) for c in columns], *matrix]

    row_xml_parts: list[str] = []
    for r_idx, row_vals in enumerate(all_rows, start=1):
        cell_parts: list[str] = []
        style_attr = ' s="1"' if r_idx == 1 else ""
        for c_idx, val in enumerate(row_vals, start=1):
            ref = f"{_col_letter(c_idx)}{r_idx}"
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                cell_parts.append(f'<c r="{ref}"{style_attr}><v>{val}</v></c>')
            else:
                escaped = xml_escape(str(val))
                cell_parts.append(
                    f'<c r="{ref}"{style_attr} t="inlineStr"><is><t xml:space="preserve">{escaped}</t></is></c>'
                )
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cell_parts)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(row_xml_parts)}</sheetData>"
        "</worksheet>"
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{safe_title}" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    workbook_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
        "</Relationships>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="10"/><name val="Calibri"/></font>'
        '<font><b/><sz val="10"/><name val="Calibri"/></font>'
        "</fonts>"
        '<fills count="2">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        "</fills>"
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        "<cellXfs count=\"2\">"
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        "</cellXfs>"
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        "</styleSheet>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels_xml)
        zf.writestr("xl/styles.xml", styles_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


def build_xlsx_bytes(
    *,
    sheet_title: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any] | Mapping[str, Any]],
    force_stdlib: bool = False,
) -> bytes:
    """Generate valid ``.xlsx`` bytes using ``openpyxl`` or stdlib fallback."""
    matrix = _normalize_rows(columns, rows)
    if not force_stdlib:
        try:
            return _build_with_openpyxl(sheet_title, columns, matrix)
        except ImportError:
            pass
    return _build_with_stdlib_ooxml(sheet_title, columns, matrix)


def encode_xlsx_export_payload(
    *,
    filename: str,
    sheet_title: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any] | Mapping[str, Any]],
    force_stdlib: bool = False,
) -> dict[str, Any]:
    """Build the ``smartlight.canvas.export_xlsx`` wire response dict."""
    safe_name = filename if filename.lower().endswith(".xlsx") else f"{filename}.xlsx"
    xlsx_bytes = build_xlsx_bytes(
        sheet_title=sheet_title,
        columns=columns,
        rows=rows,
        force_stdlib=force_stdlib,
    )
    return {
        "filename": safe_name,
        "mime_type": XLSX_MIME_TYPE,
        "base64": base64.b64encode(xlsx_bytes).decode("ascii"),
        "row_count": len(rows),
    }
