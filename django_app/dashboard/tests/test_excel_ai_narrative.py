"""
Testes das narrativas de auditoria por IA do Excel Studio (Nemotron → NIM)
e do Copiloto ligado à cadeia de motores (llm_client).

Cobre:
  • excel_ai_narrative: construção de factos, chamada à cadeia, sanitização,
    falha graciosa (None), contraatos auto/reconcile/compare.
  • Copiloto: plano via cadeia NIM (patch de llm_client.generate_meta) com
    model_used "NVIDIA/…", fallback rule-engine sem motor.
  • Builders: folha "Comentário IA" no workbook quando há narrativa e a sua
    ausência quando não há.
  • Views: /excel/ai/narrative (kind=auto) com IA disponível/indisponível e
    ai=0 a saltar a chamada; relatório Auto com folha Comentário IA.

Nenhum teste acede à rede: generate_meta é sempre patchado.
"""
import io
import json
from unittest.mock import patch

import pandas as pd
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import load_workbook
from rest_framework.test import APIClient

from dashboard.models import ApiToken
from dashboard import excel_ai_narrative as xai
from dashboard import excel_ai_service as ai
from dashboard import excel_auto_service as auto


def make_xlsx(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df.to_excel(w, index=False, sheet_name="Folha1")
    return buf.getvalue()


SAMPLE = pd.DataFrame([
    {"transaction_id": "NF-1", "vendor": "Alpha", "amount": 1200.0,
     "currency": "EUR", "timestamp": "2025-03-04", "category": "TI",
     "user_id": "u1", "status": "Pending"},
    {"transaction_id": "NF-2", "vendor": "Beta", "amount": 25000.0,
     "currency": "EUR", "timestamp": "2025-03-05", "category": "Admin",
     "user_id": "u2", "status": "Approved"},
    {"transaction_id": "NF-3", "vendor": "Alpha", "amount": 900.5,
     "currency": "EUR", "timestamp": "2025-04-10", "category": "TI",
     "user_id": "u1", "status": "Pending"},
])

FAKE_LLM = ("Comentário de auditoria gerado pela IA para teste. " * 3).strip()
FAKE_META = {"provider": "nvidia", "model": "nvidia/nemotron-3-ultra-550b-a55b",
             "latency_ms": 1234}


def _fake_generate(prompt, **kwargs):
    return FAKE_LLM, dict(FAKE_META)


ANALYSIS_RESULT = {
    "sheet": "Folha1",
    "mapping": {c: c for c in ("transaction_id", "vendor", "amount", "currency",
                               "timestamp", "category", "user_id", "status")},
    "mapping_missing": [],
    "sheets_tried": [],
    "by_category": [],
    "profile": {"period_start": "2025-01-01", "period_end": "2025-03-31",
                "days_span": 90, "valid_rows": 3, "skipped_rows": 0,
                "total_amount": 27100.5, "avg_amount": 9033.5,
                "max_amount": 25000.0, "vendors": 2, "categories": 2,
                "negatives": 0, "currencies": ["EUR"]},
    "quality": {"score": 90, "grade": "A", "grade_msg": "Muito boa",
                "checks": [{"id": "mapping", "status": "pass",
                            "label": "Mapeamento de colunas",
                            "detail": "Valor e Data mapeados automaticamente."}]},
    "risk": {"score": 0.2, "verdict": "Risco baixo"},
    "analyses": {"risk_score": 0.2, "duplicates": {}, "benford": {},
                 "splits": {}, "weekend": {}, "round_values": {}},
    "insights": ["3 transações legíveis."],
    "top_vendors": [{"name": "Beta", "total": 25000.0, "share": 92.2,
                     "count": 1}],
    "alert_suggestions": [{"key": "materialidade", "why": "1 acima do limiar."}],
}


class NarrativeUnitTest(TestCase):
    """Unidade: factos, prompt, sanitização e falha graciosa."""

    def test_auto_narrative_ok(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate) as gm:
            out = xai.auto_narrative(ANALYSIS_RESULT)
        self.assertIsNotNone(out)
        self.assertEqual(out["kind"], "auto")
        self.assertEqual(out["provider"], "nvidia")
        self.assertIn("nemotron", out["model"])
        self.assertEqual(out["latency_ms"], 1234)
        self.assertTrue(out["text"].startswith("Comentário de auditoria"))
        prompt = gm.call_args[0][0]
        # factos calculados pelo motor chegam ao prompt
        self.assertIn("27100.50", prompt)
        self.assertIn("Beta", prompt)
        self.assertIn("90/100", prompt)

    def test_auto_narrative_includes_alerts_and_insights(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate) as gm:
            xai.auto_narrative(ANALYSIS_RESULT)
        prompt = gm.call_args[0][0]
        self.assertIn("1 acima do limiar", prompt)
        self.assertIn("3 transações legíveis", prompt)

    def test_reconcile_narrative_ok(self):
        r = {"file_a": "a.xlsx", "sheet_a": "S1", "file_b": "Base de dados",
             "source_b": "base de dados",
             "summary": {"rows_a": 10, "rows_b": 10, "matched": 8,
                         "unmatched_a": 2, "unmatched_b": 1,
                         "weak_matches": 1, "total_a": 5000.0,
                         "total_b": 4900.0, "difference": 100.0},
             "threshold": {"amount_tol": 0.01, "date_tol_days": 3},
             "verdict": "Quase perfeita", "level": "warn",
             "message": "80% conciliado", "insights": ["8 de 10 linhas."]}
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate) as gm:
            out = xai.reconcile_narrative(r)
        self.assertIsNotNone(out)
        self.assertEqual(out["kind"], "reconcile")
        prompt = gm.call_args[0][0]
        self.assertIn("a.xlsx", prompt)
        self.assertIn("100.00", prompt)
        self.assertIn("Quase perfeita", prompt)

    def test_compare_narrative_ok(self):
        r = {"file_a": "A.xlsx", "file_b": "B.xlsx",
             "overview": {"a": {"rows": 5, "total": 1000.0, "vendors": 3},
                          "b": {"rows": 6, "total": 1200.0, "vendors": 4},
                          "delta": {"rows": 1, "total": 200.0,
                                    "total_pct": 20.0}},
             "vendors": {"top_increases": [{"vendor": "Beta", "a": 100.0,
                                            "b": 300.0, "pct": 200.0}],
                         "top_decreases": [], "new": [], "dropped": []},
             "repeated_ids": {"count": 2},
             "patterns": {"weekend": {"a": 0, "b": 1},
                          "above_threshold": {"a": 1, "b": 2}},
             "verdict": "Crescimento controlado", "level": "warn",
             "message": "Total subiu 20%", "insights": ["Variação +20%."]}
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate) as gm:
            out = xai.compare_narrative(r)
        self.assertIsNotNone(out)
        self.assertEqual(out["kind"], "compare")
        prompt = gm.call_args[0][0]
        self.assertIn("+20.0%", prompt)
        self.assertIn("Beta", prompt)
        self.assertIn("2", prompt)

    def test_failure_returns_none(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            self.assertIsNone(xai.auto_narrative(ANALYSIS_RESULT))
            self.assertIsNone(xai.reconcile_narrative({"summary": {}}))
            self.assertIsNone(xai.compare_narrative({}))

    def test_short_or_empty_answer_rejected(self):
        with patch("dashboard.llm_client.generate_meta",
                   return_value=("curto", FAKE_META)):
            self.assertIsNone(xai.auto_narrative(ANALYSIS_RESULT))

    def test_clean_strips_think_and_fences(self):
        dirty = "<think>raciocínio</think>```markdown\nComentário final " \
                "suficientemente longo para passar a validação do teste.\n```"
        cleaned = xai._clean(dirty)
        self.assertNotIn("<think>", cleaned)
        self.assertNotIn("```", cleaned)
        self.assertIn("Comentário final", cleaned)

    def test_facts_block_caps_length(self):
        facts = [f"facto {i}" * 30 for i in range(100)]
        block = xai._facts_block(facts)
        self.assertLessEqual(len(block.splitlines()), xai._MAX_FACTS)


class CopilotChainTest(TestCase):
    """Copiloto ligado à cadeia llm_client (NIM Nemotron → primary)."""

    def setUp(self):
        self.df = SAMPLE.copy()

    def test_plan_via_nvidia_chain(self):
        plan = {"intent": "top_n",
                "answer": "Aqui está o top 2 por valor: Beta e Alpha.",
                "operations": [{"op": "top_n", "by": "amount", "n": 2}],
                "followups": ["E por categoria?"],
                "_meta": {"provider": "nvidia",
                          "model": "nvidia/nemotron-3-ultra-550b-a55b",
                          "latency_ms": 800}}
        with patch("dashboard.llm_client.generate_meta",
                   return_value=(json.dumps(plan), dict(FAKE_META))) as gm:
            out = ai._chat_core(self.df, "Folha1", {}, "top 2 por valor")
        self.assertEqual(out["model_used"], "NVIDIA/nemotron-3-ultra-550b-a55b")
        self.assertEqual(out["provider"], "nvidia")
        self.assertEqual(len(out["operations_applied"]), 1)
        self.assertIn("Beta", str(out["result"]["rows"]))
        prompt = gm.call_args[0][0]
        self.assertIn("ESQUEMA DOS DADOS", prompt)
        # _meta não vaza para a resposta
        self.assertNotIn("_meta", json.dumps(out, default=str))

    def test_plan_via_primary_chain_label(self):
        plan = {"intent": "explain",
                "answer": "Resposta do motor local com mais de quarenta "
                          "caracteres para valer.",
                "operations": [], "followups": []}
        primary_meta = {"provider": "primary", "model": "deepseek-r1:1.5b",
                        "latency_ms": 40}
        with patch("dashboard.llm_client.generate_meta",
                   return_value=(json.dumps(plan), dict(primary_meta))):
            out = ai._chat_core(self.df, "Folha1", {}, "explica")
        self.assertEqual(out["model_used"], "Ollama/deepseek-r1:1.5b")
        self.assertEqual(out["provider"], "primary")

    def test_llm_failure_falls_back_to_rule_engine(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("indisponível")):
            out = ai._chat_core(self.df, "Folha1", {}, "top 2 por valor")
        self.assertEqual(out["model_used"], "rule-engine")
        self.assertEqual(out["provider"], "")
        # rule engine continua a executar a operação pedida
        self.assertTrue(out["operations_applied"])

    def test_invalid_json_falls_back(self):
        with patch("dashboard.llm_client.generate_meta",
                   return_value=("isto não tem estrutura json válida nenhuma",
                                 dict(FAKE_META))):
            out = ai._chat_core(self.df, "Folha1", {}, "top 2 por valor")
        self.assertEqual(out["model_used"], "rule-engine")

    def test_call_ollama_plan_alias(self):
        """Alias retro-compat mantém a assinatura e devolve o mesmo tipo."""
        plan = {"intent": "explain", "answer": "x" * 50, "operations": [],
                "followups": []}
        with patch("dashboard.llm_client.generate_meta",
                   return_value=(json.dumps(plan), dict(FAKE_META))):
            out = ai.call_ollama_plan("q", {}, "Folha1")
        self.assertIsNotNone(out)
        self.assertEqual(out.get("intent"), "explain")


class BuildersAiSheetTest(TestCase):
    """Folha 'Comentário IA' nos workbooks dos relatórios."""

    def test_ai_comment_sheet_shape(self):
        sheet = auto._ai_comment_sheet({"text": "Parágrafo 1.\n\nParágrafo 2.",
                                        "provider": "nvidia",
                                        "model": "nemotron", "latency_ms": 950})
        self.assertEqual(sheet["name"], "Comentário IA")
        vals = list(sheet["df"]["Comentário IA"])
        self.assertIn("Parágrafo 1.", vals)
        self.assertIn("Parágrafo 2.", vals)
        self.assertTrue(any("NVIDIA NIM" in v for v in vals))
        self.assertTrue(any("950 ms" in v for v in vals))

    def test_ai_comment_sheet_none(self):
        self.assertIsNone(auto._ai_comment_sheet(None))
        self.assertIsNone(auto._ai_comment_sheet({"text": ""}))

    def test_build_auto_report_with_and_without_ai(self):
        content = make_xlsx(SAMPLE)
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate):
            nar = xai.auto_narrative(ANALYSIS_RESULT)
        wb1, _ = auto.build_auto_report(content, "s.xlsx",
                                        analysis=ANALYSIS_RESULT,
                                        ai_narrative=nar)
        names1 = load_workbook(io.BytesIO(wb1)).sheetnames
        self.assertIn("Comentário IA", names1)
        wb2, _ = auto.build_auto_report(content, "s.xlsx",
                                        analysis=ANALYSIS_RESULT,
                                        ai_narrative=None)
        self.assertNotIn("Comentário IA",
                         load_workbook(io.BytesIO(wb2)).sheetnames)

    def test_build_reconcile_report_reuses_result(self):
        content = make_xlsx(SAMPLE)
        r = auto.auto_reconcile(content, "A.xlsx", content, "B.xlsx")
        with patch.object(auto, "auto_reconcile",
                          side_effect=AssertionError("não deve recalcular")) as _:
            wb, _ = auto.build_reconcile_report(content, "A.xlsx", content,
                                                "B.xlsx", result=r,
                                                ai_narrative=None)
        self.assertIn("Só em A", load_workbook(io.BytesIO(wb)).sheetnames)


