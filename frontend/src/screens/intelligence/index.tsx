/**
 * Intelligence: where the next submittable Alpha comes from.
 *
 * The planner reads the vault, the catalog and today's allowance, proposes tasks with the
 * numbers behind each, and runs the ones you approve, or all of them when you switch on full
 * automation. An Alpha is only called submittable once BRAIN's own submission check has
 * resolved and both its self- and production correlation have been measured: Certification.
 */

import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { fmt, moment } from '@/lib/format'
import {
  Badge,
  Button,
  Disclosure,
  Empty,
  ErrorNotice,
  Field,
  Input,
  Metric,
  Notice,
  Page,
  PageHeader,
  Panel,
  Segmented,
  Switch,
  type Tone,
} from '@/ui/kit'
import { type IntelSettings, type IntelTask, intel, type Mode, useAct } from './api'
import { GeniusPanel } from './genius'

const POLL = 10_000

const MODES: { value: Mode; label: string; text: string }[] = [
  { value: 'approve', label: 'Approve first', text: 'Every task waits for your click.' },
  {
    value: 'assist',
    label: 'Assist',
    text: 'Tasks that spend no simulations run by themselves; the rest wait for you.',
  },
  {
    value: 'auto',
    label: 'Full automation',
    text: 'Everything runs inside the budget, the reserve and the open-task cap below.',
  },
]

const STATE_TONE: Record<IntelTask['state'], Tone | 'outline'> = {
  proposed: 'warn',
  approved: 'neutral',
  running: 'neutral',
  done: 'profit',
  rejected: 'muted',
  failed: 'loss',
  expired: 'muted',
}

function Controls({ settings }: { settings: IntelSettings }) {
  const [draft, setDraft] = useState(settings)
  const save = useAct(intel.saveSettings, () => 'Saved')
  const tick = useAct(intel.tick, (r) => `Round done: ${r.started.length} task(s) started`)
  const set = (patch: Partial<IntelSettings>) => {
    const next = { ...draft, ...patch }
    setDraft(next)
    save.mutate(next)
  }
  const num = (key: 'dailySimulationBudget' | 'reserve' | 'maxOpenTasks' | 'taskSize') => (
    <Input
      type="number"
      min={0}
      value={draft[key]}
      onChange={(e) => setDraft({ ...draft, [key]: Number(e.target.value) })}
      onBlur={() => save.mutate(draft)}
      className="num h-8"
    />
  )
  return (
    <Panel
      title="Autopilot"
      description="Approve each task, or let the planner run on its own. Nothing here ever submits an Alpha."
      actions={
        <Button size="sm" loading={tick.isPending} onClick={() => tick.mutate(undefined)}>
          Run a round now
        </Button>
      }
      bodyClassName="flex flex-col gap-4 p-4"
    >
      <Segmented
        label="Mode"
        value={draft.mode}
        onChange={(mode) => set({ mode })}
        items={MODES.map((m) => ({ value: m.value, label: m.label }))}
      />
      <p className="text-body-compact text-ink-subtle">
        {MODES.find((m) => m.value === draft.mode)?.text}
      </p>
      <div className="flex flex-wrap items-center gap-6">
        <div className="flex items-center gap-2 text-body text-ink">
          <Switch
            aria-label="Autopilot"
            checked={draft.autopilot}
            onChange={(autopilot) => set({ autopilot })}
          />
          Autopilot every {draft.intervalMinutes} min
        </div>
        <div className="flex items-center gap-2 text-body text-ink">
          <Switch
            aria-label="Screen automatically"
            checked={draft.autoCertify}
            onChange={(autoCertify) => set({ autoCertify })}
          />
          Screen candidates automatically
        </div>
        <div className="flex items-center gap-2 text-body text-ink">
          <Switch
            aria-label="Plan around pyramids"
            checked={draft.pyramidAware}
            onChange={(pyramidAware) => set({ pyramidAware })}
          />
          Plan around pyramids
        </div>
      </div>
      {draft.mode === 'auto' && (
        <div className="flex flex-col gap-2 rounded-md border border-hairline bg-surface-2 p-3">
          <p className="text-body-compact text-ink-subtle">
            In full automation every round also finishes the work that needs no simulations. Each of
            these is off until you turn it on:
          </p>
          <div className="flex flex-wrap items-center gap-6">
            <div className="flex items-center gap-2 text-body text-ink">
              <Switch
                aria-label="Tag AQP automatically"
                checked={draft.aqp.autoApply}
                onChange={(autoApply) => set({ aqp: { ...draft.aqp, autoApply } })}
              />
              Write and tag AQP picks (can be undone)
            </div>
            <div className="flex items-center gap-2 text-body text-ink">
              <Switch
                aria-label="Submit SPC automatically"
                checked={draft.spc.autoSubmit}
                onChange={(autoSubmit) => set({ spc: { ...draft.spc, autoSubmit } })}
              />
              Submit SPC entries that pass every gate
            </div>
          </div>
          <p className="text-body-compact text-ink-subtle">
            Alphas are never submitted by the app. That stays your click on BRAIN.
          </p>
        </div>
      )}
      {draft.mode === 'auto' && draft.autopilot && (
        <Notice tone="warn" title="Full automation is on">
          The planner will start simulations without asking, up to{' '}
          {fmt.int(draft.dailySimulationBudget)} a day, keeping {fmt.int(draft.reserve)} in reserve.
        </Notice>
      )}
      <div className="grid grid-cols-[repeat(auto-fit,minmax(10rem,1fr))] gap-3">
        <Field label="Daily budget (simulations)">{num('dailySimulationBudget')}</Field>
        <Field label="Reserve for your own work">{num('reserve')}</Field>
        <Field label="Open tasks at once">{num('maxOpenTasks')}</Field>
        <Field label="Alphas per task">{num('taskSize')}</Field>
      </div>
    </Panel>
  )
}

