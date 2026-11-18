"""
Insights IA + Fórmula IA do Excel Studio (Nemotron → NIM).
===========================================================

Re-land do Task 43 (perdido no recycle do sandbox), integrado à arquitetura
da cadeia de motores do Task 44 (`llm_client.generate_meta`):
NVIDIA NIM Nemotron (credencial encriptada na BD) → provider clássico
(Ollama/openai-compatible) → rede de segurança DETERMINÍSTICA.

1) INSIGHTS  — evidência numérica calculada pelos motores do Excel Studio
   (Benford, duplicados, redondos, weekend, concentração, nulos) → prompt
   anti-alucinação ("cite só estes números") → JSON {summary, insights[]} →
   severidades coeridas (aliases PT/EN). Sem motor / JSON inválido →
   `rule_insights` determinístico com a MESMA estrutura (nunca falha).

2) FÓRMULA   — pergunta em lingu natural + esquema real das colunas →
   fórmula real PT-PT (';') + EN (','), sanitizada; `_check_formula_columns`
   sinaliza colunas fantasmas (não existentes no ficheiro). Sem motor →
   pack semântico determinístico por overlap de tokens.

Princípios (iguais às narrativas do Task 44):
  • Factualidade — a IA só interpreta números calculados; nunca inventa.
  • Nunca derruba o fluxo — qualquer falha cai na rede determinística.
  • Transparência — provider/modelo/latência + engine ('ia'|'regras').
"""
import logging
import re

import pandas as pd

from . import excel_service as es
from . import excel_ai_service as ai
from . import llm_client

logger = logging.getLogger(__name__)

# Timeout dos pedidos IA de insights/fórmula (Nemotron 3-27 s observado;
# 45 s cobre picos com reasoning desligado).
AI_TIMEOUT = float(__import__("os").environ.get("AUDIT_AI_INSIGHTS_TIMEOUT", "45"))

_MAX_EVIDENCE = 46
_MAX_INSIGHTS = 6
_MAX_BODY = 700

# Severidades canônicas (PT) + aliases aceites (PT/EN, com/sem acento)
_SEV_ALIASES = {
    "critico": "critico", "critica": "critico", "critical": "critico",
    "high": "critico", "alto": "critico", "alta": "critico",
    "vermelho": "critico", "red": "critico", "urgent": "critico",
    "aviso": "aviso", "aviso_": "aviso", "warning": "aviso", "warn": "aviso",
    "medium": "aviso", "media": "aviso", "medio": "aviso",
    "moderate": "aviso", "amarelo": "aviso", "yellow": "aviso",
    "info": "info", "informativo": "info", "low": "info", "baixo": "info",
    "baixa": "info", "ok": "info", "good": "info", "green": "info",
    "verde": "info", "note": "info", "normal": "info",
}
_SEV_LABEL = {"critico": "crítico", "aviso": "aviso", "info": "info"}

_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)


def _norm(text: str) -> str:
    return ai.norm_q(text)


# ---------------------------------------------------------------------------
# 1) EVIDÊNCIA — factos numéricos calculados pelos motores determinísticos
# ---------------------------------------------------------------------------

