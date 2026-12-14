import { Cell, Pie, PieChart } from 'recharts'

export default function JudgeScore({ score }: { score: number }) {
  return <div aria-hidden="true">
    <PieChart width={56} height={56}>
      <Pie data={[{ value: score }, { value: 1 - score }]} dataKey="value" startAngle={90} endAngle={-270} innerRadius={24} outerRadius={28} stroke="none" isAnimationActive={false}>
        <Cell fill="var(--cyan)"/>
        <Cell fill="var(--line)"/>
      </Pie>
    </PieChart>
  </div>
}
