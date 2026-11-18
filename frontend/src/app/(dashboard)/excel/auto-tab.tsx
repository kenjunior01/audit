"use client"
/**
 * Análise Auto do Excel Studio — a porta de entrada mais simples possível.
 * Larga UM ficheiro (ou clica "Testar com exemplo") e recebe numa resposta:
 * folha+mapeamento detetados, perfil, qualidade 0-100 com checks, risco,
 * insights e próximos passos. Importar é sempre um clique explícito.
 * Reconciliação Auto: 2 ficheiros de uma vez, ou contra a base de dados.
 * Dossiê completo: 1 clique → importa, gera o painel REA e consolida tudo.
 * Alertas sugeridos: padrões detetados viram regras de alerta BI com 1 clique.
 */
import { useRef, useState } from 'react'
import { apiFetch } from '@/lib/api'
import { useRequireToken } from '@/lib/auth'
import { Card, CardContent } from "@/components/ui/card"
import {
  Zap, Upload, Loader2, CheckCircle2, AlertTriangle, XCircle,
  FileDown, Sparkles, Database, GitBranch, ArrowRight, FileSpreadsheet,
  GitCompareArrows, FileArchive, Bell, BellPlus, Check, ArrowLeftRight,
} from 'lucide-react'

const MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'

type Check = { id: string; label: string; status: 'pass' | 'warn' | 'fail'; detail: string }
type TopItem = { name: string; total: number; count: number; share: number }
type AutoResult = {
  file: string; sheet: string
  sheets: { name: string; rows: number }[]
  sheets_tried?: string[]
  mapping: Record<string, string>
  mapping_missing: string[]
  profile: {
    total_rows: number; valid_rows: number; skipped_rows: number
    columns: string[]; period_start: string | null; period_end: string | null
    days_span: number; vendors: number; categories: number
    total_amount: number; avg_amount: number; max_amount: number
    negatives: number; currencies: string[]
  }
  quality: { score: number; grade: string; grade_msg?: string; checks: Check[] }
  risk: {
    score: number; verdict: string; level: string; benford_applicable: boolean
    duplicates_exact: number; round_values: number; weekend: number; splits: number
  }
  insights: string[]
  top_vendors: TopItem[]
  by_category: TopItem[]
  next_steps: string[]
  alert_suggestions?: AlertSuggestion[]
}
type AlertRule = {
  name: string
  measure: any
  filters: any[]
  comparator: 'gt' | 'lt' | 'gte' | 'lte'
  threshold: number
  active: boolean
}
type AlertSuggestion = { key: string; title: string; why: string; rule: AlertRule }
type RecMatch = {
  a_id: string; b_id: string; a_vendor?: string; b_vendor?: string
  a_date?: string; b_date?: string; amount: number; weak?: boolean
}
type ReconcileResult = {
  file_a: string; sheet_a: string; file_b: string; source_b: string
  summary: {
    rows_a: number; rows_b: number; matched: number; unmatched_a: number
    unmatched_b: number; weak_matches: number; total_a: number; total_b: number
    difference: number
  }
  verdict: string; level: string; message: string
  insights: string[]
  matches: RecMatch[]
  unmatched_a: any[]; unmatched_b: any[]
}

const GRADE_STYLE: Record<string, { ring: string; chip: string }> = {
  A: { ring: 'text-emerald-400 border-emerald-500/40', chip: 'bg-emerald-950/60 text-emerald-300 border-emerald-700' },
  B: { ring: 'text-lime-400 border-lime-500/40', chip: 'bg-lime-950/60 text-lime-300 border-lime-700' },
  C: { ring: 'text-amber-400 border-amber-500/40', chip: 'bg-amber-950/60 text-amber-300 border-amber-700' },
  D: { ring: 'text-red-400 border-red-500/40', chip: 'bg-red-950/60 text-red-300 border-red-700' },
}
const CHECK_ICON: Record<string, { Icon: any; cls: string }> = {
  pass: { Icon: CheckCircle2, cls: 'text-emerald-400' },
  warn: { Icon: AlertTriangle, cls: 'text-amber-400' },
  fail: { Icon: XCircle, cls: 'text-red-400' },
}
const LEVEL_STYLE: Record<string, string> = {
  ok: 'border-emerald-700 bg-emerald-950/50 text-emerald-200',
  warn: 'border-amber-700 bg-amber-950/50 text-amber-200',
  high: 'border-red-700 bg-red-950/50 text-red-200',
}
const SEV_STYLE: Record<string, string> = {
  critico: 'border-red-800 bg-red-950/60 text-red-300',
  aviso: 'border-amber-800 bg-amber-950/60 text-amber-300',
  info: 'border-sky-800 bg-sky-950/60 text-sky-300',
}
const SEV_LABEL: Record<string, string> = {
  critico: 'crítico', aviso: 'aviso', info: 'info',
}

type CmpVendor = { vendor: string; a: number; b: number; delta: number; pct: number }
type CmpRep = { id: string; vendor_a: string; vendor_b: string
  amount_a: number | null; amount_b: number | null; same_amount: boolean }
type CompareResult = {
  file_a: string; file_b: string
  overview: { a: any; b: any; delta: { rows: number; total: number; total_pct: number } }
  vendors: { deltas: CmpVendor[]; top_increases: CmpVendor[]; top_decreases: CmpVendor[]
    new: CmpVendor[]; dropped: CmpVendor[] }
  patterns: { weekend: { a: number; b: number }; duplicates: { a: number; b: number }
    above_threshold: { a: number; b: number } }
  repeated_ids: { count: number; rows: CmpRep[] }
  verdict: string; level: string; message: string
  insights: string[]
}

// Narrativa de auditoria por IA (Nemotron → NIM, degradação graciosa)
type AiNarrative = {
  available: boolean; kind: string; text: string
  provider: string; model: string; latency_ms: number
}

// Insights IA (Nemotron sobre evidência dos motores; fallback determinístico)
type AiInsight = {
  title: string; severity: 'critico' | 'aviso' | 'info'
  body: string; evidence: string
}
type AiInsightsResult = {
  engine: 'ia' | 'regras'; summary: string; insights: AiInsight[]
  provider: string; model: string; latency_ms: number
  rows: number; source?: string
}
// Qualidade de Dados IA (perfil determinístico coluna a coluna + parecer Nemotron)
type AiFinding = {
  title: string; severity: 'critico' | 'aviso' | 'info'
  column: string; body: string; evidence: string
}
type AiQualityResult = {
  engine: 'ia' | 'regras'; summary: string; findings: AiFinding[]
  provider: string; model: string; latency_ms: number
  rows: number; clean_score: number; source?: string
}
// Amostragem IA (amostra determinística com seed + justificação Nemotron)
type SmpRow = {
  row_no: number; transaction_id: string; vendor: string
  category: string; timestamp: string; status: string
  amount: number | null; reasons: string[]
}
type AiSamplingResult = {
  engine: 'ia' | 'regras'; summary: string; notes: string
  sample: SmpRow[]; buckets: Record<string, number>
  size: number; seed: number
  coverage_rows_pct: number; coverage_value_pct: number
  provider: string; model: string; latency_ms: number
  rows: number; source?: string
}

const fmt = (v: any) => new Intl.NumberFormat('pt-PT', { maximumFractionDigits: 2 }).format(Number(v) || 0)

function CardHeader_({ title, icon }: { title: string; icon: React.ReactNode }) {
  return (
    <div className="flex items-center gap-2 pb-3 border-b border-slate-800 mb-3">
      {icon}
      <h3 className="text-sm font-semibold text-slate-200">{title}</h3>
    </div>
  )
}

