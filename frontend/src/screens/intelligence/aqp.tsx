/** Alpha Quality Project: pick, describe and tag this month's best USA Alphas. */

import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { fmt } from '@/lib/format'
import {
  Badge,
  Button,
  Checkbox,
  Empty,
  ErrorNotice,
  Notice,
  Page,
  PageHeader,
  Panel,
} from '@/ui/kit'
import { intel, useAct } from './api'

export function AqpScreen() {
  const q = useQuery({ queryKey: ['intel', 'aqp'], queryFn: intel.aqp, refetchInterval: 20_000 })
  const [picked, setPicked] = useState<string[]>([])
  const prepare = useAct(
    () => intel.aqpPrepare(picked),
    (r) => `${r.ready} of ${r.drafted} description(s) passed every check`,
  )
  const apply = useAct(
    (ids: string[]) => intel.aqpApply(ids),
    (r) => `Tagged and described ${r.applied.length} alpha(s) on BRAIN`,
  )
  const data = q.data
  const drafts = Object.values(data?.drafts ?? {})
  const ready = drafts.filter((d) => d.ok && !data?.applied.some((a) => a.alphaId === d.alphaId))
  const toggle = (id: string) =>
    setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id]))
  return (
    <Page>
      <PageHeader
        title={`Alpha Quality Project${data ? ` · ${data.cycle}` : ''}`}
        description={`Up to ${data?.maxPicks ?? 3} USA Alphas per month carry the cycle tag. Candidates are ranked by how describable they are and how well they hold up out of sample; each gets a written description that names every field and operator, graded by your assistant model. Nothing is written to BRAIN until you confirm.`}
        actions={
          <Button
            variant="primary"
            loading={prepare.isPending}
            onClick={() => prepare.mutate(undefined)}
          >
            {picked.length ? `Draft ${picked.length} chosen` : 'Draft the best picks'}
          </Button>
        }
      />
      {q.error && <ErrorNotice error={q.error} />}
      {prepare.error && <ErrorNotice error={prepare.error} title="Drafting failed" />}
      <Notice title="How this is scored">
        BRAIN does the scoring; this screen only prepares and checks. The out-of-sample figure shown
        is the held-out test Sharpe when the vault has one, otherwise half the in-sample Sharpe,
        labelled as an estimate.
      </Notice>

      <Panel
        title="Candidates"
        description="Active USA Alphas not yet in this cycle, best first."
        bodyClassName="p-4"
      >
        {(data?.candidates ?? []).length === 0 ? (
          <Empty title="No candidates">
            Sync your Alphas, or none is Active in the AQP region.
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
                  onChange={() => toggle(c.alphaId)}
                />
                <div className="flex min-w-0 flex-1 flex-col gap-1">
                  <code className="num text-body-compact break-all text-ink-muted">
                    {c.expression}
                  </code>
                  <div className="flex flex-wrap gap-2">
                    <Badge tone="outline">score {fmt.ratio(c.score)}</Badge>
                    <Badge tone="outline">
                      OS Sharpe {fmt.ratio(c.testSharpe)} ({c.basis})
                    </Badge>
                    <Badge tone="outline">
                      {c.fields} field(s) · {c.operators} operator(s)
                    </Badge>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Panel>

      <Panel
        title="Drafts"
        actions={
          <Button
            variant="primary"
            size="sm"
            disabled={ready.length === 0}
            loading={apply.isPending}
            onClick={() => {
              if (
                window.confirm(
                  `Write the description and the tag ${data?.cycle} to ${ready.length} alpha(s) on BRAIN? The tag cannot be cleanly undone.`,
                )
              )
                apply.mutate(ready.map((d) => d.alphaId))
            }}
          >
            Confirm and tag {ready.length || ''}
          </Button>
        }
        bodyClassName="p-4"
      >
        {apply.error && <ErrorNotice error={apply.error} title="Not applied" />}
        {drafts.length === 0 ? (
          <Empty title="No drafts yet" />
        ) : (
          <ul className="flex flex-col gap-3">
            {drafts.map((d) => (
              <li
                key={d.alphaId}
                className="flex flex-col gap-2 rounded-md border border-hairline bg-surface-2 p-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="num text-ink">{d.alphaId}</span>
                  <div className="flex gap-2">
                    {data?.applied.some((a) => a.alphaId === d.alphaId) ? (
                      <Badge tone="profit">tagged</Badge>
                    ) : (
                      <Badge tone={d.ok ? 'profit' : 'warn'}>{d.ok ? 'ready' : 'needs work'}</Badge>
                    )}
                    <Badge tone="outline">{fmt.int(d.chars)} chars</Badge>
                    {d.grade && (
                      <Badge tone="outline">
                        {d.grade.match}/{d.grade.uniqueness}/{d.grade.hypothesis}
                      </Badge>
                    )}
                  </div>
                </div>
                {d.problems.length > 0 && (
                  <p className="text-body-compact text-status-warning">{d.problems.join(' · ')}</p>
                )}
                <p className="text-body-compact text-pretty whitespace-pre-wrap text-ink-muted">
                  {d.description}
                </p>
              </li>
            ))}
          </ul>
        )}
      </Panel>
    </Page>
  )
}
