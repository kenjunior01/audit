"""
Testes dos Insights IA + Fórmula IA do Excel Studio (Nemotron → NIM).
Re-land do Task 43 sobre a arquitetura da cadeia do Task 44.

Cobre:
  • evidence_from_df: factos numéricos (totais, fornecedores, concentração,
    Benford, duplicados, redondos, weekend, nulos), JSON-safe, nunca lança.
  • _rule_insights: estrutura idêntica à IA, severidades válidas, focus
    reordena, nunca vazio com sinais.
  • ai_insights: JSON válido do LLM → engine 'ia' com severidades coeridas
    (aliases PT/EN), <think> removido; JSON inválido / sem motor → engine
    'regras' (mesma estrutura); resumo curto → fallback.
  • _check_formula_columns: colunas fantasmas detetadas (normalizadas).
  • _fallback_formula: overlap de tokens escolhe do pack semântico.
  • ai_formula: fórmula PT/EN sanitizada + ghost warnings; fórmula suja
    (sem '=', com chaves) → fallback; sem motor → engine 'regras'.
  • REST: /excel/ai/insights e /excel/ai/formula (file, use_db, 400 sem
    fonte, 400 ficheiro ilegível, 403 viewer, question obrigatório).

Nenhum teste acede à rede: llm_client.generate_meta é sempre patchado.
"""
import io
import json
from unittest.mock import patch

import pandas as pd
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from dashboard.models import ApiToken, Transaction
from dashboard import excel_ai_insights as xins
from dashboard import excel_ai_service as ai


