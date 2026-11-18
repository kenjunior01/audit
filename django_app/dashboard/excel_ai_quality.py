"""
Qualidade de Dados IA + Amostragem IA do Excel Studio (Nemotron → NIM).
=======================================================================

Task 46 — continuação do eixo "Excel Studio × IA" (Task 43/44/45):
duas capacidades novas na MESMA arquitetura da cadeia de motores
(`llm_client.generate_meta`): NVIDIA NIM Nemotron (credencial encriptada
na BD) → provider clássico (Ollama/openai-compatible) → rede de
segurança DETERMINÍSTICA. Escolha de modelos: o valor aqui é raciocínio
sobre factos numéricos — exatamente o slot TEXT (Nemotron). Vision
(omni) e imagem (FLUX.2) não são necessários e só se ligariam com key
própria (degradação elegante já existente noutras superfícies).

1) QUALIDADE — perfil coluna a coluna do frame canônico (nulos, tipos
   mistos, datas não convertidas, espaços, variantes de categoria,
   ids duplicados, negativos/zero, multi-moeda) → prompt anti-alucinação
   ("cite só estes números") → JSON {summary, findings[]} → severidades
   coeridas. Sem motor / JSON inválido → rede determinística
   (engine='regras') com a MESMA estrutura — nunca falha.
   `clean_score` (0-100) é SEMPRE determinístico (calculado dos sinais).

2) AMOSTRAGEM — a amostra em si é 100% determinística e reprodutível
   (seed): baldes obrigatórios (acima da materialidade, duplicados,
   weekend, valores redondos) + resto por sorteio estratificado com
   `random.Random(seed)`. A IA (Nemotron) só escreve a justificação da
   estratégia e as notas de trabalho de campo — nunca escolhe linhas.
   Sem motor → texto determinístico; a amostra sai igual.

Princípios (iguais às narrativas/insights dos Tasks 43/44):
  • Factualidade — a IA só interpreta números calculados; nunca inventa.
  • Nunca derruba o fluxo — qualquer falha cai na rede determinística.
  • Reprodutibilidade — a amostra depende só dos dados + seed.
"""
import json
import logging
import random
import re
import unicodedata

import pandas as pd

from . import excel_ai_service as ai
from . import excel_ai_insights as xins
from . import llm_client

logger = logging.getLogger(__name__)

AI_TIMEOUT = xins.AI_TIMEOUT
_MAX_FACTS = 40
_MAX_FINDINGS = 8
_MAX_BODY = 600

_TEXT_COLS = ["transaction_id", "vendor", "category", "status", "user_id"]

_THINK_RE = xins._THINK_RE


def _strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(text))
                   if not unicodedata.combining(c))


def _norm_key(text) -> str:
    """Chave de comparação: sem acentos, lower, sem pontuação/espaços."""
    t = _strip_accents(str(text or "")).lower()
    return re.sub(r"[^a-z0-9]", "", t)


# ---------------------------------------------------------------------------
# 1) QUALIDADE — evidência determinística (nunca lança)
# ---------------------------------------------------------------------------