def evidence_from_df(df: pd.DataFrame, headers: dict = None,
                     threshold: float = 10000.0) -> dict:
    """Evidência factual do DataFrame canônico. Nunca lança: cada bloco é
    independente e tolerante a colunas ausentes."""
    ev = {"rows": int(len(df)), "facts": [], "signals": {}}
    if df.empty:
        ev["facts"].append("Sem linhas legíveis neste conjunto de dados.")
        return ev

    label = lambda canon: ai._col_label(canon, headers, "pt")  # noqa: E731
    facts = ev["facts"]
    sig = ev["signals"]

    amount = pd.to_numeric(df["amount"], errors="coerce") \
        if "amount" in df else pd.Series(dtype=float)
    has_amount = len(amount.dropna()) > 0

    # Perfil geral
    facts.append(f"Linhas válidas: {ev['rows']}.")
    n_cols = len(df.columns)
    col_names = [str(c)[:22] for c in (list(df.columns)[:8] if n_cols > 8
                                       else list(df.columns))]
    suffix = "…" if n_cols > 8 else ""
    facts.append(f"Colunas mapeadas: {n_cols} ({', '.join(col_names)}{suffix}).")

    if has_amount:
        total = float(amount.sum())
        sig.update({"total": round(total, 2),
                    "mean": round(float(amount.mean()), 2),
                    "max": round(float(amount.max()), 2)})
        facts.append(f"Valor total: {total:.2f} EUR; média "
                     f"{float(amount.mean()):.2f}; máximo "
                     f"{float(amount.max()):.2f}.")
        top3 = amount.nlargest(3)
        if len(top3):
            facts.append("Maiores valores: "
                         + "; ".join(f"{float(v):.2f} EUR" for v in top3)
                         + ".")
        above = int((amount > threshold).sum())
        sig["above_threshold"] = above
        if above:
            facts.append(f"{above} valor(es) acima da materialidade "
                         f"({threshold:.0f} EUR).")

        # Concentração de fornecedores
        if "vendor" in df:
            by_v = df.assign(_a=amount.fillna(0)).groupby(
                df["vendor"].astype(str))["_a"].agg(["sum", "count"])
            by_v = by_v[by_v["sum"] > 0].sort_values("sum", ascending=False)
            top = by_v.head(5)
            for name, row in top.iterrows():
                share = float(row["sum"]) / total * 100 if total else 0
                facts.append(f"Fornecedor {str(name)[:40]}: "
                             f"{float(row['sum']):.2f} EUR "
                             f"({share:.1f}%, {int(row['count'])} transações).")
            top3_sum = float(by_v.head(3)["sum"].sum())
            conc = top3_sum / total * 100 if total else 0
            sig["top3_vendor_share"] = round(conc, 1)
            sig["top3_vendors"] = [str(i)[:40] for i in by_v.head(3).index]
            if conc >= 50:
                facts.append(f"Concentração: os 3 maiores fornecedores somam "
                             f"{conc:.1f}% do valor total.")

        # Categorias
        if "category" in df:
            cats = df["category"].astype(str).value_counts()
            if len(cats):
                facts.append("Categorias: " + ", ".join(
                    f"{str(k)[:24]} ({int(v)})" for k, v in cats.head(5).items())
                    + ".")

        # Duplicados (motores do excel_service)
        try:
            dups = es.fuzzy_duplicates(df)
            exact = dups.get("exact") or []
            if exact:
                tot_dup = sum(float(g.get("total", 0) or 0) for g in exact)
                sig["dup_groups"] = len(exact)
                sig["dup_total"] = round(tot_dup, 2)
                facts.append(f"Duplicados exatos: {len(exact)} grupo(s) — "
                             f"{tot_dup:.2f} EUR envolvidos.")
            fuzzy = dups.get("fuzzy") or []
            if fuzzy:
                facts.append(f"Possíveis duplicados 'quase' "
                             f"(fornecedor semelhante): {len(fuzzy)}.")
        except Exception:  # noqa: BLE001 — evidência nunca lança
            pass

        # Valores redondos
        try:
            rv = es.round_value_flags(df)
            cnt = int(rv.get("count") or 0)
            if cnt:
                sig["round_values"] = cnt
                facts.append(f"{cnt} valor(es) redondo(s) de alto valor "
                             f"(ex.: {', '.join(str(x.get('amount', '')) for x in (rv.get('items') or [])[:3])}).")
        except Exception:  # noqa: BLE001
            pass

    # Datas / fim de semana
    if "timestamp" in df:
        try:
            d = pd.to_datetime(df["timestamp"], errors="coerce").dropna()
            if len(d):
                wk = es.weekend_flags(df)
                wcnt = int(wk.get("count") or 0)
                sig["weekend"] = wcnt
                facts.append(f"Período: {d.min().date()} → {d.max().date()}."
                             + (f" {wcnt} transação(ões) ao fim de semana."
                                if wcnt else ""))
        except Exception:  # noqa: BLE001
            pass

    # Benford
    if has_amount:
        try:
            b = es.benford_analysis(amount)
            if b.get("applicable"):
                sig["benford"] = {"mad": b.get("mad"),
                                  "verdict": b.get("verdict")}
                facts.append(f"Lei de Benford: {b.get('verdict')} "
                             f"(MAD {float(b.get('mad', 0) or 0):.4f}, "
                             f"n={b.get('n')}).")
        except Exception:  # noqa: BLE001
            pass

    # Nulos
    null_pct = round(float(df.isna().mean().mean()) * 100, 1) if len(df) else 0
    sig["null_pct"] = null_pct
    if null_pct:
        facts.append(f"Nulos médios: {null_pct}% das células.")

    ev["facts"] = [str(f)[:320] for f in facts[:_MAX_EVIDENCE]]
    return ev


