"""
Testes da Qualidade de Dados IA + Amostragem IA do Excel Studio (Nemotron).
Task 46 — mesma arquitetura da cadeia de motores dos Tasks 43/44/45.

Cobre:
  • quality_evidence: perfil coluna a coluna — nulos, tipos mistos no
    Valor, datas não convertíveis + futuras, espaços em campos de texto,
    variantes de categoria (acento/caixa), ids duplicados, negativos/zero,
    multi-moeda; JSON-safe, nunca lança, vazio ok.
  • clean_score: 0-100 determinístico (perfeito=100; dados sujos < 60).
  • _rule_quality: estrutura idêntica à IA (title/severity/column/body/
    evidence), severidades válidas, nunca vazio; folha limpa → achado
    "Sem problemas estruturais".
  • ai_quality: JSON válido do LLM → engine 'ia' com severidades coeridas
    (aliases PT/EN), <think> removido, coluna fantasma → col="";
    JSON inválido / sem motor / resumo curto → engine 'regras' (mesma
    estrutura).
  • deterministic_sample: baldes (materialidade, duplicados, weekend,
    redondos) + aleatório estratificado; reprodutível com o mesmo seed;
    seeds diferentes podem divergir no balde aleatório; size cap.
  • ai_sampling: amostra IDÊNTICA com ou sem motor (a IA nunca escolhe
    linhas — só summary/notes); JSON inválido → engine 'regras'.
  • REST: /excel/ai/quality e /excel/ai/sampling (file, use_db, 400 sem
    fonte, 400 ficheiro ilegível, 403 viewer, size/seed coeridos).

Nenhum teste acede à rede: llm_client.generate_meta é sempre patchado.
"""
import json
from unittest.mock import patch

import pandas as pd
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from dashboard.models import ApiToken, Transaction
from dashboard import excel_ai_quality as xq


def make_xlsx(df: pd.DataFrame) -> bytes:
    import io
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df.to_excel(w, index=False, sheet_name="Folha1")
    return buf.getvalue()


SAMPLE = pd.DataFrame([
    {"transaction_id": "NF-1", "vendor": "Alpha", "amount": 1200.0,
     "currency": "EUR", "timestamp": "2025-03-04", "category": "TI",
     "user_id": "u1", "status": "Pending"},
    {"transaction_id": "NF-2", "vendor": "Alpha", "amount": 25000.0,
     "currency": "EUR", "timestamp": "2025-03-08", "category": "Admin",
     "user_id": "u2", "status": "Approved"},
    {"transaction_id": "NF-3", "vendor": "Beta", "amount": 900.5,
     "currency": "EUR", "timestamp": "2025-04-10", "category": "TI",
     "user_id": "u1", "status": "Pending"},
    {"transaction_id": "NF-4", "vendor": "Beta", "amount": 12000.0,
     "currency": "EUR", "timestamp": "2025-04-12", "category": "TI",
     "user_id": "u1", "status": "Pending"},
])

DIRTY = pd.DataFrame([
    {"transaction_id": "NF-1", "vendor": "Alpha", "amount": 1200.0,
     "currency": "EUR", "timestamp": "2025-03-04", "category": "TI",
     "user_id": "u1", "status": "Pending"},
    # id repetido + categoria variante + espaços
    {"transaction_id": "NF-1", "vendor": "Alpha", "amount": 1200.0,
     "currency": "EUR", "timestamp": "2025-03-05", "category": "ti ",
     "user_id": "u1", "status": "Pending"},
    # tipo misto no Valor + data inválida + moeda diferente
    {"transaction_id": "NF-3", "vendor": "Beta", "amount": "abc",
     "currency": "USD", "timestamp": "not-a-date", "category": "TI",
     "user_id": "u2", "status": "Pending"},
    # negativo + data futura
    {"transaction_id": "NF-4", "vendor": "Beta", "amount": -50.0,
     "currency": "USD", "timestamp": "2099-01-01", "category": "Admin",
     "user_id": "u2", "status": "Approved"},
])

