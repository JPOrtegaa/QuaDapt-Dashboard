// Copy the generated Results-tab artifacts into public/data/results so Vite
// serves them. The tree is results/generated/{experiments.json, <experiment>/*.json}
// — one subfolder per experiment run (see scripts/generate_results.py).
//
// Incremental: a file whose size and mtime match the copy already there is
// skipped (each copy takes its source's mtime), and anything in the target that
// is no longer generated is deleted — so after an incremental generator build
// only the rebuilt datasets and run-wide files are copied, and the target still
// ends up a mirror of the generated .json files.
import { copyFileSync, mkdirSync, readdirSync, rmSync, rmdirSync, statSync, utimesSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const srcDir = resolve(root, 'results/generated')
const dstDir = resolve(root, 'public/data/results')

function statOrNull(path) {
  try {
    return statSync(path)
  } catch {
    return null
  }
}

// Same size and same mtime = already copied. utimes round-trips the mtime only
// to about a millisecond (it can round either way), hence the tolerance.
function upToDate(srcStat, dstStat) {
  return (
    dstStat !== null &&
    dstStat.isFile() &&
    dstStat.size === srcStat.size &&
    Math.abs(dstStat.mtimeMs - srcStat.mtimeMs) < 2
  )
}

// Copy every changed .json under `from`, recursing into the per-experiment
// folders. Returns the counts and adds every target path to `wanted`.
function syncJson(from, to, wanted, counts) {
  mkdirSync(to, { recursive: true })
  wanted.add(to)
  for (const entry of readdirSync(from)) {
    const src = resolve(from, entry)
    const dst = resolve(to, entry)
    const srcStat = statSync(src)
    if (srcStat.isDirectory()) {
      syncJson(src, dst, wanted, counts)
    } else if (entry.endsWith('.json')) {
      wanted.add(dst)
      if (upToDate(srcStat, statOrNull(dst))) {
        counts.unchanged++
      } else {
        copyFileSync(src, dst)
        utimesSync(dst, srcStat.atimeMs / 1000, srcStat.mtimeMs / 1000)
        counts.copied++
      }
    }
  }
}

// Delete whatever under `dir` was not just synced; drop folders left empty.
function prune(dir, wanted, counts) {
  for (const entry of readdirSync(dir)) {
    const path = resolve(dir, entry)
    if (statSync(path).isDirectory()) {
      prune(path, wanted, counts)
      if (!wanted.has(path) && readdirSync(path).length === 0) rmdirSync(path)
    } else if (!wanted.has(path)) {
      rmSync(path)
      counts.removed++
    }
  }
}

const counts = { copied: 0, unchanged: 0, removed: 0 }
const wanted = new Set()
syncJson(srcDir, dstDir, wanted, counts)
prune(dstDir, wanted, counts)
console.log(
  `copied ${counts.copied} files (${counts.unchanged} unchanged, ${counts.removed} removed) ` +
    `${srcDir} -> ${dstDir}`,
)
