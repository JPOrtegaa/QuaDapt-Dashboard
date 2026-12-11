"""
Read one QuaDapt run folder, whether ovr.py left it as CSV files or it was
converted to Parquet (the experiment repo's results_parquet.py).

The generators never touch files directly: they list a run's datasets with
list_datasets() and read every table through the returned dataset object, so
both formats give them the same DataFrames / arrays and the generated JSON is
byte-identical whichever format a run is in.

CSV run (one folder per dataset):

  <dataset>/<dataset>_results.csv          wide: qnt, batch_index, [t], c<cls>_p,
                                           c<cls>_p_normalized, c<cls>_real
  <dataset>/detector_trace.csv, distances.csv, distances_<name>.csv
  <dataset>/reshape_trace.csv
  <dataset>/<label>/training_distributions.csv, multiclass/training_distributions.csv
  <dataset>/test_scores/batch_<k>_<label>.csv, batch_<k>_multiclass.csv

Parquet run (<run>_parquet/, told apart by its _manifest/ folder):

  _manifest/<dataset>.json                 one per finished dataset
  <table>/<dataset>.parquet                one file per table and dataset
  _manifest/<dataset>+<part>.json,         a later run converted as a part of this
  <table>/<dataset>+<part>.parquet         one (only new rows, e.g. the {base}_det
                                           methods): read together with the dataset

Parquet differences the readers absorb: `results` is long (one row per CSV row
and class, classes in manifest["results_classes"] order), list cells are real
lists instead of JSON strings, `model_id` is the raw class label rather than
the per-class folder name (model_dir_name()), and batches are an integer
`batch_index` rather than a zero-padded file-name id. Nulls read as the empty
CSV cell they replace.

This module is deliberately self-contained: it does not import the experiment
repo's results_parquet.py (see CLAUDE.md, "Repo boundary").
"""

from __future__ import annotations

import csv
import functools
import json
import os

import numpy as np
import pandas as pd

csv.field_size_limit(10**8)

MANIFEST_DIR = "_manifest"
# A later run that only adds quantifiers to a converted one (e.g. the
# {base}_det detector run on top of the recommender run) is stored as a part:
# <table>/<dataset>+<part>.parquet and _manifest/<dataset>+<part>.json.
PART_SEP = "+"
RESULTS_SUFFIX = "_results.csv"
# ovr.py names batch files batch_{batch_index:04d}_<label>.csv; the score
# artifacts keep that zero-padded id, so Parquet batch indices are padded alike.
BATCH_ID_WIDTH = 4
# A CSV run keeps one reference file per detector (CDT's predates the naming
# scheme); a Parquet run has them all in `detector_reference`, by `detector`.
DISTANCE_FILES = {"cdt": "distances.csv", "ibdd": "distances_ibdd.csv"}
RESULT_KINDS = ("p", "p_normalized", "real")


def is_parquet_run(run_dir: str) -> bool:
    return os.path.isdir(os.path.join(run_dir, MANIFEST_DIR))


def model_dir_name(model_id: str) -> str:
    """The detector's folder / file name for a raw class label — a copy of
    sanitize_model_name() in the experiment repo's ovr.py ("No Failure" ->
    "No_Failure", " EbM" -> "_EbM")."""
    return model_id.replace(os.sep, "_").replace("/", "_").replace(" ", "_")


def batch_id(batch_index: int) -> str:
    return f"{int(batch_index):0{BATCH_ID_WIDTH}d}"


def _empty() -> np.ndarray:
    return np.asarray([], dtype=float)


def _parse_json_cell(cell) -> np.ndarray:
    """A CSV list cell ("[0.1, 0.2]" or a nested matrix); empty -> []."""
    if not isinstance(cell, str) or not cell:
        return _empty()
    return np.asarray(json.loads(cell), dtype=float)


def _list_cell(cell) -> np.ndarray:
    """A Parquet list<float> / list<list<float>> cell; null -> []."""
    if cell is None:
        return _empty()
    if len(cell) and not np.isscalar(cell[0]):
        return np.asarray([np.asarray(row, dtype=float) for row in cell], dtype=float)
    return np.asarray(cell, dtype=float)


# --- results: long (Parquet) -> wide (CSV) ----------------------------------

