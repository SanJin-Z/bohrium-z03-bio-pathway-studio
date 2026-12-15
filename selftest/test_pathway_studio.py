#!/usr/bin/env python3
"""Isolated end-to-end test suite for Biological Mechanism & Pathway Studio (Z03)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

SKILL_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"


def _save_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


class PathwayStudioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="z03-pathway-test-"))
        self.inp = self.tmp / "input"
        self.work = self.tmp / "work"
        self.out = self.tmp / "output"
        self.inp.mkdir()
        self.work.mkdir()
        self.out.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_script(self, script_name: str, args: list[str], expected: int = 0):
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run([sys.executable, str(SCRIPTS_DIR / script_name)] + args,
                              capture_output=True, text=True, env=env)
        if proc.returncode != expected:
            self.fail(f"{script_name} exited {proc.returncode}, expected {expected}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return proc

    def test_01_pathway_compartments_polarity_data_audit_finalize(self):
        shutil.copy2(SKILL_ROOT / "examples" / "minimal_example" / "pathway_note.txt", self.inp / "pathway_note.txt")
        shutil.copy2(SKILL_ROOT / "examples" / "minimal_example" / "pathway_spec.json", self.work / "pathway_spec.json")
        _save_json(self.inp / "case.json", {
            "case_id": "Z03-DEMO",
            "output_contract": {"required_fields": ["case_id", "figure_svg", "figure_png", "figure_pdf", "source_map", "audit_report"]},
        })
        self.run_script("pathway_engine.py", ["--spec", str(self.work / "pathway_spec.json"), "--source-root", str(self.inp), "--out", str(self.out), "--dpi", "150"])
        self.run_script("svg_studio.py", ["audit", "--out", str(self.out), "--source-root", str(self.inp)])
        audit = _load_json(self.out / "audit_report.json")
        self.assertTrue(audit["all_pass"], audit)
        self.assertTrue(audit["checks"]["domain_svg_traceability"]["pass"])
        svg_txt = (self.out / "figure.svg").read_text(encoding="utf-8")
        self.assertIn("comp_plasma_membrane", svg_txt)
        self.assertIn('font-style="italic"', svg_txt)  # gene SOD2 italicized
        self.assertIn("Data Value:", svg_txt)          # synchronized expression legend
        _save_json(self.work / "draft.json", {"manual_confirmation": {"status": "performed", "method": "selftest", "notes": "Checked pathway"}})
        self.run_script("svg_editor.py" if False else "svg_studio.py", ["finalize", "--case", str(self.inp / "case.json"), "--draft", str(self.work / "draft.json"), "--out", str(self.out)])
        res = _load_json(self.out / "result.json")
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["source_map"], "pathway_source_map.json")

    def test_02_invalid_edge_endpoint_or_type_rejected(self):
        (self.inp / "note.txt").write_text("evidence", encoding="utf-8")
        _save_json(self.work / "bad_endpoint.json", {
            "case_id": "E1", "sources": [{"id": "s1", "file": "note.txt", "locator": "line 1"}],
            "entities": [{"id": "A", "type": "protein", "compartment": "cytoplasm"}],
            "interactions": [{"source": "A", "target": "GHOST", "type": "activation"}],
        })
        self.run_script("pathway_engine.py", ["--spec", str(self.work / "bad_endpoint.json"), "--source-root", str(self.inp), "--out", str(self.out)], expected=2)

        _save_json(self.work / "bad_type.json", {
            "case_id": "E2", "sources": [{"id": "s1", "file": "note.txt", "locator": "line 1"}],
            "entities": [{"id": "A", "type": "protein", "compartment": "cytoplasm"}, {"id": "B", "type": "protein", "compartment": "nucleus"}],
            "interactions": [{"source": "A", "target": "B", "type": "magic_link"}],
        })
        self.run_script("pathway_engine.py", ["--spec", str(self.work / "bad_type.json"), "--source-root", str(self.inp), "--out", str(self.out)], expected=2)

    def test_03_source_path_escape_rejected(self):
        (self.tmp / "outside.txt").write_text("outside", encoding="utf-8")
        _save_json(self.work / "escape.json", {
            "case_id": "E3", "sources": [{"id": "s1", "file": "../outside.txt", "locator": "line 1"}],
            "entities": [{"id": "A", "type": "protein", "compartment": "cytoplasm"}],
            "interactions": [],
        })
        self.run_script("pathway_engine.py", ["--spec", str(self.work / "escape.json"), "--source-root", str(self.inp), "--out", str(self.out)], expected=2)

    def test_04_chart_fallback_with_provenance(self):
        (self.inp / "expr.csv").write_text("gene,cond,log2fc\nSOD2,Ctrl,0.1\nSOD2,Ctrl,0.2\nSOD2,EGF,1.8\nSOD2,EGF,2.0\n", encoding="utf-8")
        _save_json(self.work / "cspec.json", {
            "case_id": "Z03-CHART", "preset": "nature_single",
            "panels": [{"id": "A", "type": "grouped_bar", "data_file": "expr.csv", "x": "gene", "y": "log2fc", "hue": "cond", "aggregate": "mean", "error_bar": "sd"}],
        })
        self.run_script("chart_engine.py", ["--spec", str(self.work / "cspec.json"), "--source-root", str(self.inp), "--out", str(self.out), "--dpi", "150"])
        self.run_script("svg_studio.py", ["audit", "--out", str(self.out), "--source-root", str(self.inp)])
        self.assertTrue(_load_json(self.out / "audit_report.json")["all_pass"])

    def test_05_svg_edit_preserves_nontarget(self):
        (self.inp / "p.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100" width="200" height="100">\n'
            '  <rect id="r1" x="10" y="10" width="60" height="30" fill="#DBEAFE"/>\n'
            '  <text id="t1" x="20" y="30" font-size="10">OLD_PROTEIN</text>\n'
            '  <text id="keep" x="20" y="80" font-size="10">Nucleus</text>\n</svg>\n',
            encoding="utf-8",
        )
        _save_json(self.work / "plan.json", {"case_id": "Z03-EDIT", "operations": [{"op": "set_text", "id": "t1", "value": "PI3K", "reason": "Fix label"}]})
        self.run_script("svg_studio.py", ["edit", "--source", str(self.inp / "p.svg"), "--plan", str(self.work / "plan.json"), "--out", str(self.out), "--dpi", "150"])
        self.run_script("svg_studio.py", ["audit", "--out", str(self.out)])
        txt = (self.out / "figure.svg").read_text(encoding="utf-8")
        self.assertIn("PI3K", txt)
        self.assertIn("Nucleus", txt)

    def test_06_adopt_figure03_custom_svg(self):
        (self.inp / "bio_ref.txt").write_text("Primary biological ref", encoding="utf-8")
        (self.work / "fig03.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 120" width="260" height="120">\n'
            '  <ellipse id="mito" cx="130" cy="60" rx="80" ry="35" fill="#FFF1F2" stroke="#FDA4AF"/>\n'
            '  <text id="lbl" x="130" y="64" text-anchor="middle" font-size="12">Mitochondria</text>\n</svg>\n',
            encoding="utf-8",
        )
        _save_json(self.work / "sm.json", {"sources": [{"id": "b1", "file": "bio_ref.txt", "locator": "Fig 3"}]})
        self.run_script("svg_studio.py", ["adopt", "--svg", str(self.work / "fig03.svg"), "--case-id", "Z03-ADOPT", "--source-map", str(self.work / "sm.json"), "--source-root", str(self.inp), "--out", str(self.out), "--dpi", "150"])
        self.run_script("svg_studio.py", ["audit", "--out", str(self.out)])
        self.assertEqual(len(_load_json(self.out / "source_map.json")["sources"][0]["sha256"]), 64)

    def test_07_profiler_and_hygiene(self):
        (self.inp / "m.txt").write_text("pathway note", encoding="utf-8")
        self.run_script("data_profiler.py", ["--input", str(self.inp), "--work", str(self.work)])
        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(skill_md.startswith("---\nname: biological-mechanism-pathway-studio\n"))
        files = [p for p in SKILL_ROOT.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
        self.assertLessEqual(len(files), 50)
        for p in files:
            self.assertFalse(p.is_symlink())
            self.assertNotIn(b"\x00", p.read_bytes())
            p.read_bytes().decode("utf-8")


if __name__ == "__main__":
    unittest.main(verbosity=2)
