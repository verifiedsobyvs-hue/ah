/** Intelligence: the planner, certification, themes, SPC and AQP. Plain JSON, typed by hand. */

import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { errorMessage, http } from '@/api/http'

const B = '/api/intel'

export type Mode = 'approve' | 'assist' | 'auto'

export interface PolicySettings {
  selfCeiling: number
  prodCeiling: number
  sharpeEscape: number
  prod: 'enforce' | 'advisory'
  holdout: 'require' | 'if_available' | 'off'
  holdoutKeep: number
  maxCorrelationAgeHours: number
  maxCheckAgeHours: number
  implausibleSharpe: number
}

export interface AqpSettings {
  tagPrefix: string
  region: string
  maxPicks: number
  minDescriptionChars: number
  minGrade: number
  maxRounds: number
  maxSimilarity: number
  autoApply: boolean
}

export interface SpcSettings {
  nPicks: number
  minPicks: number
  maxPicks: number
  maxChars: number
  menuSize: number
  runs: number
  maxRounds: number
  minOverlap: number
  model: string
  version: string
  frequency: string
  weight: string
  submitPath: string
  submitMethod: 'POST' | 'PUT' | 'PATCH'
  submitBody: string
  maxSubmitsPerDay: number
  mode: 'isin' | 'ticker'
  checkPrices: boolean
  minPriced: number
  autoSubmit: boolean
}

export interface IntelSettings {
  mode: Mode
  autopilot: boolean
  autoCertify: boolean
  dailySimulationBudget: number
  reserve: number
  maxOpenTasks: number
  taskSize: number
  intervalMinutes: number
  regions: string[]
  stopAfterDryTasks: number
  policy: PolicySettings
  aqp: AqpSettings
  spc: SpcSettings
  geniusThresholds: Record<string, number[]>
  pyramidAware: boolean
}

export interface IntelTask {
  id: number
  kind: string
  label: string
  title: string
  rationale: string
  cost: number
  expectedYield: number
  priority: number
  state: 'proposed' | 'approved' | 'running' | 'done' | 'rejected' | 'failed' | 'expired'
  origin: string
  decidedBy: string | null
  studyId: number | null
  result: { certified?: number; simulated?: number; error?: string }
  items: number
  preview: { e: string; s: Record<string, unknown>; why: string }[]
}

export interface PyramidTarget {
  categoryId: string
  region: string
  delay: number
  multiplier: number
  submitted: number
  need: number
  waiting: number
  short: number
  action: 'lit' | 'submit' | 'research'
  weight: number
}

export interface GeniusRow {
  level: string
  signals: { need: number; have: number; gap: number }
  pyramids: { need: number; have: number; gap: number }
  performance: { need: number; have: number | null; gap: number | null }
  met: { signals: boolean; pyramids: boolean; performance: boolean }
}

export interface Genius {
  current: string
  reachedByNumbers: string
  next: GeniusRow | null
  levels: GeniusRow[]
  quarter: string
  signals: number
  pyramids: number
  performance: number | null
  sources: Record<string, 'brain' | 'derived' | 'unavailable'>
  thresholdsNote: string
  reachable: boolean
  pyramidAware: boolean
  targets: PyramidTarget[]
  lit: number
  researchable: number
  readyToLight: PyramidTarget[]
}

export interface Insights {
  funnel: { quick: number; full: number; submitted: number; candidates: number; certified: number }
  failures: { check: string; alphas: number; fixable: boolean }[]
  settings: { neutralization: string; region: string; alphas: number; good: number; rate: number }[]
  certification: {
    screened: number
    certified: number
    screening: number
    refused: number
    certifyRate: number | null
    refusedFor: { reason: string; alphas: number }[]
    waitingOn: { step: string; alphas: number }[]
  }
  learned: Record<string, { neutralization?: string; decay?: number }>
  nearMisses: number
  quickUnverified: number
  themes: Theme[]
  themeWindows: ThemeWindow[]
  trackRecord: Record<string, { tasks: number; cost: number; certified: number; dry: number }>
  quota: { limit: number; used: number; remaining: number; queued: number }
  lastPlan: string | null
}

