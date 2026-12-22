/**
 * Alpha Quality Project: fetch your submitted alphas from BRAIN, choose the best three from
 * different idea families, have the assistant write each one's description, check it, and tag
 * it on BRAIN once you confirm.
 */

import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { fmt } from '@/lib/format'
import {
  Badge,
  Button,
  Checkbox,
  Disclosure,
  Empty,
  ErrorNotice,
  Metric,
  Notice,
  Page,
  PageHeader,
  Panel,
  Textarea,
} from '@/ui/kit'
import { type AqpDraft, type AqpState, intel, useAct } from './api'

const STATE_TONE = {
  selected: 'profit',
  eligible: 'outline',
  used: 'warn',
  excluded: 'warn',
} as const

function Draft({ d, state }: { d: AqpDraft; state: AqpState }) {
  const [text, setText] = useState(d.description)
  const edit = useAct(
    () => intel.aqpEdit(d.alphaId, text),
    () => 'Checked your edit',
  )
  const tagged = state.applied.some((a) => a.alphaId === d.alphaId)
  return (
    <li className="flex flex-col gap-2 rounded-md border border-hairline bg-surface-2 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="num text-ink">{d.alphaId}</span>
        <div className="flex flex-wrap gap-2">
          {tagged ? (
            <Badge tone="profit">tagged</Badge>
          ) : (
            <Badge tone={d.ok ? 'profit' : 'warn'}>{d.ok ? 'ready' : 'needs work'}</Badge>
          )}
          <Badge tone="outline">{fmt.int(d.chars)} chars</Badge>
          <Badge tone="outline">covers {fmt.pct(d.checks?.share, 0)} of the expression</Badge>
          {d.grade && (
            <Badge tone="outline">
              judge {d.grade.match}/{d.grade.uniqueness}/{d.grade.hypothesis}
            </Badge>
          )}
          {d.edited && <Badge tone="outline">edited</Badge>}
        </div>
      </div>
      {d.problems.length > 0 && (
        <p className="text-body-compact text-status-warning">{d.problems.join(' · ')}</p>
      )}
      <Disclosure summary="Read or edit the description">
        <div className="flex flex-col gap-2 p-3">
          <Textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            className="min-h-64 text-body-compact"
            disabled={tagged}
          />
          <div className="flex items-center gap-2">
            <Button
              size="sm"
              disabled={tagged || text === d.description}
              loading={edit.isPending}
              onClick={() => edit.mutate(undefined)}
            >
              Re-check my edit
            </Button>
            <span className="text-body-compact text-ink-subtle">
              Length and literal coverage are re-checked at once. The judge's scores are from the
              original text.
            </span>
          </div>
        </div>
      </Disclosure>
    </li>
  )
}

