#!/usr/bin/env python3
"""Deterministic input profiler and contract checklist extractor."""
from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path

from common_io import (
    load_json,
    load_table_rows,
    read_pdf_excerpt,
    save_json,
    sha256_file,
    try_float,
    utc_now,
)

UNIT_RE = re.compile(r"\(([^()]{1,24})\)|\[([^\[\]]{1,24})\]")


def profile_table(path: Path, rel_path: str) -> dict:
    info: dict = {
        "file": rel_path,
        "sha256": sha256_file(path),
        "bytes": path.stat().st_size,
        "kind": "table",
        "format": path.suffix.lower().lstrip("."),
    }
    try:
        headers, rows = load_table_rows(path)
    except Exception as exc:
        info["error"] = str(exc)
        return info

    info["row_count"] = len(rows)
    info["columns"] = []
    categorical_cols = []
    anomalies = []

    for col in headers:
        raw_vals = [str(r.get(col, "")).strip() for r in rows]
        non_empty = [v for v in raw_vals if v != ""]
        num_vals = [try_float(r.get(col, "")) for r in rows]
        valid_nums = [v for v in num_vals if v is not None]
        missing_count = len(rows) - (len(valid_nums) if len(valid_nums) > len(non_empty) * 0.5 else len(non_empty))

        unit_match = UNIT_RE.search(col)
        inferred_unit = (unit_match.group(1) or unit_match.group(2)) if unit_match else None

        col_entry: dict = {
            "name": col,
            "inferred_unit": inferred_unit,
            "missing_or_nan": max(0, missing_count),
            "numeric_count": len(valid_nums),
            "non_empty_count": len(non_empty),
        }
        if len(valid_nums) >= max(1, int(0.6 * max(len(non_empty), 1))):
            col_entry["dtype"] = "numeric"
            col_entry["min"] = min(valid_nums)
            col_entry["max"] = max(valid_nums)
            pos = [abs(v) for v in valid_nums if abs(v) > 0]
            if pos and max(pos) / min(pos) >= 1000.0:
                anomalies.append({
                    "type": "large_magnitude_span",
                    "column": col,
                    "ratio": round(max(pos) / min(pos), 2),
                    "hint": "Check units or consider log scale axis.",
                })
        else:
            col_entry["dtype"] = "categorical"
            uniq = list(dict.fromkeys(non_empty))
            col_entry["unique_count"] = len(uniq)
            col_entry["sample_values"] = uniq[:12]
            if 1 <= len(uniq) <= max(20, len(rows) // 2):
                categorical_cols.append(col)
        if missing_count > 0:
            anomalies.append({
                "type": "missing_or_nan_values",
                "column": col,
                "count": missing_count,
            })
        info["columns"].append(col_entry)

    # Detect duplicate group keys (indicates either replicates requiring explicit aggregation or potential double rows)
    if categorical_cols and rows:
        key_cols = categorical_cols[:2]
        seen_counts: dict[tuple[str, ...], int] = {}
        for r in rows:
            key = tuple(str(r.get(k, "")).strip() for k in key_cols)
            seen_counts[key] = seen_counts.get(key, 0) + 1
        dup_keys = { "|".join(k): c for k, c in seen_counts.items() if c > 1 }
        if dup_keys:
            info["duplicate_group_keys"] = {
                "key_columns": key_cols,
                "multiplicity_sample": dict(list(dup_keys.items())[:10]),
                "note": "Multiple rows share identical category keys; specify aggregate ('mean'/'median'/'sum') or 'none' explicitly in chart_spec.json.",
            }
    n_candidates = [c for c in headers if c.lower() in ("n", "sample_size", "n_samples", "count") or c.lower().startswith("n_")]
    if n_candidates:
        info["explicit_sample_size_columns"] = n_candidates
    info["anomalies"] = anomalies
    return info


def extract_contract(input_dir: Path) -> dict:
    case_path = input_dir / "case.json"
    task_path = input_dir / "task.md"
    checklist: dict = {
        "case_json_present": case_path.is_file(),
        "task_md_present": task_path.is_file(),
        "case_id": None,
        "output_root": "/app/output",
        "required_contract_fields": [],
        "required_paths": [],
        "raw_output_contract": None,
    }
    if case_path.is_file():
        case_data = load_json(case_path)
        checklist["case_id"] = case_data.get("case_id") or case_data.get("id")
        if isinstance(case_data.get("output_root"), str):
            checklist["output_root"] = case_data["output_root"]
        contract = case_data.get("output_contract")
        checklist["raw_output_contract"] = contract
        if isinstance(contract, dict):
            req_fields = contract.get("required_fields") or contract.get("result_fields") or []
            if isinstance(req_fields, list):
                checklist["required_contract_fields"] = req_fields
            elif isinstance(contract.get("properties"), dict):
                checklist["required_contract_fields"] = list(contract["properties"].keys())
            req_files = contract.get("required_files") or contract.get("artifacts") or []
            if isinstance(req_files, list):
                checklist["required_paths"] = req_files
    return checklist


def profile_directory(input_dir: Path, work_dir: Path) -> tuple[dict, dict]:
    if not input_dir.is_dir():
        raise FileNotFoundError(f"Input directory not found: {input_dir}")
    work_dir.mkdir(parents=True, exist_ok=True)

    files_profile = []
    svg_files = []
    pdf_files = []
    table_files = []

    for path in sorted(p for p in input_dir.rglob("*") if p.is_file()):
        rel = str(path.relative_to(input_dir))
        suffix = path.suffix.lower()
        if suffix in (".csv", ".tsv", ".xlsx", ".json") and path.name != "case.json":
            if suffix == ".json":
                # Include JSON tables or metadata concisely
                entry = {"file": rel, "sha256": sha256_file(path), "bytes": path.stat().st_size, "kind": "json"}
                try:
                    prof = profile_table(path, rel)
                    if "row_count" in prof:
                        entry = prof
                        table_files.append(rel)
                except Exception:
                    pass
                files_profile.append(entry)
            else:
                prof = profile_table(path, rel)
                files_profile.append(prof)
                table_files.append(rel)
        elif suffix == ".svg":
            svg_files.append(rel)
            files_profile.append({"file": rel, "sha256": sha256_file(path), "bytes": path.stat().st_size, "kind": "svg"})
        elif suffix == ".pdf":
            pdf_files.append(rel)
            excerpt = read_pdf_excerpt(path)
            files_profile.append({"file": rel, "sha256": sha256_file(path), "bytes": path.stat().st_size, "kind": "pdf", "pdf": excerpt})
        else:
            files_profile.append({"file": rel, "sha256": sha256_file(path), "bytes": path.stat().st_size, "kind": suffix.lstrip(".") or "other"})

    checklist = extract_contract(input_dir)
    profile = {
        "schema_version": "z02-data-profile/v1",
        "created_at": utc_now(),
        "input_dir": str(input_dir.resolve()),
        "case_id": checklist.get("case_id"),
        "summary": {
            "total_files": len(files_profile),
            "table_files": table_files,
            "svg_files": svg_files,
            "pdf_files": pdf_files,
        },
        "files": files_profile,
    }
    save_json(work_dir / "data_profile.json", profile)
    save_json(work_dir / "contract_checklist.json", checklist)
    return profile, checklist


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Input directory (e.g. /input)")
    parser.add_argument("--work", required=True, help="Working directory (e.g. /app/work)")
    args = parser.parse_args(argv)
    profile, checklist = profile_directory(Path(args.input), Path(args.work))
    print(f"Profiled {profile['summary']['total_files']} files; tables={profile['summary']['table_files']}, svgs={profile['summary']['svg_files']}; case_id={checklist.get('case_id')}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"data_profiler.py error: {exc}", file=sys.stderr)
        sys.exit(2)