# ---------------------------------------------------------------------------
# 2) REDE DE SEGURANÇA — insights determinísticos (mesma estrutura do IA)
# ---------------------------------------------------------------------------

def _rule_insights(ev: dict, focus: str = None) -> dict:
    """Insights calculados sem IA — MESMA estrutura de saída. Nunca falha."""
    sig = ev.get("signals") or {}
    rows = int(ev.get("rows") or 0)
    ins: list = []

    ben = sig.get("benford") or {}
    if ben.get("verdict") and "Não conformidade" in str(ben["verdict"]):
        ins.append({
            "title": "Distribuição dos valores fora da Lei de Benford",
            "severity": "critico",
            "body": f"O 1º dígito significativo diverge do esperado (MAD "
                    f"{float(ben.get('mad') or 0):.4f}). Em amostras sãs isto é "
                    "raro — vale amostragem direcionada nos valores que "
                    "empurram a desvio.",
            "evidence": f"Benford MAD {ben.get('mad')}; {ben.get('verdict')}.",
        })
    if sig.get("dup_groups"):
        ins.append({
            "title": "Transações duplicadas",
            "severity": "critico",
            "body": f"{sig['dup_groups']} grupo(s) de duplicados exatos, "
                    f"{float(sig.get('dup_total') or 0):.2f} EUR envolvidos. "
                    "Risco de pagamento duplo — validar contra documentos "
                    "originais antes de liquidar.",
            "evidence": f"{sig['dup_groups']} grupo(s); "
                        f"{float(sig.get('dup_total') or 0):.2f} EUR.",
        })
    share = sig.get("top3_vendor_share")
    if share and share >= 50:
        ins.append({
            "title": "Concentração elevada em poucos fornecedores",
            "severity": "aviso",
            "body": f"Os 3 maiores fornecedores absorvem {share:.1f}% do "
                    f"valor total ({', '.join(sig.get('top3_vendors') or [])}). "
                    "Concentração desta magnitude pede verificação de "
                    "independência e dos preços praticados.",
            "evidence": f"Top-3 = {share:.1f}% do total.",
        })
    if sig.get("round_values"):
        ins.append({
            "title": "Valores redondos de alto valor",
            "severity": "aviso",
            "body": f"{sig['round_values']} transação(ões) com valores "
                    "redondos significativos — padrão típico de estimativas "
                    "manuais ou ajustes não documentados.",
            "evidence": f"{sig['round_values']} valor(es) redondo(s).",
        })
    if sig.get("weekend"):
        ins.append({
            "title": "Movimentos ao fim de semana",
            "severity": "info",
            "body": f"{sig['weekend']} transação(ões) registadas ao sábado/"
                    "domingo — confirmar se o ciclo de aprovação permite "
                    "lançamentos fora do período útil.",
            "evidence": f"{sig['weekend']} no fim de semana.",
        })
    if sig.get("above_threshold"):
        ins.append({
            "title": "Valores acima da materialidade",
            "severity": "aviso" if sig["above_threshold"] <= 3 else "critico",
            "body": f"{sig['above_threshold']} lançamento(s) excedem a "
                    "materialidade definida — candidatos naturais à amostra "
                    "de auditoria com verificação documental completa.",
            "evidence": f"{sig['above_threshold']} acima do limiar.",
        })
    if sig.get("null_pct", 0) and sig["null_pct"] >= 10:
        ins.append({
            "title": "Qualidade de dados: células vazias",
            "severity": "info",
            "body": f"{sig['null_pct']}% das células estão nulas — cruzamentos "
                    "por campo podem subcontar; completar antes de conclusões "
                    "definitivas.",
            "evidence": f"Nulos médios {sig['null_pct']}%.",
        })

    total = sig.get("total")
    summary = (f"{rows} linhas analisadas. "
               + (f"Valor total {float(total):.2f} EUR. " if total else "")
               + (f"{len(ins)} sinal(is) relevante(s) detetado(s) pelos motores "
                  "determinísticos."
                  if ins else
                  "Nenhum sinal crítico nos testes determinísticos — "
                  "base saudável para os testes de substantivos."))

    out = {"summary": summary[:800], "insights": ins[:_MAX_INSIGHTS]}

    # focus: prioriza insights cujo título/corpo toca os tokens do foco
    if focus:
        toks = [t for t in _norm(focus).split() if len(t) >= 3]
        if toks:
            def score(i):
                t = _norm(i["title"] + " " + i["body"])
                return sum(1 for tok in toks if tok in t)
            out["insights"] = sorted(out["insights"], key=score, reverse=True)
    return out