async function downloadPost(path: string, body: FormData, filename: string) {
  const res = await apiFetch(path, { method: 'POST', body })
  if (!res.ok) {
    let msg = `Erro ${res.status}`
    try { const d = await res.json(); if (d?.error) msg = d.error } catch { /* binário */ }
    throw new Error(msg)
  }
  const blob = await res.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url; a.download = filename
  document.body.appendChild(a); a.click(); a.remove()
  URL.revokeObjectURL(url)
}

/**
 * Comentário do Auditor (IA): narrativa escrita pela cadeia de motores
 * (NVIDIA NIM Nemotron → motor local) sobre o resultado determinístico.
 * Sem motor → nota discreta; nunca bloqueia o fluxo.
 */
function NarrativeCard({ nar, loading, title }: {
  nar: AiNarrative | null; loading: boolean; title: string
}) {
  if (loading) {
    return (
      <Card className="bg-slate-900 border-slate-800">
        <CardHeader_ title={title} icon={<Sparkles className="w-4 h-4 text-violet-400" />} />
        <CardContent className="pt-0 flex items-center gap-2 text-xs text-slate-500">
          <Loader2 className="w-3.5 h-3.5 animate-spin" /> A gerar comentário com IA…
        </CardContent>
      </Card>
    )
  }
  if (!nar) return null
  if (!nar.available) {
    return (
      <Card className="bg-slate-900 border-slate-800">
        <CardHeader_ title={title} icon={<Sparkles className="w-4 h-4 text-slate-500" />} />
        <CardContent className="pt-0">
          <p className="text-xs text-slate-500">
            IA indisponível neste momento — o comentário determinístico do motor
            continua disponível acima e nos relatórios gerados.
          </p>
        </CardContent>
      </Card>
    )
  }
  const provLabel = nar.provider === 'nvidia' ? 'NVIDIA NIM'
    : nar.provider === 'primary' ? 'Motor local' : nar.provider || 'IA'
  return (
    <Card className="bg-slate-900 border-violet-900/50">
      <CardHeader_ title={title} icon={<Sparkles className="w-4 h-4 text-violet-400" />} />
      <CardContent className="pt-0 space-y-2">
        {nar.text.split('\n\n').filter(Boolean).map((par, i) => (
          <p key={i} className="text-xs text-slate-200 leading-relaxed whitespace-pre-line">{par}</p>
        ))}
        <div className="flex flex-wrap items-center gap-2 pt-1 text-[10px] text-slate-500">
          <span className="px-2 py-0.5 rounded-full bg-violet-950/60 border border-violet-800 text-violet-300">
            gerado por IA · {provLabel}
          </span>
          {nar.model && <span>{nar.model}</span>}
          {nar.latency_ms > 0 && <span>· {nar.latency_ms} ms</span>}
          <span>· confirme os factos no relatório antes de usar</span>
        </div>
      </CardContent>
    </Card>
  )
}

/**
 * Insights IA (Nemotron): interpretação da evidência calculada pelos motores
 * (Benford, duplicados, concentração…). Sem motor → o backend devolve a
 * análise determinística (engine='regras') — a carta nunca fica vazia.
 */
function InsightsCard({ res, loading, onRun }: {
  res: AiInsightsResult | null; loading: boolean; onRun: () => void
}) {
  if (loading) {
    return (
      <Card className="bg-slate-900 border-slate-800">
        <CardHeader_ title="Insights IA (Nemotron)" icon={<Sparkles className="w-4 h-4 text-violet-400" />} />
        <CardContent className="pt-0 flex items-center gap-2 text-xs text-slate-500">
          <Loader2 className="w-3.5 h-3.5 animate-spin" /> A cruzar evidência dos motores com IA…
        </CardContent>
      </Card>
    )
  }
  if (!res) {
    return (
      <Card className="bg-slate-900 border-slate-800">
        <CardHeader_ title="Insights IA (Nemotron)" icon={<Sparkles className="w-4 h-4 text-slate-500" />} />
        <CardContent className="pt-0 flex flex-wrap items-center gap-3">
          <button onClick={onRun}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 text-white text-xs font-medium">
            <Sparkles className="w-3.5 h-3.5" /> Aprofundar com IA
          </button>
          <span className="text-[11px] text-slate-500">
            Interpretação dos sinais já calculados (Benford, duplicados, concentração) — cita apenas números verdadeiros.
          </span>
        </CardContent>
      </Card>
    )
  }
  const isIa = res.engine === 'ia'
  const provLabel = res.provider === 'nvidia' ? 'NVIDIA NIM'
    : res.provider === 'primary' ? 'Motor local' : res.provider || 'IA'
  return (
    <Card className={`bg-slate-900 ${isIa ? 'border-violet-900/50' : 'border-slate-800'}`}>
      <CardHeader_ title="Insights IA (Nemotron)"
        icon={<Sparkles className={`w-4 h-4 ${isIa ? 'text-violet-400' : 'text-slate-500'}`} />} />
      <CardContent className="pt-0 space-y-3">
        <p className="text-xs text-slate-200 leading-relaxed">{res.summary}</p>
        {res.insights.map((i, k) => (
          <div key={k} className="rounded-lg border border-slate-800 bg-slate-950 p-3 space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className={`text-[10px] px-1.5 py-0.5 rounded border ${SEV_STYLE[i.severity] || SEV_STYLE.info}`}>
                {SEV_LABEL[i.severity] || i.severity}
              </span>
              <span className="text-xs font-medium text-slate-200">{i.title}</span>
            </div>
            <p className="text-xs text-slate-300 leading-relaxed">{i.body}</p>
            {i.evidence && <p className="text-[11px] text-slate-500">Evidência: {i.evidence}</p>}
          </div>
        ))}
        <div className="flex flex-wrap items-center gap-2 pt-1 text-[10px] text-slate-500">
          {isIa ? (
            <span className="px-2 py-0.5 rounded-full bg-violet-950/60 border border-violet-800 text-violet-300">
              gerado por IA · {provLabel}
            </span>
          ) : (
            <span className="px-2 py-0.5 rounded-full bg-slate-950 border border-slate-700 text-slate-400">
              motor determinístico (IA indisponível)
            </span>
          )}
          {res.model && <span>{res.model}</span>}
          {res.latency_ms > 0 && <span>· {res.latency_ms} ms</span>}
          <span>· {res.rows} linhas analisadas</span>
          <span>· confirme os factos antes de decidir</span>
          <button onClick={onRun} disabled={loading}
            className="ml-auto text-[11px] text-slate-400 hover:text-violet-300 underline underline-offset-2">
            Reanalisar
          </button>
        </div>
      </CardContent>
    </Card>
  )
}

/**
 * Qualidade de Dados IA (Nemotron): parecer sobre o perfil determinístico
 * coluna a coluna (nulos, tipos mistos, datas inválidas, variantes, ids
 * duplicados). clean_score é sempre calculado no backend, nunca pela IA.
 */