def quality_evidence(df: pd.DataFrame, headers: dict = None) -> dict:
    """Perfil de qualidade do DataFrame canônico, coluna a coluna.
    Nunca lança: cada bloco é independente e tolerante a colunas ausentes."""
    ev = {"rows": int(len(df)),
          "columns": [str(c) for c in df.columns],
          "facts": [], "signals": {}}
    if df.empty:
        ev["facts"].append("Sem linhas legíveis neste conjunto de dados.")
        return ev

    label = lambda canon: ai._col_label(canon, headers, "pt")  # noqa: E731
    facts = ev["facts"]
    sig = ev["signals"]
    facts.append(f"Linhas: {ev['rows']}; colunas mapeadas: "
                 f"{len(df.columns)}.")

    # --- Nulos por coluna -------------------------------------------------
    nulls = df.isna().sum()
    worst = nulls[nulls > 0].sort_values(ascending=False)
    sig["null_cols"] = {str(c): {"n": int(nulls[c]),
                                 "pct": round(float(nulls[c]) / ev["rows"] * 100, 1)}
                        for c in worst.index}
    if len(worst):
        top = "; ".join(f"{label(str(c))} {int(nulls[c])} "
                        f"({float(nulls[c]) / ev['rows'] * 100:.0f}%)"
                        for c in worst.index[:5])
        facts.append(f"Células vazias por coluna: {top}.")
        crit = [str(c) for c, v in sig["null_cols"].items() if v["pct"] >= 30]
        if crit:
            sig["null_critical"] = crit
            facts.append(f"Colunas com ≥30% de vazios: "
                         f"{', '.join(label(c) for c in crit)}.")

    # --- Valor (amount): tipos mistos, negativos, zero --------------------
    if "amount" in df:
        raw_amount = df["amount"]
        num = pd.to_numeric(raw_amount, errors="coerce")
        bad = int((num.isna() & raw_amount.notna()).sum())
        neg = int((num < 0).sum())
        zero = int((num == 0).sum())
        sig["amount_bad"] = bad
        sig["amount_negative"] = neg
        sig["amount_zero"] = zero
        if bad:
            facts.append(f"{bad} célula(s) no campo {label('amount')} com "
                         "texto/não numérico — a coluna tem tipos mistos.")
        if neg:
            facts.append(f"{neg} valor(es) negativo(s) em {label('amount')} "
                         "(podem ser notas de crédito — confirmar natureza).")
        if zero:
            facts.append(f"{zero} valor(es) zero em {label('amount')} — "
                         "verificar se são lançamentos incompletos.")
        if not len(num.dropna()) and not bad:
            facts.append(f"Coluna {label('amount')} sem valores numéricos "
                         "utilizáveis.")

    # --- Data: não convertidas, fora de período plausível -----------------
    if "timestamp" in df:
        raw_ts = df["timestamp"]
        parsed = pd.to_datetime(raw_ts, errors="coerce")
        bad_ts = int((parsed.isna() & raw_ts.notna()).sum())
        sig["date_bad"] = bad_ts
        if bad_ts:
            examples = [str(v)[:16] for v in raw_ts[parsed.isna()
                                                    & raw_ts.notna()].head(3)]
            facts.append(f"{bad_ts} data(s) não convertíveis em "
                         f"{label('timestamp')}"
                         + (f" (ex.: {', '.join(examples)})" if examples else "")
                         + " — formato inconsistente na coluna.")
        d = parsed.dropna()
        if len(d):
            sig["date_min"] = str(d.min().date())
            sig["date_max"] = str(d.max().date())
            future = int((d > pd.Timestamp.now().normalize()
                          + pd.Timedelta(days=1)).sum())
            if future:
                sig["date_future"] = future
                facts.append(f"{future} data(s) no futuro — verificar "
                             "lançamentos antecipados ou erros de digitação.")

    # --- Texto: espaços, variantes de categoria, ids duplicados -----------
    ws_total = 0
    for col in _TEXT_COLS:
        if col not in df or col == "transaction_id":
            continue
        s = df[col].dropna().astype(str)
        n_ws = int((s != s.str.strip()).sum())
        ws_total += n_ws
        if n_ws:
            sig[f"ws_{col}"] = n_ws
    if ws_total:
        facts.append(f"{ws_total} célula(s) de texto com espaços a mais no "
                     "início/fim — dificulta agrupamentos e cruzamentos.")
        sig["whitespace_cells"] = ws_total

    if "category" in df:
        raw_cats = df["category"].dropna().astype(str)
        if len(raw_cats):
            variants = raw_cats.groupby(raw_cats.map(_norm_key)).nunique()
            multi = variants[variants > 1]
            if len(multi):
                ex = []
                for key in multi.index[:3]:
                    forms = sorted(raw_cats[raw_cats.map(_norm_key) == key]
                                   .unique())[:3]
                    ex.append(" / ".join(forms))
                sig["category_variants"] = int(multi.sum())
                facts.append(f"{int(multi.sum())} chave(s) de "
                             f"{label('category')} com variantes de escrita "
                             f"(ex.: {'; '.join(ex)}) — normalizar antes de "
                             "agregar por categoria.")

    if "transaction_id" in df:
        ids = df["transaction_id"].dropna()
        if len(ids):
            dup_ids = ids[ids.duplicated(keep=False)]
            if len(dup_ids):
                groups = int(dup_ids.nunique())
                sig["id_dup_groups"] = groups
                sig["id_dup_rows"] = int(len(dup_ids))
                facts.append(f"{groups} identificador(es) de "
                             f"{label('transaction_id')} repetido(s) em "
                             f"{len(dup_ids)} linha(s) — confirmar se são "
                             "duplicados reais ou reutilização de refs.")

    # --- Moeda -------------------------------------------------------------
    if "currency" in df:
        curs = df["currency"].dropna().astype(str).str.upper().unique()
        sig["currencies"] = list(curs[:8])
        if len(curs) > 1:
            facts.append(f"{len(curs)} moedas diferentes no ficheiro "
                         f"({', '.join(sorted(curs)[:5])}) — sem conversão, "
                         "totais agregam valores heterogéneos.")

    ev["facts"] = [str(f)[:320] for f in facts[:_MAX_FACTS]]
    return ev