# ---------------------------------------------------------------------------
# 3) INSIGHTS IA — Nemotron sobre a evidência, com rede de segurança
# ---------------------------------------------------------------------------

_INSIGHTS_TASK = (
    "És um auditor sénior a interpretar evidência numérica de uma folha "
    "Excel. Com base APENAS nos FACTOS seguintes (calculados pelos motores "
    "de análise), devolve um objeto JSON válido, sem texto antes ou depois, "
    "neste formato exato:\n"
    '{"summary": "1-2 frases em português de Portugal resumindo a leitura '
    'de risco",\n'
    ' "insights": [{"title": "título curto", "severity": "critico|aviso|info",'
    ' "body": "2-4 frases interpretando o sinal e o que o auditor deve '
    'fazer", "evidence": "os números EXATOS dos factos que sustentam esta '
    'conclusão"}]}\n'
    "Regras: 3 a 6 insights; cita APENAS números presentes nos factos; não "
    "inventas valores, nomes ou percentagens; severidades apenas critico, "
    "aviso ou info; escreve em português de Portugal.")


def _parse_llm_json(raw: str):
    """Extrai o primeiro objeto JSON balanceado da resposta (tolerante a
    <think>, cercas de código e texto envolvente)."""
    t = _THINK_RE.sub("", str(raw or ""))
    t = re.sub(r"```(?:json)?", "", t, flags=re.I).strip()
    start = t.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(t)):
        ch = t[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                import json
                try:
                    return json.loads(t[start:i + 1])
                except ValueError:
                    return None
    return None


def _coerce_severity(value) -> str:
    raw = _norm(str(value or "")).strip()
    raw = raw.strip("_-")
    for token in raw.replace("-", " ").replace("/", " ").split():
        if token in _SEV_ALIASES:
            return _SEV_ALIASES[token]
    return _SEV_ALIASES.get(raw, "info")


def _sanitize_insights(parsed: dict, facts: list) -> list:
    """Valida/coage os insights do LLM: severidade, limites, texto mínimo."""
    out = []
    for item in (parsed.get("insights") or [])[:_MAX_INSIGHTS]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:140]
        body = str(item.get("body") or "").strip()[:_MAX_BODY]
        if not title or not body:
            continue
        out.append({
            "title": title,
            "severity": _coerce_severity(item.get("severity")),
            "body": body,
            "evidence": str(item.get("evidence") or "").strip()[:300],
        })
    return out


