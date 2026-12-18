# QuaDapt Dashboard

A **standalone**, static dashboard to explore dataset characteristics and (later) QuaDapt
experiment results. QuaDapt is a concept-drift quantification framework built on the CDT/HDy
method (One-vs-Rest, n binary detectors). This repo is the **dashboard only**.

## Repo boundary (important)

- This is a **separate repo** from the QuaDapt experimental codebase. The experimental repo
  is **not** a dependency and must **not** be imported, vendored, or modified. Do not assume
  its files are present.
- This dashboard is **self-contained**. It consumes data **artifacts** (a `datasets.json`
  and, later, result CSVs) that are produced from the experiments and copied into this repo
  (e.g. under `public/data/`). It does not run experiments or import experiment code.
- Any Python needed to turn raw dataset files or experiment outputs into `datasets.json`
  lives **here**, in this repo (e.g. `scripts/`), reading its inputs by path. Nothing new
  gets added to the experimental repo.

## Architecture (decided — do not re-litigate without asking)

- **Data prep: Python.** A script in this repo computes the dataset descriptors with pandas
  and writes a static `datasets.json`. No computation happens in the browser.
- **UI layer: React, built with Vite**, exported as a **static bundle** (`npm run build` →
  `dist/`). No backend, no runtime Node server. Node is a build-time dependency only.
- **Data flow:**
  - Datasets tab ← a single `datasets.json` (committed under `public/data/`).
  - Results tab ← per-experiment JSON artifacts under `public/data/results/<experiment>/`,
    precomputed from the raw run CSVs by `scripts/generate_results.py`. Runs are declared
    in that script's `EXPERIMENTS` list and indexed by `public/data/results/experiments.json`;
    the tab's experiment switcher picks which run feeds it.
  - Score distributions card (per dataset, inside the Results tab) ← runs that dump raw
    classifier scores also get `results/<experiment>/scores/<id>/training.json` plus one
    `batch_<k>.json` per shipped test batch (KDE curves precomputed by
    `scripts/score_distributions.py`, capped at `SCORE_BATCH_LIMIT` except for the datasets listed in
    `generate_results.py`'s `SCORE_ALL_BATCHES`, which ship every batch); the manifest entry
    carries a `scores` block and the card only renders when it is present.
    Runs with a `reshape_trace.csv` (gamma variants) also get each batch's gamma-picked
    reference, rebuilt from the detector's training scores (`reshaped.gamma` per OvR model,
    `scores.picks` in the manifest) — the card then shows a Syn / Gamma switch in test view.
  - Detector-gated runs (`"detectors": [...]` on the `EXPERIMENTS` entry, e.g. `ours_cdt_ibdd`,
    whose `<base>_cdt` / `<base>_ibdd` methods use `_syn` on drift and the base otherwise):
    each `<id>.json` also carries `variantBoxes` (method × classic/cdt/ibdd/syn AE box stats,
    all classes + per class) and `detectors` (CDT/IBDD calibration vs. test histograms,
    thresholds, per-batch drift flags — `scripts/drift_detectors.py`). The `detectors` field
    is copied to `experiments.json`, and the UI then switches every chart to the
    classic/cdt/ibdd/syn palette (royalblue/seagreen/darkorange/crimson, via
    `PaletteContext`). Runs with reshaped `<base>_gamma` / `<base>_gamma1` methods (e.g.
    `all_variants`) add `gamma` (mediumpurple) and `gamma1` (rebeccapurple) variants to the
    boxes and the palette; runs with `<base>_rec` methods (the `recommender` run) add `rec`
    (darkturquoise, labelled QuaDapt_rec), `<base>_det` methods (QuaDapt_Detector gated on
    IBDD, also in `recommender`) add `det` (gold, labelled QuaDapt_Detector (IBDD)), and
    `<base>_detcdt` methods (the same QuaDapt_Detector gated per class on CDT, `recommender`)
    add `detcdt` (hotpink, labelled QuaDapt_Detector (CDT)). A detector listed in `detectors`
    without its own `<base>_<detector>` family (CDT in `recommender`, which only gates
    `_detcdt`) gets its detector card but no QuaDapt_<detector> legend entry; the detector
    card and the per-batch verdict name the families each detector gates.
  - A Parquet run can carry **parts**: a later run converted into the same folder as
    `<table>/<dataset>+<part>.parquet` + `_manifest/<dataset>+<part>.json` (the `_det` methods
    are the `+det` part of the recommender run, `_detcdt` the `+detcdt` part, which also
    brings the CDT `detector_trace` / `detector_reference` rows). `run_source.py` reads each dataset together
    with its parts; a part flagged `empty` (dataset too small for IBDD) is skipped.
  - Runs flagged `"topline": True` get synthesized `<base>_topline` oracles (dashboard-only,
    never written back to the experiment repo): per class, whichever of the training scores
    (`<base>`), `_syn`, `_gamma` and `_gamma1` the run has with the lowest mean per-class AE
    (`topline_candidates` / `synthesize_topline`); each topline's `pick` names the winners.
  - General page method ranking + mean-AE cards use `general.json`'s `methodPool` (the
    datasets every method ran on, e.g. 56/59 in `recommender` since `_ibdd`/`_det` skip
    iris/wine/zoo) so partial-coverage methods show and compare like-for-like; the field is
    absent when every method covers every dataset.
  - Raw runs are CSV dumps or their Parquet conversion (`<run>_parquet/` with `_manifest/`;
    future runs are Parquet only). All three scripts read them through
    `scripts/run_source.py` (pandas + pyarrow, no import from the experiment repo), and the
    same run must generate byte-identical JSON in either format. An `EXPERIMENTS` entry may
    list `"dirs": [...]` (one experiment split across machines); a dataset in two of its
    folders is an error. When some of those folders aren't on this machine, their datasets
    are carried over from the last build in `results/generated/<experiment>/` (records
    rebuilt from `manifest.json` / `general.json` / `<id>.json`), so a new dataset can join
    the run without the rest; `--force` drops them. On a fresh checkout, seed
    `results/generated/` from `public/data/results/` first (`cp -rp`, mtimes kept).
  - Raw run folders under `results/` may be junctions into the experiment repo's `results/`
    (only ever read); the experiment repo's `results/ovr_results2` is in turn a junction
    into this repo's copy, so don't delete `results/ovr_results2` here.
