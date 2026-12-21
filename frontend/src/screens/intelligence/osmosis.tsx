/** Osmosis: this week's points plan per scope, from the daily PnL of your submitted alphas. */

import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { fmt } from '@/lib/format'
import {
  Badge,
  Empty,
  ErrorNotice,
  Field,
  Input,
  LINK,
  Notice,
  Page,
  PageHeader,
  Panel,
  Segmented,
} from '@/ui/kit'
import { type OsmosisScope, tools } from './api'

const METHODS = [
  { value: 'equal_risk', label: 'Equal risk' },
  { value: 'quality', label: 'Quality' },
  { value: 'half_kelly', label: 'Half Kelly' },
  { value: 'inverse_corr', label: 'Inverse correlation' },
  { value: 'equal_points', label: 'Equal points' },
] as const

const RULES: Record<string, string> = {
  total: 'Points add up',
  enoughAlphas: 'Enough alphas',
  pointsInRange: 'Points in range',
  lowCorrelation: 'Low correlation',
}

function Scope({ s }: { s: OsmosisScope }) {
  return (
    <Panel
      title={`${s.region} delay ${s.delay}`}
      actions={
        <div className="flex flex-wrap gap-2">
          <Badge tone="outline">{s.submitted} submitted</Badge>
          <Badge tone="outline">{s.eligible} eligible</Badge>
          {s.combinedSharpe != null && (
            <Badge tone="profit">combined Sharpe {fmt.ratio(s.combinedSharpe, 2)}</Badge>
          )}
          {s.avgCorrelation != null && (
            <Badge tone="outline">avg correlation {fmt.ratio(s.avgCorrelation, 2)}</Badge>
          )}
        </div>
      }
      bodyClassName="flex flex-col gap-3 p-4"
    >
      {s.note && (
        <Notice tone="warn" title="No plan for this scope">
          {s.note}
        </Notice>
      )}
      {s.alphas.length > 0 && (
        <>
          <div className="flex flex-wrap gap-2">
            {Object.entries(s.rules).map(([k, ok]) => (
              <Badge key={k} tone={ok ? 'profit' : 'warn'}>
                {RULES[k] ?? k}
              </Badge>
            ))}
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-body">
              <thead>
                <tr className="text-left text-caption text-ink-muted">
                  <th className="py-1 pr-3">Alpha</th>
                  <th className="pr-3">Points</th>
                  <th className="pr-3">Sharpe (2y)</th>
                  <th className="pr-3">Turnover</th>
                  <th>Expression</th>
                </tr>
              </thead>
              <tbody>
                {s.alphas.map((a) => (
                  <tr key={a.alphaId} className="border-t border-hairline">
                    <td className="py-1 pr-3 font-mono">{a.alphaId}</td>
                    <td className="pr-3 font-medium">{fmt.int(a.points)}</td>
                    <td className="pr-3">{fmt.ratio(a.sharpe2y, 2)}</td>
                    <td className="pr-3">{a.turnover == null ? '—' : fmt.pct(a.turnover, 0)}</td>
                    <td className="max-w-md truncate font-mono text-ink-subtle">{a.expression}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {s.leftOut.length > 0 && (
        <details className="text-body-compact text-ink-subtle">
          <summary className="cursor-pointer">{s.leftOut.length} left out</summary>
          <ul className="mt-1 list-disc pl-5">
            {s.leftOut.map((l) => (
              <li key={l.alphaId}>
                <span className="font-mono">{l.alphaId}</span>: {l.why}
              </li>
            ))}
          </ul>
        </details>
      )}
    </Panel>
  )
}

export function OsmosisScreen() {
  const [method, setMethod] = useState<string>('equal_risk')
  const [max, setMax] = useState(30)
  const params = { method, maxAlphas: max }
  const q = useQuery({
    queryKey: ['intel', 'osmosis', method, max],
    queryFn: () => tools.osmosis(params),
  })
  return (
    <Page>
      <PageHeader
        title="Osmosis"
        description="A weekly points plan per region and delay, built from the daily PnL of your submitted alphas. It plans only: nothing is sent to BRAIN, so you enter the points there."
        actions={
          <a className={LINK} href={tools.osmosisCsvUrl(params)} download>
            Download CSV
          </a>
        }
      />
      {q.error && <ErrorNotice error={q.error} />}
      <Panel title="Plan settings" bodyClassName="flex flex-wrap items-end gap-6 p-4">
        <Segmented
          label="Weighting"
          value={method}
          onChange={(v) => setMethod(v)}
          items={METHODS.map((m) => ({ value: m.value, label: m.label }))}
        />
        <Field label="Most alphas per scope">
          <Input
            type="number"
            min={1}
            max={100}
            value={max}
            onChange={(e) => setMax(Math.max(1, Math.min(100, Number(e.target.value) || 1)))}
            className="w-24"
          />
        </Field>
        {q.data && (
          <div className="text-body-compact text-ink-subtle">
            Next lock: {new Date(q.data.nextLock).toLocaleString()}
          </div>
        )}
      </Panel>
      {q.data && (
        <Notice tone="info" title="Check the limits against BRAIN">
          {q.data.note}
        </Notice>
      )}
      {q.isLoading && <div className="text-body text-ink-muted">Working out the plan…</div>}
      {q.data && q.data.scopes.length === 0 && (
        <Empty title="No submitted alphas">
          Osmosis plans over ACTIVE alphas with stored daily PnL. Sync your alphas first.
        </Empty>
      )}
      {q.data?.scopes.map((s) => (
        <Scope key={`${s.region}${s.delay}`} s={s} />
      ))}
    </Page>
  )
}
