/** Themes: what BRAIN is rewarding, how much of it you already cover, and alphas to cover more. */

import { useQuery } from '@tanstack/react-query'
import { fmt } from '@/lib/format'
import { Badge, Button, Empty, ErrorNotice, Notice, Page, PageHeader, Panel } from '@/ui/kit'
import { intel, useAct } from './api'

export function ThemesScreen() {
  const q = useQuery({ queryKey: ['intel', 'themes'], queryFn: intel.themes })
  const plan = useAct(
    intel.plan,
    (r) => `${r.created} new task(s) proposed. Review them on Intelligence.`,
  )
  return (
    <Page>
      <PageHeader
        title="Themes"
        description="Themes come from the catalog as last synced, so they are as current as your last sync. A themed dataset or field can raise the pyramid multiplier on a submitted Alpha."
        actions={
          <Button variant="primary" loading={plan.isPending} onClick={() => plan.mutate(undefined)}>
            Plan theme alphas
          </Button>
        }
      />
      {q.error && <ErrorNotice error={q.error} />}
      {(q.data?.windows ?? []).map((w) => (
        <Notice
          key={w.id}
          tone={w.tooLate ? 'warn' : 'info'}
          title={`${w.name}: ${w.open ? `${w.daysLeft} day(s) left` : 'not open'}`}
        >
          {w.region} delay {w.delay}, {w.start} to {w.end}, multiplier {w.multiplier}×.{' '}
          {w.tooLate
            ? 'Too late to start new work for this window: simulating, checking and submitting take hours. '
            : ''}
          From {w.source}; confirm dates and multipliers on BRAIN.
        </Notice>
      ))}
      <Panel title="Themes in your catalog" bodyClassName="p-4">
        {(q.data?.themes ?? []).length === 0 ? (
          <Empty title="No themed fields found">
            Sync the Data Explorer catalog: themes arrive with each dataset and field.
          </Empty>
        ) : (
          <ul className="flex flex-col gap-2">
            {q.data?.themes.map((t) => (
              <li
                key={`${t.theme}${t.region}${t.delay}${t.universe}`}
                className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-hairline bg-surface-2 p-3"
              >
                <div className="flex flex-col">
                  <span className="font-medium text-ink">{t.theme}</span>
                  <span className="text-body-compact text-ink-subtle">
                    {t.region} D{t.delay} {t.universe} · {fmt.int(t.fields)} fields in{' '}
                    {fmt.int(t.datasets)} dataset(s)
                  </span>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Badge tone={t.coverage < 0.5 ? 'warn' : 'profit'}>
                    you use {fmt.int(t.used)} ({fmt.pct(t.coverage, 0)})
                  </Badge>
                  <Badge tone="outline">multiplier {t.multiplier ?? '—'}</Badge>
                  <Badge tone="outline" title="Average Alphas per field: lower is less crowded">
                    crowding {fmt.ratio(t.crowding, 1)}
                  </Badge>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Panel>
    </Page>
  )
}