HEADERS = {"transaction_id": "Nº Documento", "vendor": "Fornecedor",
           "amount": "Valor", "timestamp": "Data", "category": "Categoria"}
META = {"provider": "nvidia", "model": "nvidia/nemotron-3-ultra-550b-a55b",
        "latency_ms": 987}

VALID_QUALITY_LLM = json.dumps({
    "summary": "Folha com tipos mistos no Valor e datas inválidas; corrigir "
               "antes dos testes de substantivos.",
    "findings": [
        {"title": "Tipos mistos no Valor", "severity": "Critical",
         "column": "amount",
         "body": "Uma célula com texto faz os somatórios ignorarem linhas "
                 "silenciosamente.",
         "evidence": "1 célula não numérica."},
        {"title": "Datas não convertíveis", "severity": "warning",
         "column": "timestamp",
         "body": "Padronizar o formato de data antes do corte por período.",
         "evidence": "1 data inválida."},
        {"title": "Variantes de Categoria", "severity": "low",
         "column": "category",
         "body": "Normalizar caixa e espaços antes de agregar.",
         "evidence": "1 chave com variantes."},
    ],
})


def _fake_generate(text):
    def inner(prompt, **kwargs):
        return text, dict(META)
    return inner


# ---------------------------------------------------------------------------
# 1) quality_evidence — perfil determinístico
# ---------------------------------------------------------------------------

class QualityEvidenceTest(TestCase):
    def test_clean_sheet_core_facts(self):
        ev = xq.quality_evidence(SAMPLE, HEADERS)
        joined = "\n".join(ev["facts"])
        self.assertEqual(ev["rows"], 4)
        self.assertIn("Linhas: 4", joined)
        self.assertIn("colunas mapeadas", joined)

    def test_dirty_sheet_detects_all(self):
        ev = xq.quality_evidence(DIRTY, HEADERS)
        joined = "\n".join(ev["facts"])
        self.assertIn("tipos mistos", joined)
        self.assertIn("negativo(s)", joined)
        self.assertIn("não convertíveis", joined)
        self.assertIn("futuro", joined)
        self.assertIn("espaços a mais", joined)
        self.assertIn("variantes de escrita", joined)
        self.assertIn("repetido(s)", joined)
        self.assertIn("moedas diferentes", joined)
        sig = ev["signals"]
        self.assertEqual(sig["amount_bad"], 1)
        self.assertEqual(sig["amount_negative"], 1)
        self.assertEqual(sig["date_bad"], 1)
        self.assertEqual(sig["date_future"], 1)
        self.assertGreaterEqual(sig["id_dup_groups"], 1)
        self.assertGreaterEqual(sig["category_variants"], 1)
        self.assertEqual(len(sig["currencies"]), 2)

    def test_empty_never_raises(self):
        ev = xq.quality_evidence(pd.DataFrame(), HEADERS)
        self.assertEqual(ev["rows"], 0)
        self.assertTrue(ev["facts"])

    def test_json_safe(self):
        ev = xq.quality_evidence(DIRTY, HEADERS)
        json.dumps(ev)  # não pode lançar

    def test_headers_labels_used(self):
        ev = xq.quality_evidence(DIRTY, HEADERS)
        joined = "\n".join(ev["facts"])
        self.assertIn("Nº Documento", joined)
        self.assertIn("Valor", joined)


# ---------------------------------------------------------------------------
# 2) clean_score — nota determinística
# ---------------------------------------------------------------------------

class CleanScoreTest(TestCase):
    def test_clean_sheet_high_score(self):
        ev = xq.quality_evidence(SAMPLE, HEADERS)
        self.assertGreaterEqual(xq.clean_score(ev), 85)

    def test_dirty_sheet_low_score(self):
        ev = xq.quality_evidence(DIRTY, HEADERS)
        self.assertLess(xq.clean_score(ev), 60)

    def test_empty_zero(self):
        self.assertEqual(xq.clean_score({"rows": 0, "signals": {}}), 0)

    def test_bounds(self):
        ev = xq.quality_evidence(DIRTY, HEADERS)
        self.assertTrue(0 <= xq.clean_score(ev) <= 100)