def ai_insights(df: pd.DataFrame, headers: dict = None, focus: str = None,
                threshold: float = 10000.0) -> dict:
    """Insights de auditoria: evidência → Nemotron → JSON; qualquer falha →
    `rule_insights` determinístico (mesma estrutura). Contrato devolvido:
    {engine, summary, insights, provider, model, latency_ms, rows, focus}."""
    ev = evidence_from_df(df, headers, threshold=threshold)
    facts_block = "\n".join(f"- {f}" for f in ev["facts"])
    prompt = (_INSIGHTS_TASK
              + (f"\n\nPRIORIDADE DO AUDITOR: {str(focus)[:200]}"
                 if focus and str(focus).strip() else "")
              + "\n\nFACTOS:\n" + facts_block + "\n\nJSON:")

    engine, provider, model, latency = "regras", "", "", 0
    parsed = None
    try:
        raw, meta = llm_client.generate_meta(prompt, timeout=AI_TIMEOUT,
                                             temperature=0.2, max_tokens=1400)
        parsed = _parse_llm_json(raw)
        if parsed and isinstance(parsed, dict):
            provider = str(meta.get("provider") or "")
            model = str(meta.get("model") or "")
            latency = int(meta.get("latency_ms") or 0)
            engine = "ia"
        else:
            logger.warning("insights IA: JSON inválido do LLM — fallback regras")
    except Exception as e:  # noqa: BLE001 — rede de segurança
        logger.warning("insights IA indisponível (%s: %s) — fallback regras",
                       type(e).__name__, e)

    if engine == "ia":
        summary = str(parsed.get("summary") or "").strip()[:800]
        ins = _sanitize_insights(parsed, ev["facts"])
        if not summary or len(summary) < 20:
            engine, provider, model, latency = "regras", "", "", 0
        elif not ins:
            # resumo bom mas insights vazios → complementa com os regras
            rule = _rule_insights(ev, focus)
            ins = rule["insights"] or [{
                "title": "Sem sinais estruturados adicionais",
                "severity": "info",
                "body": "A IA não identificou padrões adicionais aos factos "
                        "listados; use o resumo acima com os insights "
                        "determinísticos dos relatórios.",
                "evidence": "",
            }]
        if engine == "ia":
            return {"engine": "ia", "summary": summary, "insights": ins,
                    "provider": provider, "model": model,
                    "latency_ms": latency, "rows": ev["rows"],
                    "focus": str(focus or "")}

    rule = _rule_insights(ev, focus)
    return {"engine": "regras", "summary": rule["summary"],
            "insights": rule["insights"], "provider": "", "model": "",
            "latency_ms": 0, "rows": ev["rows"], "focus": str(focus or "")}


# ---------------------------------------------------------------------------
# 4) FÓRMULA IA — linguagem natural → fórmula real PT/EN
# ---------------------------------------------------------------------------

_FORMULA_TASK = (
    "És um especialista em Excel para auditores. O utilizador descreve o que "
    "quer calcular; os dados estão numa Tabela Excel chamada 'tblDados' com "
    "as colunas REAIS listadas no ESQUEMA. Devolve um objeto JSON válido, "
    "sem texto antes ou depois:\n"
    '{"formula_pt": "=FÓRMULA em português de Portugal, separador ;",\n'
    ' "formula_en": "=FORMULA in English, separator ,",\n'
    ' "explanation": "o que a fórmula faz e onde usar (1-2 frases, PT)",\n'
    ' "where": "folha/célula sugerida"}\n'
    "Regras: use referências estruturadas tblDados[Coluna] APENAS com colunas "
    "do esquema; fórmulas com até 500 caracteres; sem código além da fórmula; "
    "português de Portugal nos nomes das funções (SOMASES, CONT.SES, "
    "MÁXIMO.SES, ÚNICO, FILTRAR…).")


