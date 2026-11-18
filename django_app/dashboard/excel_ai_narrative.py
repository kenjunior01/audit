"""
Narrativas de auditoria por IA para o Excel Studio.
====================================================

Converte o resultado DETERMINÍSTICO dos motores do Excel Studio (análise
Auto, reconciliação, comparação de períodos) num comentário de auditoria
escrito por IA — a cadeia de motores da plataforma (`llm_client`):
NVIDIA NIM Nemotron (credencial encriptada na BD) → provider clássico
(Ollama/openai-compatible).

Princípios:
  • Factualidade — o prompt só contém factos calculados pelos motores
    (profile/quality/insights/veredictos); a IA interpreta, nunca inventa.
  • Nunca derruba o fluxo — qualquer falha (sem motor, timeout, resposta
    vazia) devolve None e o workbook/UI segue com o insight determinístico.
  • Transparência — o resultado identifica provider/modelo/latência para
    trilha de auditoria.

Contrato devolvido: {"text", "provider", "model", "latency_ms"} ou None.
"""
import logging
import os
import re

logger = logging.getLogger(__name__)

# Timeout da chamada de narrativa (Nemotron pode demorar 25-60 s nos picos;
# configurável via AUDIT_AI_NARRATIVE_TIMEOUT). Falha/timeout → None (o
# fluxo determinístico continua — degradação graciosa).
NARRATIVE_TIMEOUT = float(os.environ.get("AUDIT_AI_NARRATIVE_TIMEOUT", "60"))

_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
_MAX_TEXT = 4000
_MAX_FACTS = 60

_AUTO_TASK = (
    "És um auditor sénior a fechar um trabalho de análise de dados. Com base "
    "APENAS nos factos seguintes (calculados pelo motor de análise), escreve "
    "um comentário de auditoria em português de Portugal, 1 a 2 parágrafos "
    "curtos: interpreta o risco, destaca os padrões mais relevantes para o "
    "auditor (duplicados, fraccionamento, Benford, fim-de-semana, "
    "concentração) e termina com 2 recomendações concretas de auditoria. "
    "Não inventes números que não estejam nos factos.")

_RECONCILE_TASK = (
    "És um auditor sénior a rever uma reconciliação entre duas fontes. Com "
    "base APENAS nos factos seguintes, escreve um comentário de auditoria em "
    "português de Portugal, 1 a 2 parágrafos curtos: interpreta o veredicto, "
    "explica o que as diferenças e órfãos podem significar e termina com 2 "
    "passos de investigação concretos. Não inventes números.")

_COMPARE_TASK = (
    "És um auditor sénior a comparar dois períodos de movimentos. Com base "
    "APENAS nos factos seguintes, escreve um comentário de auditoria em "
    "português de Portugal, 1 a 2 parágrafos curtos: interpreta as variações "
    "(totais, fornecedores, novos/saídas, padrões) e termina com 2 "
    "recomendações de auditoria. Não inventes números.")


def _clean(text: str) -> str:
    """Limpa a resposta do LLM: remove reasoning, cercas de código e limita."""
    t = _THINK_RE.sub("", str(text or ""))
    t = re.sub(r"```(?:markdown|md|text)?", "", t, flags=re.I)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t[:_MAX_TEXT]


def _ask_llm(prompt: str, *, timeout: float = None, max_tokens: int = 600) -> dict:
    """Chama a cadeia de motores e devolve o contrato da narrativa.
    Qualquer falha → None (o fluxo determinístico continua)."""
    try:
        from . import llm_client
        text, meta = llm_client.generate_meta(
            prompt, timeout=(NARRATIVE_TIMEOUT if timeout is None else timeout),
            max_tokens=max_tokens)
        cleaned = _clean(text)
        if len(cleaned) < 60:
            raise ValueError("resposta da IA demasiado curta")
        return {
            "text": cleaned,
            "provider": str((meta or {}).get("provider") or ""),
            "model": str((meta or {}).get("model") or ""),
            "latency_ms": int((meta or {}).get("latency_ms") or 0),
        }
    except Exception as e:  # noqa: BLE001 — narrativa é best-effort por design
        logger.info("narrativa IA indisponível: %s", e)
        return None


def _facts_block(facts: list) -> str:
    """Linhas de factos (strings) → bloco de texto para o prompt."""
    lines = []
    for f in (facts or [])[:_MAX_FACTS]:
        s = str(f or "").strip()
        if s:
            lines.append(f"- {s[:300]}")
    return "\n".join(lines)


