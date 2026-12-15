# Pathway Specification & Biological Grammar Reference

## `pathway_spec.json` Schema (`scripts/pathway_engine.py`)

```json
{
  "case_id": "CASE_ID",
  "title": "Descriptive Pathway Title",
  "sources": [
    {"id": "paper1", "file": "notes.txt", "locator": "Section 2.1, p.3"}
  ],
  "entities": [
    {
      "id": "EGFR",
      "label": "EGFR",
      "type": "receptor",
      "compartment": "plasma_membrane",
      "canonical_id": "UniProt:P00533",
      "ptm": "Tyr1068-P",
      "data_value": 1.8,
      "source_ref": "paper1",
      "locator": "Fig 1A"
    }
  ],
  "interactions": [
    {
      "id": "egfr_akt",
      "source": "EGFR",
      "target": "AKT1",
      "type": "phosphorylation",
      "confidence": 0.9,
      "feedback": false,
      "label": "Ser473",
      "source_ref": "paper1",
      "locator": "Fig 1B"
    }
  ]
}
```

## Supported Controlled Vocabularies (`presets/bio_symbols.json`)

- **Compartments** (rendered top-to-bottom): `extracellular`, `plasma_membrane` (lipid bilayer), `cytoplasm`, `organelle`, `mitochondria`, `nucleus`.
- **Entity types**: `gene` (italicized rectangle), `protein` (upright pill), `receptor` (transmembrane rounded box), `complex` (double-bordered pill), `small_molecule` (diamond), `process` (banner), `cell` (ellipse).
- **Interaction types**: `activation`, `inhibition` (T-bar), `phosphorylation` (`P` badge), `ubiquitination` (`Ub` badge), `binding` (dual-circle), `translocation` (dashed arrow), `transcription` (`TX` badge), `uncertain` (`?` hollow arrow).
- **Data value color ramp**: `data_value < -0.5` -> downregulated `#56B4E9`, `[-0.5, 0.5]` -> `#E5E7EB`, `> 0.5` -> upregulated `#E69F00`.
