"""In-memory Excel ``.xlsx`` workbook builder with stdlib OOXML fallback.

Uses ``openpyxl`` when installed for styled municipal O&M workbooks, and
provides a zero-dependency stdlib ``zipfile`` OOXML ``.xlsx`` writer so valid
Excel exports work in every Python environment.
"""

from __future__ import annotations

import base64
import io
import math
import re
import zipfile
from collections.abc import Mapping, Sequence
from typing import Any
from xml.sax.saxutils import escape as xml_escape

Sheet = tuple[str, Sequence[str], Sequence[Sequence[Any] | Mapping[str, Any]]]
_Matrix = list[list[str | int | float]]
_Workbook = list[tuple[str, _Matrix]]

XLSX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_SHEET_INVALID_CHARS_RE = re.compile(r"[:\\/?*\[\]]")
_FORMULA_PREFIXES = ("=", "+", "@", "\t", "\r")


_LABEL_REPLACEMENTS = {
    "RTU编号": "终端编号", "RTU名称": "配电箱名称", "巡测时间": "监测时间", "巡测日期": "监测日期",
    "非当前": "已退出实时", "周期复发": "反复出现", "核销": "关闭旧告警", "整定": "调整",
    "高置信度": "可自动处理", "设备体检": "设备巡检", "体检": "设备巡检", "稽核": "核查",
}

_COLUMN_EXACT_LABELS = {
    "名称": "道路名称",
    "控制箱编码": "配电箱编号",
    "控制箱名称": "配电箱名称",
    "末次巡测": "末次监测时间",
    "今日亮灯率": "报表日亮灯率",
    "昨日亮灯率": "前一日亮灯率",
    "今日在线率": "报表日在线率",
    "昨日在线率": "前一日在线率",
    "故障率": "故障率(%)",
    "回路额定电流": "回路额定电流(A)",
    "当前电流": "当前电流(A)",
    "前一天电流": "前一天电流(A)",
    "前两天电流": "前两天电流(A)",
    "灯源1额定功率": "灯源1额定功率(W)",
    "灯源1实际功率": "灯源1实际功率(W)",
    "灯源2额定功率": "灯源2额定功率(W)",
    "灯源2实际功率": "灯源2实际功率(W)",
}


def _display_label(label: str) -> str:
    for original, replacement in _LABEL_REPLACEMENTS.items():
        label = label.replace(original, replacement)
    return label


def _display_column(col: str) -> str:
    if col in _COLUMN_EXACT_LABELS:
        return _COLUMN_EXACT_LABELS[col]
    return _display_label(col)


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


def _widths(matrix: _Matrix) -> list[int]:
    return [
        min(48, max(12, max(_display_width(row[i]) for row in matrix[:201]) + 3))
        for i in range(len(matrix[0]))
    ]


def _build_with_openpyxl(sheets: _Workbook) -> bytes:
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, NamedStyle, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    wb.remove(wb.worksheets[0])
    header_fill = PatternFill(fill_type="solid", fgColor="1E293B")
    header_font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
    body_font = Font(name="Microsoft YaHei", size=10)
    centered = Alignment(horizontal="center", vertical="center", wrap_text=True)
    wrapped = Alignment(horizontal="general", vertical="center", wrap_text=True)
    thin = Side(border_style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    wb.add_named_style(NamedStyle(name="Header", font=header_font, border=border, fill=header_fill, alignment=centered))
    wb.add_named_style(NamedStyle(name="Body", font=body_font, border=border, alignment=wrapped))

    for title, matrix in sheets:
        ws = wb.create_sheet(title)
        widths = _widths(matrix)
        wide = len(widths) > 8
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.orientation = "landscape" if len(widths) > 2 else "portrait"
        ws.page_setup.paperSize = ws.PAPERSIZE_A3 if wide else ws.PAPERSIZE_A4
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.print_title_rows = "1:1"
        ws.oddFooter.center.text = "第 &P 页 / 共 &N 页"
        for r_idx, row_vals in enumerate(matrix, start=1):
            lines = max(
                sum(max(1, math.ceil(_display_width(line) / (width - 3))) for line in str(value).split("\n"))
                for value, width in zip(row_vals, widths, strict=True)
            )
            ws.row_dimensions[r_idx].height = min(409, max(24, lines * 17 + 6))
            ws.append(row_vals)
            for col_idx in range(1, len(row_vals) + 1):
                cell = ws.cell(row=r_idx, column=col_idx)
                cell.style = "Header" if r_idx == 1 else "Body"
        ws.freeze_panes = "A2"
        for idx, width in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(idx)].width = width

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _sheet_xml(matrix: _Matrix) -> str:
    widths = "".join(
        f'<col min="{idx}" max="{idx}" width="{width}" customWidth="1"/>'
        for idx, width in enumerate(_widths(matrix), start=1)
    )
    row_xml_parts: list[str] = []
    for r_idx, row_vals in enumerate(matrix, start=1):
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

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>'
        f"<cols>{widths}</cols>"
        f"<sheetData>{''.join(row_xml_parts)}</sheetData>"
        '<pageSetup orientation="landscape" fitToWidth="1" fitToHeight="0"/>'
        "</worksheet>"
    )