def make_xlsx(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df.to_excel(w, index=False, sheet_name="Folha1")
    return buf.getvalue()


SAMPLE = pd.DataFrame([
    {"transaction_id": "NF-1", "vendor": "Alpha", "amount": 1200.0,
     "currency": "EUR", "timestamp": "2025-03-04", "category": "TI",
     "user_id": "u1", "status": "Pending"},
    {"transaction_id": "NF-2", "vendor": "Alpha", "amount": 25000.0,
     "currency": "EUR", "timestamp": "2025-03-09", "category": "Admin",
     "user_id": "u2", "status": "Approved"},
    {"transaction_id": "NF-3", "vendor": "Beta", "amount": 900.5,
     "currency": "EUR", "timestamp": "2025-04-10", "category": "TI",
     "user_id": "u1", "status": "Pending"},
    # NF-4 duplicado exato de NF-1 (mesmo fornecedor + valor) → 1 grupo dup
    {"transaction_id": "NF-4", "vendor": "Alpha", "amount": 1200.0,
     "currency": "EUR", "timestamp": "2025-04-12", "category": "TI",
     "user_id": "u1", "status": "Pending"},
])

HEADERS = {"transaction_id": "Nº Documento", "vendor": "Fornecedor",
           "amount": "Valor", "timestamp": "Data", "category": "Categoria"}
META = {"provider": "nvidia", "model": "nvidia/nemotron-3-ultra-550b-a55b",
        "latency_ms": 987}

VALID_LLM = json.dumps({
    "summary": "Folha com duplicados a validar e concentração moderada; "
               "risco global contido.",
    "insights": [
        {"title": "Duplicados exatos", "severity": "Critical",
         "body": "Pagamentos repetidos com o mesmo fornecedor e valor idêntico "
                 "pedem confirmação documental antes de qualquer liquidação.",
         "evidence": "Duplicados exatos: 2 grupo(s) — 6000.00 EUR."},
        {"title": "Valor máximo acima da materialidade", "severity": "warning",
         "body": "O maior lançamento excede o limiar definido e deve entrar "
                 "na amostra de auditoria com procedimentos de substantivos.",
         "evidence": "Máximo 25000.00 EUR."},
        {"title": "Fim de semana", "severity": "low",
         "body": "Transações registadas ao fim de semana merecem verificação "
                 "do ciclo de aprovação.", "evidence": "1 no fim de semana."},
    ],
})

GHOST_FORMULA = json.dumps({
    "formula_pt": '=SOMASES(tblDados[Valor];tblDados[ColunaFantasma];"X")',
    "formula_en": '=SUMIFS(tblDados[Valor],tblDados[ColunaFantasma],"X")',
    "explanation": "Soma condicional por fornecedor.",
    "where": "Folha Sumário",
})

GOOD_FORMULA = json.dumps({
    "formula_pt": '=SOMASES(tblDados[Valor];tblDados[Categoria];"TI")',
    "formula_en": '=SUMIFS(tblDados[Valor],tblDados[Categoria],"TI")',
    "explanation": "Total de valor por categoria num KPI vivo.",
    "where": "Folha Sumário",
})


def _fake_generate(text):
    def inner(prompt, **kwargs):
        return text, dict(META)
    return inner


# ---------------------------------------------------------------------------
# Evidência
# ---------------------------------------------------------------------------

class EvidenceTest(TestCase):
    """evidence_from_df — factos calculados pelos motores, nunca lança."""

    def _df(self):
        return SAMPLE.copy()

    def test_core_facts_present(self):
        ev = xins.evidence_from_df(self._df(), HEADERS)
        joined = "\n".join(ev["facts"])
        self.assertEqual(ev["rows"], 4)
        self.assertIn("28300.50", joined)   # 1200+25000+900.5+1200
        self.assertIn("25000.00", joined)
        self.assertIn("Alpha", joined)
        # Benford não aplicável (4 valores < mínimo 50) → sem facto Benford
        self.assertNotIn("Lei de Benford", joined)
        self.assertIn("Período", joined)

    def test_benford_small_sample_not_applicable(self):
        ev = xins.evidence_from_df(self._df(), HEADERS)
        ben = (ev["signals"].get("benford") or {})
        self.assertEqual(ben, {})  # 4 valores < 50 → não aplicável

    def test_duplicates_and_round_values(self):
        df = pd.concat([SAMPLE, SAMPLE.iloc[[0]]], ignore_index=True)
        ev = xins.evidence_from_df(df, HEADERS)
        self.assertEqual(ev["signals"].get("dup_groups"), 1)
        self.assertGreaterEqual(ev["signals"].get("round_values", 0), 1)
        joined = "\n".join(ev["facts"])
        self.assertIn("Duplicados exatos", joined)
        self.assertIn("redondo(s)", joined)

    def test_vendor_concentration_signal(self):
        df = SAMPLE.copy()
        df.loc[:, "amount"] = [10000.0, 8000.0, 7000.0, 5000.0]
        df.loc[:, "vendor"] = ["Alpha", "Alpha", "Alpha", "Beta"]
        ev = xins.evidence_from_df(df, HEADERS)
        self.assertGreaterEqual(ev["signals"].get("top3_vendor_share", 0), 85)
        self.assertIn("Concentração", "\n".join(ev["facts"]))

    def test_empty_and_missing_columns_never_raise(self):
        ev = xins.evidence_from_df(pd.DataFrame(), HEADERS)
        self.assertEqual(ev["rows"], 0)
        self.assertTrue(ev["facts"])
        df = pd.DataFrame({"vendor": ["A"], "amount": [None]})
        ev2 = xins.evidence_from_df(df, HEADERS)
        self.assertEqual(ev2["rows"], 1)
        self.assertNotIn("total", ev2["signals"])


# ---------------------------------------------------------------------------
# Rede determinística
# ---------------------------------------------------------------------------

class RuleInsightsTest(TestCase):
    """_rule_insights — mesma estrutura da IA; nunca falha; focus reordena."""

    def _ev(self):
        return xins.evidence_from_df(SAMPLE.assign(
            amount=[1200.0, 25000.0, 900.5, 1200.0]), HEADERS)

    def test_structure_and_severities(self):
        out = xins._rule_insights(self._ev())
        self.assertIsInstance(out["summary"], str)
        self.assertTrue(out["summary"])
        self.assertTrue(out["insights"])
        for i in out["insights"]:
            self.assertIn(i["severity"], ("critico", "aviso", "info"))
            self.assertTrue(i["title"])
            self.assertTrue(i["body"])
        # duplicados presentes no sample reforçado
        titles = [i["title"] for i in out["insights"]]
        self.assertTrue(any("uplic" in t for t in titles))

    def test_no_signals_still_returns_summary(self):
        df = SAMPLE.iloc[:2].copy()  # sem duplicados/redondos relevantes
        df.loc[:, "amount"] = [1234.56, 2345.67]
        df.loc[:, "vendor"] = ["A", "B"]
        ev = xins.evidence_from_df(df, HEADERS)
        ev["signals"] = {}
        out = xins._rule_insights(ev)
        self.assertIsInstance(out["summary"], str)
        self.assertEqual(out["insights"], [])

    def test_focus_reorders(self):
        ev = self._ev()
        ev["signals"]["weekend"] = 3  # força um insight de fim de semana
        base = xins._rule_insights(ev)
        focused = xins._rule_insights(ev, focus="fim de semana weekend")
        if any("emana" in i["title"] for i in base["insights"]):
            self.assertIn("emana", focused["insights"][0]["title"])


# ---------------------------------------------------------------------------
# Insights IA (cadeia)
# ---------------------------------------------------------------------------

class AiInsightsChainTest(TestCase):
    """ai_insights — Nemotron → JSON coerido; falha → engine 'regras'."""

    def _df(self):
        return SAMPLE.copy()

    def test_valid_llm_json_engine_ia(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(VALID_LLM)):
            out = xins.ai_insights(self._df(), HEADERS)
        self.assertEqual(out["engine"], "ia")
        self.assertEqual(out["provider"], "nvidia")
        self.assertIn("nemotron", out["model"])
        self.assertEqual(out["latency_ms"], 987)
        self.assertEqual(len(out["insights"]), 3)
        self.assertEqual([i["severity"] for i in out["insights"]],
                         ["critico", "aviso", "info"])

    def test_think_and_fences_stripped(self):
        raw = "<think>raciocínio secreto</think>```json\n" + VALID_LLM + "\n```"
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(raw)):
            out = xins.ai_insights(self._df(), HEADERS)
        self.assertEqual(out["engine"], "ia")
        self.assertNotIn("raciocínio secreto", json.dumps(out))

    def test_invalid_json_falls_back(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate("sem json aqui")):
            out = xins.ai_insights(self._df(), HEADERS)
        self.assertEqual(out["engine"], "regras")
        self.assertEqual(out["provider"], "")

    def test_llm_error_falls_back(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("timeout")):
            out = xins.ai_insights(self._df(), HEADERS)
        self.assertEqual(out["engine"], "regras")
        self.assertTrue(out["summary"])

    def test_short_summary_falls_back(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(json.dumps(
                       {"summary": "curto", "insights": [
                           {"title": "t", "severity": "info", "body": "b"}]}))):
            out = xins.ai_insights(self._df(), HEADERS)
        self.assertEqual(out["engine"], "regras")

    def test_focus_reaches_prompt(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(VALID_LLM)) as gm:
            xins.ai_insights(self._df(), HEADERS, focus="fraccionamento")
        self.assertIn("fraccionamento", gm.call_args[0][0])


