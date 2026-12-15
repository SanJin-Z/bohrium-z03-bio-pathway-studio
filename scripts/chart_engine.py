#!/usr/bin/env python3
"""Publication-grade Matplotlib chart engine with bidirectional element-to-source provenance."""
from __future__ import annotations

import argparse
import csv
import math
import re
import statistics
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from common_io import (
    configure_matplotlib_fonts,
    load_json,
    load_table_rows,
    resolve_inside,
    save_json,
    sha256_file,
    try_float,
    utc_now,
)

PRESETS_PATH = Path(__file__).resolve().parent.parent / "presets" / "journal_styles.json"


def _safe_gid(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.:-]+", "_", raw).strip("_") or "elem"


def _wrap_label(label: str, width: int = 16) -> str:
    s = str(label)
    if len(s) <= width or "\n" in s:
        return s
    words = s.split(" ")
    if len(words) > 1:
        lines, cur = [], ""
        for w in words:
            if not cur:
                cur = w
            elif len(cur) + 1 + len(w) <= width:
                cur += " " + w
            else:
                lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        return "\n".join(lines)
    return "\n".join(s[i:i + width] for i in range(0, len(s), width))


def _compute_stats(vals: list[float], agg: str, err_type: str, pre_err_vals=None,
                   pre_low_vals=None, pre_high_vals=None, n_override_vals=None) -> dict:
    if not vals:
        raise ValueError("Cannot aggregate empty value list")
    rows_used = len(vals)
    if agg == "mean":
        val = sum(vals) / rows_used
    elif agg == "median":
        val = statistics.median(vals)
    elif agg == "sum":
        val = sum(vals)
    elif agg == "none":
        val = vals[0]
    else:
        raise ValueError(f"Unsupported aggregate mode '{agg}'")

    n_eff = int(round(sum(n_override_vals))) if n_override_vals else rows_used

    err_low, err_high = 0.0, 0.0
    if err_type == "none":
        pass
    elif err_type == "precomputed":
        if pre_low_vals is not None and pre_high_vals is not None:
            err_low = float(pre_low_vals[0])
            err_high = float(pre_high_vals[0])
        elif pre_err_vals is not None:
            err_low = float(pre_err_vals[0])
            err_high = float(pre_err_vals[0])
        else:
            raise ValueError("error_bar='precomputed' requires error_col or error_low_col+error_high_col")
    elif err_type in ("sd", "sem", "ci95"):
        if rows_used >= 2:
            sd = statistics.stdev(vals)
            if err_type == "sd":
                err = sd
            elif err_type == "sem":
                err = sd / math.sqrt(rows_used)
            else:
                err = 1.96 * sd / math.sqrt(rows_used)
        else:
            err = 0.0
        err_low = err_high = err
    else:
        raise ValueError(f"Unsupported error_bar '{err_type}'")

    return {
        "value": float(val),
        "err_low": float(err_low),
        "err_high": float(err_high),
        "rows_used": rows_used,
        "n_eff": n_eff,
    }


def _apply_filters(rows: list[dict], filters: dict | None) -> list[dict]:
    if not filters:
        return rows
    kept = []
    for r in rows:
        ok = True
        for col, expected in filters.items():
            actual = str(r.get(col, "")).strip()
            if isinstance(expected, list):
                if actual not in [str(x).strip() for x in expected]:
                    ok = False
                    break
            elif actual != str(expected).strip():
                ok = False
                break
        if ok:
            kept.append(r)
    return kept


def _sort_categories(items: list[str], explicit_order: list[str] | None) -> list[str]:
    if explicit_order:
        seen = [str(x) for x in explicit_order if str(x) in items]
        rest = [x for x in items if x not in seen]
        return seen + rest
    nums = [(try_float(x), x) for x in items]
    if all(n is not None for n, _ in nums):
        return [x for _, x in sorted(nums, key=lambda pair: pair[0])]
    return items


def _check_columns(headers: list[str], required: list[str], data_file: str):
    missing = [c for c in required if c and c not in headers]
    if missing:
        raise ValueError(f"Missing column(s) {missing} in '{data_file}'; available columns: {headers}")


def _fail_early(out_dir: Path, spec: dict, error_msg: str) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    # Remove any stale outputs from prior failed attempts in same out_dir
    for stale in ("figure.svg", "figure.png", "figure.pdf", "plotted_data.csv", "element_source_map.json"):
        p = out_dir / stale
        if p.exists():
            p.unlink()
    manifest = {
        "schema_version": "z02-build-manifest/v1",
        "case_id": spec.get("case_id"),
        "status": "failed",
        "error": error_msg,
        "created_at": utc_now(),
        "artifacts": {},
    }
    save_json(out_dir / "build_manifest.json", manifest)
    print(f"chart_engine.py failed: {error_msg}", file=sys.stderr)
    return 2