function QualityCard({ res, loading, onRun }: {
  res: AiQualityResult | null; loading: boolean; onRun: () => void
}) {
  if (loading) {
    return (
      <Card className="bg-slate-900 border-slate-800">
        <CardHeader_ title="Qualidade de Dados IA (Nemotron)" icon={<CheckCircle2 className="w-4 h-4 text-emerald-400" />} />
        <CardContent className="pt-0 flex items-center gap-2 text-xs text-slate-500">
          <Loader2 className="w-3.5 h-3.5 animate-spin" /> A perfilar colunas e cruzar com IA…
        </CardContent>
      </Card>
    )
  }
  if (!res) {
    return (
      <Card className="bg-slate-900 border-slate-800">
        <CardHeader_ title="Qualidade de Dados IA (Nemotron)" icon={<CheckCircle2 className="w-4 h-4 text-slate-500" />} />
        <CardContent className="pt-0 flex flex-wrap items-center gap-3">
          <button onClick={onRun}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-medium">
            <CheckCircle2 className="w-3.5 h-3.5" /> Avaliar qualidade dos dados
          </button>
          <span className="text-[11px] text-slate-500">
            Perfil coluna a coluna: nulos, tipos mistos, datas inválidas, variantes de escrita, ids duplicados — parecer IA sobre factos medidos.
          </span>
        </CardContent>
      </Card>
    )
  }
  const isIa = res.engine === 'ia'
  const provLabel = res.provider === 'nvidia' ? 'NVIDIA NIM'
    : res.provider === 'primary' ? 'Motor local' : res.provider || 'IA'
  const score = res.clean_score ?? 0
  const scoreCls = score >= 85 ? 'text-emerald-300 border-emerald-800 bg-emerald-950/60'
    : score >= 60 ? 'text-amber-300 border-amber-800 bg-amber-950/60'
    : 'text-red-300 border-red-800 bg-red-950/60'
  return (
    <Card className={`bg-slate-900 ${isIa ? 'border-emerald-900/50' : 'border-slate-800'}`}>
      <CardHeader_ title="Qualidade de Dados IA (Nemotron)"
        icon={<CheckCircle2 className={`w-4 h-4 ${isIa ? 'text-emerald-400' : 'text-slate-500'}`} />} />
      <CardContent className="pt-0 space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className={`text-xs font-semibold px-2 py-0.5 rounded border ${scoreCls}`}>
            nota {score}/100
          </span>
          <span className="text-[11px] text-slate-500">{res.rows} linhas · {res.findings.length} achado(s)</span>
        </div>
        <p className="text-xs text-slate-200 leading-relaxed">{res.summary}</p>
        {res.findings.map((fd, k) => (
          <div key={k} className="rounded-lg border border-slate-800 bg-slate-950 p-3 space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className={`text-[10px] px-1.5 py-0.5 rounded border ${SEV_STYLE[fd.severity] || SEV_STYLE.info}`}>
                {SEV_LABEL[fd.severity] || fd.severity}
              </span>
              <span className="text-xs font-medium text-slate-200">{fd.title}</span>
              {fd.column && (
                <span className="text-[10px] px-1.5 py-0.5 rounded bg-slate-800 border border-slate-700 text-slate-400">
                  {fd.column}
                </span>
              )}
            </div>
            <p className="text-xs text-slate-300 leading-relaxed">{fd.body}</p>
            {fd.evidence && <p className="text-[11px] text-slate-500">Evidência: {fd.evidence}</p>}
          </div>
        ))}
        <div className="flex flex-wrap items-center gap-2 pt-1 text-[10px] text-slate-500">
          {isIa ? (
            <span className="px-2 py-0.5 rounded-full bg-emerald-950/60 border border-emerald-800 text-emerald-300">
              parecer por IA · {provLabel}
            </span>
          ) : (
            <span className="px-2 py-0.5 rounded-full bg-slate-950 border border-slate-700 text-slate-400">
              motor determinístico (IA indisponível)
            </span>
          )}
          {res.model && <span>{res.model}</span>}
          {res.latency_ms > 0 && <span>· {res.latency_ms} ms</span>}
          <span>· limpar os achados críticos antes de analisar</span>
          <button onClick={onRun} disabled={loading}
            className="ml-auto text-[11px] text-slate-400 hover:text-emerald-300 underline underline-offset-2">
            Reavaliar
          </button>
        </div>
      </CardContent>
    </Card>
  )
}

/**
 * Amostragem IA: a amostra é 100% determinística (seed reprodutível) com
 * baldes obrigatórios (materialidade, duplicados, weekend, redondos) —
 * a IA só escreve a justificação da estratégia e notas de campo.
 */