def clean_score(ev: dict) -> int:
    """Nota de qualidade 0-100, SEMPRE determinística (dos sinais)."""
    if not ev.get("rows"):
        return 0
    score = 100
    rows = ev["rows"]
    nulls = ev["signals"].get("null_cols") or {}
    if nulls:
        avg_pct = sum(v["pct"] for v in nulls.values()) / len(nulls)
        score -= min(25, avg_pct * 0.6)
        if ev["signals"].get("null_critical"):
            score -= 10
    score -= min(20, (ev["signals"].get("amount_bad") or 0) / rows * 100 * 2)
    score -= min(15, (ev["signals"].get("date_bad") or 0) / rows * 100 * 2)
    score -= min(10, (ev["signals"].get("id_dup_groups") or 0) * 3)
    score -= min(8, (ev["signals"].get("category_variants") or 0) * 2)
    score -= min(6, (ev["signals"].get("whitespace_cells") or 0) / rows * 100)
    if (ev["signals"].get("amount_negative") or 0) > 0:
        score -= 3
    if len(ev["signals"].get("currencies") or []) > 1:
        score -= 3
    return max(0, min(100, round(score)))


# ---------------------------------------------------------------------------
# 2) REDE DE SEGURANÇA — findings determinísticos (mesma estrutura do IA)
# ---------------------------------------------------------------------------