def _add_significance(ax, sig_list: list[dict], bar_top_lookup: dict[tuple[str, str], tuple[float, float]],
                      axis_lw: float, font_pt: float, warnings: list[str]):
    if not sig_list:
        return
    y_min, y_max = ax.get_ylim()
    y_span = max(y_max - y_min, 1e-6)
    bump = 0.055 * y_span
    max_drawn = y_max
    used_heights: dict[str, float] = {}
    for sig in sig_list:
        x_key = str(sig.get("x", ""))
        g1 = str(sig.get("group1", ""))
        g2 = str(sig.get("group2", ""))
        label = str(sig.get("label", ""))
        k1 = (x_key, g1) if (x_key, g1) in bar_top_lookup else ("_single_", g1)
        k2 = (x_key, g2) if (x_key, g2) in bar_top_lookup else ("_single_", g2)
        if k1 not in bar_top_lookup or k2 not in bar_top_lookup:
            warnings.append(f"Skipped significance marker {sig}: matching bars not found")
            continue
        x1, top1 = bar_top_lookup[k1]
        x2, top2 = bar_top_lookup[k2]
        if x1 > x2:
            x1, x2 = x2, x1
        base_y = max(top1, top2) + bump * 0.65
        prev = used_heights.get(x_key, 0.0)
        h = max(base_y, prev + bump * 1.15)
        used_heights[x_key] = h
        tick_h = bump * 0.32
        ax.plot([x1, x1, x2, x2], [h - tick_h, h, h, h - tick_h],
                lw=max(axis_lw, 0.8), color="#222222", clip_on=False)
        ax.text((x1 + x2) / 2.0, h + bump * 0.12, label,
                ha="center", va="bottom", fontsize=max(font_pt - 0.5, 6.0), color="#111111")
        max_drawn = max(max_drawn, h + bump * 1.1)
    if max_drawn > y_max:
        ax.set_ylim(y_min, max_drawn)


