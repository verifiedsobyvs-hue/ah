/**
 * Systematic Predictions Challenge.
 *
 * A thesis becomes a prompt that carries a menu of real instruments (ISINs check-digit
 * validated), is test-run several times on your assistant model, and has to pass every gate:
 * format, count, only menu instruments, no duplicates, stable between runs. The package is
 * what you submit; the app can submit for you only through an endpoint you configure.
 */

import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { fmt } from '@/lib/format'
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
  Textarea,
} from '@/ui/kit'
import { intel, type SpcRun, useAct } from './api'

function Universe({ count, sources }: { count: number; sources: string[] }) {
  const [csv, setCsv] = useState('')
  const imp = useAct(
    () => intel.universeImport(csv),
    (r) => `Universe loaded: ${r.kept} kept, ${r.dropped} dropped for a bad ISIN or MIC`,
  )
  const fetch = useAct(
    intel.universeFetch,
    (r) => `Universe fetched: ${r.kept} kept, ${r.dropped} dropped`,
  )
  return (
    <Panel
      title="Instrument universe"
      description="The pool the menu is built from. Each row keeps its source and load time, so a stale pair can be refreshed on its own. A valid check digit proves an ISIN is well formed, not that it exists."
      actions={
        <Button size="sm" loading={fetch.isPending} onClick={() => fetch.mutate(undefined)}>
          Fetch from Wikidata
        </Button>
      }
      bodyClassName="flex flex-col gap-3 p-4"
    >
      <p className="text-body text-ink">
        {count
          ? `${fmt.int(count)} instruments (${sources.join(', ')})`
          : 'Empty: import a CSV or fetch it.'}
      </p>
      {fetch.error && <ErrorNotice error={fetch.error} title="Fetch failed" />}
      {imp.error && <ErrorNotice error={imp.error} title="Import failed" />}
      <Disclosure summary="Import a CSV (name, isin, mic, optional country, industry, sector, symbol)">
        <div className="flex flex-col gap-2 p-3">
          <Textarea value={csv} onChange={(e) => setCsv(e.target.value)} className="num min-h-32" />
          <div>
            <Button
              size="sm"
              disabled={!csv.trim()}
              loading={imp.isPending}
              onClick={() => imp.mutate(undefined)}
            >
              Replace the universe
            </Button>
          </div>
        </div>
      </Disclosure>
    </Panel>
  )
}