# ---------------------------------------------------------------------------
# 3) _rule_quality — rede determinística (mesma estrutura do IA)
# ---------------------------------------------------------------------------

class RuleQualityTest(TestCase):
    def test_structure_and_severities(self):
        ev = xq.quality_evidence(DIRTY, HEADERS)
        out = xq._rule_quality(ev)
        self.assertIn("nota", out["summary"])
        self.assertTrue(out["findings"])
        for f in out["findings"]:
            self.assertIn(f["severity"], ("critico", "aviso", "info"))
            self.assertTrue(f["title"])
            self.assertTrue(f["body"])
            self.assertIn("column", f)

    def test_dirty_finds_critical_first(self):
        ev = xq.quality_evidence(DIRTY, HEADERS)
        out = xq._rule_quality(ev)
        sev_order = {"critico": 0, "aviso": 1, "info": 2}
        sevs = [sev_order[f["severity"]] for f in out["findings"]]
        self.assertEqual(sevs, sorted(sevs))
        self.assertTrue(any(f["severity"] == "critico" for f in out["findings"]))

    def test_clean_sheet_still_returns_finding(self):
        ev = xq.quality_evidence(SAMPLE, HEADERS)
        out = xq._rule_quality(ev)
        self.assertEqual(len(out["findings"]), 1)
        self.assertIn("Sem problemas", out["findings"][0]["title"])

    def test_empty_sheet(self):
        out = xq._rule_quality({"rows": 0, "columns": [], "signals": {},
                                "facts": []})
        self.assertEqual(len(out["findings"]), 1)
        self.assertIn("Sem dados", out["findings"][0]["title"])


# ---------------------------------------------------------------------------
# 4) ai_quality — cadeia Nemotron + fallbacks
# ---------------------------------------------------------------------------

class AiQualityChainTest(TestCase):
    def test_valid_llm_json_engine_ia(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(VALID_QUALITY_LLM)):
            out = xq.ai_quality(DIRTY, HEADERS)
        self.assertEqual(out["engine"], "ia")
        self.assertEqual(out["provider"], "nvidia")
        self.assertEqual(out["model"], META["model"])
        self.assertEqual(out["latency_ms"], META["latency_ms"])
        self.assertEqual(len(out["findings"]), 3)
        # severidades coeridas de aliases EN
        self.assertEqual(out["findings"][0]["severity"], "critico")
        self.assertEqual(out["findings"][1]["severity"], "aviso")
        self.assertEqual(out["findings"][2]["severity"], "info")
        self.assertEqual(out["rows"], 4)
        self.assertIn("amount", out["columns"])
        self.assertIsInstance(out["clean_score"], int)

    def test_think_and_fences_stripped(self):
        raw = ("<think>delírio interno</think>\n```json\n"
               + VALID_QUALITY_LLM + "\n```")
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(raw)):
            out = xq.ai_quality(DIRTY, HEADERS)
        self.assertEqual(out["engine"], "ia")
        self.assertEqual(len(out["findings"]), 3)

    def test_invalid_json_falls_back(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate("desculpe, não sei")):
            out = xq.ai_quality(DIRTY, HEADERS)
        self.assertEqual(out["engine"], "regras")
        self.assertTrue(out["findings"])
        self.assertEqual(out["provider"], "")

    def test_llm_error_falls_back(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            out = xq.ai_quality(DIRTY, HEADERS)
        self.assertEqual(out["engine"], "regras")
        self.assertTrue(out["findings"])

    def test_short_summary_falls_back(self):
        bad = json.dumps({"summary": "curto", "findings": [
            {"title": "t", "severity": "info", "column": "",
             "body": "b", "evidence": ""}]})
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(bad)):
            out = xq.ai_quality(DIRTY, HEADERS)
        self.assertEqual(out["engine"], "regras")

    def test_ghost_column_becomes_empty(self):
        raw = json.dumps({
            "summary": "Parecer com uma coluna inexistente no ficheiro.",
            "findings": [{"title": "Achado com coluna fantasma",
                          "severity": "aviso", "column": "fantasma_total",
                          "body": "Deveria ser tornado vazio.",
                          "evidence": ""}]})
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(raw)):
            out = xq.ai_quality(SAMPLE, HEADERS)
        self.assertEqual(out["engine"], "ia")
        self.assertEqual(out["findings"][0]["column"], "")

    def test_empty_findings_complemented_by_rules(self):
        raw = json.dumps({
            "summary": "Parecer geral sem achados estruturados da IA.",
            "findings": []})
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(raw)):
            out = xq.ai_quality(DIRTY, HEADERS)
        self.assertEqual(out["engine"], "ia")
        self.assertTrue(out["findings"])  # veio da rede determinística

    def test_clean_score_same_with_and_without_ia(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(VALID_QUALITY_LLM)):
            ia = xq.ai_quality(DIRTY, HEADERS)
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            rg = xq.ai_quality(DIRTY, HEADERS)
        self.assertEqual(ia["clean_score"], rg["clean_score"])


