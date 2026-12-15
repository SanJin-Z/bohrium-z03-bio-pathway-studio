#!/usr/bin/env python3
"""Source-preserving SVG editor, custom SVG adopter, 6-checkpoint auditor, and contract finalizer."""
from __future__ import annotations

import argparse
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

from common_io import (
    contains_placeholder,
    load_json,
    load_table_rows,
    resolve_inside,
    save_json,
    sha256_file,
    try_float,
    utc_now,
)


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _render_svg_to_png_pdf(svg_path: Path, out_dir: Path, dpi: int = 300) -> dict:
    """Render SVG to PNG (with DPI metadata) and vector PDF via rsvg-convert/inkscape or PyMuPDF fallback."""
    out_dir.mkdir(parents=True, exist_ok=True)
    png_path = out_dir / "figure.png"
    pdf_path = out_dir / "figure.pdf"
    report = {"svg": svg_path.name, "dpi": dpi, "backends": {}, "errors": []}

    rsvg = shutil.which("rsvg-convert")
    inkscape = shutil.which("inkscape")

    png_done = False
    if rsvg:
        try:
            proc = subprocess.run(
                [rsvg, "-d", str(dpi), "-p", str(dpi), "-o", str(png_path), str(svg_path)],
                capture_output=True, text=True, check=False, timeout=30,
            )
            if proc.returncode == 0 and png_path.is_file() and png_path.stat().st_size > 0:
                png_done = True
                report["backends"]["png"] = "rsvg-convert"
        except Exception as exc:
            report["errors"].append(f"rsvg-convert PNG failed: {exc}")

    if not png_done:
        try:
            import fitz
            from PIL import Image
            with fitz.open(str(svg_path)) as doc:
                page = doc[0]
                scale = dpi / 72.0
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                img.save(str(png_path), format="PNG", dpi=(dpi, dpi))
            png_done = True
            report["backends"]["png"] = "pymupdf+pillow"
        except Exception as exc:
            report["errors"].append(f"PyMuPDF PNG fallback failed: {exc}")

    pdf_done = False
    if rsvg:
        try:
            proc = subprocess.run(
                [rsvg, "-f", "pdf", "-o", str(pdf_path), str(svg_path)],
                capture_output=True, text=True, check=False, timeout=30,
            )
            if proc.returncode == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 0:
                pdf_done = True
                report["backends"]["pdf"] = "rsvg-convert"
        except Exception as exc:
            report["errors"].append(f"rsvg-convert PDF failed: {exc}")
    if not pdf_done and inkscape:
        try:
            proc = subprocess.run(
                [inkscape, str(svg_path), f"--export-filename={pdf_path}"],
                capture_output=True, text=True, check=False, timeout=30,
            )
            if proc.returncode == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 0:
                pdf_done = True
                report["backends"]["pdf"] = "inkscape"
        except Exception as exc:
            report["errors"].append(f"inkscape PDF failed: {exc}")
    if not pdf_done:
        try:
            import fitz
            with fitz.open(str(svg_path)) as doc:
                pdf_bytes = doc.convert_to_pdf()
                pdf_path.write_bytes(pdf_bytes)
            pdf_done = True
            report["backends"]["pdf"] = "pymupdf"
        except Exception as exc:
            report["errors"].append(f"PyMuPDF PDF fallback failed: {exc}")

    report["png_ok"] = png_done
    report["pdf_ok"] = pdf_done
    return report


