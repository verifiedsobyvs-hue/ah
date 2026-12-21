/** Quality: how comfortably alphas pass, which ideas repeat, and what fits Power Pool. */

import { useQuery } from '@tanstack/react-query'
import { fmt } from '@/lib/format'
import {
  Badge,
  Empty,
  ErrorNotice,
  Notice,
  Page,
  PageHeader,
  Panel,
  Progress,
  type Tone,
} from '@/ui/kit'
import { type QualityRow, tools } from './api'

const GRADE: Record<string, Tone> = { A: 'profit', B: 'profit', C: 'warn', D: 'loss' }
const PART_LABEL: Record<string, string> = {
  headroom: 'Correlation headroom',
  consistency: 'Sharpe by year',
  drift: 'Out-of-sample drift',
  strength: 'Strength',
  cost: 'After costs',
}

function QualityPanel() {
  const q = useQuery({ queryKey: ['intel', 'quality'], queryFn: tools.quality })
  return (
    <Panel title="Quality of certified and waiting alphas" bodyClassName="flex flex-col gap-3 p-4">
      {q.error && <ErrorNotice error={q.error} />}
      {q.data && q.data.alphas.length === 0 && (
        <Empty title="Nothing to score yet">
          Certified alphas and clean Full alphas awaiting screening appear here.
        </Empty>
      )}
      {q.data?.alphas.map((a: QualityRow) => (
        <div key={a.alphaId} className="rounded-md border border-hairline bg-surface-2 p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="font-mono text-ink">{a.alphaId}</span>
              <span className="text-ink-subtle">
                {a.region} D{a.delay}
              </span>
              {a.certified && <Badge tone="profit">certified</Badge>}
            </div>
            <div className="flex items-center gap-2">
              {a.provisional && <Badge tone="warn">provisional</Badge>}
              <Badge tone={a.grade ? GRADE[a.grade] : 'muted'}>
                {a.grade ?? '—'} {a.score == null ? '' : fmt.ratio(a.score, 0)}
              </Badge>
            </div>
          </div>
          <div className="mt-1 truncate font-mono text-body-compact text-ink-subtle">
            {a.expression}
          </div>
          <div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {Object.entries(a.parts).map(([k, p]) => (
              <div key={k} className="text-body-compact">
                <div className="flex justify-between text-ink-muted">
                  <span>{PART_LABEL[k] ?? k}</span>
                  <span>{fmt.ratio(p.score * 100, 0)}</span>
                </div>
                <Progress value={p.score} label={PART_LABEL[k] ?? k} />
                <div className="mt-0.5 text-ink-subtle">{p.detail}</div>
              </div>
            ))}
          </div>
          {a.missing.length > 0 && (
            <div className="mt-2 text-body-compact text-ink-subtle">
              Not scored (no data yet): {a.missing.map((m) => PART_LABEL[m] ?? m).join(', ')}.
            </div>
          )}
          {a.weak.length > 0 && (
            <ul className="mt-2 list-disc pl-5 text-body-compact text-pnl-negative-text">
              {a.weak.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          )}
        </div>
      ))}
      {q.data && <div className="text-caption text-ink-subtle">{q.data.note}</div>}
    </Panel>
  )
}

function FamiliesPanel() {
  const q = useQuery({ queryKey: ['intel', 'families'], queryFn: tools.families })
  return (
    <Panel
      title="Families of near-duplicates"
      actions={q.data && <Badge tone="outline">cap {q.data.cap || 'off'} per market</Badge>}
      bodyClassName="flex flex-col gap-3 p-4"
    >
      {q.error && <ErrorNotice error={q.error} />}
      <p className="text-body-compact text-ink-subtle">
        Alphas share a family when they are the same idea with other windows, the same fields and
        operators in another order, or their daily PnL correlates at 0.9 or more. The planner skips
        ideas whose family you already hold.
      </p>
      {q.data && q.data.families.length === 0 && <Empty title="No repeated ideas found" />}
      {q.data?.families.slice(0, 20).map((f) => (
        <details
          key={f.members[0]?.alphaId}
          className="rounded-md border border-hairline bg-surface-2 p-3"
        >
          <summary className="flex cursor-pointer flex-wrap items-center gap-2">
            <span className="font-medium text-ink">
              {f.size} alphas, {f.region} D{f.delay}
            </span>
            <Badge tone="outline">{f.submitted} submitted</Badge>
            <Badge tone={f.certified ? 'profit' : 'muted'}>{f.certified} certified</Badge>
          </summary>
          <ul className="mt-2 flex flex-col gap-1">
            {f.members.map((m) => (
              <li key={m.alphaId} className="flex gap-3 text-body-compact">
                <span className="font-mono">{m.alphaId}</span>
                <span className="w-12 text-ink-subtle">{fmt.ratio(m.sharpe, 2)}</span>
                <span className="truncate font-mono text-ink-subtle">{m.expression}</span>
              </li>
            ))}
          </ul>
        </details>
      ))}
    </Panel>
  )
}

function PoolPanel() {
  const q = useQuery({ queryKey: ['intel', 'power-pool'], queryFn: tools.powerPool })
  const p = q.data
  return (
    <Panel title="Power Pool tracker" bodyClassName="flex flex-col gap-3 p-4">
      {q.error && <ErrorNotice error={q.error} />}
      {p && (
        <>
          <Notice tone="info" title={`${p.month}: ${p.limit.phase}, ${p.limit.perDay} pure a day`}>
            {p.limit.note} First Power Pool submission: {p.firstSubmission ?? 'none yet'}.{' '}
            {p.todayPure} pure submitted today. {p.rules}
          </Notice>
          {p.slots.length > 0 && (
            <div className="grid gap-2 sm:grid-cols-3">
              {p.slots.map((s) => (
                <div key={s.scope} className="rounded-md border border-hairline bg-surface-2 p-3">
                  <div className="font-medium text-ink">{s.scope}</div>
                  <div className="text-body-compact text-ink-subtle">
                    {s.limit == null
                      ? `${s.used} pure this month, no monthly quota yet`
                      : `${s.used} of ${s.limit} pure slots used, ${s.remaining} left`}
                  </div>
                  <div className="text-body-compact text-ink-subtle">
                    {s.hybridSubmitted} hybrid (exempt)
                  </div>
                </div>
              ))}
            </div>
          )}
          <div className="text-caption font-medium text-ink-muted">
            Unsubmitted alphas that fit Power Pool
          </div>
          {p.candidates.length === 0 ? (
            <Empty title="None fit yet" />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-body">
                <thead>
                  <tr className="text-left text-caption text-ink-muted">
                    <th className="py-1 pr-3">Alpha</th>
                    <th className="pr-3">Scope</th>
                    <th className="pr-3">Sharpe</th>
                    <th className="pr-3">Ops / fields</th>
                    <th>Kind</th>
                  </tr>
                </thead>
                <tbody>
                  {p.candidates.map((c) => (
                    <tr key={c.alphaId} className="border-t border-hairline" title={c.note}>
                      <td className="py-1 pr-3 font-mono">{c.alphaId}</td>
                      <td className="pr-3">{c.scope}</td>
                      <td className="pr-3">{fmt.ratio(c.sharpe, 2)}</td>
                      <td className="pr-3">
                        {c.operators} / {c.fields}
                      </td>
                      <td>
                        <Badge tone={c.kind === 'hybrid' ? 'profit' : 'warn'}>
                          {c.kind === 'hybrid' ? 'hybrid, exempt' : 'pure, uses a slot'}
                        </Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </Panel>
  )
}

export function QualityScreen() {
  return (
    <Page>
      <PageHeader
        title="Quality"
        description="The gate says yes or no. This shows how comfortably an alpha passes, which of your alphas repeat an idea, and what fits Power Pool."
      />
      <QualityPanel />
      <FamiliesPanel />
      <PoolPanel />
    </Page>
  )
}