def _check_formula_columns(formula: str, df: pd.DataFrame,
                           headers: dict = None) -> list:
    """Sinaliza 'colunas fantasmas': referências tblDados[X] que não existem
    no ficheiro. O conjunto de nomes válidos inclui TODAS as variantes
    (coluna canônica, cabeçalho original, rótulos canônicos PT e EN) — um
    aviso falso positivo é pior do que deixar passar."""
    known = set()
    for c in df.columns:
        known.add(_norm(str(c)))
    for canon in ai.CANON_LABELS_PT:
        known.add(_norm(str(canon)))
        known.add(_norm(ai.CANON_LABELS_PT[canon]))
        known.add(_norm(ai.CANON_LABELS_EN.get(canon, canon)))
        if headers and headers.get(canon):
            known.add(_norm(str(headers[canon])))
    ghosts = []
    for ref in re.findall(r"\[([^\[\]]+)\]", str(formula or "")):
        name = ref.strip()
        if name and _norm(name) not in known:
            ghosts.append(name[:60])
    return sorted(set(ghosts))


def _fallback_formula(question: str, df: pd.DataFrame,
                      headers: dict = None) -> dict:
    """Pack semântico determinístico por overlap de tokens — escolhe do pack
    de fórmulas do Copiloto a entrada mais alinhada com a pergunta.
    Só devolve fórmulas reais (começam por '='); o conselho 'Converter numa
    Tabela' entra apenas quando a pergunta fala de automação/tabela."""
    q = _norm(question)
    toks = {t for t in q.split() if len(t) >= 3}
    pack = ai.suggest_formulas(df, headers)

    pool = [f for f in pack if str(f.get("formula_pt", "")).startswith("=")]
    tabela = next((f for f in pack if f.get("id") == "tabela"), None)
    if tabela and any(t in q for t in ("tabela", "ctrl", "automat")):
        pool = [tabela] + pool

    best, best_score = None, 0
    word_re = re.compile(r"[a-zà-ÿ0-9_]{3,}")
    for f in pool:
        title = _norm(f.get("title", ""))
        formula = _norm(f.get("formula_pt", "") + " " + f.get("formula_en", ""))
        score = len(toks & set(word_re.findall(title)))
        score += len(toks & set(word_re.findall(formula)))
        first = title.split()[0] if title.split() else ""
        if first and first in toks:
            score += 2  # começa pelo mesmo substantivo do pedido
        if score > best_score:
            best, best_score = f, score
    if best is None:
        best = next((f for f in pool if f.get("id") == "kpi_total"), None)
    if best is None:
        best = pool[0] if pool else None
    if best is None:
        return {"formula_pt": "", "formula_en": "", "explanation": "",
                "where": "", "needs_365": False}
    return {"formula_pt": best["formula_pt"], "formula_en": best["formula_en"],
            "explanation": best["explanation"], "where": best["where"],
            "needs_365": best.get("needs_365", False)}


