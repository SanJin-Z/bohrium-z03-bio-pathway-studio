---
name: biological-mechanism-pathway-studio
description: "Create, audit, and edit source-bound biological mechanism and signaling pathway diagrams (compartments, transmembrane receptors, activation/inhibition/PTM/binding/translocation/feedback arrows, data encoding, synchronized legends) plus custom SVG adoption, data charting, and contract-complete result.json delivery."
---

# Biological Mechanism & Pathway Studio

Turn biological mechanism text, entity/interaction tables, and primary literature into accurate, layered, source-grounded pathway figures with editable `figure.svg`, verified `figure.png`/`figure.pdf`, full `pathway_source_map.json`, and complete `/app/output/result.json`.

> Default paths: `SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"`. Always read `/input/case.json`, `/input/task.md`, and real source files under `/input`. Never fabricate pathways or quantitative values.

## Quick Decision Tree

1. **Profile inputs & contract (~30s)**:
   ```bash
   mkdir -p /app/work /app/output
   python3 "$SKILL_DIR/scripts/data_profiler.py" --input /input --work /app/work
   ```
   Extract `case_id`, `output_root`, `output_contract`, source tables/PDFs/notes, and existing SVGs.

2. **Choose primary production path**:
   - **Path A — Structured Biological Mechanism / Signaling Pathway**:
     Author `/app/work/pathway_spec.json` (see [references/pathway-spec-and-rules.md](references/pathway-spec-and-rules.md)) specifying `entities` (with canonical `type`, `compartment`, optional `canonical_id`, `data_value`, `ptm`, `source_ref`/`locator`) and `interactions` (with explicit `type`, polarity, `confidence`, `feedback`, `source_ref`/`locator`):
     ```bash
     python3 "$SKILL_DIR/scripts/pathway_engine.py" \
       --spec /app/work/pathway_spec.json --source-root /input \
       --out /app/output --dpi 300
     ```
   - **Path B — Bespoke Biological Figure (`figure03` / multi-panel mechanism illustration)**:
     When complex anatomical silhouettes or bespoke figure geometry exceed box-and-arrow diagrams, write a layered SVG in `/app/work/custom_figure.svg` (explicit `viewBox`, compartment layers, `<text>` labels, biological vector shapes, activation triangles vs inhibition T-bars) + `/app/work/source_map.json` citing primary biological sources (`file` + `locator`), and validate:
     ```bash
     python3 "$SKILL_DIR/scripts/svg_studio.py" adopt \
       --svg /app/work/custom_figure.svg --case-id "<CASE_ID>" \
       --source-map /app/work/source_map.json --source-root /input \
       --change-log /app/work/change_log.json --out /app/output --dpi 300
     ```
   - **Path C — Quantitative Biological Data Chart (when case specifies tabular plot)**:
     ```bash
     python3 "$SKILL_DIR/scripts/chart_engine.py" \
       --spec /app/work/chart_spec.json --source-root /input --out /app/output --dpi 300
     ```
   - **Path D — Source-Preserving Edit of Existing Pathway SVG**:
     ```bash
     python3 "$SKILL_DIR/scripts/svg_studio.py" edit \
       --source /input/<source.svg> --plan /app/work/edit_plan.json --out /app/output --dpi 300
     ```

3. **Run 6-checkpoint independent audit**:
   ```bash
   python3 "$SKILL_DIR/scripts/svg_studio.py" audit --out /app/output --source-root /input
   ```
   Verifies live editable SVG `<text>` & vectors, PNG/PDF read-back, same-batch SHA-256 integrity, and 100% SVG DOM `id` coverage for all documented entities & interactions.

4. **Visual scientific review (mandatory before `completed`)**:
   Open `/app/output/figure.png`. Verify:
   - Compartments flow logically (`Extracellular → Plasma Membrane → Cytoplasm → Nucleus`) with transmembrane receptors spanning the membrane;
   - Every activation (`▲`), inhibition (`⊥`), phosphorylation (`P`), translocation (dashed arrow), and binding (`○—○`) matches source evidence;
   - Gene symbols vs proteins (italic vs upright) and canonical IDs match input sources;
   - Legend matches drawn arrows and `data_value` colors cleanly without clipped text.
   Save `/app/work/result_draft.json` with `"manual_confirmation": {"status": "performed", "method": "visual_png_inspection", "notes": "..."}` (or `"not_performed"` honestly if viewing is unavailable).

5. **Finalize contract `result.json`**:
   ```bash
   python3 "$SKILL_DIR/scripts/svg_studio.py" finalize \
     --case /input/case.json --draft /app/work/result_draft.json --out /app/output
   ```

## Hard Biological Rules

- **Strict entity & polarity fidelity**: Never convert uncertain association or binding into causal activation; never omit an interaction direction (`pathway_engine.py` exits `2` on undefined endpoints or invalid `type`).
- **Source verification**: Every file cited in `sources` is SHA-256 checked inside `--source-root`; missing files or `../` escapes halt with exit code `2`.
- **Budget discipline (64 requests / 900s)**: Profile & build first audited pathway SVG within ~400s, inspect PNG, fix any crowding/polarity defect, and finalize cleanly before 800s.

## Minimal Synthetic Interface Example

Synthetic demo under `examples/minimal_example/` (not an official case):

```bash
python3 scripts/pathway_engine.py \
  --spec examples/minimal_example/pathway_spec.json \
  --source-root examples/minimal_example \
  --out /tmp/z03-demo --dpi 150
python3 scripts/svg_studio.py audit --out /tmp/z03-demo --source-root examples/minimal_example
```