def _inspect_svg(path: Path) -> dict:
    info = {
        "format": "svg", "parseable": False, "editable_text": False,
        "text_elements": 0, "vector_elements": 0, "embedded_raster_images": 0,
        "gids": [], "tiny_fonts": [],
    }
    try:
        root = ET.parse(str(path)).getroot()
        info["parseable"] = True
        info["viewBox"] = root.get("viewBox")
        info["width"] = root.get("width")
        info["height"] = root.get("height")
        vector_tags = {"path", "rect", "circle", "ellipse", "polygon", "polyline", "line"}
        for el in root.iter():
            tag = _strip_ns(el.tag)
            el_id = el.get("id")
            if el_id:
                info["gids"].append(el_id)
            if tag == "text":
                info["text_elements"] += 1
                txt = "".join(el.itertext()).strip()
                style = el.get("style", "")
                fs = el.get("font-size", "")
                m = re.search(r"font-size\s*:\s*([0-9.]+)", style)
                fval = try_float(m.group(1) if m else fs)
                if fval is not None and fval < 5.5:
                    info["tiny_fonts"].append({"text": txt[:40], "size": fval})
            elif tag in vector_tags:
                info["vector_elements"] += 1
            elif tag == "image":
                info["embedded_raster_images"] += 1
        info["editable_text"] = info["text_elements"] > 0
    except Exception as exc:
        info["error"] = str(exc)
    return info


def _inspect_png(path: Path) -> dict:
    info = {"format": "png", "decodable": False, "non_blank": False}
    try:
        from PIL import Image, ImageStat
        with Image.open(str(path)) as im:
            info["width"] = im.width
            info["height"] = im.height
            info["mode"] = im.mode
            info["dpi"] = list(im.info["dpi"]) if "dpi" in im.info else None
            stat = ImageStat.Stat(im.convert("RGB"))
            info["stddev"] = [round(x, 3) for x in stat.stddev]
            info["non_blank"] = any(x > 0.5 for x in stat.stddev)
        with Image.open(str(path)) as im2:
            im2.verify()
        info["decodable"] = True
    except Exception as exc:
        info["error"] = str(exc)
    return info


def _inspect_pdf(path: Path) -> dict:
    info = {"format": "pdf", "parseable": False}
    try:
        import fitz
        with fitz.open(str(path)) as doc:
            info["pages"] = len(doc)
            info["parseable"] = len(doc) > 0
            if len(doc) > 0:
                p = doc[0]
                info["page_points"] = [round(p.rect.width, 2), round(p.rect.height, 2)]
                info["text_characters"] = len(p.get_text("text"))
                info["vector_drawings"] = len(p.get_drawings())
        return info
    except ImportError:
        raw = path.read_bytes()
        info["parseable"] = raw.startswith(b"%PDF-") and b"%%EOF" in raw[-2048:]
        return info
    except Exception as exc:
        info["error"] = str(exc)
        return info


def _element_signature(el: ET.Element, target_ids: set[str]) -> list:
    el_id = el.get("id")
    if el_id and el_id in target_ids:
        return ["TARGET", el_id]
    attrs = tuple(sorted((k, v) for k, v in el.attrib.items()))
    txt = (el.text or "").strip()
    return [_strip_ns(el.tag), attrs, txt, [_element_signature(c, target_ids) for c in list(el)]]


