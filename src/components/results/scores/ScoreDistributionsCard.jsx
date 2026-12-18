import { useState } from 'react'
import Card from '../../Card'
import Stat from '../../Stat'
import { CurvesIcon } from '../../Icons'
import ScoreSourceToggle from './ScoreSourceToggle'
import DetectorPills from './DetectorPills'
import BatchScrubber from './BatchScrubber'
import PickSourceToggle from './PickSourceToggle'
import DetectorVerdict from './DetectorVerdict'
import DensityLegend from './DensityLegend'
import DensityChart from './DensityChart'
import { useScoreTraining, useScoreBatch } from '../../../data/useResults'
import { detectorOptions, scoreState, MULTICLASS } from '../../../lib/scoresDerive'

const SUBTITLE = 'what each detector sees · kernel density of classifier scores over [0, 1] · pick a detector, then a batch'
const SUBTITLE_BINARY = 'what the detector sees · kernel density of classifier scores over [0, 1] · pick a batch'

// The training / test score distributions behind one dataset's detectors:
// the validation scores each one-vs-rest detector was fitted on, and, per
// test batch, the unlabeled incoming scores next to the synthetic positive /
// negative scores QuaDapt selected to explain them. Rendered only for runs
// that dumped raw scores (`manifest.scores`). In detector-gated runs
// (`detectors`, from the dataset JSON) the test view also says, per batch,
// whether each detector sent its gated methods to these synthetic scores.
// Runs with reshaped variants (`scores.picks`) can swap the dashed synthetic
// pick for the gamma-reshaped one. A binary dataset has a single detector
// (positive class vs. the other), so it gets no detector pills: only the
// training / test switch over that detector's positives and negatives.
export default function ScoreDistributionsCard({ experimentId, datasetId, scores, detectors = null, variants = null }) {
  const [view, setView] = useState('training')
  const [model, setModel] = useState(null)
  const [batchIndex, setBatchIndex] = useState(0)
  const [pick, setPick] = useState('syn')

  const { status: tStatus, data: training, error: tError } = useScoreTraining(experimentId, datasetId)
  const isTest = view === 'test'
  const { status: bStatus, data: batch, error: bError } = useScoreBatch(experimentId, datasetId, batchIndex, isTest)

  // Class labels are per dataset, so a model picked for another dataset falls
  // back to the first detector instead of pointing at a missing key.
  const binary = training?.labels.length === 1
  const activeModel = !training
    ? null
    : !binary && (model === MULTICLASS || training.labels.includes(model))
      ? model
      : training.labels[0]
  const subtitle = binary ? SUBTITLE_BINARY : SUBTITLE

  const right = <ScoreSourceToggle value={view} onChange={setView} />

  if (tStatus !== 'ready' || !training) {
    return (
      <Card wide icon={<CurvesIcon />} title="Score distributions" subtitle={subtitle} right={right} style={{ padding: '22px 24px' }}>
        <div className="chart-sub">
          {tStatus === 'error' ? `Failed to load scores/${datasetId}/training.json — ${tError}` : 'Loading score distributions…'}
        </div>
      </Card>
    )
  }

  const activePick = scores.picks?.includes(pick) ? pick : 'syn'
  const state = scoreState({ training, view, model: activeModel, batch: isTest ? batch : null, pick: activePick })
  const caption = isTest && bStatus === 'error' ? `Failed to load batch ${batchIndex} — ${bError}` : state.caption

  return (
    <Card wide icon={<CurvesIcon />} title="Score distributions" subtitle={subtitle} right={right} style={{ padding: '22px 24px' }}>
      <div className="dist-grid">
        <div className="dist-side">
          {!binary && (
            <>
              <div className="lbl">Detector</div>
              <DetectorPills options={detectorOptions(training)} selected={activeModel} onSelect={setModel} />
            </>
          )}

          {isTest && (
            <BatchScrubber
              index={batchIndex}
              count={scores.nBatches}
              total={scores.nBatchesTotal}
              batchId={batch?.id ?? training.batchIds[batchIndex]}
              onChange={setBatchIndex}
            />
          )}

          {isTest && activeModel !== MULTICLASS && (
            <PickSourceToggle picks={scores.picks} value={activePick} onChange={setPick} />
          )}

          {isTest && detectors && activeModel !== MULTICLASS && (
            <DetectorVerdict
              detectors={detectors}
              variants={variants}
              model={activeModel}
              batchIndex={Number(training.batchIds[batchIndex])}
            />
          )}

          <div className="divt dist-stats">
            {state.stats.map((s) => (
              <Stat key={s.label} label={s.label} value={s.value} valueColor={s.color} />
            ))}
          </div>

          <div className="note" style={{ lineHeight: 1.5 }}>{state.note}</div>
        </div>

        <div className="dist-main">
          <DensityLegend series={state.series} />
          <DensityChart x={training.x} series={state.series} yMax={state.yMax} />
          <div className="dist-caption">
            <span>{caption}</span>
            <span className="mono">{isTest ? `batch ${batchIndex + 1} / ${scores.nBatches}` : 'reference distribution'}</span>
          </div>
        </div>
      </div>
    </Card>
  )
}