def _rule_quality(ev: dict) -> dict:
    """Achados de qualidade sem IA — MESMA estrutura de saída. Nunca falha."""
    sig = ev.get("signals") or {}
    rows = int(ev.get("rows") or 0)
    label = ai._col_label
    f: list = []

    if rows == 0:
        f.append({
            "title": "Sem dados para avaliar",
            "severity": "info",
            "column": "",
            "body": "O conjunto de dados não tem linhas legíveis — verifique "
                    "a aba Importar e o mapeamento antes de voltar a avaliar "
                    "a qualidade.",
            "evidence": "0 linhas.",
        })
        return {"summary": "Sem linhas legíveis — qualidade não avaliável.",
                "findings": f}

    bad = sig.get("amount_bad") or 0
    if bad:
        f.append({
            "title": f"Tipos mistos no campo {label('amount', {}, 'pt')}",
            "severity": "critico",
            "column": "amount",
            "body": f"{bad} célula(s) têm texto onde se esperava número. "
                    "Somatórios e fórmulas vão ignorar estas linhas "
                    "silenciosamente — corrigir antes de qualquer teste de "
                    "substantivos.",
            "evidence": f"{bad} célula(s) não numérica(s).",
        })
    bad_ts = sig.get("date_bad") or 0
    if bad_ts:
        f.append({
            "title": f"Datas não convertíveis em {label('timestamp', {}, 'pt')}",
            "severity": "critico",
            "column": "timestamp",
            "body": f"{bad_ts} linha(s) têm datas num formato que não "
                    "converte. Cortes por período e testes de cutoff falham "
                    "às escondidas — padronizar o formato (ISO yyyy-mm-dd).",
            "evidence": f"{bad_ts} data(s) inválida(s).",
        })
    for col, v in (sig.get("null_cols") or {}).items():
        if v["pct"] >= 30:
            sev = "critico" if col in ("amount", "timestamp") else "aviso"
            f.append({
                "title": f"Coluna {label(col, {}, 'pt')} com "
                         f"{v['pct']:.0f}% de células vazias",
                "severity": sev,
                "column": col,
                "body": f"{v['n']} de {rows} linhas estão vazias nesta "
                        "coluna. Cruzamentos por este campo subcontam "
                        "sistematicamente — completar ou justificar a "
                        "ausência no papel de trabalho.",
                "evidence": f"{v['n']} vazios ({v['pct']}%).",
            })
    idg = sig.get("id_dup_groups") or 0
    if idg:
        f.append({
            "title": f"Identificadores repetidos em "
                     f"{label('transaction_id', {}, 'pt')}",
            "severity": "aviso",
            "column": "transaction_id",
            "body": f"{idg} id(s) aparecem em várias linhas "
                    f"({sig.get('id_dup_rows')} no total). Pode ser "
                    "duplicação real (pagamento duplo) ou reutilização de "
                    "referências — decidir antes de somar.",
            "evidence": f"{idg} grupo(s), {sig.get('id_dup_rows')} linhas.",
        })
    catv = sig.get("category_variants") or 0
    if catv:
        f.append({
            "title": f"Variantes de escrita em {label('category', {}, 'pt')}",
            "severity": "aviso",
            "column": "category",
            "body": f"{catv} chave(s) aparecem com acentuação/maiúsculas "
                    "diferentes. Agregações por categoria vão separar o que "
                    "é o mesmo grupo — normalizar (TRIM + caixa + acentos).",
            "evidence": f"{catv} chave(s) com variantes.",
        })
    neg = sig.get("amount_negative") or 0
    if neg:
        f.append({
            "title": "Valores negativos no campo Valor",
            "severity": "info",
            "column": "amount",
            "body": f"{neg} linha(s) com valor negativo. Podem ser notas de "
                    "crédito ou estornos legítimos — confirmar natureza e "
                    "garantir que a amostragem as cobre.",
            "evidence": f"{neg} negativo(s).",
        })
    ws = sig.get("whitespace_cells") or 0
    if ws:
        f.append({
            "title": "Espaços extra em campos de texto",
            "severity": "info",
            "column": "",
            "body": f"{ws} célula(s) de texto têm espaços no início/fim. "
                    "Procura por fornecedor passa a falhar sem razão "
                    "aparente — aplicar TRIM a todas as colunas de texto.",
            "evidence": f"{ws} célula(s) com espaços.",
        })
    if len(sig.get("currencies") or []) > 1:
        f.append({
            "title": "Várias moedas sem conversão",
            "severity": "aviso",
            "column": "currency",
            "body": "O ficheiro mistura moedas — qualquer total agregado "
                    "compara valores heterogéneos. Converter para uma moeda "
                    "de referência com câmbio documentado.",
            "evidence": f"Moedas: {', '.join(sig['currencies'][:5])}.",
        })
    if sig.get("date_future"):
        f.append({
            "title": "Datas no futuro",
            "severity": "info",
            "column": "timestamp",
            "body": f"{sig['date_future']} lançamento(s) com data futura — "
                    "verificar se são antecipações legítimas ou erros.",
            "evidence": f"{sig['date_future']} no futuro.",
        })

    if not f:
        f.append({
            "title": "Sem problemas estruturais detetados",
            "severity": "info",
            "column": "",
            "body": "Não foram encontrados problemas de qualidade "
                    "estruturais (nulos críticos, tipos mistos, datas "
                    "inválidas, duplicados de id). A base está apta para os "
                    "testes analíticos do separador Análise.",
            "evidence": f"{rows} linhas, "
                        f"{len(ev.get('columns') or [])} colunas.",
        })

    score = clean_score(ev)
    if score >= 85:
        head = "Qualidade sólida"
    elif score >= 60:
        head = "Qualidade aceitável com reparações pontuais"
    else:
        head = "Qualidade insuficiente — limpar antes de analisar"
    summary = (f"{head} (nota {score}/100): {rows} linhas, "
               f"{len(f)} problema(s) de qualidade detetado(s) pelos "
               "motores determinísticos.")
    # Ordena por severidade (crítico → aviso → info) antes de devolver
    sev_rank = {"critico": 0, "aviso": 1, "info": 2}
    f.sort(key=lambda x: sev_rank.get(x["severity"], 3))
    return {"summary": summary, "findings": f[:_MAX_FINDINGS]}


# ---------------------------------------------------------------------------
# 3) QUALIDADE IA — Nemotron sobre evidência → JSON; fallback determinístico
# ---------------------------------------------------------------------------