class NarrativeEndpointTest(TestCase):
    """POST /excel/ai/narrative (kind=auto) — disponível, indisponível, ai=0."""

    def setUp(self):
        self.token = "tok-narr-1"
        ApiToken.objects.create(token=self.token, user_id="test_admin",
                                role="admin")
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + self.token)
        self.content = make_xlsx(SAMPLE)
        self.upload = SimpleUploadedFile("s.xlsx", self.content,
                                         content_type="application/vnd"
                                                      ".openxmlformats-"
                                                      "officedocument"
                                                      ".spreadsheetml.sheet")

    def test_available(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate):
            resp = self.client.post("/django/api/excel/ai/narrative",
                                    {"kind": "auto", "file": self.upload})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["available"])
        self.assertEqual(body["kind"], "auto")
        self.assertEqual(body["provider"], "nvidia")
        self.assertIn("Comentário de auditoria", body["text"])

    def test_unavailable_degrades(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            resp = self.client.post("/django/api/excel/ai/narrative",
                                    {"kind": "auto", "file": self.upload})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertFalse(body["available"])
        self.assertEqual(body["text"], "")

    def test_bad_kind(self):
        resp = self.client.post("/django/api/excel/ai/narrative", {"kind": "x"})
        self.assertEqual(resp.status_code, 400)

    def test_missing_file(self):
        resp = self.client.post("/django/api/excel/ai/narrative", {"kind": "auto"})
        self.assertEqual(resp.status_code, 400)

    def test_ai_zero_skips_llm(self):
        upload = SimpleUploadedFile("s.xlsx", self.content,
                                    content_type="application/vnd"
                                                 ".openxmlformats-"
                                                 "officedocument"
                                                 ".spreadsheetml.sheet")
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=AssertionError("não deve chamar LLM")):
            resp = self.client.post("/django/api/excel/auto/report",
                                    {"file": upload, "ai": "0"})
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("Comentário IA",
                         load_workbook(io.BytesIO(resp.content)).sheetnames)