export interface Theme {
  theme: string
  region: string
  delay: number
  universe: string
  fields: number
  datasets: number
  used: number
  coverage: number
  multiplier: number | null
  crowding: number
}

export interface ThemeWindow {
  id: string
  name: string
  region: string
  delay: number
  start: string
  end: string
  daysLeft: number
  open: boolean
  tooLate: boolean
  multiplier: number
  source: string
}

export interface Requirement {
  name: string
  state: string
  detail: string
}

export interface Certification {
  certified: number
  waiting: number
  counts: Record<string, number>
  lastError: string | null
  rows: {
    alphaId: string
    status: string
    fresh: boolean
    selfCorrelation: number | null
    prodCorrelation: number | null
    steps: string[]
    requirements: Requirement[]
    evaluatedAt: string | null
    lastError: string | null
  }[]
}

export interface IntelEvent {
  id: number
  at: string
  level: string
  area: string
  message: string
}

export interface AqpDraft {
  alphaId: string
  expression: string
  description: string
  chars: number
  grade: { match: number; uniqueness: number; hypothesis: number; gaps: string[] } | null
  checks: { terms: number; missing: string[]; missingNumbers: string[]; share: number }
  problems: string[]
  rounds: number
  ok: boolean
  edited?: boolean
  similarity?: number
}

export interface AqpCandidate {
  alphaId: string
  expression: string
  sharpe: number | null
  osSharpe: number | null
  testSharpe: number | null
  selfCorr: number | null
  score: number
  describability: number
  perf: number
  oos: number | null
  basis: string
  notes: string
  operators: number
  fields: number
  state: 'selected' | 'eligible' | 'used' | 'excluded'
  reason: string
  family: number
  hasDraft: boolean
  draftOk: boolean
}

export interface AqpState {
  cycle: string
  maxPicks: number
  region: string
  fetchedAt: string | null
  eligible: number
  used: number
  suggested: string[]
  drafts: Record<string, AqpDraft>
  applied: { alphaId: string; at: string }[]
  candidates: AqpCandidate[]
}

export interface SpcRun {
  id: number
  name: string
  thesis: string
  status: 'draft' | 'ready' | 'submitted' | 'scored'
  config: {
    mode?: 'isin' | 'ticker'
    rounds?: {
      round: number
      problems: string[]
      evidence?: string[]
      stability: number
      menu: number
      priced: number | null
    }[]
    stability?: number
    tokens?: number
    passed?: boolean
  }
  picks: number
  chars: number
  submission: Record<string, unknown>
  menu?: {
    name: string
    isin: string
    mic: string
    country: string
    industry: string
    score: number
  }[]
  prompt?: string
  predictions?: { isin: string; mic: string; pair: string; name: string; reason: string }[]
  rejected?: { pair: string; name: string; why: string }[]
}

export interface SpcList {
  runs: SpcRun[]
  universe: number
  universeSources: string[]
  submitConfigured: boolean
  submittedToday: number
  dailyLimit: number
}