_QUALITY_TASK = (
    "És um auditor sénior a avaliar a QUALIDADE DE DADOS de uma folha Excel "
    "antes dos testes de auditoria. Recebes FACTOS calculados por motores "
    "determinísticos sobre o ficheiro. Escreve um parecer curto e acionável "
    "em português de Portugal, citando APENAS números presentes nos factos "
    "— nunca inventes valores. Para cada achado indica a coluna afetada.\n"
    "Responde SÓ com JSON válido no formato:\n"
    '{"summary": "parecer geral em 2-4 frases", "findings": [{"title": "...",'
    ' "severity": "critico|aviso|info", "column": "amount", "body": "...",'
    ' "evidence": "número(s) dos factos"}]}\n'
    "Máximo 6 findings, ordenados por severidade. body = o que fazer."
)


def _sanitize_findings(parsed: dict, columns: list) -> list:
    out = []
    colset = {str(c).lower(): str(c) for c in columns}
    for item in (parsed.get("findings") or [])[:_MAX_FINDINGS]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:140]
        body = str(item.get("body") or "").strip()[:_MAX_BODY]
        if not title or not body:
            continue
        col_raw = _norm_key(item.get("column"))
        col = ""
        if col_raw:
            for k, orig in colset.items():
                if _norm_key(k) == col_raw:
                    col = orig
                    break
        out.append({
            "title": title,
            "severity": xins._coerce_severity(item.get("severity")),
            "column": col,
            "body": body,
            "evidence": str(item.get("evidence") or "").strip()[:300],
        })
    return out


def ai_quality(df: pd.DataFrame, headers: dict = None) -> dict:
    """Parecer de qualidade: evidência → Nemotron → JSON; qualquer falha →
    `_rule_quality` determinístico (mesma estrutura). Contrato devolvido:
    {engine, summary, findings, provider, model, latency_ms, rows, columns,
     clean_score}."""
    ev = quality_evidence(df, headers)
    score = clean_score(ev)
    base = {"rows": ev["rows"], "columns": ev["columns"],
            "clean_score": score}

    facts_block = "\n".join(f"- {f}" for f in ev["facts"])
    prompt = _QUALITY_TASK + "\n\nFACTOS:\n" + facts_block + "\n\nJSON:"

    engine, provider, model, latency = "regras", "", "", 0
    parsed = None
    try:
        raw, meta = llm_client.generate_meta(prompt, timeout=AI_TIMEOUT,
                                             temperature=0.2, max_tokens=1200)
        parsed = xins._parse_llm_json(raw)
        if parsed and isinstance(parsed, dict):
            provider = str(meta.get("provider") or "")
            model = str(meta.get("model") or "")
            latency = int(meta.get("latency_ms") or 0)
            engine = "ia"
        else:
            logger.warning("qualidade IA: JSON inválido do LLM — fallback regras")
    except Exception as e:  # noqa: BLE001 — rede de segurança
        logger.warning("qualidade IA indisponível (%s: %s) — fallback regras",
                       type(e).__name__, e)

    if engine == "ia":
        summary = str(parsed.get("summary") or "").strip()[:800]
        find = _sanitize_findings(parsed, ev["columns"])
        if not summary or len(summary) < 20:
            engine, provider, model, latency = "regras", "", "", 0
        elif not find:
            # parecer bom mas sem findings → complementa com os determinísticos
            find = _rule_quality(ev)["findings"]
        if engine == "ia":
            return {"engine": "ia", "summary": summary, "findings": find,
                    "provider": provider, "model": model,
                    "latency_ms": latency, **base}

    rule = _rule_quality(ev)
    return {"engine": "regras", "summary": rule["summary"],
            "findings": rule["findings"], "provider": "", "model": "",
            "latency_ms": 0, **base}


# ---------------------------------------------------------------------------
# 4) AMOSTRAGEM — amostra 100% determinística (seed) + justificação IA
# ---------------------------------------------------------------------------

_DEFAULT_SIZE = 15
_MAX_SIZE = 60


