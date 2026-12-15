#!/usr/bin/env python3
"""Deterministic biological mechanism & pathway SVG/PNG/PDF engine."""
from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

from common_io import load_json, resolve_inside, save_json, sha256_file, try_float, utc_now

SYMBOLS_PATH = Path(__file__).resolve().parent.parent / "presets" / "bio_symbols.json"
SVG_NS = "http://www.w3.org/2000/svg"


def _safe_id(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.:-]+", "_", str(raw)).strip("_") or "item"


def _sub(parent: ET.Element, tag: str, attrib: dict | None = None, text: str | None = None) -> ET.Element:
    attrs = {k: str(v) for k, v in (attrib or {}).items() if v is not None}
    el = ET.SubElement(parent, f"{{{SVG_NS}}}{tag}", attrs)
    if text is not None:
        el.text = str(text)
    return el


def _box_edge_point(cx: float, cy: float, w: float, h: float, tx: float, ty: float) -> tuple[float, float]:
    """Ray intersection with axis-aligned box centered at (cx, cy) toward (tx, ty)."""
    dx, dy = tx - cx, ty - cy
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return cx, cy
    hx, hy = w / 2.0, h / 2.0
    sx = (hx / abs(dx)) if abs(dx) > 1e-6 else 1e9
    sy = (hy / abs(dy)) if abs(dy) > 1e-6 else 1e9
    t = min(sx, sy)
    return cx + dx * t, cy + dy * t


def _draw_endpoint_cap(group: ET.Element, etype: str, px: float, py: float, ux: float, uy: float, color: str):
    """Draw explicit vector arrowhead/T-bar/circle so MuPDF/SVG/PDF renderers always show exact polarity."""
    # Unit vector (ux, uy) points INTO endpoint (px, py)
    nx, ny = -uy, ux
    if etype in ("activation", "phosphorylation", "ubiquitination", "translocation", "transcription", "uncertain"):
        length = 9.0
        half_w = 4.2
        bx, by = px - ux * length, py - uy * length
        p1 = f"{px:.1f},{py:.1f}"
        p2 = f"{bx + nx * half_w:.1f},{by + ny * half_w:.1f}"
        p3 = f"{bx - nx * half_w:.1f},{by - ny * half_w:.1f}"
        fill = "none" if etype == "uncertain" else color
        _sub(group, "polygon", {"points": f"{p1} {p2} {p3}", "fill": fill, "stroke": color, "stroke-width": "1.2"})
    elif etype == "inhibition":
        half_w = 7.0
        _sub(group, "line", {
            "x1": f"{px + nx * half_w:.1f}", "y1": f"{py + ny * half_w:.1f}",
            "x2": f"{px - nx * half_w:.1f}", "y2": f"{py - ny * half_w:.1f}",
            "stroke": color, "stroke-width": "2.6", "stroke-linecap": "round",
        })
    elif etype == "binding":
        _sub(group, "circle", {
            "cx": f"{px:.1f}", "cy": f"{py:.1f}", "r": "4.2",
            "fill": "#FFFFFF", "stroke": color, "stroke-width": "1.8",
        })


def _expression_fill(val: float, ramp: list[dict]) -> str:
    for band in ramp:
        if float(band["min"]) <= val <= float(band["max"]):
            return str(band["fill"])
    return "#E5E7EB"


def _resolve_sources(spec: dict, source_root: Path | None) -> tuple[dict, list[str]]:
    sources_out: dict = {}
    errors: list[str] = []
    for src in spec.get("sources", []):
        if isinstance(src, dict) and src.get("file"):
            sid = src.get("id") or src["file"]
            entry = dict(src)
            if source_root is not None:
                try:
                    resolved = resolve_inside(source_root, src["file"])
                    if not resolved.is_file():
                        errors.append(f"Declared source file not found: {src['file']}")
                    else:
                        real_hash = sha256_file(resolved)
                        if not entry.get("sha256"):
                            entry["sha256"] = real_hash
                        elif entry["sha256"] != real_hash:
                            errors.append(f"SHA-256 mismatch on source {src['file']}")
                except ValueError as exc:
                    errors.append(str(exc))
            sources_out[sid] = entry
    return sources_out, errors


