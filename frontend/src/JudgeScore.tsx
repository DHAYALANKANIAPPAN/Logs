export default function JudgeScore({ score }: { score: number }) {
  const value = Math.max(0, Math.min(100, Math.round(score * 100)))
  return (
    <div className="judge-score">
      <span>Review score <strong>{value}<small>/100</small></strong></span>
      <meter aria-label="Review score" min={0} max={100} value={value}/>
    </div>
  )
}