def ai_formula(question: str, df: pd.DataFrame, headers: dict = None) -> dict:
    """Fórmula real PT/EN a partir de linguagem natural. Contrato:
    {engine, question, formula_pt, formula_en, explanation, where,
     needs_365, warnings, provider, model, latency_ms, columns}."""
    ctx = ai.describe_frame(df)
    schema_lines = [f"FOLHA: linhas={ctx.get('rows', 0)}"]
    for c in ctx.get("columns") or []:
        bits = [f"{c['name']} ({c['type']})"]
        if c["type"] == "numeric":
            bits.append(f"soma={float(c.get('sum', 0) or 0):.2f} "
                        f"média={float(c.get('mean', 0) or 0):.2f}")
        elif c["type"] == "date":
            bits.append(f"de {c.get('min', '?')} a {c.get('max', '?')}")
        else:
            bits.append(f"exemplos={str(c.get('sample', [])[:2])}")
        schema_lines.append("- " + ", ".join(bits))
    prompt = (_FORMULA_TASK + "\n\nESQUEMA:\n" + "\n".join(schema_lines)
              + "\n\nPEDIDO: " + str(question)[:600] + "\n\nJSON:")

    engine, provider, model, latency = "regras", "", "", 0
    parsed = None
    try:
        raw, meta = llm_client.generate_meta(prompt, timeout=AI_TIMEOUT,
                                             temperature=0.1, max_tokens=900)
        parsed = _parse_llm_json(raw)
        if parsed and isinstance(parsed, dict):
            provider = str(meta.get("provider") or "")
            model = str(meta.get("model") or "")
            latency = int(meta.get("latency_ms") or 0)
            engine = "ia"
    except Exception as e:  # noqa: BLE001
        logger.warning("fórmula IA indisponível (%s: %s) — fallback pack "
                       "semântico", type(e).__name__, e)

    warnings: list = []
    if engine == "ia":
        f_pt = ai._sanitize_llm_formula(str(parsed.get("formula_pt") or ""))
        f_en = ai._sanitize_llm_formula(str(parsed.get("formula_en") or ""))
        if not f_pt and not f_en:
            engine = "regras"
        else:
            if not f_pt:
                f_pt = f_en
            if not f_en:
                f_en = f_pt
            ghosts = sorted(set(
                _check_formula_columns(f_pt, df, headers)
                + _check_formula_columns(f_en, df, headers)))
            if ghosts:
                warnings.append("Colunas não encontradas no ficheiro: "
                                + ", ".join(ghosts) + " — confirme os nomes.")
            expl = str(parsed.get("explanation") or "").strip()[:600] or \
                "Fórmula gerada pela IA a partir do seu pedido."
            where = str(parsed.get("where") or "").strip()[:160] or \
                "Numa célula livre fora da Tabela 'tblDados'."
            return {"engine": "ia", "question": str(question)[:600],
                    "formula_pt": f_pt, "formula_en": f_en,
                    "explanation": expl, "where": where,
                    "needs_365": bool(re.search(r"ÚNICO|FILTRAR|LET|ORDERNAR|"
                                                r"UNIQUE|FILTER|SORT", f_pt)),
                    "warnings": warnings, "provider": provider,
                    "model": model, "latency_ms": latency,
                    "columns": [c["name"] for c in ctx.get("columns") or []]}

    # Fallback: pack semântico determinístico
    fb = _fallback_formula(question, df, headers)
    if not fb.get("formula_pt"):
        raise ValueError("Não foi possível gerar uma fórmula para este "
                         "ficheiro — nenhuma coluna reconhecível.")
    ghosts = sorted(set(
        _check_formula_columns(fb["formula_pt"], df, headers)
        + _check_formula_columns(fb["formula_en"], df, headers)))
    if ghosts:
        warnings.append("Colunas não encontradas no ficheiro: "
                        + ", ".join(ghosts) + " — confirme os nomes.")
    return {"engine": "regras", "question": str(question)[:600],
            "formula_pt": fb["formula_pt"], "formula_en": fb["formula_en"],
            "explanation": (fb.get("explanation") or
                            "Sugestão determinística do pack de fórmulas."),
            "where": fb.get("where") or "Folha de dados",
            "needs_365": fb.get("needs_365", False),
            "warnings": warnings, "provider": "", "model": "",
            "latency_ms": 0,
            "columns": [c["name"] for c in ctx.get("columns") or []]}