def auto_narrative(result: dict) -> dict:
    """Comentário de auditoria (IA) para a análise Auto.

    `result` é o dict devolvido por excel_auto_service.auto_analyze
    (profile, quality, analyses, insights, top_vendors, risk).
    Devolve {"text","provider","model","latency_ms"} ou None."""
    if not result or not isinstance(result, dict):
        return None
    p, q, a = result.get("profile") or {}, result.get("quality") or {}, \
        result.get("analyses") or {}
    risk = result.get("risk") or {}
    facts = []

    facts.append(f"Período: {p.get('period_start') or '—'} → "
                 f"{p.get('period_end') or '—'} ({p.get('days_span', 0)} dias).")
    facts.append(f"Transações legíveis: {p.get('valid_rows', 0)} "
                 f"(ignoradas: {p.get('skipped_rows', 0)}).")
    facts.append(f"Valor total: {p.get('total_amount', 0):.2f} EUR; média "
                 f"{p.get('avg_amount', 0):.2f}; máximo {p.get('max_amount', 0):.2f}.")
    facts.append(f"Fornecedores distintos: {p.get('vendors', 0)}; categorias: "
                 f"{p.get('categories', 0)}.")
    if p.get("negatives"):
        facts.append(f"{p['negatives']} valor(es) negativo(s) no ficheiro.")
    if p.get("currencies"):
        facts.append(f"Moedas: {', '.join(map(str, p['currencies'][:6]))}.")
    top = result.get("top_vendors") or []
    for v in top[:3]:
        facts.append(f"Fornecedor {v.get('name')}: {v.get('total', 0):.2f} EUR "
                     f"({v.get('share', 0)}% do total, {v.get('count', 0)} transações).")
    facts.append(f"Qualidade dos dados: {q.get('score', 0)}/100 "
                 f"(nota {q.get('grade', '—')}) — {q.get('grade_msg', '')}")
    dups = (a.get("duplicates") or {}).get("exact") or []
    if dups:
        tot = sum(float(g.get("total", 0) or 0) for g in dups)
        facts.append(f"Duplicados exatos: {len(dups)} grupo(s) — {tot:.2f} EUR em risco.")
    sp = (a.get("splits") or {}).get("groups") or []
    if sp:
        facts.append(f"Fraccionamento: {len(sp)} grupo(s) abaixo do limiar que somam acima dele.")
    rv = (a.get("round_values") or {}).get("count") or 0
    if rv:
        facts.append(f"{rv} valor(es) redondo(s) de alto valor.")
    wk = (a.get("weekend") or {}).get("count") or 0
    if wk:
        facts.append(f"{wk} transação(ões) ao fim de semana.")
    b = a.get("benford") or {}
    if b.get("applicable"):
        facts.append(f"Lei de Benford: {b.get('verdict', '—')} "
                     f"(MAD {float(b.get('mad', 0) or 0):.4f}).")
    facts.append(f"Risco global: {a.get('risk_score', 0):.2f} — {risk.get('verdict', '')}")
    for alert in (result.get("alert_suggestions") or [])[:4]:
        if isinstance(alert, dict) and alert.get("why"):
            facts.append(f"Alerta sugerido ({alert.get('key', '—')}): {alert['why']}")
    for ins in (result.get("insights") or [])[:6]:
        facts.append(f"Insight do motor: {ins}")

    prompt = (_AUTO_TASK + "\n\nFACTOS:\n" + _facts_block(facts)
              + "\n\nEscreve só o comentário (sem títulos, sem saudações).")
    out = _ask_llm(prompt, max_tokens=600)
    if out:
        out["kind"] = "auto"
    return out


def reconcile_narrative(r: dict) -> dict:
    """Comentário de auditoria (IA) para a reconciliação Auto.
    `r` = dict devolvido por excel_auto_service.auto_reconcile."""
    if not r or not isinstance(r, dict):
        return None
    s = r.get("summary") or {}
    facts = [
        f"Ficheiro A: {r.get('file_a', '—')} (folha {r.get('sheet_a', '—')}).",
        f"Ficheiro/base B: {r.get('file_b', '—')} ({r.get('source_b', '—')}).",
        f"Linhas em A: {s.get('rows_a', 0)}; em B: {s.get('rows_b', 0)}; "
        f"conciliadas: {s.get('matched', 0)}.",
        f"Só em A: {s.get('unmatched_a', 0)}; só em B: {s.get('unmatched_b', 0)}.",
        f"Correspondências fracas (fornecedor semelhante): {s.get('weak_matches', 0)}.",
        f"Totais — A: {float(s.get('total_a', 0) or 0):.2f} EUR; "
        f"B: {float(s.get('total_b', 0) or 0):.2f} EUR; "
        f"diferença: {float(s.get('difference', 0) or 0):.2f} EUR.",
        f"Tolerâncias: {float(r.get('threshold', {}).get('amount_tol', 0.01) or 0.01):.2f} EUR / "
        f"{int(r.get('threshold', {}).get('date_tol_days', 3) or 3)} dias.",
        f"Veredicto do motor: {r.get('verdict', '—')} ({r.get('level', '—')}) — "
        f"{r.get('message', '')}",
    ]
    for ins in (r.get("insights") or [])[:6]:
        facts.append(f"Insight do motor: {ins}")

    prompt = (_RECONCILE_TASK + "\n\nFACTOS:\n" + _facts_block(facts)
              + "\n\nEscreve só o comentário (sem títulos, sem saudações).")
    out = _ask_llm(prompt, max_tokens=550)
    if out:
        out["kind"] = "reconcile"
    return out