- **Update model:** regenerate/drop in a new artifact → rebuild. Static output hosts
  anywhere (e.g. GitHub Pages). `generate_results.py` builds incrementally: per-dataset
  fingerprints in `results/cache/<experiment>/` (`scripts/results_cache.py`) mean only
  new/changed datasets are recomputed, while `manifest.json` / `general.json` are always
  rebuilt from every dataset; `--force` rebuilds all, `--dataset <id>` one.
  `copy-results.mjs` likewise copies only changed files.

## Non-negotiable conventions

- **Component-wise, never repeated divs.** Every repeated block in the sketch
  (dropdown options, class-bar segments, class legend, feature-stat rows) MUST be a
  component rendered by mapping over data. If you're about to paste a near-identical `<div>`
  twice, make it a component instead.
- **Reuse two primitives everywhere:** a `<Card>` shell (icon + title + subtitle + body)
  and a `<Stat>` (label-over-big-number). Most cards are compositions of these.
- **The sketch in `docs/Dataset_Tab.reference.html` is the source of truth for visual
  design.** Port its CSS almost verbatim. Do not restyle or "improve" the aesthetic.
- **Datasets tab is a static reference catalog.** Generic descriptors only. Do NOT add
  concept-aware or OvR-specific views here (that was explicitly scoped out).
- No CSS framework unless asked. The sketch uses hand-written CSS + CSS variables; keep that.

## Descriptors shown on the Datasets tab

Size & shape (instances, features, rows:cols) · Feature composition (numeric / categorical /
binary / constant) · Data quality (missing, duplicates, malformed) · Redundancy (avg
pairwise |r|, count of highly-correlated pairs) · Class structure (n classes, per-class
count + %, normalized entropy, Gini, imbalance ratio) · Feature statistics (per feature:
min, max, mean, std, skew, range bar).

## Component tree (target)

```
App
├── TabNav                     # Datasets | Results (future)
└── DatasetTab
    ├── DatasetSelector        # pill + dropdown
    │   └── DatasetOption ×N   # mapped from dataset list
    └── CardGrid
        ├── Card               # reusable shell
        ├── Stat               # reusable label + big number
        ├── SizeShape
        ├── FeatureComposition
        ├── DataQuality
        ├── Redundancy
        ├── ClassStructure
        │   ├── ClassBar    → ClassSegment ×N     # mapped
        │   └── ClassLegend → ClassLegendItem ×N  # same class array
        └── FeatureStats
            └── FeatureRow ×N                      # mapped
```

## Getting started

See `docs/SPEC.md` for the full brief, the `datasets.json` shape, and the build plan.
Suggested first step: scaffold Vite + React, port the sketch's CSS, build `<Card>` and
`<Stat>`, then the `DatasetSelector`, then wire one dataset from a sample `datasets.json`.