def results_long_to_wide(long: pd.DataFrame, classes: list[str], header: list[str] | None = None) -> pd.DataFrame:
    """Rebuild the wide <dataset>_results.csv frame from the long Parquet table.

    `long` holds one row per (CSV row, class), CSV rows in order and classes in
    `classes` order within each. Returns qnt, batch_index, [t], then
    c<cls>_p / c<cls>_p_normalized / c<cls>_real per class (or the order of the
    original CSV `header`, when given and it names the same columns). `t` is
    kept only when the run has it (not all null).
    """
    n_cls = len(classes)
    if n_cls == 0:
        raise ValueError("results: no classes")
    if len(long) % n_cls:
        raise ValueError(f"results: {len(long)} rows is not a multiple of {n_cls} classes")
    n = len(long) // n_cls
    long = long.reset_index(drop=True)

    cls = long["class"].astype(object).to_numpy().reshape(n, n_cls)
    if not (cls == np.asarray(classes, dtype=object)[None, :]).all():
        raise ValueError("results: rows are not in (CSV row, class) order")

    has_t = "t" in long.columns and bool(long["t"].notna().any())
    keys = ["qnt", "batch_index"] + (["t"] if has_t else [])
    first = long.iloc[::n_cls].reset_index(drop=True)
    for key in keys:
        block = long[key].astype(object).to_numpy().reshape(n, n_cls)
        same = (block == block[:, :1]) | pd.isna(block)
        if not same.all():
            raise ValueError(f"results: `{key}` differs between the class rows of one CSV row")

    data = {key: first[key] for key in keys}
    for kind in RESULT_KINDS:
        values = long[kind].to_numpy(dtype=float, na_value=np.nan).reshape(n, n_cls)
        for j, c in enumerate(classes):
            data[f"c{c}_{kind}"] = values[:, j]
    wide = pd.DataFrame(data)

    if header and set(header) == set(wide.columns) and len(header) == len(wide.columns):
        wide = wide[list(header)]
    return wide


def read_results(run_dir: str, dataset: str) -> pd.DataFrame:
    """The wide results frame of one dataset, for either run format."""
    if is_parquet_run(run_dir):
        return ParquetDataset(run_dir, dataset).read_results()
    return pd.read_csv(os.path.join(run_dir, dataset, f"{dataset}{RESULTS_SUFFIX}"))