def _build_with_stdlib_ooxml(sheets: _Workbook) -> bytes:
    overrides: list[str] = []
    entries: list[str] = []
    relations: list[str] = []
    for idx, (title, _) in enumerate(sheets, start=1):
        safe_title = xml_escape(title, {'"': "&quot;"})
        entries.append(f'<sheet name="{safe_title}" sheetId="{idx}" r:id="rId{idx}"/>')
        overrides.append(
            f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
        relations.append(
            f'<Relationship Id="rId{idx}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{idx}.xml"/>'
        )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        f"{''.join(overrides)}"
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
        f"<sheets>{''.join(entries)}</sheets>"
        "</workbook>"
    )
    workbook_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{''.join(relations)}"
        f'<Relationship Id="rId{len(sheets) + 1}" '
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
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment wrapText="1"/></xf>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1"><alignment wrapText="1"/></xf>'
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
        for idx, (_, matrix) in enumerate(sheets, start=1):
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", _sheet_xml(matrix))
    return buf.getvalue()


def build_xlsx_bytes(
    *,
    sheet_title: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any] | Mapping[str, Any]],
    force_stdlib: bool = False,
) -> bytes:
    """Generate valid ``.xlsx`` bytes using ``openpyxl`` or stdlib fallback."""
    return build_multi_sheet_xlsx_bytes([(sheet_title, columns, rows)], force_stdlib=force_stdlib)


def build_multi_sheet_xlsx_bytes(sheets: Sequence[Sheet], *, force_stdlib: bool = False) -> bytes:
    if not sheets:
        raise ValueError("A workbook needs at least one sheet")
    normalized: _Workbook = []
    names: set[str] = set()
    for title, columns, rows in sheets:
        name = _clean_sheet_title(_display_label(title))
        if not columns or name.casefold() in names:
            raise ValueError("Sheets require columns and distinct names")
        names.add(name.casefold())
        headers = [_normalize_cell(_display_column(col)) for col in columns]
        normalized.append((name, [headers, *_normalize_rows(columns, rows)]))
    if not force_stdlib:
        try:
            return _build_with_openpyxl(normalized)
        except ImportError:
            pass
    return _build_with_stdlib_ooxml(normalized)


def encode_xlsx_export_payload(
    *,
    filename: str,
    sheet_title: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any] | Mapping[str, Any]],
    force_stdlib: bool = False,
) -> dict[str, Any]:
    """Build the ``smartlight.canvas.export_xlsx`` wire response dict."""
    return encode_workbook(filename, [(sheet_title, columns, rows)], force_stdlib=force_stdlib)


def encode_workbook(filename: str, sheets: Sequence[Sheet], *, force_stdlib: bool = False) -> dict[str, Any]:
    safe_name = filename if filename.lower().endswith(".xlsx") else f"{filename}.xlsx"
    xlsx_bytes = build_multi_sheet_xlsx_bytes(sheets, force_stdlib=force_stdlib)
    return {
        "filename": safe_name,
        "mime_type": XLSX_MIME_TYPE,
        "base64": base64.b64encode(xlsx_bytes).decode("ascii"),
        "row_count": sum(len(rows) for _, _, rows in sheets),
    }