def deterministic_sample(df: pd.DataFrame, headers: dict = None,
                         size: int = _DEFAULT_SIZE, seed: int = 7) -> dict:
    """Amostra de auditoria reprodutível. Baldes obrigatórios (materialidade,
    duplicados, weekend, redondos) + resto por sorteio estratificado com
    `random.Random(seed)`. Nunca depende de IA; nunca lança."""
    size = max(1, min(_MAX_SIZE, int(size or _DEFAULT_SIZE)))
    seed = int(seed or 7)
    out = {"size": size, "seed": seed, "sample": [],
           "buckets": {}, "coverage_rows_pct": 0.0,
           "coverage_value_pct": 0.0}

    if df.empty:
        return out

    label = lambda canon: ai._col_label(canon, headers, "pt")  # noqa: E731
    n = len(df)
    amount = (pd.to_numeric(df["amount"], errors="coerce")
              if "amount" in df else pd.Series(dtype=float))
    total_val = float(amount.fillna(0).sum())

    picked: dict = {}  # position → reasons set

    def take(pos: int, reason: str, budget: int):
        if pos in picked:
            picked[pos].add(reason)
            return True
        if len(picked) >= size:
            return False
        picked[pos] = {reason}
        return True

    # B1 — acima da materialidade (top por valor, até 40% da amostra)
    b1 = 0
    if len(amount.dropna()):
        b1_budget = max(3, int(size * 0.4))
        for pos in amount.nlargest(size).index:  # candidatas por ordem
            if b1 >= b1_budget:
                break
            if take(int(pos), "acima da materialidade (top valor)", b1_budget):
                b1 += 1
    out["buckets"]["materialidade"] = b1

    # B2 — duplicados (todos os membros de até 2 grupos)
    b2 = 0
    try:
        dups = (xins.es.fuzzy_duplicates(df) or {}).get("exact") or []
        for g in dups[:2]:
            for idx in (g.get("indices") or [])[:6]:
                if take(int(idx), "duplicado (pagamento duplo?)", size):
                    b2 += 1
    except Exception:  # noqa: BLE001 — amostra nunca lança
        pass
    out["buckets"]["duplicados"] = b2

    # B3 — weekend (até 3)
    b3 = 0
    if "timestamp" in df:
        try:
            wk = xins.es.weekend_flags(df)
            for idx in (wk.get("indices") or [])[:3]:
                if take(int(idx), "lançamento ao fim de semana", 3):
                    b3 += 1
        except Exception:  # noqa: BLE001
            pass
    out["buckets"]["weekend"] = b3

    # B4 — valores redondos (até 2)
    b4 = 0
    try:
        rv = xins.es.round_value_flags(df)
        for item in (rv.get("items") or [])[:2]:
            idx = item.get("index")
            if idx is not None and take(int(idx), "valor redondo", 2):
                b4 += 1
    except Exception:  # noqa: BLE001
        pass
    out["buckets"]["redondos"] = b4

    # B5 — resto por sorteio estratificado (seed → reprodutível)
    remaining = size - len(picked)
    if remaining > 0:
        pool = [i for i in range(n) if i not in picked]
        rng = random.Random(seed)
        if len(pool) > remaining:
            extra = rng.sample(pool, remaining)
        else:
            extra = pool
        for pos in extra:
            picked[pos] = {"seleção aleatória estratificada (seed "
                           f"{seed})"}
    out["buckets"]["aleatorio"] = len(picked) - b1 - b2 - b3 - b4

    # Saída ordenada por posição (estável para reprodutibilidade)
    sample = []
    sampled_val = 0.0
    for pos in sorted(picked):
        row = df.iloc[pos]
        amt = float(amount.iloc[pos]) if pos < len(amount) and \
            pd.notna(amount.iloc[pos]) else None
        if amt is not None:
            sampled_val += amt
        entry = {"row_no": int(pos) + 1,
                 "reasons": sorted(picked[pos])}
        for canon, key in (("transaction_id", "transaction_id"),
                           ("vendor", "vendor"), ("category", "category"),
                           ("timestamp", "timestamp"), ("status", "status")):
            if canon in df:
                v = row.get(canon)
                entry[key] = "" if pd.isna(v) else str(v)[:60]
        entry["amount"] = amt
        sample.append(entry)

    out["sample"] = sample
    out["coverage_rows_pct"] = round(len(sample) / n * 100, 1)
    out["coverage_value_pct"] = (round(sampled_val / total_val * 100, 1)
                                 if total_val else 0.0)
    out["labels"] = {c: label(c) for c in
                     ("transaction_id", "vendor", "amount", "timestamp",
                      "category", "status") if c in df or c == "amount"}
    return out


_SAMPLING_TASK = (
    "És um auditor sénior a justificar uma AMOSTRA DE AUDITORIA já "
    "selecionada por motores determinísticos (acima da materialidade, "
    "duplicados, fim de semana, valores redondos + seleção aleatória "
    "estratificada com seed). Recebes os FACTOS da amostra (tamanho, "
    "cobertura em linhas e em valor, baldes). Escreve em português de "
    "Portugal: (1) uma justificação da estratégia para o papel de trabalho "
    "(2-4 frases, cita só os números dados); (2) notas curtas de trabalho "
    "de campo para quem for testar as linhas. Nunca inventes números.\n"
    "Responde SÓ com JSON válido:\n"
    '{"summary": "justificação da estratégia", "notes": "procedimentos '
    'sugeridos por linha da amostra (2-4 frases)"}'
)


