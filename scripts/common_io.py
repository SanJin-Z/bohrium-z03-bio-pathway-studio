#!/usr/bin/env python3
"""Shared stdlib I/O, path-safety, table-loading, and font-discovery utilities."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

PLACEHOLDER_RE = re.compile(r"\b(TODO|PENDING)\b|<REQUIRED:[^>]*>", re.IGNORECASE)
NAN_STRINGS = {"", "na", "n/a", "nan", "null", "none", "-", "--"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_json(path: str | Path):
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def save_json(path: str | Path, data) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(str(tmp), str(target))
    return target


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_inside(root: str | Path, rel_or_abs: str | Path) -> Path:
    """Resolve a path strictly inside `root`; reject directory traversal or external paths."""
    root_path = Path(root).resolve()
    cand = Path(rel_or_abs)
    resolved = (root_path / cand).resolve() if not cand.is_absolute() else cand.resolve()
    try:
        resolved.relative_to(root_path)
    except ValueError as exc:
        raise ValueError(f"Path escapes source root ({root_path}): {rel_or_abs}") from exc
    return resolved


def try_float(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    s = str(val).strip()
    if s.lower() in NAN_STRINGS:
        return None
    if s.endswith("%"):
        s = s[:-1].strip()
    try:
        f = float(s)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except ValueError:
        return None


def _col_letters_to_idx(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(idx - 1, 0)


def read_xlsx_table(path: Path, sheet_name: str | None = None) -> tuple[list[str], list[dict[str, str]], list[str]]:
    """Pure-stdlib XLSX reader supporting sharedStrings, inlineStr, and multi-sheet workbooks."""
    ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ns_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    with zipfile.ZipFile(path, "r") as zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sst = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sst.findall(f"{{{ns_main}}}si"):
                parts = [t.text or "" for t in si.iter(f"{{{ns_main}}}t")]
                shared_strings.append("".join(parts))

        sheet_targets: list[tuple[str, str]] = []
        if "xl/workbook.xml" in zf.namelist() and "xl/_rels/workbook.xml.rels" in zf.namelist():
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
            rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            rid_to_target = {r.get("Id"): r.get("Target") for r in rels}
            for sh in wb.findall(f".//{{{ns_main}}}sheet"):
                name = sh.get("name", "Sheet1")
                rid = sh.get(f"{{{ns_rel}}}id")
                target = rid_to_target.get(rid, "")
                if target and not target.startswith("xl/"):
                    target = "xl/" + target.lstrip("/")
                if target in zf.namelist():
                    sheet_targets.append((name, target))
        if not sheet_targets:
            ws_files = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            sheet_targets = [(Path(w).stem, w) for w in ws_files]
        if not sheet_targets:
            raise ValueError(f"No worksheets found in XLSX: {path}")

        chosen_target = sheet_targets[0][1]
        if sheet_name:
            for name, tgt in sheet_targets:
                if name == sheet_name:
                    chosen_target = tgt
                    break
            else:
                raise ValueError(f"Sheet '{sheet_name}' not found in {path}; available: {[n for n, _ in sheet_targets]}")

        ws_root = ET.fromstring(zf.read(chosen_target))
        raw_rows: list[list[str]] = []
        for row_el in ws_root.findall(f".//{{{ns_main}}}sheetData/{{{ns_main}}}row"):
            row_map: dict[int, str] = {}
            max_idx = -1
            for cell in row_el.findall(f"{{{ns_main}}}c"):
                ref = cell.get("r", "")
                cidx = _col_letters_to_idx(ref) if ref else (max_idx + 1)
                max_idx = max(max_idx, cidx)
                ctype = cell.get("t")
                if ctype == "inlineStr":
                    val = "".join(t.text or "" for t in cell.iter(f"{{{ns_main}}}t"))
                else:
                    v_el = cell.find(f"{{{ns_main}}}v")
                    raw_val = v_el.text if v_el is not None and v_el.text is not None else ""
                    if ctype == "s" and raw_val.isdigit():
                        sidx = int(raw_val)
                        val = shared_strings[sidx] if 0 <= sidx < len(shared_strings) else ""
                    else:
                        val = raw_val
                row_map[cidx] = val
            if row_map:
                raw_rows.append([row_map.get(i, "") for i in range(max_idx + 1)])

    if not raw_rows:
        return [], [], [n for n, _ in sheet_targets]
    headers = [str(h).strip() or f"col_{i}" for i, h in enumerate(raw_rows[0])]
    records: list[dict[str, str]] = []
    for r in raw_rows[1:]:
        if not any(str(v).strip() for v in r):
            continue
        rec = {headers[i]: (r[i] if i < len(r) else "") for i in range(len(headers))}
        records.append(rec)
    return headers, records, [n for n, _ in sheet_targets]


def load_table_rows(path: str | Path, sheet: str | None = None) -> tuple[list[str], list[dict]]:
    """Load CSV, TSV, JSON (list of dicts or dict of lists), or XLSX into (headers, rows_with_1based_source_row)."""
    file_path = Path(path)
    suffix = file_path.suffix.lower()
    if suffix in (".csv", ".tsv", ".txt"):
        delim = "\t" if suffix == ".tsv" else ","
        with file_path.open("r", encoding="utf-8-sig", newline="") as handle:
            sample = handle.read(4096)
            handle.seek(0)
            if suffix == ".txt" and "\t" in sample and "," not in sample:
                delim = "\t"
            reader = csv.DictReader(handle, delimiter=delim)
            if not reader.fieldnames:
                return [], []
            headers = [str(h).strip() for h in reader.fieldnames if h is not None]
            rows = []
            for row_idx, row in enumerate(reader, start=2):  # CSV line number (header=1)
                cleaned = {str(k).strip(): (v if v is not None else "") for k, v in row.items() if k is not None}
                if any(str(v).strip() for v in cleaned.values()):
                    cleaned["__source_row__"] = row_idx
                    rows.append(cleaned)
            return headers, rows
    if suffix == ".xlsx":
        headers, raw_records, _ = read_xlsx_table(file_path, sheet_name=sheet)
        rows = []
        for idx, rec in enumerate(raw_records, start=2):
            item = dict(rec)
            item["__source_row__"] = idx
            rows.append(item)
        return headers, rows
    if suffix == ".json":
        obj = load_json(file_path)
        if isinstance(obj, dict) and isinstance(obj.get("data"), list):
            obj = obj["data"]
        if isinstance(obj, dict) and isinstance(obj.get("rows"), list):
            obj = obj["rows"]
        if isinstance(obj, list) and all(isinstance(r, dict) for r in obj):
            headers = list(dict.fromkeys(k for r in obj for k in r.keys()))
            rows = []
            for idx, r in enumerate(obj, start=1):
                item = {str(k): r.get(k, "") for k in headers}
                item["__source_row__"] = idx
                rows.append(item)
            return headers, rows
        raise ValueError(f"Unsupported JSON table shape in {file_path}")
    raise ValueError(f"Unsupported table format '{suffix}' for {file_path}")


def read_pdf_excerpt(path: Path, max_pages: int = 8) -> dict:
    """Extract PDF page count and concise text preview using PyMuPDF or pdftotext."""
    info = {"pages": 0, "text_chars": 0, "preview": "", "extractor": None}
    try:
        import fitz
        with fitz.open(str(path)) as doc:
            info["pages"] = len(doc)
            info["extractor"] = "pymupdf"
            chunks = []
            for idx in range(min(len(doc), max_pages)):
                chunks.append(doc[idx].get_text("text"))
            text = "\n".join(chunks)
            info["text_chars"] = len(text)
            info["preview"] = text[:1200]
            return info
    except Exception:
        pass
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        try:
            proc = subprocess.run([pdftotext, "-l", str(max_pages), str(path), "-"],
                                  capture_output=True, text=True, check=False, timeout=20)
            if proc.returncode == 0:
                info["extractor"] = "pdftotext"
                info["text_chars"] = len(proc.stdout)
                info["preview"] = proc.stdout[:1200]
                return info
        except Exception:
            pass
    info["extractor"] = "unavailable"
    return info


def contains_placeholder(value) -> list[str]:
    hits: list[str] = []
    if isinstance(value, str):
        if PLACEHOLDER_RE.search(value):
            hits.append(value[:120])
    elif isinstance(value, dict):
        for v in value.values():
            hits.extend(contains_placeholder(v))
    elif isinstance(value, list):
        for v in value:
            hits.extend(contains_placeholder(v))
    return hits


def configure_matplotlib_fonts(cjk_candidates: list[str], latin_candidates: list[str]) -> dict:
    """Discover installed CJK + Latin fonts cleanly without silent missing-glyph traps."""
    import matplotlib
    import matplotlib.font_manager as fm

    available = {f.name for f in fm.fontManager.ttflist}
    chosen_cjk = [f for f in cjk_candidates if f in available]
    chosen_latin = [f for f in latin_candidates if f in available]
    chain = list(dict.fromkeys(chosen_cjk[:3] + chosen_latin[:3] + ["DejaVu Sans"]))
    matplotlib.rcParams["font.family"] = "sans-serif"
    matplotlib.rcParams["font.sans-serif"] = chain
    matplotlib.rcParams["axes.unicode_minus"] = False
    matplotlib.rcParams["svg.fonttype"] = "none"  # Keep editable <text> in SVG!
    matplotlib.rcParams["pdf.fonttype"] = 42      # Embed TrueType fonts in PDF!
    matplotlib.rcParams["ps.fonttype"] = 42
    return {
        "cjk_fonts_found": chosen_cjk,
        "latin_fonts_found": chosen_latin,
        "font_chain": chain,
        "cjk_warning": None if chosen_cjk else "No dedicated CJK font found; non-ASCII Chinese glyphs may fall back or render as tofu.",
    }