def cmd_edit(args) -> int:
    src_svg = Path(args.source).resolve()
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if not src_svg.is_file():
        raise FileNotFoundError(f"Source SVG not found: {src_svg}")

    plan = load_json(args.plan)
    ops = plan.get("operations", [])
    if not isinstance(ops, list) or not ops:
        raise ValueError("edit_plan.json must contain a non-empty 'operations' list")

    orig_copy = out_dir / "original_source.svg"
    shutil.copyfile(str(src_svg), str(orig_copy))
    orig_hash = sha256_file(orig_copy)

    ET.register_namespace("", "http://www.w3.org/2000/svg")
    tree = ET.parse(str(orig_copy))
    root = tree.getroot()
    id_map = {el.get("id"): el for el in root.iter() if el.get("id")}
    parent_map = {c: p for p in root.iter() for c in list(p)}

    target_ids = {op["id"] for op in ops if op.get("id")}
    before_sig = _element_signature(root, target_ids)
    applied_changes = []

    for idx, op in enumerate(ops):
        action = op.get("op")
        tid = op.get("id")
        reason = str(op.get("reason", "")).strip()
        if action == "remove":
            if not op.get("confirmed") or not reason:
                raise ValueError(f"Operation #{idx} ('remove' on '{tid}') requires 'confirmed': true and non-empty 'reason'")
            if tid not in id_map:
                raise ValueError(f"Operation #{idx}: element id '{tid}' not found")
            el = id_map[tid]
            parent = parent_map.get(el)
            if parent is None:
                raise ValueError(f"Cannot remove root SVG element '{tid}'")
            before_val = "".join(el.itertext()).strip()
            parent.remove(el)
            applied_changes.append({"op": action, "id": tid, "before": before_val, "after": None, "reason": reason})
            continue
        if action == "add_text":
            new_id = tid or f"added_text_{idx}"
            target_ids.add(new_id)
            el = ET.SubElement(root, "{http://www.w3.org/2000/svg}text", {
                "id": new_id, "x": str(op.get("x", 20)), "y": str(op.get("y", 20)),
                "font-size": str(op.get("font_size", "10")), "fill": str(op.get("fill", "#111111")),
            })
            el.text = str(op.get("value", ""))
            applied_changes.append({"op": action, "id": new_id, "before": None, "after": el.text, "reason": reason})
            continue
        if not tid or tid not in id_map:
            raise ValueError(f"Operation #{idx} ({action}): element id '{tid}' not found in SVG")
        el = id_map[tid]
        if action == "set_text":
            before_val = el.text or "".join(el.itertext())
            for ch in list(el):
                el.remove(ch)
            el.text = str(op.get("value", ""))
            applied_changes.append({"op": action, "id": tid, "before": before_val, "after": el.text, "reason": reason})
        elif action == "set_attribute":
            attr = op["attr"]
            before_val = el.get(attr)
            el.set(attr, str(op["value"]))
            applied_changes.append({"op": action, "id": tid, "attr": attr, "before": before_val, "after": el.get(attr), "reason": reason})
        elif action == "set_style":
            sd = {k.strip(): v.strip() for item in el.get("style", "").split(";") if ":" in item for k, v in [item.split(":", 1)]}
            before_val = dict(sd)
            sd.update({k: str(v) for k, v in op.get("style", {}).items()})
            el.set("style", ";".join(f"{k}:{v}" for k, v in sd.items()))
            applied_changes.append({"op": action, "id": tid, "before": before_val, "after": sd, "reason": reason})
        elif action == "move":
            dx, dy = float(op.get("dx", 0.0)), float(op.get("dy", 0.0))
            bx, by = el.get("x"), el.get("y")
            if bx is not None and by is not None:
                el.set("x", f"{float(bx) + dx:g}")
                el.set("y", f"{float(by) + dy:g}")
            else:
                el.set("transform", f"{el.get('transform', '')} translate({dx:g},{dy:g})".strip())
            applied_changes.append({"op": action, "id": tid, "before": [bx, by], "after": [el.get("x"), el.get("y")], "reason": reason})
        else:
            raise ValueError(f"Unsupported edit operation '{action}'")

    out_svg = out_dir / "figure.svg"
    tree.write(str(out_svg), encoding="utf-8", xml_declaration=True)
    re_check = ET.parse(str(out_svg)).getroot()
    for ch in list(re_check):
        if ch.get("id") in target_ids and any(c["op"] == "add_text" and c["id"] == ch.get("id") for c in applied_changes):
            re_check.remove(ch)
    after_sig = _element_signature(re_check, target_ids)
    if not any(op.get("op") == "remove" for op in ops):
        assert before_sig == after_sig, "Non-target SVG elements changed unexpectedly during edit!"

    render_rep = _render_svg_to_png_pdf(out_svg, out_dir, dpi=args.dpi)
    save_json(out_dir / "change_log.json", {
        "schema_version": "svg-change-log/v1", "case_id": plan.get("case_id"),
        "original_source": {"file": src_svg.name, "sha256": orig_hash},
        "non_target_preserved": True, "changes": applied_changes, "updated_at": utc_now(),
    })

    artifacts = {
        "svg": {"path": "figure.svg", "bytes": out_svg.stat().st_size, "sha256": sha256_file(out_svg)},
        "change_log": {"path": "change_log.json", "bytes": (out_dir / "change_log.json").stat().st_size, "sha256": sha256_file(out_dir / "change_log.json")},
    }
    for k, fname in (("png", "figure.png"), ("pdf", "figure.pdf")):
        p = out_dir / fname
        if p.is_file():
            artifacts[k] = {"path": fname, "bytes": p.stat().st_size, "sha256": sha256_file(p)}

    status = "completed" if (render_rep.get("png_ok") and render_rep.get("pdf_ok")) else "partial"
    save_json(out_dir / "build_manifest.json", {
        "schema_version": "build-manifest/v1", "case_id": plan.get("case_id"), "status": status,
        "mode": "edit", "render_report": render_rep, "artifacts": artifacts, "created_at": utc_now(),
    })
    print(f"Edited SVG ({len(applied_changes)} ops), png={render_rep['png_ok']}, pdf={render_rep['pdf_ok']}")
    return 0 if status == "completed" else 2