def _file_stats(root: str) -> list:
    """[path relative to root, size, mtime_ns] of every file under root, sorted."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            path = os.path.join(dirpath, fn)
            st = os.stat(path)
            out.append([os.path.relpath(path, root).replace(os.sep, "/"), st.st_size, st.st_mtime_ns])
    return out


@functools.lru_cache(maxsize=None)
def _parquet_tables(run_dir: str) -> tuple[str, ...]:
    """The table folders of a Parquet run (every folder but _manifest/)."""
    return tuple(sorted(
        name for name in os.listdir(run_dir)
        if name != MANIFEST_DIR and os.path.isdir(os.path.join(run_dir, name))
    ))


# --- datasets ---------------------------------------------------------------

class CsvDataset:
    """One dataset folder of a CSV run."""

    format = "csv"

    def __init__(self, run_dir: str, csv_path: str, group: str | None = None):
        self.run_dir = run_dir
        self.csv_path = csv_path
        self.dir = os.path.dirname(csv_path)
        self.name = os.path.basename(csv_path)[: -len(RESULTS_SUFFIX)]
        self.group = group
        self.sort_key = os.path.relpath(csv_path, run_dir)
        self.label = self.sort_key

    def _file(self, *parts) -> str:
        return os.path.join(self.dir, *parts)

    def input_stats(self) -> list:
        """[relative path, size, mtime_ns] of every file in the dataset's folder
        (results, traces, score dumps) — what generate_results.py's cache
        fingerprints to tell whether the dataset changed since its last build."""
        return _file_stats(self.dir)

    @staticmethod
    def _row(path: str) -> dict:
        with open(path, newline="", encoding="utf-8") as handle:
            return next(csv.DictReader(handle))

    def read_results(self) -> pd.DataFrame:
        return pd.read_csv(self.csv_path)

    # drift detectors
    def detector_trace(self) -> pd.DataFrame | None:
        path = self._file("detector_trace.csv")
        if not os.path.isfile(path):
            return None
        return pd.read_csv(path, dtype={"model_id": str})

    def detector_reference(self, name: str) -> pd.DataFrame | None:
        """model_id-indexed thr_lower / thr_upper / distances (arrays), or None."""
        path = self._file(DISTANCE_FILES.get(name, f"distances_{name}.csv"))
        if not os.path.isfile(path):
            return None
        dist = pd.read_csv(path, dtype={"model_id": str})
        if "thr" in dist.columns and "thr_upper" not in dist.columns:
            dist = dist.rename(columns={"thr": "thr_upper"})
        for col in ("thr_lower", "thr_upper"):
            if col not in dist.columns:
                dist[col] = np.nan
        dist["distances"] = [_parse_json_cell(c) for c in dist["distances"]]
        return dist.set_index("model_id")

    # score dumps
    def score_labels(self) -> list[str]:
        """Folder names of the one-vs-rest detectors with a training dump."""
        return [
            name
            for name in os.listdir(self.dir)
            if name not in ("multiclass", "test_scores")
            and os.path.isfile(self._file(name, "training_distributions.csv"))
        ]

    def has_multiclass_training(self) -> bool:
        return os.path.isfile(self._file("multiclass", "training_distributions.csv"))

    def training_multiclass(self) -> np.ndarray:
        return _parse_json_cell(self._row(self._file("multiclass", "training_distributions.csv"))["training_scores"])

    def training_binary(self, label: str) -> tuple[np.ndarray, np.ndarray]:
        row = self._row(self._file(label, "training_distributions.csv"))
        return _parse_json_cell(row["pos_scores"]), _parse_json_cell(row["neg_scores"])

    def batch_ids(self) -> list[str]:
        test_dir = self._file("test_scores")
        if not os.path.isdir(test_dir):
            return []
        suffix = "_multiclass.csv"
        return sorted({
            fn[len("batch_"): -len(suffix)]
            for fn in os.listdir(test_dir)
            if fn.startswith("batch_") and fn.endswith(suffix)
        })

    def load_test_batches(self, batch_ids: list[str]) -> None:
        """Parquet reads the shipped batches in one pass; CSV reads per file."""

    def test_multiclass(self, batch_id: str) -> np.ndarray:
        row = self._row(self._file("test_scores", f"batch_{batch_id}_multiclass.csv"))
        return _parse_json_cell(row["incoming_test_scores"])

    def test_binary(self, batch_id: str, label: str) -> dict:
        """incoming / selP / selN score arrays and the incoming 0/1 labels
        (None when the run does not store them)."""
        row = self._row(self._file("test_scores", f"batch_{batch_id}_{label}.csv"))
        labels_cell = row.get("incoming_test_labels", "")
        return {
            "incoming": _parse_json_cell(row["incoming_test_scores"]),
            "selP": _parse_json_cell(row.get("selected_p_scores", "")),
            "selN": _parse_json_cell(row.get("selected_n_scores", "")),
            "labels": _parse_json_cell(labels_cell) if labels_cell else None,
        }

    def reshape_picks(self) -> dict:
        """{variant: {(batch_index, folder name): gamma}} from reshape_trace.csv, or {}."""
        path = self._file("reshape_trace.csv")
        if not os.path.isfile(path):
            return {}
        picks = {}
        with open(path, newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                key = (int(row["batch_index"]), model_dir_name(row["model_id"]))
                picks.setdefault(row["variant"], {})[key] = float(row["param"])
        return picks


class ParquetDataset:
    """One dataset of a Parquet run (<table>/<dataset>.parquet files)."""

    format = "parquet"

    def __init__(self, run_dir: str, name: str, manifest: dict | None = None, parts: dict | None = None):
        self.run_dir = run_dir
        self.name = name
        if manifest is None:
            with open(os.path.join(run_dir, MANIFEST_DIR, f"{name}.json"), encoding="utf-8") as f:
                manifest = json.load(f)
        self.manifest = manifest
        # Parts of the run converted on top of this dataset ({part: manifest}):
        # their tables are <table>/<dataset>+<part>.parquet and only add rows.
        self.parts = dict(parts or {})
        self.group = None
        # Same key a flat CSV run sorts this dataset by, so the processing order
        # (and with it general.json's dataset order) matches the CSV run's.
        self.sort_key = os.path.join(name, f"{name}{RESULTS_SUFFIX}")
        self.label = f"{name} [parquet{''.join(f' +{p}' for p in sorted(self.parts))}]"
        self._test = None  # {(batch_index, folder name or "multiclass"): row}
        self._train = None  # {folder name: (pos, neg)}

    def _stems(self) -> list[tuple[str, dict]]:
        """(file stem, manifest) of the dataset's own tables, then each part's."""
        return [(self.name, self.manifest)] + [
            (f"{self.name}{PART_SEP}{part}", self.parts[part]) for part in sorted(self.parts)
        ]

    def input_stats(self) -> list:
        """The manifests of the dataset and its parts, plus [table, stem, size,
        mtime_ns] of every Parquet file they own — what generate_results.py's
        cache fingerprints to tell whether the dataset changed since its last
        build."""
        out = []
        for stem, manifest in self._stems():
            out.append(["manifest", stem, manifest])
            for table in _parquet_tables(self.run_dir):
                path = os.path.join(self.run_dir, table, f"{stem}.parquet")
                if os.path.isfile(path):
                    st = os.stat(path)
                    out.append([table, stem, st.st_size, st.st_mtime_ns])
        return out

    def _paths(self, table: str) -> list[tuple[str, dict]]:
        out = []
        for stem, manifest in self._stems():
            path = os.path.join(self.run_dir, table, f"{stem}.parquet")
            if os.path.isfile(path):
                out.append((path, manifest))
        return out

    def _read(self, table: str, columns: list[str], filters=None) -> pd.DataFrame | None:
        """The table's rows from the dataset's own file and every part's."""
        frames = [pd.read_parquet(path, columns=columns, filters=filters) for path, _ in self._paths(table)]
        if not frames:
            return None
        return frames[0] if len(frames) == 1 else pd.concat(frames, ignore_index=True)

    def read_results(self) -> pd.DataFrame:
        # Each file is long in its own manifest's class order, so each is made
        # wide on its own; the parts are then appended in the run's columns.
        columns = ["qnt", "batch_index", "t", "class", *RESULT_KINDS]
        header = (self.manifest.get("headers") or {}).get("results")
        own_classes = [str(c) for c in self.manifest["results_classes"]]
        frames = []
        for path, manifest in self._paths("results"):
            classes = [str(c) for c in manifest["results_classes"]]
            if set(classes) != set(own_classes):
                raise ValueError(f"{path}: classes {classes} differ from the run's {own_classes}")
            wide = results_long_to_wide(pd.read_parquet(path, columns=columns), classes, header)
            frames.append(wide if not frames else wide.reindex(columns=frames[0].columns))
        if not frames:
            raise FileNotFoundError(f"{self.run_dir}: no results table for {self.name}")
        return frames[0] if len(frames) == 1 else pd.concat(frames, ignore_index=True)

    # drift detectors
    def detector_trace(self) -> pd.DataFrame | None:
        return self._read("detector_trace", ["batch_index", "detector", "model_id", "statistic", "drift"])

    def detector_reference(self, name: str) -> pd.DataFrame | None:
        dist = self._read(
            "detector_reference", ["detector", "model_id", "thr_lower", "thr_upper", "distances"],
            filters=[("detector", "==", name)],
        )
        if dist is None or dist.empty:
            return None
        dist = dist.drop(columns="detector")
        dist["distances"] = [_list_cell(c) for c in dist["distances"]]
        return dist.set_index("model_id")

    # score dumps
    def score_labels(self) -> list[str]:
        rows = self._read("training_binary", ["model_id"])
        return [] if rows is None else [model_dir_name(m) for m in rows["model_id"]]

    def has_multiclass_training(self) -> bool:
        rows = self._read("training_multiclass", ["model_id"])
        return rows is not None and not rows.empty

    def training_multiclass(self) -> np.ndarray:
        rows = self._read("training_multiclass", ["training_scores"])
        return _list_cell(rows["training_scores"].iloc[0])

    def training_binary(self, label: str) -> tuple[np.ndarray, np.ndarray]:
        if self._train is None:
            rows = self._read("training_binary", ["model_id", "pos_scores", "neg_scores"])
            self._train = {
                model_dir_name(m): (_list_cell(pos), _list_cell(neg))
                for m, pos, neg in zip(rows["model_id"], rows["pos_scores"], rows["neg_scores"])
            }
        try:
            return self._train[label]
        except KeyError:
            raise KeyError(f"{self.name}: no training scores for {label!r}") from None

    def batch_ids(self) -> list[str]:
        rows = self._read("test_scores_multiclass", ["batch_index"])
        if rows is None:
            return []
        return [batch_id(b) for b in sorted(set(rows["batch_index"].tolist()))]

    def load_test_batches(self, batch_ids: list[str]) -> None:
        """Read the test score rows of `batch_ids` once (test_scores_binary is
        most of a run's bytes: only the needed columns and batches)."""
        wanted = sorted({int(b) for b in batch_ids})
        self._test = {}
        if not wanted:
            return
        filters = [("batch_index", "in", wanted)]
        multi = self._read("test_scores_multiclass", ["batch_index", "incoming_test_scores"], filters)
        for b, scores in zip(multi["batch_index"], multi["incoming_test_scores"]):
            self._test[(int(b), "multiclass")] = {"incoming": _list_cell(scores)}
        binary = self._read(
            "test_scores_binary",
            ["batch_index", "model_id", "incoming_test_scores", "incoming_test_labels",
             "selected_p_scores", "selected_n_scores"],
            filters,
        )
        if binary is None:
            return
        for b, model_id, inc, truth, sel_p, sel_n in zip(
            binary["batch_index"], binary["model_id"], binary["incoming_test_scores"],
            binary["incoming_test_labels"], binary["selected_p_scores"], binary["selected_n_scores"],
        ):
            self._test[(int(b), model_dir_name(model_id))] = {
                "incoming": _list_cell(inc),
                "selP": _list_cell(sel_p),
                "selN": _list_cell(sel_n),
                "labels": None if truth is None else _list_cell(truth),
            }

    def _test_row(self, batch_id: str, key: str) -> dict:
        if self._test is None or (int(batch_id), key) not in self._test:
            # not prefetched: load it (with whatever was loaded before)
            self.load_test_batches([batch_id, *{b for b, _ in (self._test or {})}])
        try:
            return self._test[(int(batch_id), key)]
        except KeyError:
            raise KeyError(f"{self.name}: no test scores for batch {batch_id}, {key!r}") from None

    def test_multiclass(self, batch_id: str) -> np.ndarray:
        return self._test_row(batch_id, "multiclass")["incoming"]

    def test_binary(self, batch_id: str, label: str) -> dict:
        return self._test_row(batch_id, label)

    def reshape_picks(self) -> dict:
        rows = self._read("reshape_trace", ["batch_index", "model_id", "variant", "param"])
        if rows is None:
            return {}
        picks = {}
        for b, model_id, variant, param in zip(rows["batch_index"], rows["model_id"], rows["variant"], rows["param"]):
            picks.setdefault(variant, {})[(int(b), model_dir_name(model_id))] = float(param)
        return picks