function TaskCard({ task }: { task: IntelTask }) {
  const decide = useAct(
    ({ approve }: { approve: boolean }) => intel.decide(task.id, approve),
    (t) => (t.state === 'rejected' ? 'Rejected' : 'Approved and started'),
  )
  const open = task.state === 'proposed'
  return (
    <li className="flex flex-col gap-2 rounded-md border border-hairline bg-surface-2 p-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="flex min-w-0 flex-col gap-0.5">
          <span className="font-medium text-balance break-words text-ink">{task.title}</span>
          <span className="text-caption text-ink-subtle">
            {task.label} · {task.origin}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={STATE_TONE[task.state]}>{task.state}</Badge>
          <Badge tone="outline">{task.cost ? `${fmt.int(task.cost)} sims` : 'free'}</Badge>
          {task.expectedYield > 0 && (
            <Badge tone="outline" title="Estimated share of its simulations that end certified">
              ~{fmt.pct(task.expectedYield)} certified
            </Badge>
          )}
        </div>
      </div>
      <p className="text-body-compact text-pretty text-ink-muted">{task.rationale}</p>
      {task.preview.length > 0 && (
        <Disclosure summary={`Preview ${task.preview.length} of ${task.items}`}>
          <ul className="flex flex-col gap-1">
            {task.preview.map((p) => (
              <li key={p.e + p.why} className="text-body-compact text-ink-subtle">
                <code className="num text-ink-muted">{p.e}</code> — {p.why}
              </li>
            ))}
          </ul>
        </Disclosure>
      )}
      {task.state === 'done' && (
        <p className="text-body-compact text-ink-subtle">
          {task.result.certified ?? 0} certified so far
          {task.result.simulated ? ` of ${task.result.simulated} simulated` : ''}.
        </p>
      )}
      {task.state === 'failed' && (
        <p className="text-body-compact text-status-warning">{task.result.error ?? ''}</p>
      )}
      {open && (
        <div className="flex gap-2">
          <Button
            variant="primary"
            size="sm"
            loading={decide.isPending}
            onClick={() => decide.mutate({ approve: true })}
          >
            Approve and run
          </Button>
          <Button
            size="sm"
            disabled={decide.isPending}
            onClick={() => decide.mutate({ approve: false })}
          >
            Reject
          </Button>
        </div>
      )}
    </li>
  )
}