def _draw_panel(ax, panel: dict, panel_idx: int, source_root: Path, style: dict,
                elements: dict, source_index: dict, plotted_rows: list[dict],
                source_files_meta: dict, warnings: list[str], total_panels: int):
    pid = str(panel.get("id") or chr(ord("A") + panel_idx))
    ptype = str(panel.get("type", "grouped_bar")).lower()
    data_rel = panel.get("data_file")
    if not data_rel:
        raise ValueError(f"Panel {pid} missing required 'data_file'")
    data_path = resolve_inside(source_root, data_rel)
    if not data_path.is_file():
        raise FileNotFoundError(f"Panel {pid} source file does not exist: {data_rel}")
    file_hash = sha256_file(data_path)
    source_files_meta[data_rel] = file_hash

    headers, all_rows = load_table_rows(data_path, sheet=panel.get("sheet"))
    rows = _apply_filters(all_rows, panel.get("filters"))
    if not rows:
        raise ValueError(f"Panel {pid}: no rows remain after filtering '{data_rel}'")

    palette = panel.get("palette") or style["palette"]
    lw = float(style["line_width_pt"])
    ax_lw = float(style["axis_linewidth_pt"])
    capsize = float(style["capsize_pt"])
    ms = float(style["marker_size"])
    font_pt = float(style["font_size_pt"])
    markers = ["o", "s", "^", "D", "v", "P", "X"]

    x_col = panel.get("x")
    y_col = panel.get("y")
    hue_col = panel.get("hue") or panel.get("series")
    agg = panel.get("aggregate")
    err_type = str(panel.get("error_bar", "none")).lower()
    err_col = panel.get("error_col")
    err_low_col = panel.get("error_low_col")
    err_high_col = panel.get("error_high_col")
    n_col = panel.get("n_col")
    show_points = bool(panel.get("show_points", False))
    show_n = bool(panel.get("show_n", False))

    dropped_nans = []

    if ptype == "heatmap":
        cols = panel.get("columns") or [c for c in headers if c != x_col]
        _check_columns(headers, ([x_col] if x_col else []) + list(cols), data_rel)
        mat = []
        y_labels = []
        used_row_objs = []
        for r in rows:
            vals = [try_float(r.get(c)) for c in cols]
            if any(v is None for v in vals):
                dropped_nans.append(r["__source_row__"])
                continue
            mat.append(vals)
            y_labels.append(str(r.get(x_col, r["__source_row__"])) if x_col else f"Row {r['__source_row__']}")
            used_row_objs.append(r)
        if not mat:
            raise ValueError(f"Panel {pid}: heatmap contains no valid numeric rows")
        arr = np.array(mat, dtype=float)
        import matplotlib.cm as cm
        import matplotlib.colors as mcolors
        from matplotlib.patches import Rectangle
        cmap_obj = matplotlib.colormaps.get_cmap(panel.get("cmap", "viridis"))
        vmin = float(panel["vmin"]) if "vmin" in panel else float(arr.min())
        vmax = float(panel["vmax"]) if "vmax" in panel else float(arr.max())
        norm = mcolors.Normalize(vmin=vmin, vmax=vmax if vmax > vmin else vmin + 1.0)
        for ri in range(arr.shape[0]):
            for ci in range(arr.shape[1]):
                cid_gid = _safe_gid(f"mark_{pid}_cell_{ri}_{ci}")
                rect = Rectangle((ci - 0.5, ri - 0.5), 1.0, 1.0, facecolor=cmap_obj(norm(arr[ri, ci])), edgecolor="white", linewidth=0.5)
                rect.set_gid(cid_gid)
                ax.add_patch(rect)
        ax.set_xlim(-0.5, arr.shape[1] - 0.5)
        ax.set_ylim(arr.shape[0] - 0.5, -0.5)
        ax.set_xticks(range(len(cols)))
        ax.set_xticklabels([_wrap_label(c, 12) for c in cols], fontsize=style["tick_size_pt"])
        ax.set_yticks(range(len(y_labels)))
        ax.set_yticklabels(y_labels, fontsize=style["tick_size_pt"])
        if panel.get("annotate", True):
            mid = (vmin + vmax) / 2.0
            for ri in range(arr.shape[0]):
                for ci in range(arr.shape[1]):
                    v = arr[ri, ci]
                    color = "white" if v < mid else "#111111"
                    ax.text(ci, ri, f"{v:.2g}", ha="center", va="center",
                            fontsize=max(font_pt - 1.0, 5.5), color=color)
        sm = cm.ScalarMappable(norm=norm, cmap=cmap_obj)
        sm.set_array([])
        cbar = ax.figure.colorbar(sm, ax=ax, fraction=0.046, pad=0.04)
        if panel.get("cbar_label"):
            cbar.set_label(panel["cbar_label"], fontsize=font_pt)
        for ri, r in enumerate(used_row_objs):
            for ci, c in enumerate(cols):
                eid = _safe_gid(f"mark_{pid}_cell_{ri}_{ci}")
                val = float(arr[ri, ci])
                elements[eid] = {
                    "panel": pid, "type": "heatmap_cell", "x": c, "y_label": y_labels[ri],
                    "plotted_value": val, "source_file": data_rel, "source_sha256": file_hash,
                    "source_columns": ([x_col] if x_col else []) + [c], "source_rows": [r["__source_row__"]],
                    "raw_values": [val], "n": 1, "error_type": "none",
                }
                key = f"{data_rel}::{r['__source_row__']}::{c}"
                source_index.setdefault(key, []).append(eid)
                plotted_rows.append({"panel": pid, "element_id": eid, "series": y_labels[ri], "x": c,
                                     "value": val, "err_low": 0.0, "err_high": 0.0, "n": 1,
                                     "source_file": data_rel, "source_rows": str(r["__source_row__"])})
    elif ptype == "scatter":
        _check_columns(headers, [x_col, y_col, hue_col], data_rel)
        series_groups: dict[str, list[tuple[float, float, dict]]] = {}
        for r in rows:
            xv, yv = try_float(r.get(x_col)), try_float(r.get(y_col))
            if xv is None or yv is None:
                dropped_nans.append(r["__source_row__"])
                continue
            s_name = str(r.get(hue_col, "All")).strip() if hue_col else "All"
            series_groups.setdefault(s_name, []).append((xv, yv, r))
        if not series_groups:
            raise ValueError(f"Panel {pid}: no valid numeric (x, y) pairs in '{data_rel}'")
        s_order = _sort_categories(list(series_groups.keys()), panel.get("hue_order"))
        for idx, s_name in enumerate(s_order):
            pts = series_groups[s_name]
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            color = palette[idx % len(palette)]
            marker = markers[idx % len(markers)]
            sc = ax.scatter(xs, ys, s=ms * 7.5, color=color, marker=marker, alpha=0.88,
                            edgecolors="white", linewidths=0.5, label=s_name if hue_col else None, zorder=3)
            sc_gid = _safe_gid(f"mark_{pid}_{s_name}")
            sc.set_gid(sc_gid)
            if panel.get("show_trendline") and len(xs) >= 2 and len(set(xs)) >= 2:
                slope, intercept = np.polyfit(xs, ys, 1)
                x_line = np.linspace(min(xs), max(xs), 50)
                ax.plot(x_line, slope * x_line + intercept, linestyle="--", linewidth=lw * 0.9, color=color, alpha=0.75)
            for p_i, (xv, yv, r) in enumerate(pts):
                eid = _safe_gid(f"mark_{pid}_{s_name}_p{p_i}")
                elements[eid] = {
                    "panel": pid, "type": "scatter_point", "svg_group_gid": sc_gid, "series": s_name,
                    "x": xv, "plotted_value": yv, "source_file": data_rel, "source_sha256": file_hash,
                    "source_columns": [c for c in (x_col, y_col, hue_col) if c],
                    "source_rows": [r["__source_row__"]], "raw_values": [yv], "n": 1, "error_type": "none",
                }
                for col in (x_col, y_col):
                    source_index.setdefault(f"{data_rel}::{r['__source_row__']}::{col}", []).append(eid)
                plotted_rows.append({"panel": pid, "element_id": eid, "series": s_name, "x": xv,
                                     "value": yv, "err_low": 0.0, "err_high": 0.0, "n": 1,
                                     "source_file": data_rel, "source_rows": str(r["__source_row__"])})
        if hue_col:
            ax.legend(frameon=False, fontsize=style["legend_size_pt"])
    elif ptype == "box":
        _check_columns(headers, [x_col, y_col], data_rel)
        groups: dict[str, list[tuple[float, dict]]] = {}
        for r in rows:
            yv = try_float(r.get(y_col))
            if yv is None:
                dropped_nans.append(r["__source_row__"])
                continue
            gk = str(r.get(x_col, "")).strip()
            groups.setdefault(gk, []).append((yv, r))
        if not groups:
            raise ValueError(f"Panel {pid}: no valid numeric values for box plot")
        cats = _sort_categories(list(groups.keys()), panel.get("x_order"))
        data_arrays = [[p[0] for p in groups[c]] for c in cats]
        bp = ax.boxplot(data_arrays, labels=[_wrap_label(c) for c in cats], patch_artist=True,
                        widths=0.52, medianprops={"color": "#111111", "linewidth": lw * 1.1})
        for idx, (box, c) in enumerate(zip(bp["boxes"], cats)):
            color = palette[idx % len(palette)]
            box.set_facecolor(color)
            box.set_alpha(0.65)
            box.set_edgecolor("#222222")
            gid = _safe_gid(f"mark_{pid}_{c}")
            box.set_gid(gid)
            pts = groups[c]
            vals = [p[0] for p in pts]
            row_ids = [p[1]["__source_row__"] for p in pts]
            if show_points:
                rng = np.random.default_rng(100 + idx)
                jx = np.full(len(vals), idx + 1.0) + rng.uniform(-0.1, 0.1, size=len(vals))
                ax.scatter(jx, vals, s=ms * 4.5, color="#111111", alpha=0.65, zorder=4)
            med = float(statistics.median(vals))
            elements[gid] = {
                "panel": pid, "type": "boxplot", "series": c, "x": c,
                "plotted_value": med, "aggregation": "median", "n": len(vals), "rows_used": len(vals),
                "source_file": data_rel, "source_sha256": file_hash, "source_columns": [x_col, y_col],
                "source_rows": row_ids, "raw_values": vals, "error_type": "iqr",
            }
            for rn in row_ids:
                source_index.setdefault(f"{data_rel}::{rn}::{y_col}", []).append(gid)
            plotted_rows.append({"panel": pid, "element_id": gid, "series": c, "x": c,
                                 "value": med, "err_low": 0.0, "err_high": 0.0, "n": len(vals),
                                 "source_file": data_rel, "source_rows": ";".join(map(str, row_ids))})
    else:
        # bar, grouped_bar, stacked_bar, line
        req_cols = [x_col, y_col, hue_col, err_col, err_low_col, err_high_col, n_col]
        _check_columns(headers, req_cols, data_rel)
        grouped: dict[tuple[str, str], list[dict]] = {}
        x_seen, s_seen = [], []
        for r in rows:
            yv = try_float(r.get(y_col))
            if yv is None:
                dropped_nans.append(r["__source_row__"])
                continue
            xk = str(r.get(x_col, "")).strip()
            sk = str(r.get(hue_col, "_single_")).strip() if hue_col else "_single_"
            if xk not in x_seen:
                x_seen.append(xk)
            if sk not in s_seen:
                s_seen.append(sk)
            grouped.setdefault((xk, sk), []).append(r)

        if not grouped:
            raise ValueError(f"Panel {pid}: all rows had missing/NaN '{y_col}' values in '{data_rel}'")

        has_duplicates = any(len(v) > 1 for v in grouped.values())
        if has_duplicates and not agg:
            raise ValueError(
                f"Panel {pid}: duplicate rows detected per (x, hue) group in '{data_rel}'. "
                "Specify 'aggregate' ('mean', 'median', or 'sum') explicitly in chart_spec.json."
            )
        eff_agg = agg or "none"
        x_cats = _sort_categories(x_seen, panel.get("x_order"))
        s_cats = _sort_categories(s_seen, panel.get("hue_order")) if hue_col else ["_single_"]

        x_positions = np.arange(len(x_cats), dtype=float)
        is_line_numeric_x = ptype == "line" and all(try_float(xc) is not None for xc in x_cats)
        if is_line_numeric_x:
            x_coords_map = {xc: float(try_float(xc)) for xc in x_cats}
        else:
            x_coords_map = {xc: float(i) for i, xc in enumerate(x_cats)}

        bar_top_lookup: dict[tuple[str, str], tuple[float, float]] = {}

        if ptype in ("bar", "grouped_bar"):
            n_series = len(s_cats)
            total_w = 0.78 if n_series > 1 else 0.56
            bar_w = total_w / max(n_series, 1)
            for s_idx, s_name in enumerate(s_cats):
                offset = (s_idx - (n_series - 1) / 2.0) * bar_w
                color = palette[s_idx % len(palette)]
                for x_idx, x_name in enumerate(x_cats):
                    cell_rows = grouped.get((x_name, s_name), [])
                    if not cell_rows:
                        continue
                    vals = [try_float(r[y_col]) for r in cell_rows]
                    pre_err = [try_float(r[err_col]) for r in cell_rows] if err_col else None
                    pre_lo = [try_float(r[err_low_col]) for r in cell_rows] if err_low_col else None
                    pre_hi = [try_float(r[err_high_col]) for r in cell_rows] if err_high_col else None
                    n_ov = [try_float(r[n_col]) for r in cell_rows] if n_col else None
                    st = _compute_stats(vals, eff_agg, err_type, pre_err, pre_lo, pre_hi, n_ov)
                    bx = x_positions[x_idx] + offset
                    label_arg = s_name if (hue_col and x_idx == 0) else None
                    rects = ax.bar(
                        [bx], [st["value"]], width=bar_w * 0.9, color=color, edgecolor="#1F2937",
                        linewidth=0.65, label=label_arg, zorder=2
                    )
                    eid = _safe_gid(f"mark_{pid}_{s_name}_{x_name}")
                    rects[0].set_gid(eid)
                    yerr_arg = [[st["err_low"]], [st["err_high"]]] if err_type != "none" else None
                    if yerr_arg is not None:
                        ax.errorbar([bx], [st["value"]], yerr=yerr_arg, fmt="none",
                                    ecolor="#111111", elinewidth=max(ax_lw, 0.85), capsize=capsize, zorder=3)
                    top_y = st["value"] + st["err_high"]
                    if show_points and len(vals) > 0:
                        rng = np.random.default_rng(17 + s_idx * 31 + x_idx)
                        jx = np.full(len(vals), bx) + rng.uniform(-bar_w * 0.16, bar_w * 0.16, size=len(vals))
                        ax.scatter(jx, vals, s=ms * 3.8, color="#111111", alpha=0.72, zorder=4)
                        top_y = max(top_y, max(vals))
                    bar_top_lookup[(x_name, s_name)] = (bx, top_y)
                    if show_n:
                        ax.text(bx, top_y + 0.015 * max(abs(st["value"]), 1.0), f"n={st['n_eff']}",
                                ha="center", va="bottom", fontsize=max(font_pt - 1.5, 5.5), color="#333333")
                    row_ids = [r["__source_row__"] for r in cell_rows]
                    elements[eid] = {
                        "panel": pid, "type": "bar", "series": s_name, "x": x_name,
                        "plotted_value": st["value"], "err_low": st["err_low"], "err_high": st["err_high"],
                        "error_type": err_type, "aggregation": eff_agg, "n": st["n_eff"],
                        "rows_used": st["rows_used"], "source_file": data_rel, "source_sha256": file_hash,
                        "source_columns": [c for c in (x_col, y_col, hue_col, err_col, n_col) if c],
                        "source_rows": row_ids, "raw_values": vals,
                    }
                    for rn in row_ids:
                        source_index.setdefault(f"{data_rel}::{rn}::{y_col}", []).append(eid)
                    plotted_rows.append({
                        "panel": pid, "element_id": eid, "series": s_name, "x": x_name,
                        "value": st["value"], "err_low": st["err_low"], "err_high": st["err_high"],
                        "n": st["n_eff"], "source_file": data_rel, "source_rows": ";".join(map(str, row_ids)),
                    })
            ax.set_xticks(x_positions)
            ax.set_xticklabels([_wrap_label(xc) for xc in x_cats], fontsize=style["tick_size_pt"])
            if hue_col:
                ax.legend(frameon=False, fontsize=style["legend_size_pt"])
            _add_significance(ax, panel.get("significance", []), bar_top_lookup, ax_lw, font_pt, warnings)

        elif ptype == "stacked_bar":
            bottoms = np.zeros(len(x_cats), dtype=float)
            for s_idx, s_name in enumerate(s_cats):
                color = palette[s_idx % len(palette)]
                for x_idx, x_name in enumerate(x_cats):
                    cell_rows = grouped.get((x_name, s_name), [])
                    if not cell_rows:
                        continue
                    vals = [try_float(r[y_col]) for r in cell_rows]
                    n_ov = [try_float(r[n_col]) for r in cell_rows] if n_col else None
                    st = _compute_stats(vals, eff_agg, "none", n_override_vals=n_ov)
                    rect = ax.bar([x_positions[x_idx]], [st["value"]], bottom=[bottoms[x_idx]],
                                  width=0.58, color=color, edgecolor="#1F2937", linewidth=0.6,
                                  label=s_name if (hue_col and x_idx == 0) else None)
                    eid = _safe_gid(f"mark_{pid}_{s_name}_{x_name}")
                    rect[0].set_gid(eid)
                    bottoms[x_idx] += st["value"]
                    row_ids = [r["__source_row__"] for r in cell_rows]
                    elements[eid] = {
                        "panel": pid, "type": "stacked_bar", "series": s_name, "x": x_name,
                        "plotted_value": st["value"], "cumulative_top": float(bottoms[x_idx]),
                        "aggregation": eff_agg, "n": st["n_eff"], "rows_used": st["rows_used"],
                        "source_file": data_rel, "source_sha256": file_hash,
                        "source_columns": [c for c in (x_col, y_col, hue_col) if c],
                        "source_rows": row_ids, "raw_values": vals, "error_type": "none",
                    }
                    for rn in row_ids:
                        source_index.setdefault(f"{data_rel}::{rn}::{y_col}", []).append(eid)
                    plotted_rows.append({
                        "panel": pid, "element_id": eid, "series": s_name, "x": x_name,
                        "value": st["value"], "err_low": 0.0, "err_high": 0.0,
                        "n": st["n_eff"], "source_file": data_rel, "source_rows": ";".join(map(str, row_ids)),
                    })
            ax.set_xticks(x_positions)
            ax.set_xticklabels([_wrap_label(xc) for xc in x_cats], fontsize=style["tick_size_pt"])
            if hue_col:
                ax.legend(frameon=False, fontsize=style["legend_size_pt"])

        elif ptype == "line":
            for s_idx, s_name in enumerate(s_cats):
                color = palette[s_idx % len(palette)]
                marker = markers[s_idx % len(markers)]
                xs_plot, ys_plot, elo_plot, ehi_plot, point_meta = [], [], [], [], []
                for x_name in x_cats:
                    cell_rows = grouped.get((x_name, s_name), [])
                    if not cell_rows:
                        continue
                    vals = [try_float(r[y_col]) for r in cell_rows]
                    pre_err = [try_float(r[err_col]) for r in cell_rows] if err_col else None
                    pre_lo = [try_float(r[err_low_col]) for r in cell_rows] if err_low_col else None
                    pre_hi = [try_float(r[err_high_col]) for r in cell_rows] if err_high_col else None
                    n_ov = [try_float(r[n_col]) for r in cell_rows] if n_col else None
                    st = _compute_stats(vals, eff_agg, err_type, pre_err, pre_lo, pre_hi, n_ov)
                    xs_plot.append(x_coords_map[x_name])
                    ys_plot.append(st["value"])
                    elo_plot.append(st["err_low"])
                    ehi_plot.append(st["err_high"])
                    point_meta.append((x_name, st, [r["__source_row__"] for r in cell_rows], vals))
                if not xs_plot:
                    continue
                line_obj = ax.plot(xs_plot, ys_plot, marker=marker, markersize=ms, linewidth=lw,
                                   color=color, label=s_name if hue_col else None, zorder=3)[0]
                lgid = _safe_gid(f"mark_{pid}_line_{s_name}")
                line_obj.set_gid(lgid)
                if err_type != "none":
                    ax.errorbar(xs_plot, ys_plot, yerr=[elo_plot, ehi_plot], fmt="none",
                                ecolor=color, elinewidth=max(ax_lw, 0.8), capsize=capsize, alpha=0.85, zorder=2)
                for x_name, st, row_ids, vals in point_meta:
                    eid = _safe_gid(f"mark_{pid}_{s_name}_{x_name}")
                    elements[eid] = {
                        "panel": pid, "type": "line_point", "svg_group_gid": lgid, "series": s_name, "x": x_name,
                        "plotted_value": st["value"], "err_low": st["err_low"], "err_high": st["err_high"],
                        "error_type": err_type, "aggregation": eff_agg, "n": st["n_eff"], "rows_used": st["rows_used"],
                        "source_file": data_rel, "source_sha256": file_hash,
                        "source_columns": [c for c in (x_col, y_col, hue_col, err_col) if c],
                        "source_rows": row_ids, "raw_values": vals,
                    }
                    for rn in row_ids:
                        source_index.setdefault(f"{data_rel}::{rn}::{y_col}", []).append(eid)
                    plotted_rows.append({
                        "panel": pid, "element_id": eid, "series": s_name, "x": x_name,
                        "value": st["value"], "err_low": st["err_low"], "err_high": st["err_high"],
                        "n": st["n_eff"], "source_file": data_rel, "source_rows": ";".join(map(str, row_ids)),
                    })
            if not is_line_numeric_x:
                ax.set_xticks(x_positions)
                ax.set_xticklabels([_wrap_label(xc) for xc in x_cats], fontsize=style["tick_size_pt"])
            if hue_col:
                ax.legend(frameon=False, fontsize=style["legend_size_pt"])
        else:
            raise ValueError(f"Unsupported panel type '{ptype}' in panel {pid}")

    if dropped_nans:
        warnings.append(f"Panel {pid}: dropped {len(dropped_nans)} row(s) with NaN/missing values at source rows {dropped_nans[:10]}")

    # Axes styling & labels
    if ptype != "heatmap":
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_linewidth(ax_lw)
        ax.spines["bottom"].set_linewidth(ax_lw)
        ax.tick_params(labelsize=style["tick_size_pt"], width=ax_lw)
        # Auto-rotate long categorical tick labels to avoid horizontal collision
        tick_texts = [t.get_text() for t in ax.get_xticklabels()]
        if tick_texts and (len(tick_texts) >= 7 or max((len(t) for t in tick_texts), default=0) >= 14):
            plt.setp(ax.get_xticklabels(), rotation=28, ha="right")

    if panel.get("x_scale") == "log":
        ax.set_xscale("log")
    if panel.get("y_scale") == "log":
        ax.set_yscale("log")
    if panel.get("xlim"):
        ax.set_xlim(panel["xlim"])
    if panel.get("ylim"):
        ax.set_ylim(panel["ylim"])

    ax.set_xlabel(panel.get("x_label") or (x_col or ""), fontsize=font_pt)
    ax.set_ylabel(panel.get("y_label") or (y_col or ""), fontsize=font_pt)
    if panel.get("title"):
        ax.set_title(panel["title"], fontsize=float(style["title_size_pt"]), pad=6)
    if total_panels > 1 or panel.get("show_panel_label"):
        ax.text(-0.14, 1.07, pid, transform=ax.transAxes, fontsize=float(style["panel_label_pt"]),
                fontweight="bold", va="bottom", ha="right")


