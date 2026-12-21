/** Readiness: the calendar, the planner's own record, and a live test of the BRAIN paths. */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { toast } from 'sonner'
import { errorMessage } from '@/api/http'
import { fmt } from '@/lib/format'
import {
  Badge,
  Button,
  Checkbox,
  Empty,
  ErrorNotice,
  Field,
  Input,
  Notice,
  Page,
  PageHeader,
  Panel,
  type Tone,
} from '@/ui/kit'
import { type SmokeResult, tools } from './api'

function CalendarPanel() {
  const q = useQuery({ queryKey: ['intel', 'calendar'], queryFn: tools.calendar })
  const c = q.data
  return (
    <Panel title="Submission calendar" bodyClassName="flex flex-col gap-3 p-4">
      {q.error && <ErrorNotice error={q.error} />}
      {c && (
        <>
          <div className="flex flex-wrap gap-2">
            <Badge tone="outline">
              quarter {c.quarter.start} to {c.quarter.end}
            </Badge>
            <Badge tone={c.quarter.phase === 'last_month' ? 'warn' : 'profit'}>
              {c.quarter.phase === 'last_month' ? 'last month' : 'before the last month'}
            </Badge>
            <Badge tone="outline">{c.quarter.daysLeft} day(s) left</Badge>
            <Badge tone="outline">
              up to {c.need.capacity} more alphas at {c.need.dailyCap} a day
            </Badge>
          </div>
          {c.advice.map((a) => (
            <Notice
              key={a}
              tone={c.quarter.phase === 'last_month' ? 'warn' : 'info'}
              title="Timing"
            >
              {a}
            </Notice>
          ))}
          {!c.genius.reachable && (
            <div className="text-body-compact text-ink-subtle">
              BRAIN's Genius figures could not be read, so level gaps are missing. Sign in and
              reload.
            </div>
          )}
          <ul className="flex flex-col gap-1">
            {c.events.map((e) => (
              <li
                key={`${e.kind}${e.date}`}
                className="flex flex-wrap items-baseline gap-3 border-t border-hairline py-1.5 first:border-t-0"
              >
                <span className="w-24 font-mono text-body-compact text-ink-muted">{e.date}</span>
                <Badge tone="outline">in {e.inDays} d</Badge>
                <span className="text-ink">{e.title}</span>
                <span className="text-body-compact text-ink-subtle">{e.note}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </Panel>
  )
}

const VERDICT_TONE: Record<string, Tone> = {
  'beating its prior': 'profit',
  'below its prior': 'loss',
}

function RecordPanel() {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['intel', 'backtest'], queryFn: tools.backtest })
  const refresh = () => qc.invalidateQueries({ queryKey: ['intel'] })
  const adopt = useMutation({
    mutationFn: tools.adopt,
    onSuccess: (r) => {
      toast.success(`Adopted your own rates for ${Object.keys(r.adopted).length} kind(s) of task.`)
      void refresh()
    },
    onError: (e) => toast.error('Nothing adopted', { description: errorMessage(e) }),
  })
  const reset = useMutation({ mutationFn: tools.resetPriors, onSuccess: () => void refresh() })
  const d = q.data
  return (
    <Panel
      title="The planner's record"
      actions={
        <div className="flex gap-2">
          <Button variant="secondary" loading={adopt.isPending} onClick={() => adopt.mutate()}>
            Use my record as priors
          </Button>
          {d && Object.keys(d.adopted).length > 0 && (
            <Button variant="secondary" loading={reset.isPending} onClick={() => reset.mutate()}>
              Back to defaults
            </Button>
          )}
        </div>
      }
      bodyClassName="flex flex-col gap-3 p-4"
    >
      {q.error && <ErrorNotice error={q.error} />}
      {d && d.kinds.length === 0 && (
        <Empty title="No finished tasks yet">
          Approve and run planner tasks; their results are counted here once the alphas are
          screened.
        </Empty>
      )}
      {d && d.kinds.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-body">
            <thead>
              <tr className="text-left text-caption text-ink-muted">
                <th className="py-1 pr-3">Kind of task</th>
                <th className="pr-3">Tasks</th>
                <th className="pr-3">Simulations</th>
                <th className="pr-3">Certified</th>
                <th className="pr-3">Per 1,000</th>
                <th className="pr-3">Prior per 1,000</th>
                <th>Verdict</th>
              </tr>
            </thead>
            <tbody>
              {d.kinds.map((k) => (
                <tr key={k.kind} className="border-t border-hairline">
                  <td className="py-1 pr-3">{k.kind.replaceAll('_', ' ')}</td>
                  <td className="pr-3">{k.tasks}</td>
                  <td className="pr-3">{fmt.int(k.simulated)}</td>
                  <td className="pr-3">{k.certified}</td>
                  <td className="pr-3 font-medium">{k.per1000 ?? '—'}</td>
                  <td className="pr-3">{fmt.ratio(k.prior * 1000, 1)}</td>
                  <td>
                    <Badge tone={VERDICT_TONE[k.verdict] ?? 'muted'}>{k.verdict}</Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {d && d.shapes.length > 0 && (
        <>
          <div className="text-caption font-medium text-ink-muted">By template shape</div>
          <div className="flex flex-wrap gap-2">
            {d.shapes.slice(0, 16).map((s) => (
              <Badge key={s.shape} tone={s.certified ? 'profit' : 'muted'}>
                {s.shape}: {s.certified} of {s.simulated}
              </Badge>
            ))}
          </div>
        </>
      )}
      {d && (
        <div className="text-caption text-ink-subtle">
          {d.note} A kind needs {d.minSims} simulations before its rate can replace the prior.
        </div>
      )}
    </Panel>
  )
}

const STATE_TONE: Record<string, Tone> = { pass: 'profit', fail: 'loss', skip: 'muted' }

function SmokePanel() {
  const qc = useQueryClient()
  const last = useQuery({ queryKey: ['intel', 'smoke'], queryFn: tools.smokeLast })
  const [alphaId, setAlphaId] = useState('')
  const [aqpId, setAqpId] = useState('')
  const [confirm, setConfirm] = useState(false)
  const [simulate, setSimulate] = useState(false)
  const run = useMutation({
    mutationFn: tools.smoke,
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['intel', 'smoke'] }),
    onError: (e) => toast.error('The live test did not run', { description: errorMessage(e) }),
  })
  const result: SmokeResult | null | undefined = run.data ?? last.data?.last
  const go = () =>
    run.mutate({
      ...(alphaId.trim() ? { alphaId: alphaId.trim() } : {}),
      ...(aqpId.trim() ? { aqpAlphaId: aqpId.trim() } : {}),
      confirmWrites: confirm,
      simulate,
    })
  return (
    <Panel
      title="Live test"
      actions={
        <Button variant="primary" loading={run.isPending} onClick={go}>
          Run the live test
        </Button>
      }
      bodyClassName="flex flex-col gap-4 p-4"
    >
      <p className="text-body-compact text-ink-subtle">
        Checks the BRAIN paths this app was written without being able to run: your session,
        screening one alpha (check and both correlations), a description and tag write that is read
        back and then put back, and optionally one simulation. Nothing here submits an alpha.
      </p>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Alpha to screen" hint="Leave empty to use the best waiting candidate.">
          <Input
            value={alphaId}
            onChange={(e) => setAlphaId(e.target.value)}
            placeholder="e.g. Xk2m9a"
          />
        </Field>
        <Field
          label="Alpha for the tag test"
          hint={`Its description and tags are changed for a moment (scratch tag ${last.data?.scratchTag ?? 'ZZ_HARNESS_TEST'}) and restored. Use an unsubmitted alpha.`}
        >
          <Input value={aqpId} onChange={(e) => setAqpId(e.target.value)} placeholder="optional" />
        </Field>
      </div>
      <div className="flex flex-wrap gap-6">
        <Checkbox
          label="I confirm the write steps above"
          checked={confirm}
          onChange={(v) => setConfirm(v)}
        />
        <Checkbox
          label="Also run one simulation (spends 1)"
          checked={simulate}
          onChange={(v) => setSimulate(v)}
        />
      </div>
      {result && (
        <div className="flex flex-col gap-2">
          <div className="flex items-center gap-2">
            <Badge
              tone={
                result.verdict === 'pass' ? 'profit' : result.verdict === 'fail' ? 'loss' : 'muted'
              }
            >
              {result.verdict}
            </Badge>
            <span className="text-body-compact text-ink-subtle">
              {new Date(result.ranAt).toLocaleString()}
            </span>
          </div>
          <ul className="flex flex-col">
            {result.steps.map((s) => (
              <li
                key={s.id}
                className="flex flex-wrap items-baseline gap-3 border-t border-hairline py-1.5"
              >
                <Badge tone={STATE_TONE[s.state] ?? 'muted'}>{s.state}</Badge>
                <span className="text-ink">{s.label}</span>
                <span className="text-body-compact text-ink-subtle">{s.detail}</span>
                {s.ms > 0 && <span className="text-caption text-ink-subtle">{s.ms} ms</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </Panel>
  )
}

export function ReadinessScreen() {
  return (
    <Page>
      <PageHeader
        title="Readiness"
        description="When the quarter closes, what the planner has actually returned, and a test that the BRAIN connections work before you rely on them."
      />
      <CalendarPanel />
      <RecordPanel />
      <SmokePanel />
    </Page>
  )
}