export const intel = {
  settings: () => http.get<IntelSettings>(`${B}/settings`),
  saveSettings: (s: IntelSettings) => http.put<IntelSettings>(`${B}/settings`, s),
  insights: () => http.get<Insights>(`${B}/insights`),
  genius: () => http.get<Genius>(`${B}/genius`),
  tasks: (closed = false) => http.get<IntelTask[]>(`${B}/tasks?include_closed=${closed}`),
  plan: () => http.post<{ created: number }>(`${B}/plan`),
  decide: (id: number, approve: boolean) =>
    http.post<IntelTask>(`${B}/tasks/${id}/decide`, { approve, run: true }),
  tick: () => http.post<{ started: number[]; skipped: number[] }>(`${B}/tick`),
  events: () => http.get<IntelEvent[]>(`${B}/events?limit=60`),
  certification: () => http.get<Certification>(`${B}/certification`),
  screen: (alphaIds: string[], sweep: boolean) =>
    http.post<{ queued: number; waiting: number }>(`${B}/certification/screen`, {
      alphaIds,
      sweep,
    }),
  themes: () => http.get<{ themes: Theme[]; windows: ThemeWindow[] }>(`${B}/themes`),
  aqp: () => http.get<AqpState>(`${B}/aqp`),
  aqpFetch: () => http.post<{ fetched: number; at: string; region: string }>(`${B}/aqp/fetch`),
  aqpPrepare: (alphaIds: string[], refresh = true) =>
    http.post<{ drafted: number; ready: number; picked: string[] }>(`${B}/aqp/prepare`, {
      alphaIds,
      refresh,
    }),
  aqpEdit: (alphaId: string, text: string) =>
    http.post<AqpDraft>(`${B}/aqp/edit`, { alphaId, text }),
  aqpCheck: (alphaIds: string[]) =>
    http.post<{ ok: boolean; errors: string[] }>(`${B}/aqp/check`, { alphaIds }),
  aqpApply: (alphaIds: string[]) =>
    http.post<{ applied: string[] }>(`${B}/aqp/apply`, { alphaIds, confirm: true }),
  aqpUntag: (alphaIds: string[], restore: boolean) =>
    http.post<{ removed: string[] }>(`${B}/aqp/untag`, { alphaIds, restore, confirm: true }),
  spcDraft: (
    brief: { theme: string; nStocks: number; style: string; notes: string },
    run: boolean,
  ) =>
    http.post<SpcRun & { run: { passed: boolean; error?: string } | null }>(`${B}/spc/draft`, {
      ...brief,
      run,
    }),
  spcThemes: (count: number, hint: string) =>
    http.post<{ ideas: { theme: string; why: string }[] }>(`${B}/spc/themes`, { count, hint }),
  spcPreview: (id: number) =>
    http.get<{
      request: { method: string; path: string; body: unknown } | null
      problems: string[]
      canSubmit: boolean
      usedToday: number
      autoSubmit: boolean
    }>(`${B}/spc/${id}/preview`),
  spcList: () => http.get<SpcList>(`${B}/spc`),
  spcGet: (id: number) => http.get<SpcRun>(`${B}/spc/${id}`),
  spcNew: (name: string, thesis: string, nPicks: number | null) =>
    http.post<SpcRun>(`${B}/spc`, { name, thesis, nPicks }),
  spcRun: (id: number) =>
    http.post<{
      passed: boolean
      picks: number
      chars: number
      tokens: number
      autoSubmit?: { submitted?: boolean; reason?: string }
    }>(`${B}/spc/${id}/run`),
  spcPackage: (id: number) =>
    http.get<{ prompt: string; pairs: string; csv: string }>(`${B}/spc/${id}/package`),
  spcSubmit: (id: number) =>
    http.post<{ submitted: boolean }>(`${B}/spc/${id}/submit`, { confirm: true }),
  spcMark: (id: number, status: 'submitted' | 'scored', note: string) =>
    http.post<SpcRun>(`${B}/spc/${id}/mark`, { status, note }),
  universeImport: (csv: string) =>
    http.post<{ kept: number; dropped: number }>(`${B}/spc/universe/import`, { csv }),
  universeFetch: () => http.post<{ kept: number; dropped: number }>(`${B}/spc/universe/fetch`),
}

/** A mutation that says what it did, says why it failed, and refreshes the Intelligence queries. */
export function useAct<A, R>(fn: (arg: A) => Promise<R>, done?: (r: R) => string | undefined) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: fn,
    onSuccess: (r) => {
      const message = done?.(r)
      if (message) toast.success(message)
      for (const key of ['intel', 'pool', 'tasks', 'today'])
        void queryClient.invalidateQueries({ queryKey: [key] })
    },
    onError: (error) => toast.error('That did not work', { description: errorMessage(error) }),
  })
}

// -- tools: Osmosis, quality, families, Power Pool, calendar, planner record, live test --------

export interface OsmosisAlpha {
  alphaId: string
  points: number
  sharpe2y: number
  turnover: number | null
  expression: string | null
}

export interface OsmosisScope {
  region: string
  delay: number
  submitted: number
  eligible: number
  method: string
  alphas: OsmosisAlpha[]
  leftOut: { alphaId: string; why: string }[]
  rules: Record<string, boolean>
  combinedSharpe: number | null
  avgCorrelation: number | null
  note?: string
}