# ---------------------------------------------------------------------------
# 5) deterministic_sample — baldes + reprodutibilidade
# ---------------------------------------------------------------------------

class DeterministicSampleTest(TestCase):
    def test_reproducible_same_seed(self):
        a = xq.deterministic_sample(SAMPLE, HEADERS, size=3, seed=7)
        b = xq.deterministic_sample(SAMPLE, HEADERS, size=3, seed=7)
        self.assertEqual(a["sample"], b["sample"])
        self.assertEqual(a["buckets"], b["buckets"])

    def test_materiality_bucket_present(self):
        out = xq.deterministic_sample(SAMPLE, HEADERS, size=3, seed=7)
        self.assertGreaterEqual(out["buckets"].get("materialidade", 0), 1)
        # maior valor (25000, linha 2) tem de estar na amostra
        rows = [e["row_no"] for e in out["sample"]]
        self.assertIn(2, rows)

    def test_reasons_attached(self):
        out = xq.deterministic_sample(SAMPLE, HEADERS, size=4, seed=7)
        for e in out["sample"]:
            self.assertTrue(e["reasons"])
            self.assertTrue(all(isinstance(r, str) for r in e["reasons"]))

    def test_size_and_seed_coerced(self):
        out = xq.deterministic_sample(SAMPLE, HEADERS, size=999, seed=0)
        self.assertEqual(out["size"], 60)  # cap _MAX_SIZE
        self.assertEqual(out["seed"], 7)   # seed 0 → 7
        out2 = xq.deterministic_sample(SAMPLE, HEADERS, size=None, seed=None)
        self.assertEqual(out2["size"], 15)
        self.assertEqual(out2["seed"], 7)

    def test_all_rows_when_size_ge_n(self):
        out = xq.deterministic_sample(SAMPLE, HEADERS, size=10, seed=7)
        self.assertEqual(len(out["sample"]), 4)
        self.assertEqual(out["coverage_rows_pct"], 100.0)

    def test_empty_df(self):
        out = xq.deterministic_sample(pd.DataFrame(), HEADERS, size=5, seed=7)
        self.assertEqual(out["sample"], [])

    def test_coverage_value(self):
        out = xq.deterministic_sample(SAMPLE, HEADERS, size=3, seed=7)
        self.assertGreater(out["coverage_value_pct"], 0)
        self.assertLessEqual(out["coverage_value_pct"], 100.0)

    def test_labels_present(self):
        out = xq.deterministic_sample(SAMPLE, HEADERS, size=3, seed=7)
        self.assertIn("amount", out["labels"])
        self.assertEqual(out["labels"]["amount"], "Valor")

    def test_entry_fields(self):
        out = xq.deterministic_sample(SAMPLE, HEADERS, size=3, seed=7)
        e = out["sample"][0]
        for k in ("row_no", "transaction_id", "vendor", "timestamp",
                  "amount", "reasons"):
            self.assertIn(k, e)