class AutoReportEndpointAiTest(TestCase):
    """Relatório Auto via endpoint: folha Comentário IA com IA disponível."""

    def setUp(self):
        self.token = "tok-narr-2"
        ApiToken.objects.create(token=self.token, user_id="test_admin",
                                role="admin")
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + self.token)
        self.content = make_xlsx(SAMPLE)

    def _post(self):
        upload = SimpleUploadedFile("s.xlsx", self.content,
                                    content_type="application/vnd"
                                                 ".openxmlformats-"
                                                 "officedocument"
                                                 ".spreadsheetml.sheet")
        return self.client.post("/django/api/excel/auto/report",
                                {"file": upload, "threshold": "10000"})

    def test_report_has_ai_sheet_when_llm_available(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate):
            resp = self._post()
        self.assertEqual(resp.status_code, 200)
        wb = load_workbook(io.BytesIO(resp.content))
        self.assertIn("Comentário IA", wb.sheetnames)
        ws = wb["Comentário IA"]
        texts = [c.value for row in ws.iter_rows() for c in row
                 if c.value]
        self.assertTrue(any("gerado por IA" in str(t) for t in texts))

    def test_report_without_llm_has_no_ai_sheet(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            resp = self._post()
        self.assertEqual(resp.status_code, 200)
        wb = load_workbook(io.BytesIO(resp.content))
        self.assertNotIn("Comentário IA", wb.sheetnames)

    def test_reconcile_report_with_ai(self):
        upload_a = SimpleUploadedFile("a.xlsx", self.content,
                                      content_type="application/vnd"
                                                   ".openxmlformats-"
                                                   "officedocument"
                                                   ".spreadsheetml.sheet")
        upload_b = SimpleUploadedFile("b.xlsx", self.content,
                                      content_type="application/vnd"
                                                   ".openxmlformats-"
                                                   "officedocument"
                                                   ".spreadsheetml.sheet")
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate):
            resp = self.client.post("/django/api/excel/auto/reconcile/report",
                                    {"file_a": upload_a, "file_b": upload_b})
        self.assertEqual(resp.status_code, 200)
        wb = load_workbook(io.BytesIO(resp.content))
        self.assertIn("Comentário IA", wb.sheetnames)
