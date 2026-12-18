// "_ibdd synthetic, " — which scores one gated family used on this batch:
// the training scores without drift; on drift the synthetic ones for
// <base>_<detector>, gamma1 or synthetic (whichever is closer) for
// QuaDapt_Detector (_det / _detcdt).
export default function FamilyUse({ family, drift, last }) {
  const used = !drift ? 'training' : family.startsWith('det') ? 'gamma1 / synthetic' : 'synthetic'
  return (
    <>
      <span className="mono">_{family}</span> {used}{last ? ' scores' : ', '}
    </>
  )
}
