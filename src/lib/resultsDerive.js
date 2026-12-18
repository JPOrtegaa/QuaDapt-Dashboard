// Visual/statistical values DERIVED in the UI from the precomputed results
// JSON (binning, color scales) — mirrors the spirit of lib/derive.js for the
// Datasets tab. No AE/win-rate/etc. math happens here; that's all done by
// scripts/generate_results.py.

export const MINT = '#74e0a3' // our adapted (_syn) methods
export const GREY = '#7f8a80' // classic baselines
export const AMBER = '#e0a750' // regression / base-better
export const SAGE = '#c3e29a' // <base>_topline: per class, the best of training / syn / gamma / gamma1 (oracle)

// Method category -> color, per run. `default`: mint = our adapted (_syn)
// methods, grey = classic, sage = _topline. `family` (runs that gate QuaDapt
// with drift detectors): the classic / cdt / ibdd / syn / gamma palette of
// the experiment repo's analysis notebooks (royalblue / seagreen / darkorange
// / crimson / mediumpurple), so the dashboard reads like those figures; gamma1
// (the mixing-gamma reshape) is a darker purple, rebeccapurple, rec (the
// recommender, which the notebooks don't color yet) darkturquoise, det
// (QuaDapt_Detector gated on IBDD, uncolored in the notebooks too) gold, and
// detcdt (the same QuaDapt_Detector gated on CDT) hotpink.
export const VARIANT_PALETTES = {
  default: { classic: GREY, cdt: GREY, ibdd: GREY, syn: MINT, gamma: GREY, gamma1: GREY, rec: GREY, det: GREY, detcdt: GREY, topline: SAGE },
  family: {
    classic: '#4169e1', cdt: '#2e8b57', ibdd: '#ff8c00', syn: '#dc143c',
    gamma: '#9370db', gamma1: '#663399', rec: '#00ced1', det: '#ffd700', detcdt: '#ff69b4', topline: SAGE,
  },
}
export const VARIANT_LABELS = {
  classic: 'classic',
  cdt: 'QuaDapt_cdt',
  ibdd: 'QuaDapt_ibdd',
  syn: 'QuaDapt (_syn)',
  gamma: 'QuaDapt_gamma',
  gamma1: 'QuaDapt_gamma1',
  rec: 'QuaDapt_rec',
  det: 'QuaDapt_Detector (IBDD)',
  detcdt: 'QuaDapt_Detector (CDT)',
  topline: '_topline',
}

// Name-based fallbacks for artifacts that carry no flags (general.json's
// methodDatasetAE matrix, runs generated before `variant` existed). Mirror
// SYN_ALIASES / method_variant() in scripts/generate_results.py.
const SYN_ALIASES = new Set(['DySyn'])
export function isSynName(name) {
  return name.endsWith('_syn') || SYN_ALIASES.has(name)
}
export function isToplineName(name) {
  return name.endsWith('_topline')
}
export function methodVariant(name) {
  if (isToplineName(name)) return 'topline'
  if (name.endsWith('_cdt')) return 'cdt'
  if (name.endsWith('_ibdd')) return 'ibdd'
  if (name.endsWith('_gamma')) return 'gamma'
  if (name.endsWith('_gamma1')) return 'gamma1'
  if (name.endsWith('_rec')) return 'rec'
  if (name.endsWith('_det')) return 'det'
  if (name.endsWith('_detcdt')) return 'detcdt'
  if (isSynName(name)) return 'syn'
  return 'classic'
}
function variantOf(m) {
  return m.variant ?? (m.isTopline ? 'topline' : m.isSyn ? 'syn' : methodVariant(m.name ?? ''))
}

// The variants a dataset's methods belong to (classic, ibdd, det, ...).
export function datasetVariants(dataset) {
  return [...new Set((dataset?.methods ?? []).map(variantOf))]
}

// Category color of a method entry under the active run's palette.
export function methodColor(m, palette = VARIANT_PALETTES.default) {
  return palette[variantOf(m)]
}

// Y-axis label color: the classic baselines stay muted in the default palette
// (mint/sage bars carry the signal); the family palette names every variant.
export function methodLabelColor(m, palette = VARIANT_PALETTES.default) {
  const v = variantOf(m)
  if (palette === VARIANT_PALETTES.default) {
    return v === 'topline' ? SAGE : v === 'syn' ? '#eef1ec' : '#93998f'
  }
  return palette[v]
}
export function isAdaptedVariant(m) {
  return variantOf(m) !== 'classic'
}

// In cross-run compare mode the bar color encodes the *run*, not syn-vs-base
// (the bold Y-axis label carries that instead). Same palette as everywhere
// else — mint, sage, amber, then the muted greens.
const RUN_RAMP = [MINT, SAGE, AMBER, '#6fbf9c', '#93998f']
export function runColor(i) {
  return RUN_RAMP[i % RUN_RAMP.length]
}

// Bucket per-batch AE pairs by their total-variation distance from the
// dataset's global class prior, for the "error vs. prevalence shift" chart.
export function prevalenceShiftBins(tv, aeBase, aeSyn, nBins = 6) {
  const max = Math.max(...tv, 1e-6)
  const width = max / nBins || 1e-6
  const bins = Array.from({ length: nBins }, (_, i) => ({
    x0: i * width,
    x1: (i + 1) * width,
    x: (i + 0.5) * width,
    count: 0,
    sumBase: 0,
    sumSyn: 0,
  }))
  for (let i = 0; i < tv.length; i++) {
    const bi = Math.min(nBins - 1, Math.floor(tv[i] / width))
    const b = bins[bi]
    b.count++
    b.sumBase += aeBase[i]
    b.sumSyn += aeSyn[i]
  }
  return bins.map((b) => ({
    ...b,
    meanAEBase: b.count ? b.sumBase / b.count : null,
    meanAESyn: b.count ? b.sumSyn / b.count : null,
  }))
}