def build_pathway(spec_path: Path, source_root: Path | None, out_dir: Path, dpi: int = 300) -> int:
    from svg_studio import _render_svg_to_png_pdf

    spec = load_json(spec_path)
    symbols = load_json(SYMBOLS_PATH)
    entities = spec.get("entities") or []
    edges = spec.get("interactions") or spec.get("edges") or []
    if not entities:
        raise ValueError("pathway_spec.json must define a non-empty 'entities' list")

    sources_meta, src_errors = _resolve_sources(spec, source_root)
    if src_errors:
        raise ValueError("; ".join(src_errors))

    entity_by_id: dict[str, dict] = {}
    for ent in entities:
        eid = str(ent.get("id", "")).strip()
        if not eid:
            raise ValueError("Every entity must have a non-empty 'id'")
        if eid in entity_by_id:
            raise ValueError(f"Duplicate entity id '{eid}'")
        etype = str(ent.get("type", "protein")).lower()
        if etype not in symbols["entity_types"]:
            raise ValueError(f"Unknown entity type '{etype}' on '{eid}'")
        entity_by_id[eid] = ent

    # Validate edge endpoints & types strictly
    for idx, edge in enumerate(edges):
        src_id = str(edge.get("source") or edge.get("from") or "").strip()
        dst_id = str(edge.get("target") or edge.get("to") or "").strip()
        itype = str(edge.get("type", "")).lower().strip()
        if not src_id or src_id not in entity_by_id:
            raise ValueError(f"Edge #{idx} missing/unknown source entity '{src_id}'")
        if not dst_id or dst_id not in entity_by_id:
            raise ValueError(f"Edge #{idx} missing/unknown target entity '{dst_id}'")
        if not itype or itype not in symbols["interaction_types"]:
            raise ValueError(f"Edge #{idx} ({src_id}->{dst_id}) missing or invalid interaction type '{itype}'")

    # Determine present compartments in canonical top-to-bottom biological order
    order = list(symbols["compartments_order"])
    used_compartments: list[str] = []
    for c in order:
        if any(str(e.get("compartment", "cytoplasm")).lower() == c for e in entities):
            used_compartments.append(c)
    if not used_compartments:
        used_compartments = ["cytoplasm"]
    for ent in entities:
        comp = str(ent.get("compartment", "cytoplasm")).lower()
        if comp not in symbols["compartments"]:
            raise ValueError(f"Unknown compartment '{comp}' on entity '{ent['id']}'")
        if comp not in used_compartments:
            used_compartments.append(comp)

    # Compute compartment bands & entity coordinates deterministically
    by_comp: dict[str, list[dict]] = {c: [] for c in used_compartments}
    for ent in entities:
        by_comp[str(ent.get("compartment", "cytoplasm")).lower()].append(ent)

    max_cols = max(len(v) for v in by_comp.values())
    canvas_w = max(860.0, 220.0 + max_cols * 175.0)
    margin_x = 64.0
    band_left = margin_x
    band_w = canvas_w - 2 * margin_x - 70.0  # Reserve right outer channel for feedback routing

    top_y = 66.0
    comp_boxes: dict[str, tuple[float, float, float, float]] = {}
    cur_y = top_y
    for comp in used_compartments:
        n_items = len(by_comp[comp])
        rows_in_band = max(1, math.ceil(n_items / max(1, int((band_w - 40) // 165))))
        if comp == "plasma_membrane":
            bh = 74.0
        else:
            bh = max(108.0, 44.0 + rows_in_band * 72.0)
        comp_boxes[comp] = (band_left, cur_y, band_w, bh)
        cur_y += bh + 18.0

    legend_h = 110.0
    canvas_h = cur_y + legend_h + 24.0

    positions: dict[str, dict] = {}
    for comp in used_compartments:
        bx, by, bw, bh = comp_boxes[comp]
        items = by_comp[comp]
        if not items:
            continue
        cols_in_band = max(1, min(len(items), int((bw - 40) // 165)))
        rows_cnt = math.ceil(len(items) / cols_in_band)
        for i, ent in enumerate(items):
            r_idx = i // cols_in_band
            c_idx = i % cols_in_band
            in_row = min(cols_in_band, len(items) - r_idx * cols_in_band)
            step_x = bw / (in_row + 1)
            cx = bx + step_x * (c_idx + 1)
            cy = by + (bh / (rows_cnt + 1)) * (r_idx + 1) + (4.0 if comp != "plasma_membrane" else 0.0)
            label_text = str(ent.get("label") or ent["id"])
            nw = max(108.0, min(168.0, 28.0 + len(label_text) * 7.2))
            nh = 48.0 if ent.get("type") == "receptor" else 38.0
            positions[str(ent["id"])] = {"cx": cx, "cy": cy, "w": nw, "h": nh}

    # Build clean layered SVG
    ET.register_namespace("", SVG_NS)
    root = ET.Element(f"{{{SVG_NS}}}svg", {
        "viewBox": f"0 0 {canvas_w:.0f} {canvas_h:.0f}",
        "width": f"{canvas_w:.0f}",
        "height": f"{canvas_h:.0f}",
        "font-family": "Arial, Helvetica, Noto Sans CJK SC, DejaVu Sans, sans-serif",
    })
    _sub(root, "rect", {"x": "0", "y": "0", "width": f"{canvas_w:.0f}", "height": f"{canvas_h:.0f}", "fill": "#FFFFFF"})

    # Title
    title_str = str(spec.get("title") or "Biological Mechanism & Signaling Pathway")
    _sub(root, "text", {
        "id": "pathway_title", "x": f"{canvas_w / 2:.1f}", "y": "36",
        "text-anchor": "middle", "font-size": "17", "font-weight": "bold", "fill": "#0F172A",
    }, title_str)

    # Layer 1: Compartments + bilayer detail
    layer_comp = _sub(root, "g", {"id": "layer-compartments"})
    for comp in used_compartments:
        bx, by, bw, bh = comp_boxes[comp]
        cstyle = symbols["compartments"][comp]
        cg = _sub(layer_comp, "g", {"id": _safe_id(f"comp_{comp}")})
        rect_attrs = {
            "x": f"{bx:.1f}", "y": f"{by:.1f}", "width": f"{bw:.1f}", "height": f"{bh:.1f}",
            "rx": "10", "fill": cstyle["fill"], "stroke": cstyle["stroke"], "stroke-width": "1.6",
        }
        if cstyle.get("dash"):
            rect_attrs["stroke-dasharray"] = cstyle["dash"]
        _sub(cg, "rect", rect_attrs)
        if comp == "plasma_membrane":
            # Lipid bilayer double band indicator
            _sub(cg, "line", {"x1": f"{bx + 6:.1f}", "y1": f"{by + bh * 0.38:.1f}", "x2": f"{bx + bw - 6:.1f}", "y2": f"{by + bh * 0.38:.1f}", "stroke": "#D97706", "stroke-width": "1.2", "stroke-dasharray": "5,4"})
            _sub(cg, "line", {"x1": f"{bx + 6:.1f}", "y1": f"{by + bh * 0.62:.1f}", "x2": f"{bx + bw - 6:.1f}", "y2": f"{by + bh * 0.62:.1f}", "stroke": "#D97706", "stroke-width": "1.2", "stroke-dasharray": "5,4"})
        _sub(cg, "text", {
            "x": f"{bx + 12:.1f}", "y": f"{by + 18:.1f}",
            "font-size": "11", "font-weight": "bold", "fill": "#334155",
        }, cstyle["label"])

    # Track data-mapped elements & source maps
    has_expression_data = any(ent.get("data_value") is not None for ent in entities)
    used_itypes: list[str] = []
    edges_map: dict = {}

    # Layer 2: Edges (with outer-channel feedback routing & endpoint markers)
    layer_edges = _sub(root, "g", {"id": "layer-interactions"})
    feedback_lane = 0
    for idx, edge in enumerate(edges):
        src_id = str(edge.get("source") or edge.get("from"))
        dst_id = str(edge.get("target") or edge.get("to"))
        itype = str(edge.get("type")).lower()
        if itype not in used_itypes:
            used_itypes.append(itype)
        istyle = symbols["interaction_types"][itype]
        color = str(edge.get("color") or istyle["stroke"])
        conf = try_float(edge.get("confidence"))
        stroke_w = 1.6 if conf is None else (1.2 + 2.2 * max(0.0, min(1.0, conf)))
        eid = _safe_id(edge.get("id") or f"edge_{idx}_{src_id}_to_{dst_id}")

        spos = positions[src_id]
        dpos = positions[dst_id]
        eg = _sub(layer_edges, "g", {"id": eid})

        is_feedback = bool(edge.get("feedback")) or (dpos["cy"] < spos["cy"] - 10.0)
        if is_feedback:
            feedback_lane += 1
            rx = band_left + band_w + 18.0 + (feedback_lane - 1) * 18.0
            sx0, sy0 = spos["cx"] + spos["w"] / 2.0, spos["cy"]
            dx1, dy1 = dpos["cx"] + dpos["w"] / 2.0, dpos["cy"]
            p_attrs = {
                "d": f"M {sx0:.1f},{sy0:.1f} L {rx:.1f},{sy0:.1f} L {rx:.1f},{dy1:.1f} L {dx1:.1f},{dy1:.1f}",
                "fill": "none", "stroke": color, "stroke-width": f"{stroke_w:.2f}",
            }
            if istyle.get("dash"):
                p_attrs["stroke-dasharray"] = istyle["dash"]
            _sub(eg, "path", p_attrs)
            _draw_endpoint_cap(eg, itype, dx1, dy1, -1.0, 0.0, color)
            mid_x, mid_y = rx - 4.0, (sy0 + dy1) / 2.0
        else:
            x1, y1 = _box_edge_point(spos["cx"], spos["cy"], spos["w"], spos["h"], dpos["cx"], dpos["cy"])
            x2, y2 = _box_edge_point(dpos["cx"], dpos["cy"], dpos["w"], dpos["h"], spos["cx"], spos["cy"])
            l_attrs = {"x1": f"{x1:.1f}", "y1": f"{y1:.1f}", "x2": f"{x2:.1f}", "y2": f"{y2:.1f}",
                       "stroke": color, "stroke-width": f"{stroke_w:.2f}"}
            if istyle.get("dash"):
                l_attrs["stroke-dasharray"] = istyle["dash"]
            _sub(eg, "line", l_attrs)
            dist = max(math.hypot(x2 - x1, y2 - y1), 1e-6)
            ux, uy = (x2 - x1) / dist, (y2 - y1) / dist
            _draw_endpoint_cap(eg, itype, x2, y2, ux, uy, color)
            if itype == "binding":
                _draw_endpoint_cap(eg, itype, x1, y1, -ux, -uy, color)
            mid_x, mid_y = (x1 + x2) / 2.0, (y1 + y2) / 2.0

        badge = edge.get("badge") or istyle.get("badge")
        lbl = str(edge.get("label") or "").strip()
        if badge:
            _sub(eg, "circle", {"cx": f"{mid_x:.1f}", "cy": f"{mid_y:.1f}", "r": "9", "fill": "#FFFFFF", "stroke": color, "stroke-width": "1.3"})
            _sub(eg, "text", {"x": f"{mid_x:.1f}", "y": f"{mid_y + 3.5:.1f}", "text-anchor": "middle", "font-size": "9", "font-weight": "bold", "fill": color}, badge)
        elif lbl:
            _sub(eg, "rect", {"x": f"{mid_x - len(lbl) * 3.4 - 4:.1f}", "y": f"{mid_y - 8:.1f}", "width": f"{len(lbl) * 6.8 + 8:.1f}", "height": "16", "rx": "4", "fill": "#FFFFFF", "opacity": "0.9"})
            _sub(eg, "text", {"x": f"{mid_x:.1f}", "y": f"{mid_y + 3:.1f}", "text-anchor": "middle", "font-size": "9", "fill": "#1E293B"}, lbl)

        edges_map[eid] = {
            "source": src_id, "target": dst_id, "type": itype, "feedback": is_feedback,
            "confidence": conf, "source_ref": edge.get("source_ref"), "locator": edge.get("locator"),
        }

    # Layer 3: Entities
    layer_ent = _sub(root, "g", {"id": "layer-entities"})
    entities_map: dict = {}
    for ent in entities:
        eid = str(ent["id"])
        svg_eid = _safe_id(f"entity_{eid}")
        etype = str(ent.get("type", "protein")).lower()
        est = symbols["entity_types"][etype]
        pos = positions[eid]
        cx, cy, w, h = pos["cx"], pos["cy"], pos["w"], pos["h"]
        dval = try_float(ent.get("data_value"))
        fill = _expression_fill(dval, symbols["expression_ramp"]) if dval is not None else str(ent.get("fill") or est["default_fill"])
        stroke = est["stroke"]

        ng = _sub(layer_ent, "g", {"id": svg_eid})
        shape = est["shape"]
        if shape == "diamond":
            pts = f"{cx:.1f},{cy - h / 2:.1f} {cx + w / 2:.1f},{cy:.1f} {cx:.1f},{cy + h / 2:.1f} {cx - w / 2:.1f},{cy:.1f}"
            _sub(ng, "polygon", {"points": pts, "fill": fill, "stroke": stroke, "stroke-width": "1.6"})
        elif shape == "ellipse":
            _sub(ng, "ellipse", {"cx": f"{cx:.1f}", "cy": f"{cy:.1f}", "rx": f"{w / 2:.1f}", "ry": f"{h / 2:.1f}", "fill": fill, "stroke": stroke, "stroke-width": "1.6"})
        elif shape == "double_pill":
            _sub(ng, "rect", {"x": f"{cx - w / 2:.1f}", "y": f"{cy - h / 2:.1f}", "width": f"{w:.1f}", "height": f"{h:.1f}", "rx": "14", "fill": fill, "stroke": stroke, "stroke-width": "1.8"})
            _sub(ng, "rect", {"x": f"{cx - w / 2 + 3:.1f}", "y": f"{cy - h / 2 + 3:.1f}", "width": f"{w - 6:.1f}", "height": f"{h - 6:.1f}", "rx": "11", "fill": "none", "stroke": stroke, "stroke-width": "0.9"})
        else:
            rx = "14" if shape in ("pill", "transmembrane") else ("4" if shape == "rect_italic" else "8")
            _sub(ng, "rect", {"x": f"{cx - w / 2:.1f}", "y": f"{cy - h / 2:.1f}", "width": f"{w:.1f}", "height": f"{h:.1f}", "rx": rx, "fill": fill, "stroke": stroke, "stroke-width": "1.7"})

        label = str(ent.get("label") or eid)
        txt_attrs = {
            "x": f"{cx:.1f}", "y": f"{cy + 4:.1f}",
            "text-anchor": "middle", "font-size": "11", "font-weight": "600", "fill": "#0F172A",
        }
        if est.get("font_style") == "italic":
            txt_attrs["font-style"] = "italic"
        _sub(ng, "text", txt_attrs, label)

        if ent.get("ptm") or dval is not None:
            sub_tag = str(ent.get("ptm") or f"{dval:+.2g}")
            _sub(ng, "text", {"x": f"{cx:.1f}", "y": f"{cy + h / 2 + 12:.1f}", "text-anchor": "middle", "font-size": "8.5", "fill": "#475569"}, sub_tag)

        entities_map[svg_eid] = {
            "entity_id": eid, "label": label, "type": etype, "compartment": ent.get("compartment", "cytoplasm"),
            "canonical_id": ent.get("canonical_id"), "data_value": dval,
            "source_ref": ent.get("source_ref"), "locator": ent.get("locator"),
        }

    # Layer 4: Synchronized Legend
    ly = cur_y + 6.0
    layer_leg = _sub(root, "g", {"id": "layer-legend"})
    _sub(layer_leg, "rect", {"x": f"{band_left:.1f}", "y": f"{ly:.1f}", "width": f"{band_w:.1f}", "height": f"{legend_h - 16:.1f}", "rx": "8", "fill": "#F8FAFC", "stroke": "#CBD5E1", "stroke-width": "1.1"})
    _sub(layer_leg, "text", {"x": f"{band_left + 12:.1f}", "y": f"{ly + 18:.1f}", "font-size": "11", "font-weight": "bold", "fill": "#1E293B"}, "Legend (Synchronized with Drawn Elements)")

    lx = band_left + 16.0
    row_y = ly + 38.0
    for itype in used_itypes[:6]:
        ist = symbols["interaction_types"][itype]
        col = ist["stroke"]
        la = {"x1": f"{lx:.1f}", "y1": f"{row_y:.1f}", "x2": f"{lx + 34:.1f}", "y2": f"{row_y:.1f}", "stroke": col, "stroke-width": "1.8"}
        if ist.get("dash"):
            la["stroke-dasharray"] = ist["dash"]
        _sub(layer_leg, "line", la)
        _draw_endpoint_cap(layer_leg, itype, lx + 34.0, row_y, 1.0, 0.0, col)
        _sub(layer_leg, "text", {"x": f"{lx + 42:.1f}", "y": f"{row_y + 3.5:.1f}", "font-size": "9.5", "fill": "#334155"}, ist["label"])
        lx += 195.0
        if lx > band_left + band_w - 170.0:
            lx = band_left + 16.0
            row_y += 22.0

    if has_expression_data:
        rx0 = band_left + 16.0
        ry0 = ly + 72.0
        _sub(layer_leg, "text", {"x": f"{rx0:.1f}", "y": f"{ry0 + 3:.1f}", "font-size": "9.5", "font-weight": "bold", "fill": "#334155"}, "Data Value:")
        rx0 += 76.0
        for band in symbols["expression_ramp"]:
            _sub(layer_leg, "rect", {"x": f"{rx0:.1f}", "y": f"{ry0 - 7:.1f}", "width": "16", "height": "12", "rx": "2", "fill": band["fill"], "stroke": "#475569", "stroke-width": "0.8"})
            _sub(layer_leg, "text", {"x": f"{rx0 + 22:.1f}", "y": f"{ry0 + 3:.1f}", "font-size": "9", "fill": "#334155"}, band["label"])
            rx0 += 170.0

    out_dir.mkdir(parents=True, exist_ok=True)
    svg_path = out_dir / "figure.svg"
    ET.ElementTree(root).write(str(svg_path), encoding="utf-8", xml_declaration=True)
    render_rep = _render_svg_to_png_pdf(svg_path, out_dir, dpi=dpi)

    pmap_path = out_dir / "pathway_source_map.json"
    save_json(pmap_path, {
        "schema_version": "z03-pathway-source-map/v1",
        "case_id": spec.get("case_id"),
        "sources": sources_meta,
        "entities": entities_map,
        "interactions": edges_map,
    })

    artifacts = {"svg": {"path": "figure.svg", "bytes": svg_path.stat().st_size, "sha256": sha256_file(svg_path)}}
    if render_rep.get("png_ok"):
        p = out_dir / "figure.png"
        artifacts["png"] = {"path": "figure.png", "bytes": p.stat().st_size, "sha256": sha256_file(p)}
    if render_rep.get("pdf_ok"):
        p = out_dir / "figure.pdf"
        artifacts["pdf"] = {"path": "figure.pdf", "bytes": p.stat().st_size, "sha256": sha256_file(p)}
    artifacts["pathway_source_map"] = {"path": "pathway_source_map.json", "bytes": pmap_path.stat().st_size, "sha256": sha256_file(pmap_path)}

    status = "completed" if (render_rep.get("png_ok") and render_rep.get("pdf_ok")) else "partial"
    save_json(out_dir / "build_manifest.json", {
        "schema_version": "z03-build-manifest/v1",
        "case_id": spec.get("case_id"),
        "status": status,
        "mode": "pathway",
        "render_report": render_rep,
        "artifacts": artifacts,
        "created_at": utc_now(),
    })
    print(f"Built pathway SVG/PNG/PDF: {len(entities_map)} entities, {len(edges_map)} interactions, compartments={used_compartments}")
    return 0 if status == "completed" else 2


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True, help="Path to pathway_spec.json")
    parser.add_argument("--source-root", help="Optional input directory for source file verification")
    parser.add_argument("--out", required=True, help="Output directory")
    parser.add_argument("--dpi", type=int, default=300)
    args = parser.parse_args(argv)
    return build_pathway(Path(args.spec), Path(args.source_root) if args.source_root else None, Path(args.out), args.dpi)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"pathway_engine.py error: {exc}", file=sys.stderr)
        sys.exit(2)