export interface OsmosisPlan {
  scopes: OsmosisScope[]
  nextLock: string
  methods: string[]
  note: string
}

export interface QualityPart {
  score: number
  weight: number
  detail: string
}

export interface QualityRow {
  alphaId: string
  expression: string | null
  region: string
  delay: number
  certified: boolean
  score: number | null
  grade: 'A' | 'B' | 'C' | 'D' | null
  provisional: boolean
  parts: Record<string, QualityPart>
  missing: string[]
  weak: string[]
  yearly: Record<string, number>
}

export interface Family {
  size: number
  region: string
  delay: number
  submitted: number
  certified: number
  members: { alphaId: string; expression: string | null; sharpe: number | null }[]
}

export interface PoolCandidate {
  alphaId: string
  expression: string
  scope: string
  sharpe: number | null
  operators: number
  fields: number
  kind: 'hybrid' | 'pure'
  note: string
}

export interface PowerPool {
  month: string
  firstSubmission: string | null
  limit: { phase: string; perDay: number; monthly: boolean; note: string }
  todayPure: number
  slots: {
    scope: string
    used: number
    hybridSubmitted: number
    limit: number | null
    remaining: number | null
  }[]
  candidates: PoolCandidate[]
  rules: string
}

export interface CalendarEvent {
  date: string
  at?: string
  kind: string
  title: string
  note: string
  inDays: number
}

export interface Calendar {
  today: string
  quarter: { start: string; end: string; daysLeft: number; cutoff: string; phase: string }
  need: {
    daysLeft: number
    dailyCap: number
    capacity: number
    signalsGap?: number
    signalsPerDay?: number
    signalsReachable?: boolean
    nextLevel?: string | null
    pyramidsGap?: number
  }
  advice: string[]
  events: CalendarEvent[]
  genius: { level: string; reachable: boolean }
}

export interface KindRecord {
  kind: string
  tasks: number
  simulated: number
  certified: number
  dry: number
  per1000: number | null
  observed: number | null
  prior: number
  verdict: string
}

export interface Backtest {
  kinds: KindRecord[]
  shapes: { shape: string; simulated: number; certified: number; per1000: number }[]
  adoptable: Record<string, number>
  adopted: Record<string, number>
  minSims: number
  note: string
}

export interface SmokeStep {
  id: string
  label: string
  state: 'pass' | 'fail' | 'skip'
  detail: string
  ms: number
}

export interface SmokeResult {
  verdict: 'pass' | 'fail' | 'skipped'
  steps: SmokeStep[]
  ranAt: string
}

export interface SmokeRequest {
  alphaId?: string
  aqpAlphaId?: string
  confirmWrites: boolean
  simulate: boolean
}

export const tools = {
  osmosis: (p: { method?: string; maxAlphas?: number }) => {
    const q = new URLSearchParams()
    if (p.method) q.set('method', p.method)
    if (p.maxAlphas) q.set('maxAlphas', String(p.maxAlphas))
    return http.get<OsmosisPlan>(`${B}/osmosis?${q}`)
  },
  osmosisCsvUrl: (p: { method?: string; maxAlphas?: number }) => {
    const q = new URLSearchParams()
    if (p.method) q.set('method', p.method)
    if (p.maxAlphas) q.set('maxAlphas', String(p.maxAlphas))
    return `${B}/osmosis.csv?${q}`
  },
  quality: () => http.get<{ alphas: QualityRow[]; note: string }>(`${B}/quality`),
  families: () => http.get<{ families: Family[]; total: number; cap: number }>(`${B}/families`),
  powerPool: () => http.get<PowerPool>(`${B}/power-pool`),
  calendar: () => http.get<Calendar>(`${B}/calendar`),
  backtest: () => http.get<Backtest>(`${B}/backtest`),
  adopt: () => http.post<{ adopted: Record<string, number> }>(`${B}/backtest/adopt`),
  resetPriors: () => http.post<{ adopted: Record<string, number> }>(`${B}/backtest/reset`),
  smokeLast: () => http.get<{ last: SmokeResult | null; scratchTag: string }>(`${B}/smoke`),
  smoke: (b: SmokeRequest) => http.post<SmokeResult>(`${B}/smoke`, b),
}