def _write_reproduce_script(out_dir: Path, spec_name: str, preset_name: str, dpi: int,
                            source_hashes: dict[str, str]):
    script = f'''#!/usr/bin/env python3
"""Reproduce figure outputs deterministically using chart_engine.py."""
import subprocess
import sys
from pathlib import Path

EXPECTED_SOURCE_SHA256 = {source_hashes!r}
CMD = [
    sys.executable,
    "chart_engine.py",
    "--spec", "{spec_name}",
    "--preset", "{preset_name}",
    "--dpi", "{dpi}",
]
print("Recorded source SHA-256:", EXPECTED_SOURCE_SHA256)
print("Run with chart_engine.py from SKILL_DIR:", " ".join(CMD))
'''
    (out_dir / "reproduce_figure.py").write_text(script, encoding="utf-8")


def build_figure(spec_path: Path, source_root: Path, out_dir: Path, preset_override: str | None = None,
                 dpi_override: int | None = None) -> int:
    presets_doc = load_json(PRESETS_PATH)
    spec = load_json(spec_path)
    panels = spec.get("panels")
    if not isinstance(panels, list) or not panels:
        return _fail_early(out_dir, spec, "chart_spec.json must define a non-empty 'panels' list")

    preset_name = preset_override or spec.get("preset") or presets_doc["default_preset"]
    if preset_name not in presets_doc["presets"]:
        return _fail_early(out_dir, spec, f"Unknown preset '{preset_name}'")
    style = dict(presets_doc["presets"][preset_name])
    dpi = int(dpi_override or spec.get("dpi") or style["dpi"])
    transparent = bool(spec.get("transparent", False))

    font_info = configure_matplotlib_fonts(presets_doc["cjk_font_candidates"], presets_doc["latin_font_candidates"])
    warnings: list[str] = []
    if font_info.get("cjk_warning"):
        warnings.append(font_info["cjk_warning"])

    n_panels = len(panels)
    ncols = int(spec.get("ncols") or (1 if n_panels == 1 else min(2, n_panels)))
    nrows = math.ceil(n_panels / ncols)

    if spec.get("figsize_mm"):
        w_mm, h_mm = spec["figsize_mm"]
    else:
        w_mm = style["width_mm"] * (1.0 if ncols == 1 else min(ncols, 2) * 0.95)
        h_mm = style["height_mm"] * nrows
    figsize_in = (w_mm / 25.4, h_mm / 25.4)

    fig, axes = plt.subplots(nrows, ncols, figsize=figsize_in, dpi=dpi, constrained_layout=True)
    axes_flat = list(np.atleast_1d(axes).ravel())

    elements: dict = {}
    source_index: dict = {}
    plotted_rows: list[dict] = []
    source_files_meta: dict[str, str] = {}

    try:
        for idx, panel in enumerate(panels):
            _draw_panel(
                axes_flat[idx], panel, idx, source_root, style,
                elements, source_index, plotted_rows, source_files_meta, warnings, n_panels,
            )
        for unused in axes_flat[n_panels:]:
            unused.set_visible(False)
        if spec.get("title"):
            fig.suptitle(spec["title"], fontsize=float(style["title_size_pt"]) + 1.0, fontweight="bold")

        out_dir.mkdir(parents=True, exist_ok=True)
        svg_path = out_dir / "figure.svg"
        png_path = out_dir / "figure.png"
        pdf_path = out_dir / "figure.pdf"
        fig.savefig(str(svg_path), format="svg", transparent=transparent)
        fig.savefig(str(png_path), format="png", dpi=dpi, transparent=transparent)
        fig.savefig(str(pdf_path), format="pdf", dpi=dpi, transparent=transparent)
    except Exception as exc:
        plt.close(fig)
        return _fail_early(out_dir, spec, str(exc))
    finally:
        plt.close(fig)

    # Write plotted_data.csv
    csv_path = out_dir / "plotted_data.csv"
    fieldnames = ["panel", "element_id", "series", "x", "value", "err_low", "err_high", "n", "source_file", "source_rows"]
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(plotted_rows)

    # Write bidirectional element_source_map.json
    map_path = out_dir / "element_source_map.json"
    save_json(map_path, {
        "schema_version": "z02-bidirectional-source-map/v1",
        "case_id": spec.get("case_id"),
        "source_files": {k: {"sha256": v} for k, v in source_files_meta.items()},
        "elements": elements,
        "source_index": source_index,
    })

    _write_reproduce_script(out_dir, spec_path.name, preset_name, dpi, source_files_meta)

    from PIL import Image
    with Image.open(str(png_path)) as im:
        png_size = [im.width, im.height]
        png_dpi = im.info.get("dpi")

    manifest = {
        "schema_version": "z02-build-manifest/v1",
        "case_id": spec.get("case_id"),
        "status": "completed",
        "mode": "chart",
        "preset": preset_name,
        "dpi": dpi,
        "transparent": transparent,
        "fonts": font_info,
        "warnings": warnings,
        "created_at": utc_now(),
        "artifacts": {
            "svg": {"path": "figure.svg", "bytes": svg_path.stat().st_size, "sha256": sha256_file(svg_path)},
            "png": {"path": "figure.png", "bytes": png_path.stat().st_size, "sha256": sha256_file(png_path), "pixels": png_size, "dpi": png_dpi},
            "pdf": {"path": "figure.pdf", "bytes": pdf_path.stat().st_size, "sha256": sha256_file(pdf_path)},
            "plotted_data": {"path": "plotted_data.csv", "bytes": csv_path.stat().st_size, "sha256": sha256_file(csv_path)},
            "element_source_map": {"path": "element_source_map.json", "bytes": map_path.stat().st_size, "sha256": sha256_file(map_path)},
        },
        "element_count": len(elements),
        "source_index_keys": len(source_index),
    }
    save_json(out_dir / "build_manifest.json", manifest)
    print(f"Built figure.svg/png/pdf ({png_size[0]}x{png_size[1]} @ {dpi} dpi), mapped {len(elements)} elements <-> {len(source_index)} source cells.")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True, help="Path to chart_spec.json")
    parser.add_argument("--source-root", required=True, help="Input directory containing relative data_file paths")
    parser.add_argument("--out", required=True, help="Output directory (e.g. /app/output)")
    parser.add_argument("--preset", help="Override journal preset name")
    parser.add_argument("--dpi", type=int, help="Override export DPI")
    args = parser.parse_args(argv)
    return build_figure(Path(args.spec), Path(args.source_root), Path(args.out), args.preset, args.dpi)


if __name__ == "__main__":
    sys.exit(main())