function Entry({ id, canSubmit }: { id: number; canSubmit: boolean }) {
  const q = useQuery({ queryKey: ['intel', 'spc', id], queryFn: () => intel.spcGet(id) })
  const run = useAct(
    () => intel.spcRun(id),
    (r) =>
      r.passed
        ? r.autoSubmit?.submitted
          ? `Passed every gate with ${r.picks} picks and was submitted`
          : `Passed every gate with ${r.picks} picks`
        : 'Ran, but a gate failed. See the rounds below.',
  )
  const submit = useAct(
    () => intel.spcSubmit(id),
    () => 'Submitted',
  )
  const mark = useAct(
    (status: 'submitted' | 'scored') => intel.spcMark(id, status, ''),
    () => 'Recorded',
  )
  const pack = useAct(() => intel.spcPackage(id), undefined)
  const preview = useQuery({
    queryKey: ['intel', 'spc', id, 'preview'],
    queryFn: () => intel.spcPreview(id),
    enabled: q.data?.status === 'ready',
  })
  const [shown, setShown] = useState<{ prompt: string; pairs: string; csv: string } | null>(null)
  const r: SpcRun | undefined = q.data
  if (!r) return null
  const copy = (text: string) => void navigator.clipboard.writeText(text)
  return (
    <Panel
      title={r.name}
      actions={<Badge tone={r.status === 'draft' ? 'warn' : 'profit'}>{r.status}</Badge>}
      bodyClassName="flex flex-col gap-3 p-4"
    >
      <p className="text-body-compact text-pretty whitespace-pre-wrap text-ink-muted">{r.thesis}</p>
      <div className="flex flex-wrap gap-2">
        <Button
          variant="primary"
          size="sm"
          loading={run.isPending}
          onClick={() => run.mutate(undefined)}
        >
          Test and gate
        </Button>
        {r.status === 'ready' && (
          <>
            <Button
              size="sm"
              loading={pack.isPending}
              onClick={() => pack.mutate(undefined, { onSuccess: setShown })}
            >
              Show package
            </Button>
            <Button
              size="sm"
              disabled={!canSubmit || preview.data?.canSubmit === false}
              loading={submit.isPending}
              onClick={() => {
                if (
                  window.confirm(
                    'Submit this entry to BRAIN now? Do not repeat it if it times out; check BRAIN first.',
                  )
                )
                  submit.mutate(undefined)
              }}
            >
              Submit via configured endpoint
            </Button>
            <Button size="sm" onClick={() => mark.mutate('submitted')}>
              I submitted it on BRAIN
            </Button>
          </>
        )}
        {r.status === 'submitted' && (
          <Button size="sm" onClick={() => mark.mutate('scored')}>
            Mark scored
          </Button>
        )}
      </div>
      {run.error && <ErrorNotice error={run.error} title="Could not run" />}
      {r.status === 'ready' && preview.data && (
        <Disclosure summary="What Submit would send">
          <div className="flex flex-col gap-2 p-3 text-body-compact text-ink-muted">
            {preview.data.request ? (
              <pre className="num max-h-48 overflow-auto whitespace-pre-wrap">
                {preview.data.request.method} {preview.data.request.path}
                {'\n'}
                {JSON.stringify(preview.data.request.body, null, 2)}
              </pre>
            ) : (
              <p>No request yet.</p>
            )}
            {preview.data.problems.length > 0 && (
              <p className="text-status-warning">{preview.data.problems.join(' ')}</p>
            )}
          </div>
        </Disclosure>
      )}
      {submit.error && <ErrorNotice error={submit.error} title="Not submitted" />}
      <div className="grid grid-cols-[repeat(auto-fit,minmax(8rem,1fr))] gap-3">
        <Metric size="sm" label="Picks" value={fmt.int(r.picks)} />
        <Metric size="sm" label="Prompt chars" value={fmt.int(r.chars)} />
        <Metric size="sm" label="Run overlap" value={fmt.pct(r.config.stability)} />
        <Metric size="sm" label="Tokens" value={fmt.compact(r.config.tokens)} />
      </div>
      {(r.config.rounds ?? []).map((rd) => (
        <p key={rd.round} className="text-body-compact text-ink-subtle">
          Round {rd.round}:{' '}
          {r.config.mode === 'ticker' ? `${fmt.pct(rd.priced, 0)} priced` : `menu of ${rd.menu}`},
          overlap {fmt.pct(rd.stability, 0)} —{' '}
          {rd.problems.length ? rd.problems.join('; ') : 'every gate passed'}
          {rd.evidence?.length ? ` (${rd.evidence.join(' | ')})` : ''}
        </p>
      ))}
      {shown && (
        <div className="flex flex-col gap-2">
          {(['pairs', 'prompt', 'csv'] as const).map((k) => (
            <Disclosure
              key={k}
              summary={
                k === 'pairs'
                  ? r.config.mode === 'ticker'
                    ? 'Picks as tickers'
                    : 'Picks as ISIN|MIC'
                  : k === 'prompt'
                    ? 'Final prompt'
                    : 'CSV'
              }
              defaultOpen={k === 'pairs'}
            >
              <div className="flex flex-col gap-2 p-3">
                <pre className="num max-h-64 overflow-auto text-body-compact whitespace-pre-wrap text-ink-muted">
                  {shown[k]}
                </pre>
                <div>
                  <Button size="sm" onClick={() => copy(shown[k])}>
                    Copy
                  </Button>
                </div>
              </div>
            </Disclosure>
          ))}
        </div>
      )}
      {(r.rejected ?? []).length > 0 && (
        <Disclosure summary={`Refused picks (${r.rejected?.length})`}>
          <ul className="p-3 text-body-compact text-ink-subtle">
            {r.rejected?.map((x, i) => (
              <li key={i}>
                {x.name || x.pair}: {x.why}
              </li>
            ))}
          </ul>
        </Disclosure>
      )}
    </Panel>
  )
}