def ai_sampling(df: pd.DataFrame, headers: dict = None,
                size: int = _DEFAULT_SIZE, seed: int = 7) -> dict:
    """Amostra determinística + justificação IA da estratégia. A AMOSTRA em
    si nunca sai do LLM. Contrato devolvido: {engine, method, summary,
    notes, sample, buckets, size, seed, coverage_rows_pct,
    coverage_value_pct, provider, model, latency_ms, rows}."""
    smp = deterministic_sample(df, headers, size=size, seed=seed)
    base = {"method": ("baldes: materialidade + duplicados + weekend + "
                       "redondos + aleatório estratificado (seed "
                       f"{smp['seed']})"),
            "size": smp["size"], "seed": smp["seed"],
            "buckets": smp["buckets"],
            "coverage_rows_pct": smp["coverage_rows_pct"],
            "coverage_value_pct": smp["coverage_value_pct"],
            "sample": smp["sample"], "labels": smp.get("labels") or {},
            "rows": int(len(df))}

    if not smp["sample"]:
        return {"engine": "regras", "summary": "Sem linhas para amostrar.",
                "notes": "", "provider": "", "model": "", "latency_ms": 0,
                **base}

    facts = [
        f"Amostra: {len(smp['sample'])} linha(s) de {len(df)} "
        f"({smp['coverage_rows_pct']}% das linhas).",
        f"Cobertura em valor: {smp['coverage_value_pct']}% do total.",
        "Composição: " + ", ".join(f"{k} {v}" for k, v in
                                   smp["buckets"].items() if v)
        + ".",
        f"Seed: {smp['seed']} (reprodutível).",
    ]
    facts_block = "\n".join(f"- {f}" for f in facts)
    prompt = _SAMPLING_TASK + "\n\nFACTOS:\n" + facts_block + "\n\nJSON:"

    engine, provider, model, latency = "regras", "", "", 0
    parsed = None
    try:
        raw, meta = llm_client.generate_meta(prompt, timeout=AI_TIMEOUT,
                                             temperature=0.2, max_tokens=700)
        parsed = xins._parse_llm_json(raw)
        if parsed and isinstance(parsed, dict):
            provider = str(meta.get("provider") or "")
            model = str(meta.get("model") or "")
            latency = int(meta.get("latency_ms") or 0)
            engine = "ia"
        else:
            logger.warning("amostragem IA: JSON inválido do LLM — fallback")
    except Exception as e:  # noqa: BLE001 — rede de segurança
        logger.warning("amostragem IA indisponível (%s: %s) — fallback",
                       type(e).__name__, e)

    if engine == "ia":
        summary = str(parsed.get("summary") or "").strip()[:800]
        notes = str(parsed.get("notes") or "").strip()[:800]
        if not summary or len(summary) < 20:
            engine, provider, model, latency = "regras", "", "", 0
        if engine == "ia":
            return {"engine": "ia", "summary": summary, "notes": notes,
                    "provider": provider, "model": model,
                    "latency_ms": latency, **base}

    tot = (f"{len(smp['sample'])} linha(s) de {len(df)} "
           f"({smp['coverage_rows_pct']}% das linhas, "
           f"{smp['coverage_value_pct']}% do valor)")
    return {"engine": "regras",
            "summary": (f"Amostra determinística de {tot}. Composição por "
                        "baldes: " + ", ".join(f"{k} {v}" for k, v in
                                               smp["buckets"].items() if v)
                        + ". A seleção é reprodutível com seed "
                        f"{smp['seed']} — repetir com o mesmo seed devolve "
                        "exatamente as mesmas linhas."),
            "notes": ("Para cada linha da amostra: confirmar o documento "
                      "de suporte, validar o aprovador e comparar o valor "
                      "com o contrato/fatura. Duplicados: confirmar se "
                      "houve pagamento duplo. Weekend: verificar o ciclo "
                      "de aprovação fora do período útil."),
            "provider": "", "model": "", "latency_ms": 0,
            **base}
