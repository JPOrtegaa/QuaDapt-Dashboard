"""
Generate the Results-tab data artifacts for the QuaDapt Dashboard.

Scans every experiment run listed in EXPERIMENTS (raw QuaDapt outputs copied
into results/<run>/ but not committed — see .gitignore) and, for every dataset
in every run, computes:

  * per-sample absolute error (AE), from the *_p_normalized columns against
    the *_real (true prevalence) columns — mean absolute error across classes
  * per-method ranking (mean AE, IQR) — ranks kept both with and without toplines;
    each method also carries its median AE across batches (the per-dataset
    Method ranking card sorts and draws by it)
  * per-method, per-class mean AE (for the "mean AE by class" heatmap)
  * base -> *_syn family pairs (delta mean AE, win-rate, paired per-batch AE)
  * <base>_topline oracle methods (runs flagged "topline" only): per class,
    the score source (training / *_syn / *_gamma / *_gamma1) with the lowest
    mean per-class AE — an upper bound on a per-class choice of reference
    distribution, kept out of families/best-method stats
  * per-batch prevalence shift (total-variation distance from the dataset's
    global class prior)
  * calibration points (true vs. estimated prevalence) for a bounded set of
    methods (the base/*_syn family members, their toplines, plus the single
    best method)

  * score-distribution curves (runs that dump raw classifier scores next to
    the results CSV — see scripts/score_distributions.py): training curves per
    detector plus the first few test batches with QuaDapt's selected synthetic
    scores, under scores/<id>/, flagged as `scores` on the manifest entry

  * detector-gated runs only ("detectors" on the EXPERIMENTS entry): per-batch
    AE box stats per base method x classic/cdt/ibdd/syn/gamma/gamma1/rec/det/detcdt variant (all classes
    and per class), and the drift detectors' calibration distances, test
    statistics and per-batch flags (see scripts/drift_detectors.py)

Output, per experiment: one JSON per dataset under
results/generated/<experiment>/<id>.json, plus that experiment's manifest.json
and general.json. A results/generated/experiments.json indexes the runs and
drives the Results-tab experiment switcher. scripts/copy-results.mjs copies the
whole tree into public/data/results/ so Vite serves it statically.

Raw runs are read through scripts/run_source.py, so a run folder can be ovr.py's
CSV dump or its Parquet conversion (<run>_parquet/, with a _manifest/ folder):
the artifacts are byte-identical either way.

Builds are incremental: a dataset whose raw files, settings and generator code
are unchanged since its last build is reused from results/cache/<experiment>/
instead of recomputed (see scripts/results_cache.py); manifest.json,
general.json and experiments.json are always rebuilt, from every dataset.

Usage:  python scripts/generate_results.py [experiment-id ...] [--force] [--dataset ID ...]
        (no ids = every experiment whose raw folder is present;
         --force = ignore the cache, recompute everything;
         --dataset = recompute that dataset id anyway, repeatable)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import time

import numpy as np
import pandas as pd

from drift_detectors import build_detectors
from results_cache import DatasetCache, dataset_fingerprint
from run_source import list_datasets
from score_distributions import write_score_distributions

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS_DIR = os.path.join(ROOT, "results")
OUT_DIR = os.path.join(ROOT, "results", "generated")
# Per-dataset build cache (results_cache.py); outside OUT_DIR so
# copy-results.mjs never ships it.
CACHE_DIR = os.path.join(ROOT, "results", "cache")

# Every experiment run the dashboard can show, newest first — this is also the
# order of the Results-tab switcher, whose default is the first entry.
#   dir    raw run folder under results/ (not committed): a CSV run, or a
#          Parquet one (<run>_parquet/ with a _manifest/ folder)
#   dirs   instead of dir: several folders holding one experiment between them
#          (e.g. a run split across machines); a dataset in two of them is an
#          error. Folders not present are warned about, and their datasets
#          kept as the last build left them (carried_records; --force drops them).
#   layout "grouped" -> <dir>/<source>/<dataset>/<dataset>_results.csv
#          "flat"    -> <dir>/<dataset>/<dataset>_results.csv, with the source
#                       resolved per dataset id through DATASET_SOURCE
#                       (Parquet runs are always flat)
#   topline synthesize <base>_topline methods (per class, the best of base,
#          its syn variant and its _gamma / _gamma1 reshapes — whichever the
#          run has); absent/False leaves the run as-is
#   detectors drift detectors that gate QuaDapt in this run (<base>_<detector>
#          quantifiers): adds the `variantBoxes` and `detectors` blocks per
#          dataset, and switches the UI to the classic/cdt/ibdd/syn/gamma palette
EXPERIMENTS = [
    {
        # One experiment run on two servers (no dataset on both), stored as
        # Parquet. IBDD is the only gating detector (no CDT); `_rec` methods are
        # QuaDapt with the recommender picking training / gamma1 / synthetic
        # scores per batch and detector; `_det` methods (QuaDapt_Detector, a
        # later run stored as each dataset's `+det` Parquet part) gate on IBDD
        # and pick gamma1 / synthetic on drift; `_detcdt` methods (the same
        # QuaDapt_Detector gated on CDT instead, part `+detcdt`) also bring a
        # CDT detector trace / reference, hence "cdt" in `detectors`: it shows
        # the CDT card only, the run has no `_cdt` methods. Later single-dataset runs with
        # the same config (horizontal_mix_11, subclass_shift,
        # reverse_horizontal_mix_11_matched; `_det` in the main table rather
        # than a part) land in the unsuffixed
        # ovr_results_recommender_parquet. Folders not on this machine keep
        # their datasets from the last build (carried_records).
        "id": "recommender",
        "name": "Recommender",
        "dirs": [
            "ovr_results_recommender_aedes_parquet",
            "ovr_results_recommender_sabethes_parquet",
            "ovr_results_recommender_parquet",
            # TODO: subclass_shift and reverse_horizontal_mix_11_matched — their
            # raw Parquet is only on the home PC, not on this machine. While this
            # folder is absent they are kept from the last build (so they still
            # carry the old base-vs-syn topline). Copy their Parquet (every table
            # + _manifest) into results/ovr_results_recommender_home_parquet/ and
            # run `generate_results.py recommender` to rebuild them.
            "ovr_results_recommender_home_parquet",
        ],
        "layout": "flat",
        "desc": (
            "All datasets but the 100-class plants, batch size 100 — classic, IBDD-gated, synthetic, "
            "gamma / gamma1-reshaped, recommender (_rec) and detector QuaDapt "
            "gated on IBDD (_det) or CDT (_detcdt)"
        ),
        "detectors": ["cdt", "ibdd"],
        "topline": True,
    },
    {
        # One folder for every dataset (the Ours run, with gamma1 merged in, plus
        # the remaining datasets); IBDD gating exists on the Ours datasets only.
        "id": "all_variants",
        "name": "All variants",
        "dir": "ovr_results_all_variants",
        "layout": "flat",
        "desc": (
            "All datasets, batch size 100 — classic, CDT-gated (IBDD on Ours), synthetic and "
            "gamma / gamma1-reshaped QuaDapt"
        ),
        "detectors": ["cdt", "ibdd"],
        "topline": True,
    },
    {
        "id": "ours_cdt_ibdd",
        "name": "Ours · CDT/IBDD gated",
        "dir": "ovr_results_cdt_ibdd_ours",
        "layout": "flat",
        "desc": "Ours datasets, batch size 100 — QuaDapt gated by the CDT / IBDD drift detectors",
        "detectors": ["cdt", "ibdd"],
        "topline": True,
    },
    {
        "id": "ovr_corrected",
        "name": "OvR corrected",
        "dir": "ovr_results_corrected",
        "layout": "flat",
        "desc": "Corrected One-vs-Rest run",
        "topline": True,
    },
    {
        "id": "topsoe_binrange",
        "name": "Topsoe bin-range",
        "dir": "ovr_results_corrected_topsoe_binrange",
        "layout": "flat",
        "desc": "Corrected One-vs-Rest run, Topsoe distance over the bin-range search",
        "topline": True,
    },
    {
        "id": "ovr_v2",
        "name": "OvR v2",
        "dir": "ovr_results2",
        "layout": "grouped",
        "desc": "Previous One-vs-Rest run",
    },
]

GROUP_SOURCE = {
    "kaggle": "kaggle",
    "uci": "uci",
    "quapy": "quapy",
    "openml": "openml",
    "ours": "ours",
    "schumacher_cdt": "schumacher",
}

# Flat runs carry no source folder, so the catalog source is pinned per dataset
# id (the slugified *_results.csv prefix). Unlisted ids fall back to "other".
DATASET_SOURCE = {
    # kaggle
    "cirrhosis": "kaggle",
    "customer_segmentation": "kaggle",
    "fashion_mnist": "kaggle",
    "healthcare": "kaggle",
    "iris": "kaggle",
    "music_genre": "kaggle",
    "predictive_maintenance": "kaggle",
    "star_classification": "kaggle",
    "student_performance_data": "kaggle",
    "zoo": "kaggle",
    # uci
    "uci_42123_article_influence": "uci",
    "wine": "uci",
    # quapy
    "academic_success": "quapy",
    "digits": "quapy",
    "dry_bean": "quapy",
    "letter": "quapy",
    "wine_quality": "quapy",
    # openml
    "dataset_313_spectrometer": "openml",
    "dataset_1457_amazon": "openml",
    "dataset_1491_one_hundred_plants_margin": "openml",
    "dataset_1492_one_hundred_plants_shape": "openml",
    "dataset_1493_one_hundred_plants_texture": "openml",
    "dataset_44478_amazon": "openml",
    "dataset_44479_amazon": "openml",
    "dataset_44480_amazon": "openml",
    "dataset_44481_amazon": "openml",
    "dataset_44482_amazon": "openml",
    "dataset_4552_bachchoralharmony": "openml",
    "fabert": "openml",
    "fars": "openml",
    "microaggregation2": "openml",
    # ours
    "avila": "ours",
    "chessgame": "ours",
    "covertype": "ours",
    "dermatology": "ours",
    "har": "ours",
    "land_use": "ours",
    "mfeat": "ours",
    "mfeat_icdm21": "ours",
    "mosquitoes": "ours",
    "nursery": "ours",
    "phishingurl": "ours",
    "satimage": "ours",
    "walking": "ours",
    # schumacher
    "bike_sharing_data": "schumacher",
    "blog_feedback_data": "schumacher",
    "concrete_data": "schumacher",
    "contraceptive_data": "schumacher",
    "diamonds_data": "schumacher",
    "drugs_data": "schumacher",
    "energy_data": "schumacher",
    "fifa19_data": "schumacher",
    "news_popularity_data": "schumacher",
    "skillcraft_data": "schumacher",
    "superconductor_data": "schumacher",
    "theorem_data": "schumacher",
    "turk_student_eval_data": "schumacher",
    "video_game_sales_data": "schumacher",
    "yeast_data": "schumacher",
    # synthetic
    "global_covariate_shift2": "synthetic",
    "horizontal_mix": "synthetic",
    "horizontal_mix_11": "synthetic",
    "label_shift_1_1": "synthetic",
    "label_shift_5_5": "synthetic",
    "subclass_shift": "synthetic",
    "reverse_horizontal_mix_11_matched": "synthetic",
}

# Nicer display names for the ids this script derives (folder / file-prefix
# based). Anything not listed here falls back to a naive title-cased humanize.
NAME_OVERRIDES = {
    "dataset_313_spectrometer": "Spectrometer",
    "dataset_4552_bachchoralharmony": "Bach Choral Harmony",
    "fars": "FARS",
    "iris": "Iris",
    "student_performance_data": "Student Performance",
    "cirrhosis": "Cirrhosis",
    "customer_segmentation": "Customer Segmentation",
    "fashion_mnist": "Fashion-MNIST",
    "healthcare": "Healthcare",
    "music_genre": "Music Genre",
    "predictive_maintenance": "Predictive Maintenance",
    "star_classification": "Star Classification",
    "zoo": "Zoo",
    "har": "HAR",
    "avila": "Avila",
    "chessgame": "Chess (King-Rook vs King)",
    "covertype": "Covertype",
    "dermatology": "Dermatology",
    "land_use": "Land Use",
    "mfeat": "Mfeat",
    "mfeat_icdm21": "Mfeat (ICDM'21)",
    "mosquitoes": "Mosquitoes",
    "nursery": "Nursery",
    "phishingurl": "Phishing URL",
    "satimage": "Satimage",
    "walking": "Walking",
    "wine": "Wine",
    "academic_success": "Academic Success",
    "digits": "Digits",
    "dry_bean": "Dry Bean",
    "letter": "Letter",
    "wine_quality": "Wine Quality",
    "fabert": "Fabert",
    "microaggregation2": "Microaggregation2",
    "bike_sharing_data": "Bike Sharing",
    "blog_feedback_data": "Blog Feedback",
    "concrete_data": "Concrete",
    "contraceptive_data": "Contraceptive",
    "diamonds_data": "Diamonds",
    "drugs_data": "Drugs",
    "energy_data": "Energy",
    "fifa19_data": "FIFA 19",
    "news_popularity_data": "News Popularity",
    "skillcraft_data": "SkillCraft",
    "superconductor_data": "Superconductor",
    "theorem_data": "First-order Theorem Proving",
    "turk_student_eval_data": "Turkish Student Eval",
    "video_game_sales_data": "Video Game Sales",
    "yeast_data": "Yeast",
    # Synthetic datasets: "<approach> (c=<concentration>)", where c is the
    # generator's Dirichlet prevalence concentration (PREVALENCE_CONCENTRATION
    # in the experiment repo's synthetic_generator; the notebook's default is
    # 50). The file names encode it inconsistently (label_shift_5,5 = c 5,
    # horizontal_mix_11 = c 1, no suffix = c 50, global_covariate_shift2 =
    # version 2 at c 50), so the ids stay as derived and only names follow it.
    "global_covariate_shift2": "Global Covariate Shift (c=50)",
    "horizontal_mix": "Horizontal Mix (c=50)",
    "horizontal_mix_11": "Horizontal Mix (c=1)",
    "label_shift_1_1": "Label Shift (c=1)",
    "label_shift_5_5": "Label Shift (c=5)",
    "subclass_shift": "Subclass Shift",
    "reverse_horizontal_mix_11_matched": "Reverse Horizontal Mix (c=1, matched)",
    "uci_42123_article_influence": "Article Influence",
    "dataset_1457_amazon": "Amazon Commerce Reviews",
    "dataset_1491_one_hundred_plants_margin": "One-hundred Plants (margin)",
    "dataset_1492_one_hundred_plants_shape": "One-hundred Plants (shape)",
    "dataset_1493_one_hundred_plants_texture": "One-hundred Plants (texture)",
}

for _seed in range(5):
    NAME_OVERRIDES[f"dataset_444{78 + _seed}_amazon"] = f"Amazon Commerce (seed {_seed})"

# Datasets whose score card ships every test batch instead of the first
# SCORE_BATCH_LIMIT (scripts/score_distributions.py). Part of each dataset's
# cache fingerprint, so editing it rebuilds only the datasets added / removed.
SCORE_ALL_BATCHES = {
    "horizontal_mix_11",  # 49 test bags
    "subclass_shift",  # 49 test bags
    "reverse_horizontal_mix_11_matched",  # 49 test bags
}

REAL_COL_RE = re.compile(r"^c(.+)_real$")

# Syn variants that don't carry the `_syn` suffix: name -> its classic base.
SYN_ALIASES = {"DySyn": "DyS"}

CALIBRATION_TARGET_POINTS = 600  # per method, spread across all classes


def syn_base(name: str) -> str | None:
    """Base method name if `name` is a syn variant (by suffix or alias), else None."""
    if name in SYN_ALIASES:
        return SYN_ALIASES[name]
    if name.endswith("_syn"):
        return name[: -len("_syn")]
    return None


# Detector-gated QuaDapt variants: <base>_<detector> (drift -> syn, else base).
DETECTOR_SUFFIXES = ("cdt", "ibdd")
# Reshaped QuaDapt variants: <base>_<suffix> searches power reshapes of the
# model's own training scores instead of MoSS, on every batch (no gating).
# gamma: one shared gamma up to where the last class fully mixes; gamma1: the
# same reshape walked from gamma = 1 (the training scores) to where the class
# means meet (the experiment repo's "mixing_gamma" scores source).
RESHAPE_SUFFIXES = ("gamma", "gamma1")
# Recommender QuaDapt: <base>_rec lets a recommender pick, per batch and
# detector, which reference to use — the training scores, the gamma1 reshape
# or the synthetic (MoSS) scores (recommender_trace.csv's chosen_source).
RECOMMENDER_SUFFIXES = ("rec",)
# QuaDapt_Detector: <base>_det — a drift detector (IBDD) gates every batch; no
# drift -> the base quantifier (training scores), drift -> the closer of the
# gamma1 reshape and the synthetic scores (detector_qnt_trace's chosen_source).
# Like <base>_rec without "training" as a drift-time candidate. <base>_detcdt is
# the same QuaDapt_Detector gated on CDT (one detector per OvR model) instead.
QUADAPT_DETECTOR_SUFFIXES = ("det", "detcdt")
SUFFIX_VARIANTS = DETECTOR_SUFFIXES + RESHAPE_SUFFIXES + RECOMMENDER_SUFFIXES + QUADAPT_DETECTOR_SUFFIXES
VARIANT_ORDER = ["classic", "cdt", "ibdd", "syn", "gamma", "gamma1", "rec", "det", "detcdt"]

# Native multiclass quantifiers have no OvR variants; the method x family box
# plot leaves them out (mirrors the experiment repo's ours_distribution_analysis).
MULTICLASS_QUANTIFIERS = {"GAC", "GPAC", "EMQ", "KDEyHD", "KDEyCS", "KDEyML", "FM", "HDx", "PWK", "CC2"}
BOX_OUTLIER_CAP = 30


def method_variant(name: str) -> str:
    """classic / cdt / ibdd / syn / gamma / gamma1 / rec / det / detcdt / topline — mirrored by methodVariant()
    in src/lib/resultsDerive.js."""
    if name.endswith("_topline"):
        return "topline"
    for suffix in SUFFIX_VARIANTS:
        if name.endswith(f"_{suffix}"):
            return suffix
    if syn_base(name) is not None:
        return "syn"
    return "classic"


def variant_base(name: str) -> str:
    """ACC_cdt -> ACC, DyS_gamma -> DyS, DyS_rec -> DyS, DySyn -> DyS, ACC -> ACC."""
    variant = method_variant(name)
    if variant == "syn":
        return syn_base(name)
    if variant in SUFFIX_VARIANTS:
        return name[: -len(variant) - 1]
    return name


def box_stats(values: np.ndarray) -> list:
    """[lo, q1, median, q3, hi, mean, nOut, outliers] — Tukey whiskers (furthest
    point within 1.5 IQR), outliers evenly subsampled to BOX_OUTLIER_CAP."""
    v = np.sort(values[np.isfinite(values)])
    q1, med, q3 = np.quantile(v, [0.25, 0.5, 0.75])
    iqr = q3 - q1
    inside = v[(v >= q1 - 1.5 * iqr) & (v <= q3 + 1.5 * iqr)]
    out = v[(v < q1 - 1.5 * iqr) | (v > q3 + 1.5 * iqr)]
    if out.size > BOX_OUTLIER_CAP:
        out = out[np.linspace(0, out.size - 1, BOX_OUTLIER_CAP).round().astype(int)]
    return [
        clean(inside.min()), clean(q1), clean(med), clean(q3), clean(inside.max()),
        clean(v.mean()), int(((v < q1 - 1.5 * iqr) | (v > q3 + 1.5 * iqr)).sum()),
        [clean(x, 3) for x in out],
    ]


def variant_boxes(df: pd.DataFrame, methods: list, classes: list) -> dict:
    """Per-batch AE box stats for every base method's classic/cdt/ibdd/syn/gamma
    members, over all classes (mean AE per batch) and per OvR class."""
    members = {}
    for m in methods:
        base = variant_base(m)
        if base in MULTICLASS_QUANTIFIERS:
            continue
        members.setdefault(base, {})[method_variant(m)] = m
    bases = sorted(members)
    present = [v for v in VARIANT_ORDER if any(v in members[b] for b in bases)]
    box_methods = [members[b][v] for b in bases for v in present if v in members[b]]

    rows = df[df["qnt"].isin(box_methods)]
    by_method = {m: g for m, g in rows.groupby("qnt")}
    scopes = {"all": {m: box_stats(by_method[m]["ae"].to_numpy()) for m in box_methods}}
    for cls in classes:
        pcol, rcol = f"c{cls}_p_normalized", f"c{cls}_real"
        scopes[cls] = {
            m: box_stats((by_method[m][pcol] - by_method[m][rcol]).abs().to_numpy())
            for m in box_methods
        }
    return {"variants": present, "bases": bases, "members": members, "scopes": scopes}


def topline_candidates(methods: list) -> dict:
    """base -> the score sources its topline picks from, in tie-break order:
    the base itself (training scores), its syn variant (MoSS synthetic), then
    the `_gamma` / `_gamma1` reshapes — whichever the run has. Bases with no
    alternative to their training scores get no topline. The gated / mixed
    variants (_cdt, _ibdd, _rec, _det, _detcdt) only switch between these
    sources, so they stay out: the topline is the bound they are judged by."""
    method_set = set(methods)
    alternatives = {}
    for m in methods:
        if (base := syn_base(m)) in method_set:
            alternatives.setdefault(base, {})["syn"] = m
    for m in methods:
        for suffix in RESHAPE_SUFFIXES:
            if m.endswith(f"_{suffix}") and (base := m[: -len(suffix) - 1]) in method_set:
                alternatives.setdefault(base, {})[suffix] = m
    return {
        base: [base] + [alts[v] for v in TOPLINE_SOURCES if v in alts]
        for base, alts in sorted(alternatives.items())
    }


# The non-training sources a topline may pick from, in tie-break order.
TOPLINE_SOURCES = ("syn",) + RESHAPE_SUFFIXES


def synthesize_topline(df: pd.DataFrame, candidates: dict, classes: list):
    """Append one `<base>_topline` method per base in `candidates` to `df`.

    For every class, the score source (training / syn / gamma / gamma1, as
    `topline_candidates` lists them) with the lowest mean per-class AE over all
    batches is chosen once for the whole dataset, and its `c<k>_p_normalized`
    column is used as-is for every batch — no renormalization, so the
    topline's per-class mean AE is exactly the minimum over the candidates
    (ties go to the earlier candidate, i.e. the base first). Returns
    (df, picks) with picks[topline][class] = winner.
    """
    picks, frames = {}, []
    for base, members in candidates.items():
        rows = [df[df["qnt"] == m].sort_values("batch_index").reset_index(drop=True) for m in members]
        n = min(len(r) for r in rows)
        rows = [r.iloc[:n] for r in rows]
        for m, r in zip(members[1:], rows[1:]):
            assert (rows[0]["batch_index"].to_numpy() == r["batch_index"].to_numpy()).all(), (base, m)
        top = rows[0].copy()
        name = f"{base}_topline"
        top["qnt"] = name
        pick = {}
        for cls in classes:
            pcol, rcol = f"c{cls}_p_normalized", f"c{cls}_real"
            maes = np.array([(r[pcol] - r[rcol]).abs().mean() for r in rows], dtype=float)
            # first minimum -> earlier candidate wins ties; a NaN mean never wins
            i = int(np.argmin(np.where(np.isfinite(maes), maes, np.inf)))
            top[pcol] = rows[i][pcol].to_numpy()
            pick[cls] = members[i]
        picks[name] = pick
        frames.append(top)
    if frames:
        df = pd.concat([df, *frames], ignore_index=True)
    return df, picks


# Some runs name the same dataset's folder differently (the OpenML amazon
# exports carry the generator's suffixes: …_seed_0_nrows_2000_…). Collapse
# those to one id so every run keys into DATASET_SOURCE / NAME_OVERRIDES /
# ID_CROSSWALK the same way and stays comparable across runs.
ID_ALIAS_PATTERNS = [
    (re.compile(r"^dataset_(\d+)_amazon.*$"), r"dataset_\1_amazon"),
]


def slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", name).strip("_").lower()
    for pat, repl in ID_ALIAS_PATTERNS:
        if pat.match(s):
            return pat.sub(repl, s)
    return s


def humanize(id_: str) -> str:
    if id_ in NAME_OVERRIDES:
        return NAME_OVERRIDES[id_]
    return id_.replace("_", " ").title()


def experiment_dirs(exp: dict) -> list[str]:
    """The raw folders (names under results/) one EXPERIMENTS entry reads."""
    if "dirs" in exp:
        return list(exp["dirs"])
    return [exp["dir"]]


class DuplicateDatasetError(ValueError):
    pass


def collect_datasets(run_dirs: list[str], layout: str) -> list:
    """Every dataset of one experiment, across its raw folders (CSV or
    Parquet), in processing order. `group` is the source folder for a grouped
    layout, None for a flat one (resolved per dataset id instead). A dataset id
    found in two folders raises DuplicateDatasetError — one experiment split
    across machines must not silently pick one copy."""
    first = {}  # dataset id -> the first source seen with it
    sources = []
    for run_dir in run_dirs:
        for source in list_datasets(run_dir, layout):
            id_ = slugify(source.name)
            prev = first.setdefault(id_, source)
            if prev.run_dir != run_dir:
                raise DuplicateDatasetError(
                    f"dataset {id_!r} is in two folders of one experiment: "
                    f"{prev.run_dir} ({prev.name}) and {run_dir} ({source.name})"
                )
            sources.append(source)
    return sorted(sources, key=lambda s: (s.group or "", s.sort_key))


def clean(x, ndigits=4):
    try:
        xf = float(x)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(xf):
        return None
    return round(xf, ndigits)


def dataset_identity(run_dataset) -> dict:
    """The dataset's id, catalog source and display name, as this script's
    lookup tables resolve them (part of the build cache's fingerprint)."""
    group = run_dataset.group
    id_ = slugify(run_dataset.name)
    source = GROUP_SOURCE.get(group, group) if group else DATASET_SOURCE.get(id_, "other")
    return {"id": id_, "source": source, "name": humanize(id_)}


def compute_dataset(run_dataset, topline: bool = False, detectors: list | None = None) -> dict | None:
    """One dataset's artifacts from a run_source dataset (CSV or Parquet)."""
    identity = dataset_identity(run_dataset)
    id_, source, name = identity["id"], identity["source"], identity["name"]

    df = run_dataset.read_results()
    classes = [m.group(1) for c in df.columns if (m := REAL_COL_RE.match(c))]
    if not classes:
        print(f"    ! skip {run_dataset.label}: no class columns found")
        return None

    p_cols = [f"c{c}_p_normalized" for c in classes]
    real_cols = [f"c{c}_real" for c in classes]
    methods = sorted(df["qnt"].unique().tolist())  # real methods only

    method_set = set(methods)
    families_map = {}
    for m in methods:
        if (base := syn_base(m)) in method_set:
            families_map[base] = m

    # Synthesized toplines join `df` before any stats so means / quantiles /
    # per-class AE / calibration cover them like any other method.
    topline_picks = {}
    if topline:
        df, topline_picks = synthesize_topline(df, topline_candidates(methods), classes)
    all_methods = sorted(df["qnt"].unique().tolist())

    # per-row AE = mean absolute error across classes, from normalized preds
    err = (df[p_cols].to_numpy() - df[real_cols].to_numpy())
    df["ae"] = np.abs(err).mean(axis=1)

    grouped = df.groupby("qnt")["ae"]
    means = grouped.mean()
    medians = grouped.median()
    q1s = grouped.quantile(0.25)
    q3s = grouped.quantile(0.75)

    # per-method, per-class mean AE (for the heatmap)
    per_class_err = {}
    for cls, pcol, rcol in zip(classes, p_cols, real_cols):
        per_class_err[cls] = (df[pcol] - df[rcol]).abs().groupby(df["qnt"]).mean()

    # real prevalence per batch (constant across methods) -> global prior
    base_rows = df[df["qnt"] == methods[0]].sort_values("batch_index")
    n_batches = len(base_rows)
    real_matrix = base_rows[real_cols].to_numpy()
    global_prior = real_matrix.mean(axis=0)
    tv = 0.5 * np.abs(real_matrix - global_prior[None, :]).sum(axis=1)

    families = []
    for base, syn in families_map.items():
        base_rows_m = df[df["qnt"] == base].sort_values("batch_index")["ae"].to_numpy()
        syn_rows_m = df[df["qnt"] == syn].sort_values("batch_index")["ae"].to_numpy()
        n = min(len(base_rows_m), len(syn_rows_m))
        base_rows_m, syn_rows_m = base_rows_m[:n], syn_rows_m[:n]
        win_rate = float(np.mean(syn_rows_m < base_rows_m)) if n else None
        families.append({
            "base": base,
            "syn": syn,
            "meanAEBase": clean(means[base]),
            "meanAESyn": clean(means[syn]),
            "deltaMeanAE": clean(means[syn] - means[base]),
            "winRate": clean(win_rate, 4),
            "aeBase": [clean(v, 3) for v in base_rows_m],
            "aeSyn": [clean(v, 3) for v in syn_rows_m],
        })
    families.sort(key=lambda f: f["deltaMeanAE"])

    methods_out = []
    best_method, best_mean = None, None
    for m in sorted(all_methods, key=lambda m: means[m]):
        is_topline = m in topline_picks
        base = syn_base(m)
        is_syn = base in method_set
        mean_v = clean(means[m])
        # toplines are an oracle bound, never the dataset's "best method"
        if not is_topline and (best_mean is None or mean_v < best_mean):
            best_mean, best_method = mean_v, m
        if is_topline:
            family = m[: -len("_topline")]
        else:
            family = base if is_syn else None
        entry = {
            "name": m,
            "family": family,
            "isSyn": is_syn,
            "variant": method_variant(m),
            "meanAE": mean_v,
            "medianAE": clean(medians[m]),
            "q1": clean(q1s[m]),
            "q3": clean(q3s[m]),
            "perClassAE": {cls: clean(per_class_err[cls].get(m)) for cls in classes},
        }
        if is_topline:  # keys only on topline entries: real-method shape unchanged
            entry["isTopline"] = True
            entry["pick"] = topline_picks[m]
        methods_out.append(entry)

    # calibration: family members (+ their toplines) + the single best method,
    # batches sampled evenly so total points/method stay roughly bounded
    # regardless of how many classes the dataset has.
    calib_methods = (
        set(families_map.keys()) | set(families_map.values()) | set(topline_picks) | {best_method}
    )
    n_classes = len(classes)
    calib_batches = max(10, min(n_batches, CALIBRATION_TARGET_POINTS // max(1, n_classes)))
    sample_idx = np.linspace(0, n_batches - 1, calib_batches).round().astype(int)
    sample_idx = np.unique(sample_idx)

    calibration = {}
    for m in sorted(calib_methods):
        rows_m = df[df["qnt"] == m].sort_values("batch_index").iloc[sample_idx]
        t, e, c = [], [], []
        for ci, cls in enumerate(classes):
            t.extend(clean(v, 3) for v in rows_m[f"c{cls}_real"])
            e.extend(clean(v, 3) for v in rows_m[f"c{cls}_p_normalized"])
            c.extend([ci] * len(rows_m))
        calibration[m] = {"t": t, "e": e, "c": c}

    dataset = {
        "id": id_,
        "name": name,
        "source": source,
        "classes": classes,
        "nMethods": len(methods),
        "nBatches": int(n_batches),
        "methods": methods_out,
        "families": families,
        "tv": [clean(v, 3) for v in tv],
        "calibration": calibration,
    }
    if topline:
        dataset["nTopline"] = len(topline_picks)
    if detectors:
        # Detector-gated runs: method x family boxes (real methods only) and
        # the detectors' calibration / per-batch flags.
        dataset["variantBoxes"] = variant_boxes(df, methods, classes)
        det_block = build_detectors(run_dataset, detectors, classes)
        if det_block:
            dataset["detectors"] = det_block

    syn_win_rates = [f["winRate"] for f in families if f["winRate"] is not None]
    families_improved = sum(1 for f in families if f["deltaMeanAE"] < 0)
    biggest = min(families, key=lambda f: f["deltaMeanAE"]) if families else None

    syn_win_rate = clean(np.mean(syn_win_rates), 4) if syn_win_rates else None

    manifest_entry = {
        "id": id_,
        "name": name,
        "source": source,
        "nClasses": n_classes,
        "nMethods": len(methods),
        "nBatches": int(n_batches),
        "bestMethod": best_method,
        "bestMeanAE": best_mean,
        "synWinRate": syn_win_rate,
        "familiesImproved": families_improved,
        "nFamilies": len(families),
        "biggestGain": (
            {"base": biggest["base"], "syn": biggest["syn"], "deltaMeanAE": biggest["deltaMeanAE"]}
            if biggest else None
        ),
    }
    if topline:
        manifest_entry["nTopline"] = len(topline_picks)

    # --- cross-dataset ("General") record ---------------------------------
    # Free-tier metadata derived straight from the results: the global class
    # prior (true prevalences average) gives imbalance/entropy/gini, and the
    # per-batch TV distances give the drift regime the test actually spanned.
    p = global_prior[global_prior > 0]
    prior_entropy = float(-(p * np.log(p)).sum()) if p.size else 0.0
    prior_entropy_norm = prior_entropy / math.log(n_classes) if n_classes > 1 else 0.0
    prior_gini = 1.0 - float((global_prior ** 2).sum())
    lo = float(global_prior.min())
    prior_imbalance = float(global_prior.max() / lo) if lo > 0 else None

    family_deltas = [f["deltaMeanAE"] for f in families if f["deltaMeanAE"] is not None]
    general_record = {
        "id": id_,
        "name": name,
        "source": source,
        "nClasses": n_classes,
        "meanDeltaAE": clean(np.mean(family_deltas), 4) if family_deltas else None,
        "meanWinRate": syn_win_rate,
        "familiesImproved": families_improved,
        "nFamilies": len(families),
        "perFamilyDelta": {f["base"]: f["deltaMeanAE"] for f in families},
        # methods_out is sorted best -> worst, so position is the rank (1-based).
        # Two pools: every method (toplines rank above their sources), and real
        # methods only, for the UI's "without topline" view.
        "methodRanks": {m["name"]: i + 1 for i, m in enumerate(methods_out)},
        "methodRanksNoTopline": {
            m["name"]: i + 1
            for i, m in enumerate(m for m in methods_out if not m.get("isTopline"))
        },
        "methodMeanAE": {m["name"]: m["meanAE"] for m in methods_out},
        "toplineMethods": list(topline_picks),
        "prior": {
            "entropyNorm": clean(prior_entropy_norm, 3),
            "gini": clean(prior_gini, 3),
            "imbalance": clean(prior_imbalance, 2),
        },
        "meanTV": clean(float(np.mean(tv)), 3),
    }

    return dataset, manifest_entry, general_record


# --- rich-tier metadata join (datasets.json) -------------------------------

DATASETS_JSON = os.path.join(ROOT, "public", "data", "datasets.json")

# results id -> datasets.json id, where slugify diverges from the catalog id.
ID_CROSSWALK = {
    "dataset_313_spectrometer": "spectrometer",
    "dataset_4552_bachchoralharmony": "bach_choral",
    "student_performance_data": "student_performance",
    "phishingurl": "phishing_url",
    "dataset_1457_amazon": "amazon_commerce",
    "dataset_1491_one_hundred_plants_margin": "plants_margin",
    "dataset_1492_one_hundred_plants_shape": "plants_shape",
    "dataset_1493_one_hundred_plants_texture": "plants_texture",
    "dataset_44478_amazon": "amazon_seed_0",
    "dataset_44479_amazon": "amazon_seed_1",
    "dataset_44480_amazon": "amazon_seed_2",
    "dataset_44481_amazon": "amazon_seed_3",
    "dataset_44482_amazon": "amazon_seed_4",
}

# The rich descriptor axes surfaced in the General view's scatter/predictor
# tools. `free` fields come from the results themselves (always present);
# `rich` fields come from datasets.json via the crosswalk (may be null).
METADATA_FIELDS = [
    {"key": "nClasses", "label": "# classes", "tier": "free", "log": False},
    {"key": "priorImbalance", "label": "imbalance ratio", "tier": "free", "log": True},
    {"key": "priorEntropyNorm", "label": "norm. entropy", "tier": "free", "log": False},
    {"key": "meanTV", "label": "mean drift (TV)", "tier": "free", "log": False},
    {"key": "instances", "label": "# instances", "tier": "rich", "log": True},
    {"key": "features", "label": "# features", "tier": "rich", "log": True},
    {"key": "rowsPerCol", "label": "rows : cols", "tier": "rich", "log": True},
    {"key": "pctCategorical", "label": "% categorical feats", "tier": "rich", "log": False},
    {"key": "avgAbsCorr", "label": "avg |r|", "tier": "rich", "log": False},
    {"key": "missingPct", "label": "% missing cells", "tier": "rich", "log": False},
    {"key": "meanAbsSkew", "label": "mean |skew|", "tier": "rich", "log": False},
]


def crosswalk(rid: str) -> str:
    if rid in ID_CROSSWALK:
        return ID_CROSSWALK[rid]
    if rid.endswith("_data"):  # schumacher: bike_sharing_data -> bike_sharing
        return rid[: -len("_data")]
    return rid


def load_datasets_meta() -> dict:
    """Flatten datasets.json into {id: entry}; empty dict if not generated yet."""
    if not os.path.exists(DATASETS_JSON):
        print(f"    ! datasets.json not found at {DATASETS_JSON} — rich metadata skipped")
        return {}
    with open(DATASETS_JSON, encoding="utf-8") as f:
        grouped = json.load(f)
    out = {}
    for items in grouped.values():
        for entry in items:
            out[entry["id"]] = entry
    return out


def rich_meta(entry: dict) -> dict:
    """Extract the rich descriptor axes from a datasets.json entry, preferring
    the preprocessed view (what the experiment classifier actually saw)."""
    view = entry.get("preprocessed")
    if not (isinstance(view, dict) and "error" not in view and view.get("sizeShape")):
        view = entry.get("raw")
    if not view:
        return {}

    ss = view.get("sizeShape") or {}
    fc = view.get("featureComposition") or {}
    dq = view.get("dataQuality") or {}
    rd = view.get("redundancy") or {}
    fs = view.get("featureStats") or {}

    total_feats = sum(fc.get(k, 0) for k in ("numeric", "categorical", "binary", "constant"))
    pct_cat = 100 * fc.get("categorical", 0) / total_feats if total_feats else None

    skews = [abs(f["skew"]) for f in fs.get("features", []) if f.get("skew") is not None]
    mean_abs_skew = float(np.mean(skews)) if skews else None

    return {
        "instances": ss.get("instances"),
        "features": ss.get("features"),
        "rowsPerCol": ss.get("rowsPerCol"),
        "pctCategorical": clean(pct_cat, 1),
        "avgAbsCorr": rd.get("avgAbsCorr"),
        "missingPct": dq.get("missingPct"),
        "meanAbsSkew": clean(mean_abs_skew, 2),
    }


def pearson(xs, ys):
    """Pearson r over pairs where both values are present; None if degenerate."""
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    if len(pairs) < 3:
        return None, len(pairs)
    x = np.array([p[0] for p in pairs], dtype=float)
    y = np.array([p[1] for p in pairs], dtype=float)
    if x.std() == 0 or y.std() == 0:
        return None, len(pairs)
    return float(np.corrcoef(x, y)[0, 1]), len(pairs)


def build_general(records, datasets_meta):
    """Assemble the cross-dataset ("General") artifact from every dataset's
    general_record plus the joined datasets.json metadata."""
    datasets = []
    for rec in records:
        meta = {
            "nClasses": rec["nClasses"],
            "priorImbalance": rec["prior"]["imbalance"],
            "priorEntropyNorm": rec["prior"]["entropyNorm"],
            "meanTV": rec["meanTV"],
        }
        entry = datasets_meta.get(crosswalk(rec["id"]))
        if entry:
            meta.update(rich_meta(entry))
        for fld in METADATA_FIELDS:
            meta.setdefault(fld["key"], None)

        datasets.append({
            "id": rec["id"],
            "name": rec["name"],
            "source": rec["source"],
            "meanDeltaAE": rec["meanDeltaAE"],
            "meanWinRate": rec["meanWinRate"],
            "familiesImproved": rec["familiesImproved"],
            "nFamilies": rec["nFamilies"],
            "perFamilyDelta": rec["perFamilyDelta"],
            "meta": meta,
        })

    # Family column order for the heatmap: most-improved (most negative mean
    # delta across datasets) first.
    fam_deltas = {}
    for d in datasets:
        for base, delta in d["perFamilyDelta"].items():
            if delta is not None:
                fam_deltas.setdefault(base, []).append(delta)
    families = sorted(fam_deltas, key=lambda b: np.mean(fam_deltas[b]))
    family_mean_delta = {b: clean(np.mean(fam_deltas[b]), 4) for b in families}

    # Predictor ranking: correlation of each metadata axis with the QuaDapt
    # benefit (= -meanDeltaAE, positive means _syn improves). Sorted by |r|.
    benefit = [(-d["meanDeltaAE"]) if d["meanDeltaAE"] is not None else None for d in datasets]
    predictors = []
    for fld in METADATA_FIELDS:
        xs = [d["meta"].get(fld["key"]) for d in datasets]
        if fld["log"]:
            xs = [math.log10(x) if (x is not None and x > 0) else None for x in xs]
        r, n = pearson(xs, benefit)
        predictors.append({"key": fld["key"], "label": fld["label"], "tier": fld["tier"],
                           "corr": clean(r, 3) if r is not None else None, "n": n})
    predictors.sort(key=lambda p: (p["corr"] is None, -abs(p["corr"] or 0)))

    # Global method ranking: mean rank of each method across all datasets it
    # appears in (lower = better). `meanRank` ranks toplines in the same pool
    # as real methods; `meanRankNoTopline` ranks real methods among themselves
    # (absent on toplines) so the UI can drop the oracles without leaving the
    # real methods' ranks shifted. Syn variants and toplines flagged for
    # coloring (`isTopline` only present on topline entries).
    #
    # Method pool: methods missing from some datasets (the IBDD-gated _ibdd /
    # _det ones skip datasets too small for IBDD) would otherwise be averaged
    # over an easier or harder subset, so ranks — and the UI's mean-AE card —
    # use only the datasets where every method ran. Kept to all datasets when
    # that would drop half of them or more (then partial methods stay hidden).
    all_names = set().union(*(rec["methodRanks"] for rec in records)) if records else set()
    pool = [rec for rec in records if all_names <= rec["methodRanks"].keys()]
    if len(pool) * 2 <= len(records):
        pool = records
    rank_lists = {}
    rank_lists_no_topline = {}
    topline_names = set()
    for rec in pool:
        for name, rank in rec["methodRanks"].items():
            rank_lists.setdefault(name, []).append(rank)
        for name, rank in rec["methodRanksNoTopline"].items():
            rank_lists_no_topline.setdefault(name, []).append(rank)
        topline_names.update(rec.get("toplineMethods", []))
    method_ranking = []
    for name, ranks in rank_lists.items():
        entry = {
            "name": name,
            "isSyn": syn_base(name) is not None,
            "variant": method_variant(name),
            "meanRank": clean(float(np.mean(ranks)), 2),
            "coverage": len(ranks),
        }
        if name in topline_names:
            entry["isTopline"] = True
        else:
            entry["meanRankNoTopline"] = clean(float(np.mean(rank_lists_no_topline[name])), 2)
        method_ranking.append(entry)
    method_ranking.sort(key=lambda m: m["meanRank"])

    # Per-method x per-dataset mean AE. Runs don't share a dataset list, so the
    # cross-run compare has to aggregate over whatever subset two runs have in
    # common — that's only possible if the matrix ships un-aggregated. Column
    # order mirrors `datasets` above; a method missing from a dataset is null.
    ae_dataset_ids = [rec["id"] for rec in records]
    method_dataset_ae = {
        name: [rec["methodMeanAE"].get(name) for rec in records]
        for name in rank_lists
    }

    n = len(datasets)
    improved = [d for d in datasets if d["meanDeltaAE"] is not None and d["meanDeltaAE"] < 0]
    win_rates = [d["meanWinRate"] for d in datasets if d["meanWinRate"] is not None]
    top_predictor = next((p for p in predictors if p["corr"] is not None), None)

    return {
        "nDatasets": n,
        "metadataFields": METADATA_FIELDS,
        "families": families,
        "familyMeanDelta": family_mean_delta,
        "datasets": datasets,
        "predictors": predictors,
        "methodRanking": method_ranking,
        "methodDatasetAE": {"datasets": ae_dataset_ids, "byMethod": method_dataset_ae},
        # Only when it is a strict subset (absent = every dataset).
        **({"methodPool": [rec["id"] for rec in pool]} if len(pool) < len(records) else {}),
        "summary": {
            "datasetsImproved": len(improved),
            "meanWinRate": clean(np.mean(win_rates), 4) if win_rates else None,
            "topPredictor": top_predictor,
            "bestFamily": families[0] if families else None,
            "bestFamilyMeanDelta": family_mean_delta.get(families[0]) if families else None,
        },
    }


def build_dataset(run_dataset, out_dir: str, settings: dict) -> dict:
    """Compute one dataset and write <id>.json (+ scores/<id>/) under out_dir.
    Returns its cache record: the manifest entry, general.json record and
    method variants the run-wide files are built from (skipped: no output)."""
    result = compute_dataset(run_dataset, topline=settings["topline"], detectors=settings["detectors"])
    if result is None:
        return {"skipped": True}
    dataset, manifest_entry, general_record = result
    try:
        scores = write_score_distributions(
            run_dataset, out_dir, dataset["id"], dataset["classes"], all_batches=settings["scoreAllBatches"],
        )
    except ValueError as exc:
        # e.g. the binary synthetic datasets: one detector, but a 3-column
        # multiclass training dump — no score card rather than no run
        print(f"    ! no score distributions: {exc}")
        shutil.rmtree(os.path.join(out_dir, "scores", dataset["id"]), ignore_errors=True)
        scores = None
    if scores:
        manifest_entry["scores"] = scores
        print(f"    scores: {scores['nClasses']} detectors, {scores['nBatches']}/{scores['nBatchesTotal']} batches")
    out_path = os.path.join(out_dir, f"{dataset['id']}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(dataset, f, separators=(",", ":"))
    return {
        "skipped": False,
        "manifest": manifest_entry,
        "general": general_record,
        "variants": sorted({m["variant"] for m in dataset["methods"]}),
    }


def outputs_present(out_dir: str, manifest_entry: dict) -> bool:
    """Whether a cached dataset's <id>.json (and score folder) are on disk."""
    id_ = manifest_entry["id"]
    if not os.path.isfile(os.path.join(out_dir, f"{id_}.json")):
        return False
    return "scores" not in manifest_entry or os.path.isdir(os.path.join(out_dir, "scores", id_))


def remove_dataset_outputs(out_dir: str, dataset_id: str) -> None:
    """Clear a dataset's outputs before rebuilding it, so nothing from an older
    build (e.g. score batches it no longer ships) outlives it."""
    path = os.path.join(out_dir, f"{dataset_id}.json")
    if os.path.isfile(path):
        os.remove(path)
    shutil.rmtree(os.path.join(out_dir, "scores", dataset_id), ignore_errors=True)


RUN_WIDE_FILES = {"manifest.json", "general.json"}


def prune_outputs(out_dir: str, kept: set[str]) -> None:
    """Delete whatever in out_dir is not a kept dataset's output or a run-wide
    file (datasets gone from the run, leftovers), so an incremental build
    leaves the same tree a full one does."""
    for name in os.listdir(out_dir):
        path = os.path.join(out_dir, name)
        if name == "scores" and os.path.isdir(path):
            for sub in os.listdir(path):
                if sub not in kept:
                    shutil.rmtree(os.path.join(path, sub), ignore_errors=True)
            if not os.listdir(path):
                os.rmdir(path)
        elif name in RUN_WIDE_FILES or (name.endswith(".json") and name[: -len(".json")] in kept):
            continue
        elif os.path.isdir(path):
            shutil.rmtree(path)
        else:
            os.remove(path)


def carried_records(out_dir: str, exclude: set[str]) -> tuple[list[tuple[str, dict]], list[str]]:
    """Cache-style records for the datasets a previous build left in out_dir,
    except the `exclude` ids, read back from its manifest.json, general.json
    and <id>.json files — for a run one of whose raw folders is gone (e.g. the
    split-across-machines folders), so adding a dataset from the folders that
    are here doesn't drop the rest. Returns the (id, record) pairs plus the
    previous general.json order of every dataset (the order build_general lays
    datasets out in), so rebuilt ones can keep their slot."""
    manifest_path = os.path.join(out_dir, "manifest.json")
    general_path = os.path.join(out_dir, "general.json")
    if not (os.path.isfile(manifest_path) and os.path.isfile(general_path)):
        return [], []
    with open(manifest_path, encoding="utf-8") as f:
        manifest = {e["id"]: e for e in json.load(f)}
    with open(general_path, encoding="utf-8") as f:
        general = json.load(f)

    carried = []
    for g in general["datasets"]:
        id_ = g["id"]
        entry = manifest.get(id_)
        if id_ in exclude or entry is None or not outputs_present(out_dir, entry):
            continue
        with open(os.path.join(out_dir, f"{id_}.json"), encoding="utf-8") as f:
            methods = json.load(f)["methods"]  # best -> worst, as compute_dataset wrote them
        meta = g["meta"]
        record = {
            "id": id_,
            "name": g["name"],
            "source": g["source"],
            "nClasses": meta["nClasses"],
            "meanDeltaAE": g["meanDeltaAE"],
            "meanWinRate": g["meanWinRate"],
            "familiesImproved": g["familiesImproved"],
            "nFamilies": g["nFamilies"],
            "perFamilyDelta": g["perFamilyDelta"],
            "methodRanks": {m["name"]: i + 1 for i, m in enumerate(methods)},
            "methodRanksNoTopline": {
                m["name"]: i + 1
                for i, m in enumerate(m for m in methods if not m.get("isTopline"))
            },
            "methodMeanAE": {m["name"]: m["meanAE"] for m in methods},
            "toplineMethods": [m["name"] for m in methods if m.get("isTopline")],
            # gini isn't in general.json, and build_general doesn't read it
            "prior": {"entropyNorm": meta["priorEntropyNorm"], "imbalance": meta["priorImbalance"]},
            "meanTV": meta["meanTV"],
        }
        carried.append((id_, {
            "skipped": False,
            "manifest": entry,
            "general": record,
            # runs generated before `variant` existed carry none (see index_entry)
            "variants": sorted({m["variant"] for m in methods if "variant" in m}),
        }))
    return carried, [g["id"] for g in general["datasets"]]


def build_experiment(exp: dict, datasets_meta: dict, force: bool = False, recompute: frozenset = frozenset()) -> dict | None:
    """Generate one run's artifacts under results/generated/<id>/, reusing
    every dataset the build cache says is unchanged (see results_cache.py).
    `force` rebuilds everything; `recompute` lists dataset ids to rebuild anyway.
    Returns its experiments.json index entry, or None if its raw folder is
    absent (a run someone else generated — leave whatever is on disk alone)."""
    dirs = experiment_dirs(exp)
    present = [d for d in dirs if os.path.isdir(os.path.join(RESULTS_DIR, d))]
    if not present:
        print(f"! skip {exp['id']}: {', '.join(f'results/{d}/' for d in dirs)} not present")
        return None
    for d in dirs:
        if d not in present:
            print(f"! {exp['id']}: results/{d}/ not present — its datasets are kept from the last build")
    sources = collect_datasets([os.path.join(RESULTS_DIR, d) for d in present], exp["layout"])

    out_dir = os.path.join(OUT_DIR, exp["id"])
    # A folder that is gone (e.g. a run split across machines, only some of
    # them here) keeps its datasets as the last build left them; with every
    # folder here, the raw files alone decide what the run holds.
    carried, previous_order = [], []
    if len(present) < len(dirs) and not force:
        carried, previous_order = carried_records(out_dir, {dataset_identity(s)["id"] for s in sources})
    cache = DatasetCache(os.path.join(CACHE_DIR, exp["id"]))
    if force:
        shutil.rmtree(out_dir, ignore_errors=True)
        shutil.rmtree(cache.dir, ignore_errors=True)
    os.makedirs(out_dir, exist_ok=True)
    settings = {"topline": bool(exp.get("topline", False)), "detectors": exp.get("detectors")}

    print(f"\n=== {exp['id']} ({exp['name']}) — {', '.join(f'results/{d}/' for d in present)} ===")
    started = time.perf_counter()
    manifest = []
    general_records = []
    variants = set()
    kept = set()  # ids with outputs on disk, cached, rebuilt or carried over
    records = []  # (id, record) of the datasets built from the raw folders here
    n_cached = 0
    for run_dataset in sources:
        prefix = f"{os.path.basename(run_dataset.run_dir)}/" if len(present) > 1 else ""
        identity = dataset_identity(run_dataset)
        id_ = identity["id"]
        dataset_settings = {**settings, "scoreAllBatches": id_ in SCORE_ALL_BATCHES}
        fingerprint = dataset_fingerprint(run_dataset, identity, dataset_settings)
        record = None if id_ in recompute else cache.load(id_, fingerprint)
        if record is not None and not record["skipped"] and not outputs_present(out_dir, record["manifest"]):
            record = None  # outputs deleted since: rebuild them
        if record is not None:
            n_cached += 1
            print(f"  {prefix}{run_dataset.label} (cached)")
        else:
            print(f"  {prefix}{run_dataset.label} ...", flush=True)
            remove_dataset_outputs(out_dir, id_)
            record = build_dataset(run_dataset, out_dir, dataset_settings)
            cache.save(id_, fingerprint, record)
        if not record["skipped"]:
            records.append((id_, record))

    if carried:
        # The previous general.json order first (rebuilt datasets keep their
        # slot), then the datasets new to the run, in processing order.
        print(f"  kept from the last build: {len(carried)} datasets")
        built = dict(records)
        merged = {**dict(carried), **built}
        records = [(i, merged[i]) for i in previous_order if i in merged]
        records += [(i, r) for i, r in built.items() if i not in previous_order]
    for id_, record in records:
        kept.add(id_)
        manifest.append(record["manifest"])
        general_records.append(record["general"])
        variants.update(record["variants"])

    prune_outputs(out_dir, kept)
    cache.prune({dataset_identity(s)["id"] for s in sources})

    manifest.sort(key=lambda d: (d["source"], d["name"]))
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    general = build_general(general_records, datasets_meta)
    with open(os.path.join(out_dir, "general.json"), "w", encoding="utf-8") as f:
        json.dump(general, f, separators=(",", ":"))

    joined = sum(1 for r in general_records if crosswalk(r["id"]) in datasets_meta)
    elapsed = time.perf_counter() - started
    print(
        f"  wrote {len(manifest)} datasets to {out_dir} "
        f"({len(sources) - n_cached} computed, {n_cached} cached, {elapsed:.0f}s)"
    )
    print(f"  general.json: {len(manifest)} datasets, {joined} joined to datasets.json metadata")
    if "methodPool" in general:
        dropped = sorted(set(general["methodDatasetAE"]["datasets"]) - set(general["methodPool"]))
        print(f"  method ranking / mean AE over {len(general['methodPool'])} datasets (not every method ran on {', '.join(dropped)})")

    return index_entry(exp, len(manifest), variants)


def index_entry(exp: dict, n_datasets: int, variants: set) -> dict:
    """One experiments.json row; `detectors` only on detector-gated runs (the
    UI switches to the classic/cdt/ibdd/syn/gamma palette on it). `variants`:
    the method categories the run has, in VARIANT_ORDER (+ topline)."""
    entry = {"id": exp["id"], "name": exp["name"], "desc": exp["desc"], "nDatasets": n_datasets}
    if exp.get("detectors"):
        entry["detectors"] = exp["detectors"]
    if variants:  # unknown for runs kept from disk that predate the field
        entry["variants"] = [v for v in VARIANT_ORDER + ["topline"] if v in variants]
    return entry


def main():
    known = {e["id"] for e in EXPERIMENTS}
    parser = argparse.ArgumentParser(description="Generate the Results-tab artifacts.")
    parser.add_argument(
        "experiments", nargs="*", metavar="experiment-id",
        help="runs to build (default: every run whose raw folder is present)",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="ignore the build cache and recompute every dataset",
    )
    parser.add_argument(
        "--dataset", action="append", default=[], metavar="ID",
        help="recompute this dataset id even if the cache says it is unchanged (repeatable)",
    )
    args = parser.parse_args()
    for w in args.experiments:
        if w not in known:
            parser.error(f"unknown experiment {w!r}; known: {', '.join(sorted(known))}")
    selected = [e for e in EXPERIMENTS if not args.experiments or e["id"] in args.experiments]

    os.makedirs(OUT_DIR, exist_ok=True)
    datasets_meta = load_datasets_meta()

    recompute = frozenset(args.dataset)
    built = {
        e["id"]: e
        for e in (build_experiment(exp, datasets_meta, args.force, recompute) for exp in selected)
        if e
    }

    # Keep the runs that were not rebuilt this pass but are already on disk, so
    # a partial run (`generate_results.py ovr_v2`) doesn't drop them from the
    # switcher. EXPERIMENTS order is the display order.
    index_path = os.path.join(OUT_DIR, "experiments.json")
    previous = {}
    if os.path.exists(index_path):
        with open(index_path, encoding="utf-8") as f:
            previous = {e["id"]: e for e in json.load(f)}
    index = []
    for exp in EXPERIMENTS:
        if exp["id"] in built:
            index.append(built[exp["id"]])
            continue
        manifest_path = os.path.join(OUT_DIR, exp["id"], "manifest.json")
        if os.path.exists(manifest_path):
            with open(manifest_path, encoding="utf-8") as f:
                n = len(json.load(f))
            index.append(index_entry(exp, n, set(previous.get(exp["id"], {}).get("variants", []))))

    with open(index_path, "w", encoding="utf-8") as f:
        json.dump(index, f, indent=2)

    summary = ", ".join(f"{e['id']} ({e['nDatasets']})" for e in index) or "none"
    print(f"\nexperiments.json: {summary}")


if __name__ == "__main__":
    main()