# ---------------------------------------------------------------------------
# 6) ai_sampling — amostra nunca sai da IA; texto pode
# ---------------------------------------------------------------------------

VALID_SAMPLING_LLM = json.dumps({
    "summary": "Amostra cobre os valores relevantes acima da materialidade "
               "e os padrões de risco clássicos.",
    "notes": "Confirmar documento de suporte e aprovador em cada linha; nos "
             "duplicados, verificar pagamento duplo junto do fornecedor.",
})


class AiSamplingChainTest(TestCase):
    def test_valid_llm_engine_ia(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(VALID_SAMPLING_LLM)):
            out = xq.ai_sampling(SAMPLE, HEADERS, size=4, seed=7)
        self.assertEqual(out["engine"], "ia")
        self.assertEqual(out["provider"], "nvidia")
        self.assertTrue(out["summary"])
        self.assertTrue(out["notes"])
        self.assertEqual(len(out["sample"]), 4)

    def test_sample_identical_with_or_without_ia(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(VALID_SAMPLING_LLM)):
            ia = xq.ai_sampling(SAMPLE, HEADERS, size=4, seed=7)
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            rg = xq.ai_sampling(SAMPLE, HEADERS, size=4, seed=7)
        self.assertEqual(ia["sample"], rg["sample"])
        self.assertEqual(ia["buckets"], rg["buckets"])
        self.assertEqual(ia["coverage_value_pct"], rg["coverage_value_pct"])
        self.assertEqual(rg["engine"], "regras")
        self.assertTrue(rg["summary"])
        self.assertTrue(rg["notes"])

    def test_invalid_json_falls_back(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate("sem json aqui")):
            out = xq.ai_sampling(SAMPLE, HEADERS, size=3, seed=7)
        self.assertEqual(out["engine"], "regras")
        self.assertTrue(out["sample"])

    def test_short_summary_falls_back(self):
        bad = json.dumps({"summary": "ok", "notes": ""})
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(bad)):
            out = xq.ai_sampling(SAMPLE, HEADERS, size=3, seed=7)
        self.assertEqual(out["engine"], "regras")

    def test_empty_df(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(VALID_SAMPLING_LLM)):
            out = xq.ai_sampling(pd.DataFrame(), HEADERS, size=3, seed=7)
        self.assertEqual(out["sample"], [])
        self.assertEqual(out["summary"], "Sem linhas para amostrar.")


# ---------------------------------------------------------------------------
# 7) REST — /excel/ai/quality e /excel/ai/sampling
# ---------------------------------------------------------------------------

class _AuthedCase(TestCase):
    def setUp(self):
        self.token = "tok-qual-1"
        ApiToken.objects.create(token=self.token, user_id="test_admin",
                                role="admin")
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + self.token)
        self.content = make_xlsx(DIRTY)
        self.upload = SimpleUploadedFile(
            "s.xlsx", self.content,
            content_type="application/vnd.openxmlformats-officedocument"
                         ".spreadsheetml.sheet")
        self.clean_upload = SimpleUploadedFile(
            "c.xlsx", make_xlsx(SAMPLE),
            content_type="application/vnd.openxmlformats-officedocument"
                         ".spreadsheetml.sheet")

    def _viewer(self):
        tok = "tok-viewer-qual"
        ApiToken.objects.create(token=tok, user_id="v1", role="viewer")
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION="Bearer " + tok)
        return c