function SamplingCard({ res, loading, size, seed, onSize, onSeed, onRun }: {
  res: AiSamplingResult | null; loading: boolean
  size: number; seed: number
  onSize: (n: number) => void; onSeed: (n: number) => void; onRun: () => void
}) {
  const inputCls = 'w-16 px-2 py-1 rounded bg-slate-950 border border-slate-700 text-xs text-slate-200'
  if (loading) {
    return (
      <Card className="bg-slate-900 border-slate-800">
        <CardHeader_ title="Amostragem IA" icon={<ArrowLeftRight className="w-4 h-4 text-cyan-400" />} />
        <CardContent className="pt-0 flex items-center gap-2 text-xs text-slate-500">
          <Loader2 className="w-3.5 h-3.5 animate-spin" /> A montar a amostra e a justificação…
        </CardContent>
      </Card>
    )
  }
  if (!res) {
    return (
      <Card className="bg-slate-900 border-slate-800">
        <CardHeader_ title="Amostragem IA" icon={<ArrowLeftRight className="w-4 h-4 text-slate-500" />} />
        <CardContent className="pt-0 flex flex-wrap items-center gap-3">
          <label className="text-[11px] text-slate-400 flex items-center gap-1.5">
            Tamanho
            <input type="number" min={1} max={60} value={size}
              onChange={e => onSize(Number(e.target.value) || 15)}
              className={inputCls} />
          </label>
          <label className="text-[11px] text-slate-400 flex items-center gap-1.5">
            Seed
            <input type="number" min={1} value={seed}
              onChange={e => onSeed(Number(e.target.value) || 7)}
              className={inputCls} />
          </label>
          <button onClick={onRun}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white text-xs font-medium">
            <ArrowLeftRight className="w-3.5 h-3.5" /> Gerar amostra
          </button>
          <span className="text-[11px] text-slate-500">
            Baldes obrigatórios (materialidade, duplicados, weekend, redondos) + aleatório estratificado — reprodutível com o mesmo seed.
          </span>
        </CardContent>
      </Card>
    )
  }
  const isIa = res.engine === 'ia'
  const provLabel = res.provider === 'nvidia' ? 'NVIDIA NIM'
    : res.provider === 'primary' ? 'Motor local' : res.provider || 'IA'
  return (
    <Card className={`bg-slate-900 ${isIa ? 'border-cyan-900/50' : 'border-slate-800'}`}>
      <CardHeader_ title="Amostragem IA"
        icon={<ArrowLeftRight className={`w-4 h-4 ${isIa ? 'text-cyan-400' : 'text-slate-500'}`} />} />
      <CardContent className="pt-0 space-y-3">
        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <span className="px-2 py-0.5 rounded border border-slate-700 bg-slate-950 text-slate-300">
            {res.sample.length} linha(s) de {res.rows}
          </span>
          <span className="px-2 py-0.5 rounded border border-slate-700 bg-slate-950 text-slate-300">
            {res.coverage_rows_pct}% das linhas
          </span>
          <span className="px-2 py-0.5 rounded border border-slate-700 bg-slate-950 text-slate-300">
            {res.coverage_value_pct}% do valor
          </span>
          <span className="px-2 py-0.5 rounded border border-slate-700 bg-slate-950 text-slate-400">
            seed {res.seed}
          </span>
        </div>
        <p className="text-xs text-slate-200 leading-relaxed">{res.summary}</p>
        {res.notes && (
          <p className="text-xs text-slate-400 leading-relaxed border-l-2 border-slate-700 pl-3">
            {res.notes}
          </p>
        )}
        {res.sample.length > 0 && (
          <div className="rounded-lg border border-slate-800 overflow-hidden">
            <div className="max-h-72 overflow-y-auto">
              <table className="w-full text-xs">
                <thead className="bg-slate-950 sticky top-0">
                  <tr className="text-left text-slate-400">
                    <th className="px-2 py-1.5 font-medium">#</th>
                    <th className="px-2 py-1.5 font-medium">Doc</th>
                    <th className="px-2 py-1.5 font-medium">Fornecedor</th>
                    <th className="px-2 py-1.5 font-medium text-right">Valor</th>
                    <th className="px-2 py-1.5 font-medium">Motivo(s)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800">
                  {res.sample.map((row, k) => (
                    <tr key={k} className="text-slate-300">
                      <td className="px-2 py-1.5 text-slate-500">{row.row_no}</td>
                      <td className="px-2 py-1.5 font-mono text-[11px]">{row.transaction_id || '—'}</td>
                      <td className="px-2 py-1.5 truncate max-w-32">{row.vendor || '—'}</td>
                      <td className="px-2 py-1.5 text-right font-mono">{row.amount === null ? '—' : fmt(row.amount)}</td>
                      <td className="px-2 py-1.5 text-[10px] text-slate-400">{row.reasons.join(' · ')}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2 pt-1 text-[10px] text-slate-500">
          {isIa ? (
            <span className="px-2 py-0.5 rounded-full bg-cyan-950/60 border border-cyan-800 text-cyan-300">
              justificação por IA · {provLabel}
            </span>
          ) : (
            <span className="px-2 py-0.5 rounded-full bg-slate-950 border border-slate-700 text-slate-400">
              justificação determinística (IA indisponível)
            </span>
          )}
          <span>· a seleção de linhas é sempre determinística (nunca sai da IA)</span>
          <button onClick={onRun} disabled={loading}
            className="ml-auto text-[11px] text-slate-400 hover:text-cyan-300 underline underline-offset-2">
            Regenerar
          </button>
        </div>
      </CardContent>
    </Card>
  )
}

export default function AutoTab({ onAskCopilot, onGoImport }: {
  onAskCopilot: (file: File) => void
  onGoImport: () => void
}) {
  useRequireToken()
  const [file, setFile] = useState<File | null>(null)
  const [result, setResult] = useState<AutoResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [importing, setImporting] = useState(false)
  const [importMsg, setImportMsg] = useState('')
  const [reporting, setReporting] = useState(false)
  const [rec, setRec] = useState<ReconcileResult | null>(null)
  const [recLoading, setRecLoading] = useState(false)
  const [recError, setRecError] = useState('')
  const [recFileB, setRecFileB] = useState<File | null>(null)
  const [cmp, setCmp] = useState<CompareResult | null>(null)
  const [cmpLoading, setCmpLoading] = useState(false)
  const [cmpError, setCmpError] = useState('')
  const [cmpFileB, setCmpFileB] = useState<File | null>(null)
  const [dossLoading, setDossLoading] = useState(false)
  const [dossMsg, setDossMsg] = useState('')
  const [alertStates, setAlertStates] = useState<Record<string, string>>({})
  const [alertBusy, setAlertBusy] = useState('')
  const [alertErr, setAlertErr] = useState('')
  const [nar, setNar] = useState<AiNarrative | null>(null)
  const [narLoading, setNarLoading] = useState(false)
  const [recNar, setRecNar] = useState<AiNarrative | null>(null)
  const [recNarLoading, setRecNarLoading] = useState(false)
  const [cmpNar, setCmpNar] = useState<AiNarrative | null>(null)
  const [cmpNarLoading, setCmpNarLoading] = useState(false)
  const [aiIns, setAiIns] = useState<AiInsightsResult | null>(null)
  const [aiInsLoading, setAiInsLoading] = useState(false)
  const [aiQual, setAiQual] = useState<AiQualityResult | null>(null)
  const [aiQualLoading, setAiQualLoading] = useState(false)
  const [aiSmp, setAiSmp] = useState<AiSamplingResult | null>(null)
  const [aiSmpLoading, setAiSmpLoading] = useState(false)
  const [smpSize, setSmpSize] = useState(15)
  const [smpSeed, setSmpSeed] = useState(7)
  const inputRef = useRef<HTMLInputElement>(null)
  const recInputRef = useRef<HTMLInputElement>(null)
  const cmpInputRef = useRef<HTMLInputElement>(null)

  const fetchNarrative = async (
    kind: 'auto' | 'reconcile' | 'compare',
    fields: [string, string | Blob][],
    set: (n: AiNarrative | null) => void,
    setLoadingNar: (b: boolean) => void,
  ) => {
    setLoadingNar(true); set(null)
    try {
      const body = new FormData()
      body.append('kind', kind)
      for (const [k, v] of fields) body.append(k, v)
      const r = await apiFetch('/excel/ai/narrative', { method: 'POST', body })
      const data = await r.json()
      if (!r.ok) throw new Error(data.error || `Erro ${r.status}`)
      set(data)
    } catch {
      set({ available: false, kind, text: '', provider: '', model: '', latency_ms: 0 })
    } finally { setLoadingNar(false) }
  }

  const fetchInsights = async (f: File) => {
    setAiInsLoading(true)
    try {
      const body = new FormData()
      body.append('file', f)
      const r = await apiFetch('/excel/ai/insights', { method: 'POST', body })
      const data = await r.json()
      if (!r.ok) throw new Error(data.error || `Erro ${r.status}`)
      setAiIns(data)
    } catch {
      setAiIns({ engine: 'regras', summary: 'IA indisponível neste momento — os insights determinísticos do motor continuam acima.', insights: [], provider: '', model: '', latency_ms: 0, rows: 0 })
    } finally { setAiInsLoading(false) }
  }

  const fetchQuality = async (f: File) => {
    setAiQualLoading(true)
    try {
      const body = new FormData()
      body.append('file', f)
      const r = await apiFetch('/excel/ai/quality', { method: 'POST', body })
      const data = await r.json()
      if (!r.ok) throw new Error(data.error || `Erro ${r.status}`)
      setAiQual(data)
    } catch {
      setAiQual({ engine: 'regras', summary: 'IA indisponível neste momento — o perfil determinístico de qualidade continua disponível nos checks acima.', findings: [], provider: '', model: '', latency_ms: 0, rows: 0, clean_score: 0 })
    } finally { setAiQualLoading(false) }
  }

  const fetchSampling = async (f: File) => {
    setAiSmpLoading(true)
    try {
      const body = new FormData()
      body.append('file', f)
      body.append('size', String(smpSize || 15))
      body.append('seed', String(smpSeed || 7))
      const r = await apiFetch('/excel/ai/sampling', { method: 'POST', body })
      const data = await r.json()
      if (!r.ok) throw new Error(data.error || `Erro ${r.status}`)
      setAiSmp(data)
    } catch {
      setAiSmp(null)
    } finally { setAiSmpLoading(false) }
  }

  const analyze = async (f: File) => {
    setLoading(true); setError(''); setResult(null); setRec(null)
    setImportMsg(''); setDossMsg(''); setRecFileB(null)
    setCmp(null); setCmpFileB(null); setCmpError('')
    setAlertStates({}); setAlertErr('')
    setRecNar(null); setCmpNar(null); setAiIns(null)
    setAiQual(null); setAiSmp(null)
    try {
      const fd = new FormData(); fd.append('file', f)
      const r = await apiFetch('/excel/auto', { method: 'POST', body: fd })
      const data = await r.json()
      if (!r.ok) throw new Error(data.error || `Erro ${r.status}`)
      setResult(data)
    } catch (e: any) { setError(e.message) } finally { setLoading(false) }
    // Comentário IA em paralelo (não bloqueia a análise)
    fetchNarrative('auto', [['file', f]], setNar, setNarLoading)
  }

  const onDrop = (e: React.DragEvent) => {
    e.preventDefault()
    const f = e.dataTransfer.files?.[0]
    if (f) { setFile(f); analyze(f) }
  }

  const trySample = async () => {
    setLoading(true); setError('')
    try {
      const res = await apiFetch('/excel/sample')
      if (!res.ok) throw new Error(`Erro ${res.status} ao buscar o exemplo`)
      const blob = await res.blob()
      const f = new File([blob], 'exemplo_movimentos.xlsx', { type: MIME })
      setFile(f)
      await analyze(f)
    } catch (e: any) { setError(e.message); setLoading(false) }
  }

  const doImport = async () => {
    if (!file || !result || importing) return
    setImporting(true); setError('')
    try {
      const fd = new FormData(); fd.append('file', file)
      fd.append('sheet', result.sheet)
      fd.append('mapping', JSON.stringify(result.mapping))
      const r = await apiFetch('/excel/import', { method: 'POST', body: fd })
      const data = await r.json()
      if (!r.ok) throw new Error(data.error || 'Falha na importação')
      setImportMsg(data.message || `${data.imported} transações importadas.`)
    } catch (e: any) { setError(e.message) } finally { setImporting(false) }
  }

  const doReport = async () => {
    if (!file || reporting) return
    setReporting(true); setError('')
    try {
      const fd = new FormData(); fd.append('file', file)
      await downloadPost('/excel/auto/report', fd,
        `Analise_Auto_${(result?.file || 'ficheiro').replace(/\.[^.]+$/, '')}.xlsx`)
    } catch (e: any) { setError(e.message) } finally { setReporting(false) }
  }

  const doDossier = async () => {
    if (!file || dossLoading) return
    setDossLoading(true); setError(''); setDossMsg('')
    try {
      const fd = new FormData(); fd.append('file', file)
      const res = await apiFetch('/excel/auto/dossier', { method: 'POST', body: fd })
      if (!res.ok) {
        let msg = `Erro ${res.status}`
        try { const d = await res.json(); if (d?.error) msg = d.error } catch { /* binário */ }
        throw new Error(msg)
      }
      const imported = res.headers.get('X-Dossier-Imported')
      const dups = res.headers.get('X-Dossier-Duplicates')
      const blob = await res.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url; a.download = 'Dossier_Auditoria.xlsx'
      document.body.appendChild(a); a.click(); a.remove()
      URL.revokeObjectURL(url)
      setDossMsg(`Dossiê completo gerado${imported !== null ? ` — ${imported} transações importadas${Number(dups) > 0 ? `, ${dups} duplicados ignorados` : ''}` : ''}.`)
    } catch (e: any) { setError(e.message) } finally { setDossLoading(false) }
  }

  const doReconcile = async (useDb: boolean, pickedFileB?: File) => {
    if (!file || !result || recLoading) return
    const fileB = pickedFileB ?? recFileB
    if (!useDb && !fileB) { setRecError('Escolha o 2º ficheiro para cruzar (ou use a base de dados).'); return }
    setRecLoading(true); setRecError('')
    try {
      const fd = new FormData(); fd.append('file_a', file)
      if (useDb) fd.append('use_db_b', '1')
      else if (fileB) fd.append('file_b', fileB)
      const r = await apiFetch('/excel/auto/reconcile', { method: 'POST', body: fd })
      const data = await r.json()
      if (!r.ok) throw new Error(data.error || `Erro ${r.status}`)
      setRec(data)
    } catch (e: any) { setRecError(e.message) } finally { setRecLoading(false) }
    // Comentário IA da reconciliação em paralelo
    const fields: [string, string | Blob][] = [['file_a', file]]
    if (useDb) fields.push(['use_db_b', '1'])
    else if (fileB) fields.push(['file_b', fileB])
    fetchNarrative('reconcile', fields, setRecNar, setRecNarLoading)
  }

  const doRecReport = async () => {
    if (!file || recLoading) return
    setRecLoading(true); setRecError('')
    try {
      const fd = new FormData(); fd.append('file_a', file)
      if (rec?.source_b === 'ficheiro' && recFileB) fd.append('file_b', recFileB)
      else fd.append('use_db_b', '1')
      await downloadPost('/excel/auto/reconcile/report', fd, 'Reconciliacao_Auto.xlsx')
    } catch (e: any) { setRecError(e.message) } finally { setRecLoading(false) }
  }

  const doCompare = async () => {
    if (!file || cmpLoading) return
    if (!cmpFileB) { setCmpError('Escolha o ficheiro do período novo para comparar.'); return }
    setCmpLoading(true); setCmpError('')
    try {
      const fd = new FormData(); fd.append('file_a', file); fd.append('file_b', cmpFileB)
      const r = await apiFetch('/excel/auto/compare', { method: 'POST', body: fd })
      const data = await r.json()
      if (!r.ok) throw new Error(data.error || `Erro ${r.status}`)
      setCmp(data)
    } catch (e: any) { setCmpError(e.message) } finally { setCmpLoading(false) }
    // Comentário IA da comparação em paralelo
    fetchNarrative('compare', [['file_a', file], ['file_b', cmpFileB]],
      setCmpNar, setCmpNarLoading)
  }

  const doCmpReport = async () => {
    if (!file || !cmpFileB || cmpLoading) return
    setCmpLoading(true); setCmpError('')
    try {
      const fd = new FormData(); fd.append('file_a', file); fd.append('file_b', cmpFileB)
      await downloadPost('/excel/auto/compare/report', fd, 'Comparacao_Auto.xlsx')
    } catch (e: any) { setCmpError(e.message) } finally { setCmpLoading(false) }
  }

  const createAlert = async (s: AlertSuggestion) => {
    if (alertBusy || alertStates[s.key] === 'ok') return
    setAlertBusy(s.key); setAlertErr('')
    try {
      const r = await apiFetch('/bi/alerts', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(s.rule),
      })
      const data = await r.json().catch(() => ({}))
      if (r.status === 409) { setAlertStates(m => ({ ...m, [s.key]: 'exists' })); return }
      if (!r.ok) throw new Error(data.error || `Erro ${r.status}`)
      setAlertStates(m => ({ ...m, [s.key]: 'ok' }))
    } catch (e: any) {
      setAlertErr(e.message); setAlertStates(m => ({ ...m, [s.key]: 'error' }))
    } finally { setAlertBusy('') }
  }

  const p = result?.profile
  const grade = result ? GRADE_STYLE[result.quality.grade] || GRADE_STYLE.C : null
  const ruleSummary = (r: AlertRule) => {
    const cmp = r.comparator === 'gt' ? '>' : r.comparator === 'gte' ? '≥' : r.comparator === 'lt' ? '<' : '≤'
    const inner = r.measure?.op === 'calc' ? r.measure.measure : r.measure
    const agg = inner?.agg === 'count' ? 'contagem' : inner?.agg === 'sum' ? 'soma' : 'valor'
    return `${agg} ${cmp} ${fmt(r.threshold)}`
  }

  return (
    <div className="space-y-4">
      {/* Upload */}
      <Card className="bg-slate-900 border-slate-800">
        <CardContent className="p-6">
          <div
            onDrop={onDrop} onDragOver={e => e.preventDefault()}
            onClick={() => inputRef.current?.click()}
            className="border-2 border-dashed border-slate-700 hover:border-blue-500 rounded-xl p-8 text-center cursor-pointer transition-colors">
            <input ref={inputRef} type="file" className="hidden" accept=".xlsx,.xlsm,.xls,.csv"
              onChange={e => { const f = e.target.files?.[0]; if (f) { setFile(f); analyze(f) } }} />
            <Upload className="w-8 h-8 mx-auto text-slate-500 mb-2" />
            <p className="text-slate-300 text-sm font-medium">
              Largue o ficheiro aqui — nós tratamos do resto
            </p>
            <p className="text-slate-500 text-xs mt-1">
              Excel ou CSV · deteção de folha e colunas · qualidade · risco · insights
            </p>
            <button onClick={e => { e.stopPropagation(); trySample() }} disabled={loading}
              className="mt-3 inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-medium disabled:opacity-50">
              {loading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Zap className="w-3.5 h-3.5 text-yellow-400" />}
              Testar com exemplo
            </button>
          </div>
          {file && (
            <p className="text-xs text-slate-500 mt-2 flex items-center gap-1.5">
              <FileSpreadsheet className="w-3.5 h-3.5" /> {file.name}
              {result && <> · folha <b className="text-slate-300">{result.sheet}</b>
                {result.sheets.length > 1 && <> ({result.sheets.length} folhas detetadas)</>}</>}
            </p>
          )}
          <p className="text-xs text-slate-600 mt-3">
            Para <b className="text-slate-400">reconciliar</b>, analise primeiro o 1º ficheiro e depois use “Reconciliar” — ou largue 2 ficheiros de uma vez
          </p>
          <input ref={recInputRef} type="file" className="hidden" accept=".xlsx,.xlsm,.xls,.csv"
            onChange={e => { const f = e.target.files?.[0]; if (f) { setRecFileB(f); doReconcile(false, f) } }} />
          <input ref={cmpInputRef} type="file" className="hidden" accept=".xlsx,.xlsm,.xls,.csv"
            onChange={e => { const f = e.target.files?.[0]; if (f) { setCmpFileB(f); setCmpError('') } }} />
        </CardContent>
      </Card>

      {error && (
        <div className="rounded-lg border border-red-800 bg-red-950/50 text-red-200 px-4 py-3 text-sm">{error}</div>
      )}

      {importMsg && (
        <div className="rounded-lg border border-emerald-800 bg-emerald-950/50 text-emerald-200 px-4 py-3 text-sm flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4" /> {importMsg}
          <a href="/studio" className="text-emerald-300 underline underline-offset-2 inline-flex items-center gap-1">Abrir Painel Auto <ArrowRight className="w-3 h-3" /></a>
          <a href="/dashboard" className="ml-auto text-emerald-300 underline underline-offset-2 inline-flex items-center gap-1">Ver na Visão Geral <ArrowRight className="w-3 h-3" /></a>
        </div>
      )}

      {dossMsg && (
        <div className="rounded-lg border border-violet-800 bg-violet-950/50 text-violet-200 px-4 py-3 text-sm flex items-center gap-2">
          <FileArchive className="w-4 h-4" /> {dossMsg}
          <a href="/studio" className="ml-auto text-violet-300 underline underline-offset-2 inline-flex items-center gap-1">Abrir Painel Auto <ArrowRight className="w-3 h-3" /></a>
        </div>
      )}

      {result && p && grade && (
        <>
          {/* Score + risco */}
          <div className="grid md:grid-cols-3 gap-4">
            <Card className="bg-slate-900 border-slate-800">
              <CardContent className="p-5 flex items-center gap-4">
                <div className={`w-20 h-20 rounded-full border-4 ${grade.ring} flex flex-col items-center justify-center shrink-0`}>
                  <span className="text-2xl font-bold">{result.quality.score}</span>
                  <span className="text-xs text-slate-500">/100 · {result.quality.grade}</span>
                </div>
                <div>
                  <p className="text-sm font-semibold text-slate-200">Qualidade dos dados</p>
                  <p className="text-xs text-slate-500 mt-1">{result.quality.grade_msg}</p>
                  <span className={`inline-block mt-2 px-2 py-0.5 rounded-full text-[10px] border ${grade.chip}`}>
                    nota {result.quality.grade}
                  </span>
                </div>
              </CardContent>
            </Card>
            <Card className="bg-slate-900 border-slate-800">
              <CardContent className="p-5">
                <p className="text-sm font-semibold text-slate-200 mb-1">Risco de auditoria</p>
                <p className="text-2xl font-bold text-slate-100">{result.risk.score.toFixed(2)}</p>
                <p className="text-xs text-slate-500 mt-1">{result.risk.verdict}</p>
                <div className="flex flex-wrap gap-1 mt-2">
                  {result.risk.duplicates_exact > 0 && <span className="px-2 py-0.5 rounded-full text-[10px] bg-red-950 text-red-300 border border-red-800">{result.risk.duplicates_exact} duplicados</span>}
                  {result.risk.splits > 0 && <span className="px-2 py-0.5 rounded-full text-[10px] bg-amber-950 text-amber-300 border border-amber-800">{result.risk.splits} fraccionamentos</span>}
                  {result.risk.round_values > 0 && <span className="px-2 py-0.5 rounded-full text-[10px] bg-amber-950 text-amber-300 border border-amber-800">{result.risk.round_values} redondos</span>}
                  {result.risk.weekend > 0 && <span className="px-2 py-0.5 rounded-full text-[10px] bg-slate-800 text-slate-300 border border-slate-700">{result.risk.weekend} weekend</span>}
                  {result.risk.benford_applicable && <span className="px-2 py-0.5 rounded-full text-[10px] bg-slate-800 text-slate-300 border border-slate-700">Benford ✓</span>}
                </div>
              </CardContent>
            </Card>
            <Card className="bg-slate-900 border-slate-800">
              <CardContent className="p-5 space-y-1.5 text-xs">
                <div className="flex justify-between"><span className="text-slate-500">Linhas válidas</span><b className="text-slate-200">{fmt(p.valid_rows)}</b></div>
                <div className="flex justify-between"><span className="text-slate-500">Ignoradas</span><b className="text-slate-200">{fmt(p.skipped_rows)}</b></div>
                <div className="flex justify-between"><span className="text-slate-500">Período</span><b className="text-slate-200">{p.period_start || '—'} → {p.period_end || '—'}</b></div>
                <div className="flex justify-between"><span className="text-slate-500">Valor total</span><b className="text-slate-200">{fmt(p.total_amount)}</b></div>
                <div className="flex justify-between"><span className="text-slate-500">Média</span><b className="text-slate-200">{fmt(p.avg_amount)}</b></div>
                <div className="flex justify-between"><span className="text-slate-500">Fornecedores</span><b className="text-slate-200">{p.vendors}</b></div>
                {p.currencies.length > 0 && <div className="flex justify-between"><span className="text-slate-500">Moedas</span><b className="text-slate-200">{p.currencies.join(', ')}</b></div>}
              </CardContent>
            </Card>
          </div>

          {/* CTAs */}
          <div className="flex flex-wrap gap-3">
            <button onClick={doImport} disabled={importing}
              className="flex items-center gap-2 px-5 py-2.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-sm font-semibold disabled:opacity-50">
              {importing ? <Loader2 className="w-4 h-4 animate-spin" /> : <Database className="w-4 h-4" />}
              Importar para a plataforma
            </button>
            <button onClick={doReport} disabled={reporting}
              className="flex items-center gap-2 px-5 py-2.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-sm font-semibold disabled:opacity-50">
              {reporting ? <Loader2 className="w-4 h-4 animate-spin" /> : <FileDown className="w-4 h-4" />}
              Descarregar relatório .xlsx
            </button>
            <button onClick={doDossier} disabled={dossLoading} title="Importa os dados, gera o painel REA sobre a base e consolida tudo num único workbook"
              className="flex items-center gap-2 px-5 py-2.5 rounded-lg bg-violet-600 hover:bg-violet-500 text-white text-sm font-semibold disabled:opacity-50">
              {dossLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : <FileArchive className="w-4 h-4" />}
              Dossiê completo (1 clique)
            </button>
            <button onClick={() => onAskCopilot(file!)}
              className="flex items-center gap-2 px-5 py-2.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-sm font-medium">
              <Sparkles className="w-4 h-4" /> Perguntar ao Copiloto
            </button>
            <button onClick={onGoImport}
              className="flex items-center gap-2 px-5 py-2.5 rounded-lg text-slate-400 hover:text-slate-200 text-sm">
              <FileSpreadsheet className="w-4 h-4" /> Refinar mapeamento
            </button>
          </div>

          <div className="grid md:grid-cols-2 gap-4">
            {/* Checks */}
            <Card className="bg-slate-900 border-slate-800">
              <CardHeader_ title="Verificações automáticas" icon={<Zap className="w-4 h-4 text-blue-400" />} />
              <CardContent className="pt-0 space-y-2.5">
                {result.quality.checks.map(c => {
                  const { Icon, cls } = CHECK_ICON[c.status]
                  return (
                    <div key={c.id} className="flex gap-2.5">
                      <Icon className={`w-4 h-4 mt-0.5 shrink-0 ${cls}`} />
                      <div>
                        <p className="text-xs font-medium text-slate-200">{c.label}</p>
                        <p className="text-[11px] text-slate-500">{c.detail}</p>
                      </div>
                    </div>
                  )
                })}
              </CardContent>
            </Card>

            {/* Insights */}
            <Card className="bg-slate-900 border-slate-800">
              <CardHeader_ title="O que os dados dizem" icon={<Sparkles className="w-4 h-4 text-violet-400" />} />
              <CardContent className="pt-0 space-y-2">
                {result.insights.map((ins, i) => (
                  <p key={i} className="text-xs text-slate-300 flex gap-2">
                    <span className="text-slate-600 mt-0.5 shrink-0">▸</span>{ins}
                  </p>
                ))}
              </CardContent>
            </Card>
          </div>

          {/* Comentário do Auditor (IA — Nemotron via NVIDIA NIM) */}
          <NarrativeCard nar={nar} loading={narLoading} title="Comentário do Auditor (IA)" />

          {/* Insights IA (Nemotron sobre a evidência dos motores) */}
          <InsightsCard res={aiIns} loading={aiInsLoading}
            onRun={() => file && fetchInsights(file)} />

          {/* Qualidade de Dados IA (perfil coluna a coluna + parecer Nemotron) */}
          <QualityCard res={aiQual} loading={aiQualLoading}
            onRun={() => file && fetchQuality(file)} />

          {/* Amostragem IA (amostra determinística seed + justificação Nemotron) */}
          <SamplingCard res={aiSmp} loading={aiSmpLoading}
            size={smpSize} seed={smpSeed}
            onSize={setSmpSize} onSeed={setSmpSeed}
            onRun={() => file && fetchSampling(file)} />

          {/* Top fornecedores */}
          {result.top_vendors.length > 0 && (
            <Card className="bg-slate-900 border-slate-800">
              <CardHeader_ title="Top fornecedores" icon={<GitBranch className="w-4 h-4 text-cyan-400" />} />
              <CardContent className="pt-0 space-y-2">
                {result.top_vendors.map(v => (
                  <div key={v.name} className="flex items-center gap-3">
                    <span className="text-xs text-slate-300 w-44 truncate">{v.name}</span>
                    <div className="flex-1 h-2 rounded-full bg-slate-800 overflow-hidden">
                      <div className="h-full rounded-full bg-gradient-to-r from-blue-500 to-cyan-400"
                        style={{ width: `${Math.min(100, v.share)}%` }} />
                    </div>
                    <span className="text-xs text-slate-400 w-28 text-right">{fmt(v.total)} · {v.share}%</span>
                  </div>
                ))}
              </CardContent>
            </Card>
          )}

          {/* Alertas sugeridos — padrões detetados viram regras com 1 clique */}
          {!!result.alert_suggestions?.length && (
            <Card className="bg-slate-900 border-slate-800">
              <CardHeader_ title="Alertas sugeridos" icon={<Bell className="w-4 h-4 text-amber-400" />} />
              <CardContent className="pt-0 space-y-3">
                <p className="text-[11px] text-slate-500">
                  Regras criadas a partir dos padrões detetados — ficam ativas sobre as transações
                  importadas e disparam notificações quando o padrão aparece. Avaliação automática
                  hora a hora (AUDIT_ALERTS_ENABLED) ou manual em BI Studio › Alertas.
                </p>
                {result.alert_suggestions.map(s => {
                  const st = alertStates[s.key] || 'idle'
                  return (
                    <div key={s.key} className="flex items-start gap-3 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                      <BellPlus className="w-4 h-4 mt-0.5 shrink-0 text-amber-400" />
                      <div className="min-w-0 flex-1">
                        <p className="text-xs font-medium text-slate-200">{s.title}</p>
                        <p className="text-[11px] text-slate-500 mt-0.5">{s.why}</p>
                        <span className="inline-block mt-1.5 px-2 py-0.5 rounded-full text-[10px] bg-slate-800 text-slate-300 border border-slate-700">
                          {ruleSummary(s.rule)}
                        </span>
                      </div>
                      {st === 'ok' ? (
                        <span className="flex items-center gap-1 text-[11px] font-medium text-emerald-400 shrink-0">
                          <Check className="w-3.5 h-3.5" /> Criado
                        </span>
                      ) : st === 'exists' ? (
                        <span className="text-[11px] text-slate-400 shrink-0">Já existe</span>
                      ) : (
                        <button onClick={() => createAlert(s)} disabled={alertBusy === s.key}
                          className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-500 text-white text-[11px] font-semibold disabled:opacity-50 shrink-0">
                          {alertBusy === s.key ? <Loader2 className="w-3 h-3 animate-spin" /> : <BellPlus className="w-3 h-3" />}
                          Criar alerta
                        </button>
                      )}
                    </div>
                  )
                })}
                {alertErr && <p className="text-[11px] text-red-300">{alertErr}</p>}
                {Object.values(alertStates).some(v => v === 'ok' || v === 'exists') && (
                  <a href="/bi" className="inline-flex items-center gap-1 text-[11px] text-amber-300 underline underline-offset-2">
                    Gerir alertas no BI Studio <ArrowRight className="w-3 h-3" />
                  </a>
                )}
              </CardContent>
            </Card>
          )}

          {/* Reconciliação Auto */}
          <Card className="bg-slate-900 border-slate-800">
            <CardHeader_ title="Reconciliar esta fonte" icon={<GitCompareArrows className="w-4 h-4 text-purple-400" />} />
            <CardContent className="pt-0 space-y-3">
              <div className="flex flex-wrap gap-2">
                <button onClick={() => recInputRef.current?.click()} disabled={recLoading}
                  className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-purple-600 hover:bg-purple-500 text-white text-xs font-semibold disabled:opacity-50">
                  <Upload className="w-3.5 h-3.5" /> Com outro ficheiro
                </button>
                <button onClick={() => doReconcile(true)} disabled={recLoading}
                  className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-medium disabled:opacity-50">
                  <Database className="w-3.5 h-3.5" /> Com a base de dados
                </button>
                {recFileB && <span className="text-xs text-slate-500 self-center">2º ficheiro: {recFileB.name}</span>}
              </div>
              {recError && <p className="text-xs text-red-300">{recError}</p>}

              {rec && (
                <div className="space-y-3">
                  <div className={`rounded-lg border px-4 py-3 text-sm ${LEVEL_STYLE[rec.level] || LEVEL_STYLE.warn}`}>
                    <b>{rec.verdict}</b> — {rec.message}
                  </div>
                  <div className="grid grid-cols-2 md:grid-cols-5 gap-2 text-center">
                    {[['Linhas A', rec.summary.rows_a], ['Linhas B', rec.summary.rows_b],
                      ['Conciliadas', rec.summary.matched], ['Só em A', rec.summary.unmatched_a],
                      ['Diferença', fmt(rec.summary.difference)]].map(([l, v]) => (
                      <div key={String(l)} className="rounded-lg bg-slate-800/60 p-2">
                        <p className="text-[10px] text-slate-500">{l}</p>
                        <p className="text-sm font-bold text-slate-200">{v}</p>
                      </div>
                    ))}
                  </div>
                  {rec.matches.length > 0 && (
                    <div className="overflow-x-auto">
                      <table className="w-full text-[11px]">
                        <thead><tr className="text-slate-500 border-b border-slate-800">
                          <th className="text-left py-1">Fornecedor (A)</th>
                          <th className="text-right py-1">Valor</th>
                          <th className="text-left py-1 pl-3">Data A</th>
                          <th className="text-left py-1 pl-3">Data B</th>
                          <th className="text-left py-1 pl-3">Estado</th>
                        </tr></thead>
                        <tbody>
                          {rec.matches.slice(0, 6).map((m, i) => (
                            <tr key={i} className="border-b border-slate-800/50 text-slate-300">
                              <td className="py-1">{m.a_vendor || m.a_id}</td>
                              <td className="py-1 text-right">{fmt(m.amount)}</td>
                              <td className="py-1 pl-3">{m.a_date || '—'}</td>
                              <td className="py-1 pl-3">{m.b_date || '—'}</td>
                              <td className="py-1 pl-3">{m.weak ? <span className="text-amber-400">fraca</span> : <span className="text-emerald-400">ok</span>}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      {rec.matches.length > 6 && (
                        <p className="text-[10px] text-slate-600 mt-1">+ {rec.matches.length - 6} correspondências no relatório completo</p>
                      )}
                    </div>
                  )}
                  <div className="space-y-1">
                    {rec.insights.map((ins, i) => (
                      <p key={i} className="text-xs text-slate-300 flex gap-2">
                        <span className="text-purple-500 mt-0.5 shrink-0">▸</span>{ins}
                      </p>
                    ))}
                  </div>
                  <NarrativeCard nar={recNar} loading={recNarLoading} title="Comentário do Auditor (IA) — reconciliação" />
                  <button onClick={doRecReport} disabled={recLoading}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold disabled:opacity-50">
                    <FileDown className="w-3.5 h-3.5" /> Descarregar relatório de reconciliação
                  </button>
                </div>
              )}
            </CardContent>
          </Card>

          {/* Análise Comparativa */}
          <Card className="bg-slate-900 border-slate-800">
            <CardHeader_ title="Comparar períodos — o que mudou?" icon={<ArrowLeftRight className="w-4 h-4 text-cyan-400" />} />
            <CardContent className="pt-0 space-y-3">
              <p className="text-xs text-slate-500">
                Compare o ficheiro analisado (período base) com um ficheiro mais recente:
                variação por fornecedor, fornecedores novos/desaparecidos, padrões e
                documentos repetidos entre os dois ficheiros.
              </p>
              <div className="flex flex-wrap gap-2 items-center">
                <button onClick={() => cmpInputRef.current?.click()} disabled={cmpLoading}
                  className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white text-xs font-semibold disabled:opacity-50">
                  <Upload className="w-3.5 h-3.5" /> {cmpFileB ? `Período novo: ${cmpFileB.name}` : 'Escolher ficheiro do período novo'}
                </button>
                {cmpFileB && (
                  <button onClick={doCompare} disabled={cmpLoading}
                    className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-medium disabled:opacity-50">
                    {cmpLoading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ArrowLeftRight className="w-3.5 h-3.5" />} Comparar
                  </button>
                )}
              </div>
              {cmpError && <p className="text-xs text-red-300">{cmpError}</p>}

              {cmp && (
                <div className="space-y-3">
                  <div className={`rounded-lg border px-4 py-3 text-sm ${LEVEL_STYLE[cmp.level] || LEVEL_STYLE.warn}`}>
                    <b>{cmp.verdict}</b> — {cmp.message}
                  </div>
                  <div className="grid grid-cols-2 md:grid-cols-5 gap-2 text-center">
                    {[['Linhas', `${cmp.overview.a.rows} → ${cmp.overview.b.rows}`],
                      ['Total A', fmt(cmp.overview.a.total)], ['Total B', fmt(cmp.overview.b.total)],
                      ['Variação', `${cmp.overview.delta.total_pct > 0 ? '+' : ''}${cmp.overview.delta.total_pct}%`],
                      ['Docs repetidos', cmp.repeated_ids.count]].map(([l, v]) => (
                      <div key={String(l)} className="rounded-lg bg-slate-800/60 p-2">
                        <p className="text-[10px] text-slate-500">{l}</p>
                        <p className="text-sm font-bold text-slate-200">{v}</p>
                      </div>
                    ))}
                  </div>
                  {(cmp.vendors.top_increases.length > 0 || cmp.vendors.top_decreases.length > 0) && (
                    <div className="overflow-x-auto">
                      <table className="w-full text-[11px]">
                        <thead><tr className="text-slate-500 border-b border-slate-800">
                          <th className="text-left py-1">Fornecedor</th>
                          <th className="text-right py-1">Em A</th>
                          <th className="text-right py-1">Em B</th>
                          <th className="text-right py-1">Diferença</th>
                          <th className="text-right py-1">Variação</th>
                        </tr></thead>
                        <tbody>
                          {[...cmp.vendors.top_increases, ...cmp.vendors.top_decreases].slice(0, 6).map((d, i) => (
                            <tr key={i} className="border-b border-slate-800/50 text-slate-300">
                              <td className="py-1">{d.vendor}</td>
                              <td className="py-1 text-right">{fmt(d.a)}</td>
                              <td className="py-1 text-right">{fmt(d.b)}</td>
                              <td className={`py-1 text-right font-semibold ${d.delta >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                                {d.delta >= 0 ? '+' : ''}{fmt(d.delta)}
                              </td>
                              <td className={`py-1 text-right ${d.delta >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                                {d.pct >= 0 ? '+' : ''}{d.pct}%
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                  {(cmp.vendors.new.length > 0 || cmp.vendors.dropped.length > 0) && (
                    <div className="flex flex-wrap gap-1.5">
                      {cmp.vendors.new.slice(0, 4).map(d => (
                        <span key={d.vendor} className="px-2 py-0.5 rounded-full text-[10px] bg-cyan-950/60 text-cyan-300 border border-cyan-800">
                          novo: {d.vendor} ({fmt(d.b)})
                        </span>))}
                      {cmp.vendors.dropped.slice(0, 4).map(d => (
                        <span key={d.vendor} className="px-2 py-0.5 rounded-full text-[10px] bg-slate-800 text-slate-400 border border-slate-700">
                          sem movimentos em B: {d.vendor}
                        </span>))}
                    </div>
                  )}
                  {cmp.repeated_ids.count > 0 && (
                    <div className="rounded-lg border border-red-800 bg-red-950/40 px-3 py-2 text-xs text-red-200">
                      <b>{cmp.repeated_ids.count} documento(s) repetido(s) nos dois ficheiros</b>
                      {' '}— se os períodos não se sobrepõem, confirmar que não são pagamentos duplicados.
                      <ul className="mt-1 space-y-0.5">
                        {cmp.repeated_ids.rows.slice(0, 3).map(x => (
                          <li key={x.id} className="font-mono">
                            {x.id} · {x.vendor_a} · {fmt(x.amount_a)} → {fmt(x.amount_b)}
                            {!x.same_amount && <span className="text-red-400"> (valor diferente)</span>}
                          </li>))}
                        {cmp.repeated_ids.rows.length > 3 && <li className="text-slate-500">+ {cmp.repeated_ids.rows.length - 3} no relatório</li>}
                      </ul>
                    </div>
                  )}
                  <div className="space-y-1">
                    {cmp.insights.map((ins, i) => (
                      <p key={i} className="text-xs text-slate-300 flex gap-2">
                        <span className="text-cyan-500 mt-0.5 shrink-0">▸</span>{ins}
                      </p>
                    ))}
                  </div>
                  <NarrativeCard nar={cmpNar} loading={cmpNarLoading} title="Comentário do Auditor (IA) — comparação" />
                  <button onClick={doCmpReport} disabled={cmpLoading}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold disabled:opacity-50">
                    <FileDown className="w-3.5 h-3.5" /> Descarregar relatório comparativo
                  </button>
                </div>
              )}
            </CardContent>
          </Card>
        </>
      )}
    </div>
  )
}