export function IntelligenceScreen() {
  const settings = useQuery({ queryKey: ['intel', 'settings'], queryFn: intel.settings })
  const insights = useQuery({
    queryKey: ['intel', 'insights'],
    queryFn: intel.insights,
    refetchInterval: POLL * 3,
  })
  const tasks = useQuery({
    queryKey: ['intel', 'tasks', true],
    queryFn: () => intel.tasks(true),
    refetchInterval: POLL,
  })
  const cert = useQuery({
    queryKey: ['intel', 'cert'],
    queryFn: intel.certification,
    refetchInterval: POLL,
  })
  const events = useQuery({
    queryKey: ['intel', 'events'],
    queryFn: intel.events,
    refetchInterval: POLL,
  })
  const plan = useAct(intel.plan, (r) =>
    r.created ? `${r.created} new task(s) proposed` : 'Nothing new to propose',
  )
  const screen = useAct(
    () => intel.screen([], true),
    (r) => `${r.queued} alpha(s) queued for screening`,
  )
  const f = insights.data?.funnel
  const open = (tasks.data ?? []).filter((t) =>
    ['proposed', 'approved', 'running'].includes(t.state),
  )
  const closed = (tasks.data ?? []).filter(
    (t) => !['proposed', 'approved', 'running'].includes(t.state),
  )

  return (
    <Page>
      <PageHeader
        title="Intelligence"
        description="Analysis of your vault, the catalog and today's allowance, turned into tasks that lead to more submittable Alphas."
        actions={
          <Button variant="primary" loading={plan.isPending} onClick={() => plan.mutate(undefined)}>
            Analyse and plan
          </Button>
        }
      />
      {settings.error && <ErrorNotice error={settings.error} />}
      {settings.data && <Controls key={settings.dataUpdatedAt} settings={settings.data} />}

      <GeniusPanel />

      <Panel
        title="Where your Alphas stand"
        bodyClassName="grid grid-cols-[repeat(auto-fit,minmax(9rem,1fr))] gap-4 p-4"
      >
        <Metric
          label="Submittable"
          value={fmt.int(f?.certified)}
          tone="profit"
          hint="Fully screened"
        />
        <Metric label="Candidates" value={fmt.int(f?.candidates)} hint="Not yet screened" />
        <Metric label="Full mode" value={fmt.int(f?.full)} />
        <Metric label="Quick only" value={fmt.int(f?.quick)} hint="BRAIN never accepts these" />
        <Metric label="Submitted" value={fmt.int(f?.submitted)} />
        <Metric
          label="Simulations left today"
          value={fmt.int(insights.data?.quota.remaining)}
          hint={`${fmt.int(insights.data?.quota.queued)} queued`}
        />
      </Panel>

      <Panel
        title="Tasks"
        description="Each task lists exactly what it will simulate; approving it runs that, not whatever the vault holds later."
        bodyClassName="p-4"
      >
        {tasks.error && <ErrorNotice error={tasks.error} />}
        {open.length === 0 ? (
          <Empty title="No open tasks">Choose Analyse and plan to look for work.</Empty>
        ) : (
          <ul className="flex flex-col gap-3">
            {open.map((t) => (
              <TaskCard key={t.id} task={t} />
            ))}
          </ul>
        )}
        {closed.length > 0 && (
          <div className="mt-4">
            <Disclosure summary={`Finished and rejected (${closed.length})`}>
              <ul className="flex flex-col gap-3">
                {closed.map((t) => (
                  <TaskCard key={t.id} task={t} />
                ))}
              </ul>
            </Disclosure>
          </div>
        )}
      </Panel>

      <Panel
        title="Certification"
        description="Submittable means BRAIN's submission check resolved, self-correlation and production correlation measured and under the ceiling, a plausible Sharpe, and a held-out test that holds. Screening reads BRAIN; it spends no simulations."
        actions={
          <Button size="sm" loading={screen.isPending} onClick={() => screen.mutate(undefined)}>
            Screen all candidates
          </Button>
        }
        bodyClassName="flex flex-col gap-3 p-4"
      >
        {cert.data && (
          <p className="text-body-compact text-ink-subtle">
            {cert.data.certified} certified now · {cert.data.waiting} waiting for BRAIN ·{' '}
            {Object.entries(cert.data.counts)
              .map(([k, v]) => `${v} ${k}`)
              .join(' · ') || 'nothing screened yet'}
          </p>
        )}
        {cert.data?.lastError && <Notice tone="warn">{cert.data.lastError}</Notice>}
        <ul className="flex flex-col gap-2">
          {(cert.data?.rows ?? []).slice(0, 25).map((r) => (
            <li key={r.alphaId} className="rounded-md border border-hairline bg-surface-2 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <a className="num text-link underline" href={`/alpha/${r.alphaId}`}>
                  {r.alphaId}
                </a>
                <div className="flex gap-2">
                  <Badge
                    tone={
                      r.status === 'certified' && r.fresh
                        ? 'profit'
                        : r.status === 'refused'
                          ? 'loss'
                          : 'warn'
                    }
                  >
                    {r.status === 'certified' && !r.fresh ? 'stale' : r.status}
                  </Badge>
                  <Badge tone="outline">self {fmt.ratio(r.selfCorrelation)}</Badge>
                  <Badge tone="outline">prod {fmt.ratio(r.prodCorrelation)}</Badge>
                </div>
              </div>
              {r.status !== 'certified' && (
                <p className="mt-1 text-body-compact text-ink-subtle">
                  {r.requirements
                    .filter((q) => q.state !== 'pass')
                    .slice(0, 3)
                    .map((q) => `${q.name}: ${q.detail}`)
                    .join(' · ') || r.steps.join(', ')}
                </p>
              )}
            </li>
          ))}
        </ul>
      </Panel>

      <Panel
        title="Why alphas do not certify"
        description="Of the alphas BRAIN has been asked about, where they stop on the way to submittable."
        bodyClassName="grid gap-4 p-4 lg:grid-cols-2"
      >
        {!insights.data?.certification.screened ? (
          <Empty title="Nothing screened yet" />
        ) : (
          <>
            <div className="flex flex-col gap-1.5">
              <p className="text-body text-ink">
                {fmt.int(insights.data.certification.certified)} certified of{' '}
                {fmt.int(insights.data.certification.screened)} screened (
                {fmt.pct(insights.data.certification.certifyRate, 0)});{' '}
                {fmt.int(insights.data.certification.refused)} refused,{' '}
                {fmt.int(insights.data.certification.screening)} still screening.
              </p>
              {insights.data.certification.refusedFor.map((x) => (
                <div key={x.reason} className="flex justify-between text-body-compact">
                  <span className="text-ink-muted">{x.reason}</span>
                  <span className="num text-ink">{fmt.int(x.alphas)}</span>
                </div>
              ))}
            </div>
            <div className="flex flex-col gap-1.5">
              <p className="text-body text-ink">Waiting on</p>
              {insights.data.certification.waitingOn.length === 0 && (
                <p className="text-body-compact text-ink-subtle">Nothing: every step is done.</p>
              )}
              {insights.data.certification.waitingOn.map((x) => (
                <div key={x.step} className="flex justify-between text-body-compact">
                  <span className="text-ink-muted">{x.step.replaceAll('_', ' ')}</span>
                  <span className="num text-ink">{fmt.int(x.alphas)}</span>
                </div>
              ))}
              {Object.keys(insights.data.learned).length > 0 && (
                <p className="mt-2 text-body-compact text-ink-subtle">
                  The planner now uses your best settings:{' '}
                  {Object.entries(insights.data.learned)
                    .map(
                      ([region, v]) =>
                        `${region} ${[v.neutralization, v.decay ? `decay ${v.decay}` : ''].filter(Boolean).join(', ')}`,
                    )
                    .join('; ')}
                  .
                </p>
              )}
            </div>
          </>
        )}
      </Panel>

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="What fails most" bodyClassName="p-4">
          {(insights.data?.failures ?? []).length === 0 ? (
            <Empty title="No failures recorded" />
          ) : (
            <ul className="flex flex-col gap-1.5">
              {insights.data?.failures.map((x) => (
                <li key={x.check} className="flex items-center justify-between text-body">
                  <span className="text-ink">{x.check}</span>
                  <span className="flex gap-2">
                    {x.fixable && <Badge tone="profit">repairable</Badge>}
                    <span className="num text-ink-muted">{fmt.int(x.alphas)}</span>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Panel>
        <Panel
          title="Settings that work for you"
          description="Share of Full-mode Alphas with Sharpe ≥ 1 and nothing refusing, shrunk for small samples."
          bodyClassName="p-4"
        >
          {(insights.data?.settings ?? []).length === 0 ? (
            <Empty title="Not enough Alphas yet" />
          ) : (
            <ul className="flex flex-col gap-1.5">
              {insights.data?.settings.map((x) => (
                <li
                  key={x.neutralization + x.region}
                  className="flex items-center justify-between text-body"
                >
                  <span className="text-ink">
                    {x.region} · {x.neutralization}
                  </span>
                  <span className="num text-ink-muted">
                    {fmt.pct(x.rate)} of {fmt.int(x.alphas)}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </div>

      <Panel title="Activity" bodyClassName="p-4">
        {(events.data ?? []).length === 0 ? (
          <Empty title="Nothing logged yet" />
        ) : (
          <ul className="flex flex-col gap-1">
            {events.data?.map((e) => (
              <li key={e.id} className="text-body-compact text-ink-muted">
                <span className="num text-ink-subtle">{moment(e.at)?.toLocaleTimeString()}</span>{' '}
                <span className={e.level === 'error' ? 'text-status-warning' : ''}>
                  {e.message}
                </span>
              </li>
            ))}
          </ul>
        )}
      </Panel>
    </Page>
  )
}
