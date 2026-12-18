import FamilyUse from './FamilyUse'

// One detector's decision on the current batch for the selected class: did
// it flag drift, and therefore which scores each family it gates used.
export default function VerdictRow({ label, color, drift, families }) {
  const unknown = drift == null
  return (
    <div className="verdict-row">
      <span className="sw" style={{ background: color, opacity: drift ? 1 : 0.35 }} />
      <b style={{ color }}>{label}</b>
      <span>
        {unknown
          ? 'no trace for this batch'
          : <>
              {drift ? 'drift → ' : 'no drift → '}
              {families.map((f, i) => (
                <FamilyUse key={f} family={f} drift={drift} last={i === families.length - 1} />
              ))}
            </>}
      </span>
    </div>
  )
}