# ---------------------------------------------------------------------------
# Fórmula IA
# ---------------------------------------------------------------------------

class FormulaColumnsTest(TestCase):
    def test_ghost_detected(self):
        ghosts = xins._check_formula_columns(
            '=SOMASES(tblDados[Valor];tblDados[Fantasma];1)',
            SAMPLE, HEADERS)
        self.assertEqual(ghosts, ["Fantasma"])

    def test_real_columns_pass(self):
        ghosts = xins._check_formula_columns(
            '=SOMASES(tblDados[Valor];tblDados[Fornecedor];"Alpha")',
            SAMPLE, HEADERS)
        self.assertEqual(ghosts, [])

    def test_accent_insensitive(self):
        ghosts = xins._check_formula_columns(
            '=SOMA(tblDados[Categoria])', SAMPLE, HEADERS)
        self.assertEqual(ghosts, [])


class FallbackFormulaTest(TestCase):
    def test_token_overlap_picks_category(self):
        out = xins._fallback_formula("total por categoria", SAMPLE, HEADERS)
        self.assertIn("Categoria", out["formula_pt"])
        self.assertIn("SOMASES", out["formula_pt"])

    def test_generic_question_returns_kpi(self):
        out = xins._fallback_formula("quero uma visão geral", SAMPLE, HEADERS)
        self.assertTrue(out["formula_pt"].startswith("="))


class AiFormulaChainTest(TestCase):
    def test_valid_llm_formula(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(GOOD_FORMULA)):
            out = xins.ai_formula("total por categoria TI", SAMPLE, HEADERS)
        self.assertEqual(out["engine"], "ia")
        self.assertIn("SOMASES", out["formula_pt"])
        self.assertIn("SUMIFS", out["formula_en"])
        self.assertEqual(out["warnings"], [])
        self.assertEqual(out["columns"], list(SAMPLE.columns))

    def test_ghost_warning(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(GHOST_FORMULA)):
            out = xins.ai_formula("soma por fantasma", SAMPLE, HEADERS)
        self.assertEqual(out["engine"], "ia")
        self.assertTrue(any("ColunaFantasma" in w for w in out["warnings"]))

    def test_dirty_formula_falls_back(self):
        dirty = json.dumps({"formula_pt": "SOMA(A1:A5)",  # sem '='
                            "formula_en": '{"x": 1}',
                            "explanation": "x"})
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(dirty)):
            out = xins.ai_formula("total geral", SAMPLE, HEADERS)
        self.assertEqual(out["engine"], "regras")
        self.assertTrue(out["formula_pt"].startswith("="))

    def test_no_engine_falls_back(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            out = xins.ai_formula("total por categoria", SAMPLE, HEADERS)
        self.assertEqual(out["engine"], "regras")
        self.assertIn("Categoria", out["formula_pt"])
        self.assertEqual(out["provider"], "")

    def test_think_stripped(self):
        raw = "<think>plano</think>" + GOOD_FORMULA
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(raw)):
            out = xins.ai_formula("total por categoria", SAMPLE, HEADERS)
        self.assertEqual(out["engine"], "ia")
        self.assertIn("SOMASES", out["formula_pt"])