function Mode() {
  const st = useQuery({ queryKey: ['intel', 'settings'], queryFn: intel.settings })
  const save = useAct(intel.saveSettings, () => 'Saved')
  const cfg = st.data
  if (!cfg) return null
  const set = (patch: Partial<typeof cfg.spc>) =>
    save.mutate({ ...cfg, spc: { ...cfg.spc, ...patch } })
  return (
    <Panel
      title="How this entry is built and submitted"
      bodyClassName="flex flex-col gap-3 p-4"
      description="Menu mode picks only from verified ISIN|MIC instruments. Ticker mode lets the assistant name companies and tickers freely, as the reference app does, and every ticker has to have Yahoo Finance prices."
    >
      <Segmented
        label="Output"
        value={cfg.spc.mode}
        onChange={(mode) => set({ mode })}
        items={[
          { value: 'isin', label: 'Menu (ISIN|MIC)' },
          { value: 'ticker', label: 'Tickers (Yahoo prices)' },
        ]}
      />
      <div className="flex flex-wrap items-center gap-6">
        {cfg.spc.mode === 'ticker' && (
          <div className="flex items-center gap-2 text-body text-ink">
            <Switch
              aria-label="Check Yahoo prices"
              checked={cfg.spc.checkPrices}
              onChange={(checkPrices) => set({ checkPrices })}
            />
            Check every ticker has prices
          </div>
        )}
        <div className="flex items-center gap-2 text-body text-ink">
          <Switch
            aria-label="Submit automatically"
            checked={cfg.spc.autoSubmit}
            onChange={(autoSubmit) => set({ autoSubmit })}
          />
          Submit automatically once every gate passes
        </div>
      </div>
      {cfg.spc.autoSubmit && (
        <Notice tone="warn" title="Automatic submission is on">
          An entry that passes every gate is sent to BRAIN without a confirmation click. It is still
          capped at {cfg.spc.maxSubmitsPerDay} a day and never sent twice. Turn this off to confirm
          each one yourself.
        </Notice>
      )}
    </Panel>
  )
}