class QualityEndpointTest(_AuthedCase):
    URL = "/django/api/excel/ai/quality"

    def test_file_ok_engine_ia(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(VALID_QUALITY_LLM)):
            resp = self.client.post(self.URL, {"file": self.upload})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["engine"], "ia")
        self.assertEqual(len(body["findings"]), 3)
        self.assertEqual(body["findings"][0]["severity"], "critico")
        self.assertIsInstance(body["clean_score"], int)
        self.assertTrue(0 <= body["clean_score"] <= 100)
        self.assertIn("source", body)

    def test_file_fallback_engine_regras(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            resp = self.client.post(self.URL, {"file": self.upload})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["engine"], "regras")
        self.assertTrue(body["findings"])
        self.assertEqual(body["provider"], "")

    def test_clean_file_high_score(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            resp = self.client.post(self.URL, {"file": self.clean_upload})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertGreaterEqual(body["clean_score"], 85)
        self.assertIn("Sem problemas", body["findings"][0]["title"])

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
        self.assertEqual(body["source"], "base de dados")
        self.assertEqual(body["rows"], 1)
        # frame da BD pode ter colunas opcionalmente nulas (ex.: user_id) —
        # nota reflete isso; o essencial é 200 + estrutura válida
        self.assertTrue(0 <= body["clean_score"] <= 100)

    def test_use_db_empty_400(self):
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            resp = self.client.post(self.URL, {"use_db": "1", "days": "30"})
        self.assertEqual(resp.status_code, 400)

    def test_missing_source_400(self):
        resp = self.client.post(self.URL, {})
        self.assertEqual(resp.status_code, 400)

    def test_unreadable_file_400(self):
        bad = SimpleUploadedFile("x.xlsx", b"not excel", content_type="text/plain")
        resp = self.client.post(self.URL, {"file": bad})
        self.assertEqual(resp.status_code, 400)

    def test_viewer_403(self):
        resp = self._viewer().post(self.URL, {"file": self.upload})
        self.assertEqual(resp.status_code, 403)


class SamplingEndpointTest(_AuthedCase):
    URL = "/django/api/excel/ai/sampling"

    def test_file_ok_engine_ia(self):
        up = SimpleUploadedFile(
            "c.xlsx", make_xlsx(SAMPLE),
            content_type="application/vnd.openxmlformats-officedo"
                         "cument.spreadsheetml.sheet")
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=_fake_generate(VALID_SAMPLING_LLM)):
            resp = self.client.post(self.URL, {"file": up,
                                               "size": "4", "seed": "7"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["engine"], "ia")
        self.assertEqual(len(body["sample"]), 4)
        self.assertEqual(body["size"], 4)
        self.assertEqual(body["seed"], 7)
        self.assertIn("coverage_value_pct", body)
        self.assertIn("buckets", body)

    def test_reproducible_across_requests(self):
        bodies = []
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            for _ in range(2):
                up = SimpleUploadedFile(
                    "c.xlsx", make_xlsx(SAMPLE),
                    content_type="application/vnd.openxmlformats-officedo"
                                 "cument.spreadsheetml.sheet")
                resp = self.client.post(self.URL, {"file": up,
                                                   "size": "3", "seed": "11"})
                self.assertEqual(resp.status_code, 200)
                bodies.append(resp.json())
        self.assertEqual(bodies[0]["sample"], bodies[1]["sample"])
        self.assertEqual(bodies[0]["engine"], "regras")

    def test_size_capped_and_bad_values_defaulted(self):
        up = SimpleUploadedFile(
            "c.xlsx", make_xlsx(SAMPLE),
            content_type="application/vnd.openxmlformats-officedo"
                         "cument.spreadsheetml.sheet")
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            resp = self.client.post(self.URL, {"file": up,
                                               "size": "9999", "seed": "x"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["size"], 60)
        self.assertEqual(body["seed"], 7)

    def test_use_db_ok(self):
        Transaction.objects.create(
            transaction_id="T-2", vendor="Beta", amount=25000.0,
            currency="EUR", category="TI", status="Approved",
            timestamp=pd.Timestamp("2026-10-05", tz="UTC"))
        with patch("dashboard.llm_client.generate_meta",
                   side_effect=RuntimeError("sem motor")):
            resp = self.client.post(self.URL, {"use_db": "1", "size": "2"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["source"], "base de dados")
        self.assertEqual(len(body["sample"]), 1)

    def test_missing_source_400(self):
        resp = self.client.post(self.URL, {})
        self.assertEqual(resp.status_code, 400)

    def test_viewer_403(self):
        resp = self._viewer().post(self.URL, {"file": self.clean_upload})
        self.assertEqual(resp.status_code, 403)