# ---------------------------------------------------------------------------
# REST
# ---------------------------------------------------------------------------

class _AuthedCase(TestCase):
    def setUp(self):
        self.token = "tok-ins-1"
        ApiToken.objects.create(token=self.token, user_id="test_admin",
                                role="admin")
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + self.token)
        self.content = make_xlsx(SAMPLE)
        self.upload = SimpleUploadedFile(
            "s.xlsx", self.content,
            content_type="application/vnd.openxmlformats-officedocument"
                         ".spreadsheetml.sheet")


class InsightsEndpointTest(_AuthedCase):
    URL = "/django/api/excel/ai/insights"

    def test_file_ok(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(VALID_LLM)):
            resp = self.client.post(self.URL, {"file": self.upload})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["engine"], "ia")
        self.assertEqual(len(body["insights"]), 3)
        self.assertIn("source", body)

    def test_file_fallback_engine_regras(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            resp = self.client.post(self.URL, {"file": self.upload})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["engine"], "regras")
        self.assertTrue(body["insights"])

    def test_use_db_ok(self):
        Transaction.objects.create(
            transaction_id="T-1", vendor="Alpha", amount=1200.0,
            currency="EUR", category="TI", status="Approved",
            timestamp=pd.Timestamp("2026-10-05", tz="UTC"))
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            resp = self.client.post(self.URL, {"use_db": "1"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["engine"], "regras")
        self.assertEqual(body["source"], "base de dados")
        self.assertEqual(body["rows"], 1)

    def test_use_db_empty_404_valueerror_400(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            resp = self.client.post(self.URL, {"use_db": "1", "days": "30"})
        # sem transações nos últimos 30 dias → 400 (ValueError)
        self.assertEqual(resp.status_code, 400)

    def test_missing_source_400(self):
        resp = self.client.post(self.URL, {})
        self.assertEqual(resp.status_code, 400)

    def test_unreadable_file_400(self):
        bad = SimpleUploadedFile("x.xlsx", b"not excel", content_type="text/plain")
        resp = self.client.post(self.URL, {"file": bad})
        self.assertEqual(resp.status_code, 400)

    def test_viewer_403(self):
        tok = "tok-viewer-ins"
        ApiToken.objects.create(token=tok, user_id="v1", role="viewer")
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION="Bearer " + tok)
        resp = c.post(self.URL, {"file": self.upload})
        self.assertEqual(resp.status_code, 403)


class FormulaEndpointTest(_AuthedCase):
    URL = "/django/api/excel/ai/formula"

    def test_file_ok(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(GOOD_FORMULA)):
            resp = self.client.post(self.URL,
                                    {"file": self.upload,
                                     "question": "total por categoria"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["engine"], "ia")
        self.assertIn("SOMASES", body["formula_pt"])
        self.assertEqual(body["warnings"], [])

    def test_question_required(self):
        resp = self.client.post(self.URL, {"file": self.upload})
        self.assertEqual(resp.status_code, 400)

    def test_question_too_long_400(self):
        resp = self.client.post(self.URL, {"file": self.upload,
                                           "question": "x" * 601})
        self.assertEqual(resp.status_code, 400)

    def test_no_source_400(self):
        resp = self.client.post(self.URL, {"question": "total"})
        self.assertEqual(resp.status_code, 400)

    def test_use_db_ok(self):
        Transaction.objects.create(
            transaction_id="T-2", vendor="Beta", amount=5000.0,
            currency="EUR", category="Admin", status="Approved",
            timestamp=pd.Timestamp("2026-10-06", tz="UTC"))
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            resp = self.client.post(self.URL,
                                    {"use_db": "1", "question": "total geral"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["engine"], "regras")
        self.assertIn("tblDados[Valor]", body["formula_pt"])

    def test_viewer_403(self):
        tok = "tok-viewer-f"
        ApiToken.objects.create(token=tok, user_id="v2", role="viewer")
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION="Bearer " + tok)
        resp = c.post(self.URL, {"file": self.upload, "question": "x"})
        self.assertEqual(resp.status_code, 403)