function Brief() {
  const [theme, setTheme] = useState('')
  const [n, setN] = useState(20)
  const [style, setStyle] = useState('long')
  const [notes, setNotes] = useState('')
  const ideas = useAct(
    () => intel.spcThemes(5, notes),
    () => 'Theme ideas ready',
  )
  const go = useAct(
    (run: boolean) => intel.spcDraft({ theme, nStocks: n, style, notes }, run),
    (r) =>
      r.run
        ? r.run.passed
          ? `Drafted and passed every gate with ${r.picks} picks`
          : 'Drafted. A gate failed: see the entry below'
        : 'Thesis drafted',
  )
  return (
    <Panel
      title="Draft with the assistant"
      description="Give a theme, or let the assistant suggest or choose one. It writes the thesis, and can then build, test and gate the entry in one go."
      bodyClassName="flex flex-col gap-3 p-4"
    >
      <Field
        label="Theme"
        hint="Type one, pick one of the assistant's ideas, or leave it empty and the assistant chooses."
      >
        <div className="flex gap-2">
          <Input
            value={theme}
            onChange={(e) => setTheme(e.target.value)}
            placeholder="Leave empty to let the assistant choose"
          />
          <Button loading={ideas.isPending} onClick={() => ideas.mutate(undefined)}>
            Suggest themes
          </Button>
        </div>
      </Field>
      {ideas.error && <ErrorNotice error={ideas.error} title="No ideas" />}
      {ideas.data && (
        <ul className="flex flex-col gap-2">
          {ideas.data.ideas.length === 0 && (
            <li className="text-body-compact text-ink-subtle">Nothing new this time. Try again.</li>
          )}
          {ideas.data.ideas.map((i) => (
            <li key={i.theme}>
              <button
                type="button"
                onClick={() => setTheme(i.theme)}
                className="w-full rounded-md border border-hairline bg-surface-2 p-3 text-left hover:border-ink-subtle"
              >
                <span className="text-body text-ink">{i.theme}</span>
                <span className="block text-body-compact text-ink-subtle">{i.why}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="flex flex-wrap gap-3">
        <Field label="Stocks to pick" className="w-36">
          <Input
            type="number"
            min={1}
            value={n}
            onChange={(e) => setN(Number(e.target.value))}
            className="num"
          />
        </Field>
        <Field label="Style" className="w-56">
          <Segmented
            label="Style"
            value={style}
            onChange={setStyle}
            items={[
              { value: 'long', label: 'Long' },
              { value: 'long/short', label: 'Long/short' },
            ]}
          />
        </Field>
      </div>
      <Field label="Notes (optional)">
        <Textarea value={notes} onChange={(e) => setNotes(e.target.value)} className="min-h-16" />
      </Field>
      {go.error && <ErrorNotice error={go.error} title="Could not draft" />}
      <div className="flex gap-2">
        <Button variant="primary" loading={go.isPending} onClick={() => go.mutate(true)}>
          Draft, test and gate
        </Button>
        <Button loading={go.isPending} onClick={() => go.mutate(false)}>
          Draft the thesis only
        </Button>
      </div>
    </Panel>
  )
}

export function SpcScreen() {
  const q = useQuery({ queryKey: ['intel', 'spc'], queryFn: intel.spcList })
  const [name, setName] = useState('')
  const [thesis, setThesis] = useState('')
  const create = useAct(
    () => intel.spcNew(name, thesis, null),
    () => 'Entry created',
  )
  return (
    <Page>
      <PageHeader
        title="Systematic Predictions Challenge"
        description="Write an investment thesis; the app builds a menu of verified instruments, tests the prompt, and only passes picks that are on the menu and stable between runs."
      />
      {q.error && <ErrorNotice error={q.error} />}
      <Notice title="What the app can and cannot do here">
        The assistant drafts and tests the entry, and the gates and the package are local.
        BRAIN&rsquo;s submission endpoint is not public, so Submit works only after you set its path
        in the SPC settings; otherwise copy the package into BRAIN&rsquo;s form yourself. It submits
        on its own only if you switch on automatic submission above.
        {q.data && ` Submitted today: ${q.data.submittedToday} of ${q.data.dailyLimit}.`}
      </Notice>
      <Mode />
      {q.data && <Universe count={q.data.universe} sources={q.data.universeSources} />}
      <Brief />
      <Panel title="New entry (write the thesis yourself)" bodyClassName="flex flex-col gap-3 p-4">
        <Field label="Name">
          <Input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} />
        </Field>
        <Field
          label="Thesis"
          hint="Say it in business terms: products, sectors, supply chains. At least 20 characters."
        >
          <Textarea
            value={thesis}
            onChange={(e) => setThesis(e.target.value)}
            className="min-h-28"
          />
        </Field>
        <div>
          <Button
            variant="primary"
            disabled={!name.trim() || thesis.trim().length < 20}
            loading={create.isPending}
            onClick={() =>
              create.mutate(undefined, {
                onSuccess: () => {
                  setName('')
                  setThesis('')
                },
              })
            }
          >
            Create entry
          </Button>
        </div>
      </Panel>
      {(q.data?.runs ?? []).length === 0 ? (
        <Empty title="No entries yet" />
      ) : (
        q.data?.runs.map((r) => <Entry key={r.id} id={r.id} canSubmit={q.data.submitConfigured} />)
      )}
    </Page>
  )
}