def list_datasets(run_dir: str, layout: str = "flat") -> list:
    """Every finished dataset of one run folder, either format.

    CSV: every <dataset>_results.csv under the folder (ovr.py writes it last);
    `group` is the first folder level for a "grouped" layout. Parquet: one per
    _manifest/<dataset>.json (only finished datasets get one); Parquet runs are
    always flat.
    """
    if is_parquet_run(run_dir):
        if layout == "grouped":
            raise ValueError(f"{run_dir}: a Parquet run has no source folders; use layout 'flat'")
        own, parts = {}, {}
        manifest_dir = os.path.join(run_dir, MANIFEST_DIR)
        for fn in sorted(os.listdir(manifest_dir)):
            if not fn.endswith(".json"):
                continue
            with open(os.path.join(manifest_dir, fn), encoding="utf-8") as f:
                manifest = json.load(f)
            stem = fn[: -len(".json")]
            part = manifest.get("part")
            if part is None and PART_SEP in stem:
                part = stem.split(PART_SEP, 1)[1]
            name = manifest.get("dataset") or stem.split(PART_SEP, 1)[0]
            label = f"{name}{PART_SEP}{part}" if part else name
            if manifest.get("complete") is False:
                print(f"    ! skip {label}: Parquet manifest says incomplete")
                continue
            if part:
                if manifest.get("empty"):
                    continue  # the part ran nothing on this dataset (no tables)
                parts.setdefault(name, {})[part] = manifest
            else:
                own[name] = manifest
        for name in sorted(set(parts) - set(own)):
            print(f"    ! skip {name}: only part(s) {sorted(parts[name])}, no run manifest")
        return [ParquetDataset(run_dir, name, own[name], parts.get(name)) for name in sorted(own)]

    out = []
    for dirpath, _dirnames, filenames in os.walk(run_dir):
        for fn in filenames:
            if fn.endswith(RESULTS_SUFFIX):
                group = None
                if layout == "grouped":
                    group = os.path.relpath(dirpath, run_dir).split(os.sep)[0]
                out.append(CsvDataset(run_dir, os.path.join(dirpath, fn), group))
    return out