export function AqpScreen() {
  const q = useQuery({ queryKey: ['intel', 'aqp'], queryFn: intel.aqp, refetchInterval: 20_000 })
  const [picked, setPicked] = useState<string[]>([])
  const fetchAlphas = useAct(
    intel.aqpFetch,
    (r) => `Read ${r.fetched} submitted ${r.region} alpha(s) from BRAIN`,
  )
  const prepare = useAct(
    () => intel.aqpPrepare(picked),
    (r) => `${r.ready} of ${r.drafted} description(s) passed every check`,
  )
  const check = useAct(
    (ids: string[]) => intel.aqpCheck(ids),
    (r) => (r.ok ? 'BRAIN accepts this batch as it stands' : 'Something would stop this batch'),
  )
  const apply = useAct(
    (ids: string[]) => intel.aqpApply(ids),
    (r) => `Described and tagged ${r.applied.length} alpha(s) on BRAIN`,
  )
  const untag = useAct(
    (v: { ids: string[]; restore: boolean }) => intel.aqpUntag(v.ids, v.restore),
    (r) => `Removed the tag from ${r.removed.length} alpha(s)`,
  )
  const data = q.data
  const drafts = Object.values(data?.drafts ?? {})
  const tagged = (id: string) => data?.applied.some((a) => a.alphaId === id) ?? false
  const ready = drafts.filter((d) => d.ok && !tagged(d.alphaId))
  const room = Math.max(0, (data?.maxPicks ?? 3) - (data?.applied.length ?? 0))
  const batch = ready.slice(0, room).map((d) => d.alphaId)
  const toggle = (id: string) =>
    setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id]))
  return (
    <Page>
      <PageHeader
        title={`Alpha Quality Project${data ? ` · ${data.cycle}` : ''}`}
        description={`Up to ${data?.maxPicks ?? 3} ${data?.region ?? 'USA'} alphas a month carry the cycle tag. The app reads your submitted alphas from BRAIN, picks the best from different idea families, writes a description for each that names every field, operator and window, and checks it. Nothing is written to BRAIN until you confirm.`}
        actions={
          <div className="flex gap-2">
            <Button loading={fetchAlphas.isPending} onClick={() => fetchAlphas.mutate(undefined)}>
              Fetch from BRAIN
            </Button>
            <Button
              variant="primary"
              loading={prepare.isPending}
              onClick={() => prepare.mutate(undefined)}
            >
              {picked.length ? `Draft ${picked.length} chosen` : 'Pick the best and draft'}
            </Button>
          </div>
        }
      />
      {q.error && <ErrorNotice error={q.error} />}
      {fetchAlphas.error && <ErrorNotice error={fetchAlphas.error} title="Fetch failed" />}
      {prepare.error && <ErrorNotice error={prepare.error} title="Drafting failed" />}
      {data && (
        <div className="grid grid-cols-[repeat(auto-fit,minmax(9rem,1fr))] gap-3">
          <Metric size="sm" label="Eligible" value={fmt.int(data.eligible)} />
          <Metric size="sm" label="Used in earlier cycles" value={fmt.int(data.used)} />
          <Metric
            size="sm"
            label="Tagged this cycle"
            value={`${data.applied.length} of ${data.maxPicks}`}
          />
          <Metric
            size="sm"
            label="Last read from BRAIN"
            value={data.fetchedAt ? fmt.ago(data.fetchedAt) : 'never'}
          />
        </div>
      )}
      <Notice title="How the picks are chosen">
        Rank = 80% how well the alpha can be explained (few operators and fields, not close to
        another of yours) and 20% out-of-sample Sharpe. The three are taken from different idea
        families where possible. The score is this app&rsquo;s own heuristic; BRAIN does the real
        scoring. An alpha already used in an earlier cycle is never offered again.
      </Notice>

      <Panel
        title="Candidates"
        description="Your submitted alphas, best first. Tick some to draft those instead of the automatic picks."
        bodyClassName="p-4"
      >
        {(data?.candidates ?? []).length === 0 ? (
          <Empty title="No candidates">
            Press Fetch from BRAIN. None are active in the AQP region otherwise.
          </Empty>
        ) : (
          <ul className="flex flex-col gap-2">
            {data?.candidates.map((c) => (
              <li
                key={c.alphaId}
                className="flex items-start gap-3 rounded-md border border-hairline bg-surface-2 p-3"
              >
                <Checkbox
                  label={null}
                  aria-label={`Choose ${c.alphaId}`}
                  checked={picked.includes(c.alphaId)}
                  disabled={c.state !== 'eligible' && c.state !== 'selected'}
                  onChange={() => toggle(c.alphaId)}
                />
                <div className="flex min-w-0 flex-1 flex-col gap-1">
                  <code className="num text-body-compact break-all text-ink-muted">
                    {c.expression}
                  </code>
                  <div className="flex flex-wrap gap-2">
                    <Badge tone={STATE_TONE[c.state]}>{c.state}</Badge>
                    {data.suggested.includes(c.alphaId) && <Badge tone="profit">suggested</Badge>}
                    <Badge tone="outline">score {fmt.ratio(c.score)}</Badge>
                    <Badge tone="outline">
                      OS Sharpe {fmt.ratio(c.oos)} ({c.basis})
                    </Badge>
                    <Badge tone="outline">
                      {c.fields} field(s) · {c.operators} operator(s)
                    </Badge>
                    <Badge tone="outline">family {c.family + 1}</Badge>
                    {c.draftOk && <Badge tone="profit">draft ready</Badge>}
                  </div>
                  {(c.reason || c.notes) && (
                    <p className="text-body-compact text-ink-subtle">{c.reason || c.notes}</p>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </Panel>

      <Panel
        title="Drafts"
        actions={
          <div className="flex gap-2">
            <Button
              size="sm"
              disabled={batch.length === 0}
              loading={check.isPending}
              onClick={() => check.mutate(batch)}
            >
              Check against BRAIN
            </Button>
            <Button
              variant="primary"
              size="sm"
              disabled={batch.length === 0}
              loading={apply.isPending}
              onClick={() => {
                if (
                  window.confirm(
                    `Write the description and the tag ${data?.cycle} to ${batch.length} alpha(s) on BRAIN? Nothing is written unless every one passes. The tag can be removed here afterwards.`,
                  )
                )
                  apply.mutate(batch)
              }}
            >
              Confirm and tag {batch.length || ''}
            </Button>
          </div>
        }
        bodyClassName="flex flex-col gap-3 p-4"
      >
        {check.data && !check.data.ok && (
          <Notice tone="warn" title="This batch cannot be applied yet">
            {check.data.errors.join(' ')}
          </Notice>
        )}
        {apply.error && <ErrorNotice error={apply.error} title="Not applied" />}
        {drafts.length === 0 ? (
          <Empty title="No drafts yet" />
        ) : (
          <ul className="flex flex-col gap-3">
            {data && drafts.map((d) => <Draft key={d.alphaId + d.chars} d={d} state={data} />)}
          </ul>
        )}
      </Panel>

      {(data?.applied.length ?? 0) > 0 && data && (
        <Panel title="Tagged this cycle" bodyClassName="flex flex-col gap-2 p-4">
          {data.applied.map((a) => (
            <div key={a.alphaId} className="flex items-center justify-between gap-2">
              <span className="num text-ink">{a.alphaId}</span>
              <Button
                size="sm"
                loading={untag.isPending}
                onClick={() => {
                  if (
                    window.confirm(
                      `Remove ${data.cycle} from ${a.alphaId} and put its old description back?`,
                    )
                  )
                    untag.mutate({ ids: [a.alphaId], restore: true })
                }}
              >
                Undo
              </Button>
            </div>
          ))}
        </Panel>
      )}
    </Page>
  )
}