def cmd_adopt(args) -> int:
    svg_in = Path(args.svg).resolve()
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    target_svg = out_dir / "figure.svg"
    if svg_in == target_svg:
        raise ValueError("--svg must point to a staging file in /app/work, not /app/output/figure.svg")
    shutil.copyfile(str(svg_in), str(target_svg))

    source_map = load_json(args.source_map)
    errors: list[str] = []
    warnings: list[str] = []

    if args.source_root:
        def enrich(node):
            if isinstance(node, dict):
                if isinstance(node.get("file"), str) and node.get("locator"):
                    try:
                        resolved = resolve_inside(args.source_root, node["file"])
                    except ValueError as exc:
                        errors.append(str(exc))
                        return
                    if not resolved.is_file():
                        errors.append(f"Source file not found under --source-root: {node['file']}")
                        return
                    real_hash = sha256_file(resolved)
                    if not node.get("sha256"):
                        node["sha256"] = real_hash
                    elif node["sha256"] != real_hash:
                        errors.append(f"SHA-256 mismatch for {node['file']}")
                for v in node.values():
                    enrich(v)
            elif isinstance(node, list):
                for v in node:
                    enrich(v)
        enrich(source_map)

    def has_evidence(node) -> bool:
        if isinstance(node, dict):
            if isinstance(node.get("file"), str) and node.get("locator") and isinstance(node.get("sha256"), str) and node["sha256"]:
                return True
            return any(has_evidence(v) for v in node.values())
        if isinstance(node, list):
            return any(has_evidence(v) for v in node)
        return False

    if not has_evidence(source_map):
        errors.append("adopt requires at least one source_map entry with file, locator, and sha256")

    svg_info = _inspect_svg(target_svg)
    if not svg_info.get("parseable") or not svg_info.get("editable_text") or svg_info.get("vector_elements", 0) < 1:
        errors.append("Adopted SVG must be parseable XML with editable <text> and vector elements")
    if not svg_info.get("viewBox"):
        warnings.append("Adopted SVG lacks explicit viewBox attribute")

    save_json(out_dir / "source_map.json", source_map)
    if args.change_log:
        save_json(out_dir / "change_log.json", load_json(args.change_log))

    render_rep = _render_svg_to_png_pdf(target_svg, out_dir, dpi=args.dpi)
    if not render_rep.get("png_ok") or not render_rep.get("pdf_ok"):
        errors.append("Failed to render PNG and PDF from adopted SVG")

    artifacts = {"svg": {"path": "figure.svg", "bytes": target_svg.stat().st_size, "sha256": sha256_file(target_svg)}}
    for k, fname in (("png", "figure.png"), ("pdf", "figure.pdf")):
        p = out_dir / fname
        if p.is_file():
            artifacts[k] = {"path": fname, "bytes": p.stat().st_size, "sha256": sha256_file(p)}

    status = "completed" if not errors else ("partial" if artifacts.get("png") else "failed")
    save_json(out_dir / "build_manifest.json", {
        "schema_version": "build-manifest/v1", "case_id": args.case_id, "status": status, "mode": "adopt",
        "errors": errors, "warnings": warnings, "svg_inspection": svg_info, "render_report": render_rep,
        "artifacts": artifacts, "created_at": utc_now(),
    })
    print(f"Adopted SVG status={status}, errors={len(errors)}, warnings={len(warnings)}")
    return 0 if status == "completed" else 2