def compare_narrative(r: dict) -> dict:
    """Comentário de auditoria (IA) para a análise comparativa A → B.
    `r` = dict devolvido por excel_auto_service.auto_compare."""
    if not r or not isinstance(r, dict):
        return None
    ov = r.get("overview") or {}
    ov_a, ov_b = ov.get("a") or {}, ov.get("b") or {}
    delta = ov.get("delta") or {}
    ven = r.get("vendors") or {}
    rep = r.get("repeated_ids") or {}
    facts = [
        f"Período A: {r.get('file_a', '—')} — {ov_a.get('rows', 0)} linhas, "
        f"total {float(ov_a.get('total', 0) or 0):.2f} EUR, "
        f"{ov_a.get('vendors', 0)} fornecedores.",
        f"Período B: {r.get('file_b', '—')} — {ov_b.get('rows', 0)} linhas, "
        f"total {float(ov_b.get('total', 0) or 0):.2f} EUR, "
        f"{ov_b.get('vendors', 0)} fornecedores.",
    ]
    if delta:
        facts.append(f"Variação do total A→B: {float(delta.get('total', 0) or 0):.2f} EUR "
                     f"({float(delta.get('total_pct', 0) or 0):+.1f}%); "
                     f"linhas {int(delta.get('rows', 0) or 0):+d}.")
    if rep:
        facts.append(f"Documentos repetidos entre ficheiros: {rep.get('count', 0)}.")
    for mv in (ven.get("top_increases") or [])[:4]:
        facts.append(f"Aumento — {mv.get('vendor', '—')}: "
                     f"{float(mv.get('a', 0) or 0):.2f} → {float(mv.get('b', 0) or 0):.2f} EUR "
                     f"({float(mv.get('pct', 0) or 0):+.1f}%).")
    for mv in (ven.get("top_decreases") or [])[:4]:
        facts.append(f"Redução — {mv.get('vendor', '—')}: "
                     f"{float(mv.get('a', 0) or 0):.2f} → {float(mv.get('b', 0) or 0):.2f} EUR "
                     f"({float(mv.get('pct', 0) or 0):+.1f}%).")
    for nv in (ven.get("new") or [])[:5]:
        facts.append(f"Fornecedor novo em B — {nv.get('vendor', '—')}: "
                     f"{float(nv.get('b', 0) or 0):.2f} EUR.")
    for dr in (ven.get("dropped") or [])[:5]:
        facts.append(f"Sem movimentos em B — {dr.get('vendor', '—')} "
                     f"(A: {float(dr.get('a', 0) or 0):.2f} EUR).")
    pat = r.get("patterns") or {}
    if pat:
        facts.append(f"Fim-de-semana: {int(pat.get('weekend', {}).get('a', 0) or 0)} → "
                     f"{int(pat.get('weekend', {}).get('b', 0) or 0)} transações; "
                     f"acima da materialidade: "
                     f"{int(pat.get('above_threshold', {}).get('a', 0) or 0)} → "
                     f"{int(pat.get('above_threshold', {}).get('b', 0) or 0)}.")
    facts.append(f"Veredicto do motor: {r.get('verdict', '—')} "
                 f"({r.get('level', '—')}) — {r.get('message', '')}")
    for ins in (r.get("insights") or [])[:6]:
        facts.append(f"Insight do motor: {ins}")

    prompt = (_COMPARE_TASK + "\n\nFACTOS:\n" + _facts_block(facts)
              + "\n\nEscreve só o comentário (sem títulos, sem saudações).")
    out = _ask_llm(prompt, max_tokens=550)
    if out:
        out["kind"] = "compare"
    return out