// Green (low error) -> amber (high error) heatmap cell color, scaled to the
// dataset's own min/max so every dataset's table reads relative to itself.
export function heatColor(v, min, max) {
  if (v == null) return 'transparent'
  const t = max > min ? Math.max(0, Math.min(1, (v - min) / (max - min))) : 0
  const lo = [116, 224, 163] // mint
  const hi = [224, 167, 80] // amber
  const rgb = lo.map((c, i) => Math.round(c + (hi[i] - c) * t))
  return `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${0.14 + t * 0.32})`
}

// Categorical palette for calibration-scatter class coloring — same ramp
// family as the Datasets tab's class-structure colors, reused here.
const CLASS_RAMP = [
  '#74e0a3', '#c3e29a', '#e0a750', '#6fbf9c', '#8fca97',
  '#63c586', '#3f7a6f', '#93998f', '#5f665e', '#2c5049',
]
export function classColor(i) {
  return CLASS_RAMP[i % CLASS_RAMP.length]
}

// ---- cross-run comparison ------------------------------------------------
// Shape every source of per-method AE into one
// `{ name: {meanAE, q1, q3, isSyn, isTopline} }` map so a single grouped-bar
// chart can render both the per-dataset card and the General aggregate.

// Per-dataset: the JSON already carries mean/Q1/Q3 across that dataset's batches.
export function methodStatsFromDataset(dataset) {
  const stats = {}
  for (const m of dataset.methods) {
    stats[m.name] = {
      meanAE: m.meanAE, q1: m.q1, q3: m.q3, isSyn: m.isSyn, isTopline: Boolean(m.isTopline),
      variant: m.variant ?? methodVariant(m.name),
    }
  }
  return stats
}

// Linear-interpolated quantile over an ascending array — numpy's default, so
// the UI numbers match a Python cross-check of the same artifact.
function quantile(sorted, p) {
  if (!sorted.length) return null
  const pos = (sorted.length - 1) * p
  const lo = Math.floor(pos)
  const hi = Math.ceil(pos)
  if (lo === hi) return sorted[lo]
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo)
}

// The datasets a run's cross-dataset method stats use: `methodPool` (the
// datasets every method ran on, shipped only when that leaves some out), else
// every dataset of the run.
export function methodPoolIds(general) {
  return general?.methodPool ?? general?.methodDatasetAE?.datasets ?? []
}

// Dataset ids in the method pool of every one of `generals` (runs don't share
// a dataset list, so a cross-run aggregate is only fair over the intersection).
export function sharedDatasetIds(generals) {
  if (!generals.length) return []
  const sets = generals.map((g) => new Set(methodPoolIds(g)))
  return methodPoolIds(generals[0]).filter((id) => sets.every((s) => s.has(id)))
}

// Macro-aggregate one run over `datasetIds`: the unit is a dataset's mean AE,
// so the whisker here is the spread ACROSS DATASETS — a different quantity
// from the per-dataset card's spread across batches. `n` reports how many of
// the requested datasets the method actually ran on.
export function aggregateMethodAE(general, datasetIds) {
  const matrix = general.methodDatasetAE
  if (!matrix) return {}
  const index = new Map(matrix.datasets.map((id, i) => [id, i]))
  const cols = datasetIds.map((id) => index.get(id)).filter((i) => i != null)

  const stats = {}
  for (const [name, row] of Object.entries(matrix.byMethod)) {
    const values = cols.map((i) => row[i]).filter((v) => v != null)
    if (!values.length) continue
    values.sort((a, b) => a - b)
    stats[name] = {
      meanAE: values.reduce((a, b) => a + b, 0) / values.length,
      q1: quantile(values, 0.25),
      q3: quantile(values, 0.75),
      isSyn: isSynName(name),
      isTopline: isToplineName(name),
      variant: methodVariant(name),
      n: values.length,
    }
  }
  return stats
}

// Grouped-bar rows: one row per method present in EVERY run, one numeric key
// per run plus its `__err` [below, above] pair for the IQR whisker. Sorted by
// the reference run's mean AE so the chart still reads best -> worst and
// switching the reference re-sorts, making rank changes visible. With
// `includeTopline` off the oracles leave the pool entirely (not counted as
// hidden either — they were never candidates).
export function buildRunCompareRows(statsByRun, runIds, referenceId, minCoverage = 0, includeTopline = true) {
  const present = runIds.filter((id) => statsByRun[id])
  if (!present.length) return { rows: [], runIds: present, hidden: 0, total: 0 }

  const covered = (s) => s && (s.n == null || s.n >= minCoverage)
  const reference = statsByRun[referenceId] ?? statsByRun[present[0]]
  const candidates = Object.keys(reference).filter((name) => includeTopline || !reference[name].isTopline)
  const total = candidates.length
  const names = candidates
    .filter((name) => present.every((id) => covered(statsByRun[id][name])))
    .sort((a, b) => reference[a].meanAE - reference[b].meanAE)

  const rows = names.map((name) => {
    const row = {
      name, isSyn: reference[name].isSyn, isTopline: reference[name].isTopline, variant: reference[name].variant,
    }
    for (const id of present) {
      const s = statsByRun[id][name]
      row[id] = s.meanAE
      row[`${id}__q1`] = s.q1
      row[`${id}__q3`] = s.q3
      row[`${id}__err`] = [s.meanAE - s.q1, s.q3 - s.meanAE]
    }
    return row
  })

  return { rows, runIds: present, hidden: total - names.length, total }
}