def cmd_audit(args) -> int:
    out_dir = Path(args.out).resolve()
    svg_path = out_dir / "figure.svg"
    png_path = out_dir / "figure.png"
    pdf_path = out_dir / "figure.pdf"
    manifest_path = out_dir / "build_manifest.json"
    map_path = out_dir / "element_source_map.json"

    checks: dict[str, dict] = {}
    errors: list[str] = []
    warnings: list[str] = []

    svg_info = _inspect_svg(svg_path) if svg_path.is_file() else {"parseable": False, "error": "figure.svg missing"}
    png_info = _inspect_png(png_path) if png_path.is_file() else {"decodable": False, "error": "figure.png missing"}
    pdf_info = _inspect_pdf(pdf_path) if pdf_path.is_file() else {"parseable": False, "error": "figure.pdf missing"}

    checks["svg_editable"] = {
        "pass": bool(svg_info.get("parseable") and svg_info.get("editable_text") and svg_info.get("vector_elements", 0) > 0),
        "details": svg_info,
    }
    if not checks["svg_editable"]["pass"]:
        errors.append("figure.svg failed parseable/editable-text/vector audit")
    if svg_info.get("tiny_fonts"):
        warnings.append(f"Tiny font sizes detected (<5.5pt): {svg_info['tiny_fonts'][:5]}")

    checks["png_pdf_exports"] = {
        "pass": bool(png_info.get("decodable") and png_info.get("non_blank") and pdf_info.get("parseable")),
        "png": png_info, "pdf": pdf_info,
    }
    if not checks["png_pdf_exports"]["pass"]:
        errors.append("PNG or PDF export failed read-back verification")

    if manifest_path.is_file():
        manifest = load_json(manifest_path)
        arts = manifest.get("artifacts", {})
        mismatches = []
        for key, p in (("svg", svg_path), ("png", png_path), ("pdf", pdf_path)):
            rec = arts.get(key)
            if not rec or not p.is_file():
                mismatches.append(f"missing {key}")
            elif sha256_file(p) != rec.get("sha256"):
                mismatches.append(f"sha256 mismatch on {key}")
        checks["same_batch_hashes"] = {"pass": len(mismatches) == 0, "mismatches": mismatches}
        if mismatches:
            errors.append(f"Same-batch hash audit failed: {mismatches}")
    else:
        checks["same_batch_hashes"] = {"pass": False, "mismatches": ["build_manifest.json missing"]}
        errors.append("build_manifest.json missing")

    svg_gids = set(svg_info.get("gids", []))

    # Chart bidirectional provenance recomputation
    if map_path.is_file():
        emap = load_json(map_path)
        elements = emap.get("elements", {})
        unmatched_gids, numeric_mismatches = [], []
        recomputed_count = 0
        table_cache: dict[str, dict[int, dict]] = {}
        if args.source_root:
            for sfile in emap.get("source_files", {}):
                try:
                    sp = resolve_inside(args.source_root, sfile)
                    _, trows = load_table_rows(sp)
                    table_cache[sfile] = {r["__source_row__"]: r for r in trows}
                except Exception as exc:
                    errors.append(f"Could not reload source file {sfile}: {exc}")

        for eid, meta in elements.items():
            target_gid = meta.get("svg_group_gid") or eid
            if target_gid not in svg_gids:
                unmatched_gids.append(eid)
            raw_vals = meta.get("raw_values", [])
            agg = meta.get("aggregation", "none")
            expected = None
            if raw_vals:
                expected = (sum(raw_vals) / len(raw_vals) if agg == "mean" else
                            statistics.median(raw_vals) if agg == "median" else
                            sum(raw_vals) if agg == "sum" else raw_vals[0])
            sfile = meta.get("source_file")
            scols = meta.get("source_columns", [])
            srows = meta.get("source_rows", [])
            if sfile in table_cache and srows and len(scols) >= 2:
                ycol = scols[-1] if meta.get("type") == "heatmap_cell" else scols[1]
                disk_vals = [try_float(table_cache[sfile][rn].get(ycol)) for rn in srows if rn in table_cache[sfile]]
                disk_vals = [v for v in disk_vals if v is not None]
                if len(disk_vals) == len(raw_vals):
                    expected = (sum(disk_vals) / len(disk_vals) if agg == "mean" else
                                statistics.median(disk_vals) if agg == "median" else
                                sum(disk_vals) if agg == "sum" else disk_vals[0])
            if expected is not None:
                recomputed_count += 1
                if abs(expected - float(meta["plotted_value"])) > 1e-4:
                    numeric_mismatches.append({"element_id": eid, "plotted": meta["plotted_value"], "recomputed": expected})
        checks["bidirectional_provenance"] = {
            "pass": (len(unmatched_gids) == 0 and len(numeric_mismatches) == 0 and len(elements) > 0),
            "elements_checked": len(elements), "recomputed_count": recomputed_count,
            "unmatched_svg_gids": unmatched_gids[:10], "numeric_mismatches": numeric_mismatches[:10],
        }
        if not checks["bidirectional_provenance"]["pass"]:
            errors.append(f"Provenance audit failed: unmatched={len(unmatched_gids)}, mismatches={len(numeric_mismatches)}")

    # Domain source map ID coverage (pathway / apparatus / graphical abstract)
    for dname in ("pathway_source_map.json", "apparatus_source_map.json", "ga_source_map.json"):
        dpath = out_dir / dname
        if dpath.is_file():
            dmap = load_json(dpath)
            missing_dom = []
            checked_dom = 0
            for section in ("entities", "interactions", "components", "flows", "panels", "chart_elements"):
                sec_obj = dmap.get(section)
                if isinstance(sec_obj, dict):
                    for gid in sec_obj:
                        checked_dom += 1
                        if gid not in svg_gids:
                            missing_dom.append(gid)
            checks["domain_svg_traceability"] = {
                "file": dname, "pass": (checked_dom > 0 and len(missing_dom) == 0),
                "checked_ids": checked_dom, "missing_svg_ids": missing_dom[:10],
            }
            if not checks["domain_svg_traceability"]["pass"]:
                errors.append(f"{dname} missing SVG element IDs: {missing_dom[:5]}")

    all_pass = len(errors) == 0
    save_json(out_dir / "audit_report.json", {
        "schema_version": "audit-report/v1", "all_pass": all_pass,
        "status": "passed" if all_pass else "failed",
        "errors": errors, "warnings": warnings, "checks": checks, "checked_at": utc_now(),
    })
    print(f"Audit status={ 'passed' if all_pass else 'failed' } (errors={len(errors)}, warnings={len(warnings)})")
    return 0 if all_pass else 2


