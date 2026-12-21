/** Genius level and pyramid targets, read live from BRAIN. */

import { useQuery } from '@tanstack/react-query'
import { fmt } from '@/lib/format'
import { Badge, Button, Empty, ErrorNotice, Notice, Panel, type Tone } from '@/ui/kit'
import { type Genius, intel, type PyramidTarget } from './api'

const ACTION: Record<PyramidTarget['action'], { label: string; tone: Tone }> = {
  research: { label: 'Research', tone: 'warn' },
  submit: { label: 'Certified Alphas waiting', tone: 'profit' },
  lit: { label: 'Lit', tone: 'muted' },
}

function Bar({
  label,
  have,
  need,
  unit,
}: {
  label: string
  have: number | null
  need: number
  unit?: string
}) {
  const pct = have == null || need <= 0 ? 0 : Math.max(0, Math.min(100, (have / need) * 100))
  return (
    <div className="min-w-40 flex-1">
      <div className="flex justify-between text-caption text-ink-muted">
        <span>{label}</span>
        <span>
          {have == null ? 'not reported' : `${have}${unit ?? ''}`} / {need}
          {unit ?? ''}
        </span>
      </div>
      <div className="mt-1 h-2 rounded-full bg-surface-sunken">
        <div className="h-2 rounded-full bg-accent" style={{ width: `${pct}%` }} />
      </div>
    </div>
  )
}

function Standing({ g }: { g: Genius }) {
  const next = g.next
  const known = g.sources['level'] === 'brain'
  return (
    <div className="space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-2 text-body text-ink">
        <span className="font-semibold">{known ? g.current : 'Level not reported by BRAIN'}</span>
        {!known && <Badge tone="muted">numbers alone suggest {g.reachedByNumbers}</Badge>}
        <span className="text-ink-muted">quarter {g.quarter}</span>
      </div>
      {next ? (
        <>
          <div className="text-caption text-ink-muted">Toward {next.level}</div>
          <div className="flex flex-wrap gap-4">
            <Bar label="Signals" have={g.signals} need={next.signals.need} />
            <Bar label="Pyramids lit" have={g.pyramids} need={next.pyramids.need} />
            <Bar label="Combined performance" have={g.performance} need={next.performance.need} />
          </div>
        </>
      ) : (
        <div className="text-body text-ink-muted">No higher level to reach.</div>
      )}
      <div className="text-caption text-ink-muted">
        Source: signals {g.sources['signals']}, pyramids {g.sources['pyramids']}, performance{' '}
        {g.sources['performance']}. {g.thresholdsNote}
      </div>
    </div>
  )
}

export function GeniusPanel() {
  const q = useQuery({
    queryKey: ['intel', 'genius'],
    queryFn: intel.genius,
    refetchInterval: 120_000,
  })
  const g = q.data
  return (
    <Panel
      title="Genius level and pyramids"
      actions={
        <Button variant="secondary" loading={q.isFetching} onClick={() => q.refetch()}>
          Refresh from BRAIN
        </Button>
      }
    >
      {q.error && <ErrorNotice error={q.error} />}
      {q.isLoading && <div className="p-4 text-body text-ink-muted">Reading BRAIN…</div>}
      {g && (
        <>
          {!g.reachable && (
            <div className="p-4 pb-0">
              <Notice tone="warn" title="BRAIN's consultant summary could not be read">
                Level and performance are unavailable, so only figures rebuilt from your activity
                are shown. Sign in and refresh.
              </Notice>
            </div>
          )}
          <Standing g={g} />
          {g.readyToLight.length > 0 && (
            <div className="px-4 pb-3">
              <Notice tone="info" title="Certified Alphas would light these pyramids">
                {g.readyToLight
                  .map((p) => `${p.region} D${p.delay} ${p.categoryId} (${p.waiting} waiting)`)
                  .join(' · ')}
                . Submitting is your decision, on BRAIN.
              </Notice>
            </div>
          )}
          {g.targets.length === 0 ? (
            <Empty title="No pyramid data">
              Download fields for your markets and sign in to BRAIN, then refresh.
            </Empty>
          ) : (
            <div className="overflow-x-auto px-4 pb-4">
              <div className="mb-2 text-caption text-ink-muted">
                {g.lit} lit of {g.researchable} researchable pyramids.{' '}
                {g.pyramidAware
                  ? 'The planner is steering toward the top rows.'
                  : 'Pyramid-aware planning is off.'}
              </div>
              <table className="w-full text-body">
                <thead>
                  <tr className="text-left text-caption text-ink-muted">
                    <th className="py-1 pr-3">Pyramid</th>
                    <th className="pr-3">Multiplier</th>
                    <th className="pr-3">Submitted</th>
                    <th className="pr-3">Still needed</th>
                    <th className="pr-3">Waiting certified</th>
                    <th>Next step</th>
                  </tr>
                </thead>
                <tbody>
                  {g.targets.slice(0, 15).map((p) => (
                    <tr
                      key={`${p.categoryId}-${p.region}-${p.delay}`}
                      className="border-t border-line"
                    >
                      <td className="py-1 pr-3">
                        {p.region} D{p.delay} {p.categoryId}
                      </td>
                      <td className="pr-3">{fmt.ratio(p.multiplier, 2)}</td>
                      <td className="pr-3">{p.submitted}</td>
                      <td className="pr-3">{p.need}</td>
                      <td className="pr-3">{p.waiting}</td>
                      <td>
                        <Badge tone={ACTION[p.action].tone}>{ACTION[p.action].label}</Badge>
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