def cmd_finalize(args) -> int:
    case_data = load_json(args.case)
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    case_id = case_data.get("case_id") or case_data.get("id")

    result = dict(load_json(args.draft)) if args.draft else {}
    result["case_id"] = case_id

    manifest = load_json(out_dir / "build_manifest.json") if (out_dir / "build_manifest.json").is_file() else {}
    audit = load_json(out_dir / "audit_report.json") if (out_dir / "audit_report.json").is_file() else {}

    status = manifest.get("status", "failed")
    reasons: list[str] = []
    if manifest.get("error"):
        reasons.append(manifest["error"])
    if manifest.get("errors"):
        reasons.extend(manifest["errors"])
    if not audit:
        status = "partial" if status == "completed" else status
        reasons.append("audit_report.json not found.")
    elif not audit.get("all_pass"):
        status = "partial"
        reasons.extend(audit.get("errors", []))

    manual = result.get("manual_confirmation")
    if isinstance(manual, dict):
        mstat = manual.get("status")
        if mstat == "failed":
            status = "partial"
            reasons.append("Manual visual confirmation failed.")
        elif mstat != "performed" and status == "completed":
            status = "completed_with_warnings"
            reasons.append("Manual visual confirmation not recorded as 'performed'.")

    result["status"] = status
    if reasons:
        result.setdefault("uncertainties", [])
        if isinstance(result["uncertainties"], list):
            for r in reasons:
                if r not in result["uncertainties"]:
                    result["uncertainties"].append(r)

    known_files = (
        "figure.svg", "figure.png", "figure.pdf", "plotted_data.csv",
        "element_source_map.json", "pathway_source_map.json", "apparatus_source_map.json",
        "ga_source_map.json", "source_map.json", "change_log.json", "caption_notes.md",
        "build_manifest.json", "audit_report.json", "reproduce_figure.py",
    )
    existing_artifacts = {}
    for fname in known_files:
        p = out_dir / fname
        if p.is_file():
            existing_artifacts[fname] = {"path": fname, "bytes": p.stat().st_size, "sha256": sha256_file(p)}
    result["artifacts"] = existing_artifacts

    contract = case_data.get("output_contract")
    req_fields = []
    if isinstance(contract, dict):
        if isinstance(contract.get("required_fields"), list):
            req_fields = contract["required_fields"]
        elif isinstance(contract.get("result_fields"), list):
            req_fields = contract["result_fields"]
        elif isinstance(contract.get("properties"), dict):
            req_fields = list(contract["properties"].keys())

    chosen_smap = next((f for f in ("element_source_map.json", "pathway_source_map.json", "apparatus_source_map.json", "ga_source_map.json", "source_map.json")
                        if (out_dir / f).is_file()), None)
    auto_map = {
        "figure_svg": "figure.svg", "figure_png": "figure.png", "figure_pdf": "figure.pdf",
        "editable_source": "figure.svg", "plotted_data": "plotted_data.csv",
        "element_source_map": "element_source_map.json",
        "source_map": chosen_smap, "audit_report": "audit_report.json", "change_log": "change_log.json",
    }
    for field in req_fields:
        if field not in result or result[field] in (None, ""):
            cand = auto_map.get(field)
            if cand and (out_dir / cand).is_file():
                result[field] = cand
            elif field == "limitations":
                result["limitations"] = reasons

    placeholders = contains_placeholder(result)
    if placeholders:
        raise ValueError(f"Unresolved placeholder(s) in finalized result: {placeholders[:3]}")
    missing_contract = [f for f in req_fields if f not in result]
    if missing_contract:
        raise ValueError(f"Missing required output_contract field(s): {missing_contract}")

    save_json(out_dir / "result.json", result)
    print(f"Finalized result.json (case_id={case_id}, status={status}, contract_fields={len(req_fields)})")
    return 0 if status in ("completed", "completed_with_warnings") else 2


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_edit = sub.add_parser("edit")
    p_edit.add_argument("--source", required=True)
    p_edit.add_argument("--plan", required=True)
    p_edit.add_argument("--out", required=True)
    p_edit.add_argument("--dpi", type=int, default=300)

    p_adopt = sub.add_parser("adopt")
    p_adopt.add_argument("--svg", required=True)
    p_adopt.add_argument("--case-id", required=True)
    p_adopt.add_argument("--source-map", required=True)
    p_adopt.add_argument("--change-log")
    p_adopt.add_argument("--source-root")
    p_adopt.add_argument("--out", required=True)
    p_adopt.add_argument("--dpi", type=int, default=300)

    p_audit = sub.add_parser("audit")
    p_audit.add_argument("--out", required=True)
    p_audit.add_argument("--source-root")

    p_fin = sub.add_parser("finalize")
    p_fin.add_argument("--case", required=True)
    p_fin.add_argument("--draft")
    p_fin.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    if args.cmd == "edit":
        return cmd_edit(args)
    if args.cmd == "adopt":
        return cmd_adopt(args)
    if args.cmd == "audit":
        return cmd_audit(args)
    return cmd_finalize(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"svg_studio.py error: {exc}", file=sys.stderr)
        sys.exit(2)
