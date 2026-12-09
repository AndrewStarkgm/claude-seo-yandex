"""Full audit report generation from non-Google audit data."""

from __future__ import annotations

import builtins
import os
import runpy
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import google_report  # noqa: E402


def test_module_import_is_safe_without_native_report_dependencies() -> None:
    real_import = builtins.__import__

    def unavailable(name, *args, **kwargs):
        if name.split(".", 1)[0] in {"matplotlib", "weasyprint"}:
            raise ImportError(f"{name} unavailable")
        return real_import(name, *args, **kwargs)

    with patch.object(builtins, "__import__", side_effect=unavailable):
        namespace = runpy.run_path(str(Path(google_report.__file__)))

    assert namespace["plt"] is None
    assert namespace["HTML"] is None


def test_html_report_without_chart_data_does_not_require_native_report_dependencies(
    tmp_path: Path,
) -> None:
    with patch.object(google_report, "plt", None), \
         patch.object(google_report, "np", None), \
         patch.object(google_report, "HTML", None), \
         patch.object(google_report, "_CHART_IMPORT_ERROR", ImportError("missing")):
        result = google_report.generate_report(
            "full",
            {"summary": {"health_score": 80}},
            "example.com",
            tmp_path,
            output_format="html",
        )

    assert result["error"] is None
    assert Path(result["files"][0]).is_file()


def test_chart_report_returns_dependency_error_at_runtime(tmp_path: Path) -> None:
    with patch.object(google_report, "plt", None), \
         patch.object(google_report, "np", None), \
         patch.object(google_report, "_CHART_IMPORT_ERROR", ImportError("missing")):
        result = google_report.generate_report(
            "cwv-audit",
            {"lighthouse_scores": {"performance": 90}},
            "example.com",
            tmp_path,
            output_format="html",
        )

    assert result["files"] == []
    assert "matplotlib and numpy are required" in result["error"]


def test_pdf_report_returns_dependency_error_at_runtime(tmp_path: Path) -> None:
    with patch.object(google_report, "HTML", None), \
         patch.object(google_report, "_find_browser", lambda: None), \
         patch.object(google_report, "_PDF_IMPORT_ERROR", ImportError("missing")):
        result = google_report.generate_report(
            "full",
            {"summary": {"health_score": 80}},
            "example.com",
            tmp_path,
            output_format="pdf",
        )

    assert result["files"] == []
    assert "PDF needs WeasyPrint" in result["error"]


def test_full_audit_html_includes_summary_categories_and_roadmap(tmp_path: Path) -> None:
    data = {
        "summary": {
            "health_score": 82,
            "business_type": "SaaS",
            "top_findings": [
                {"title": "Canonical mismatch", "severity": "Critical"},
                "Thin service pages",
            ],
            "quick_wins": ["Add missing meta descriptions"],
        },
        "categories": [
            {
                "name": "Technical SEO",
                "score": 74,
                "what_works": ["HTTPS is enabled", "Robots.txt is reachable"],
                "findings": [
                    {
                        "title": "Canonical mismatch",
                        "severity": "Critical",
                        "description": "Homepage canonical points to a staging URL.",
                        "recommendation": "Set canonical to the production HTTPS URL.",
                    }
                ],
            },
            {
                "name": "Content Quality",
                "score": 68,
                "what_works": ["Clear product positioning"],
                "findings": [
                    {
                        "title": "Thin comparison pages",
                        "severity": "High",
                        "description": "Several pages have fewer than 300 words.",
                    }
                ],
            },
        ],
        "action_plan": {
            "phases": [
                {
                    "name": "Phase 1: Indexing Fixes",
                    "timeframe": "Week 1",
                    "items": ["Fix canonical mismatch", "Resubmit sitemap"],
                },
                {
                    "name": "Phase 2: Content Expansion",
                    "timeframe": "Weeks 2-3",
                    "items": ["Expand comparison page copy"],
                },
            ]
        },
    }

    result = google_report.generate_report(
        "full",
        data,
        "example.com",
        tmp_path,
        output_format="html",
    )

    assert result["error"] is None
    html_path = Path(result["files"][0])
    html = html_path.read_text(encoding="utf-8")
    assert "Executive Summary" in html
    assert "SaaS" in html
    assert "Technical SEO" in html
    assert "What Works" in html
    assert "Canonical mismatch" in html
    assert "Action Plan" in html
    assert "Phase 1: Indexing Fixes" in html
    assert "Content Quality" in html


# --- unsevered ("Info"-prefix) findings -------------------------------------
#
# summary.top_findings and category.findings are documented as plain arrays
# (seo-audit/SKILL.md), so the common case is a list of strings. Both
# _build_executive_summary and _build_full_audit_categories must render a
# plain-string finding without inventing an "Info" severity, while a dict
# finding that carries an explicit severity keeps its prefix/badge.


def test_executive_summary_plain_string_finding_has_no_info_prefix() -> None:
    data = {
        "summary": {
            "health_score": 70,
            "top_findings": ["Thin service pages"],
        }
    }

    html = google_report._build_executive_summary("example.com", "2026-01-01", data, "full")

    assert "Thin service pages" in html
    assert "Info:" not in html


def test_executive_summary_dict_finding_keeps_explicit_severity() -> None:
    data = {
        "summary": {
            "health_score": 70,
            "top_findings": [{"title": "Canonical mismatch", "severity": "Critical"}],
        }
    }

    html = google_report._build_executive_summary("example.com", "2026-01-01", data, "full")

    assert "<strong>Critical:</strong> Canonical mismatch" in html


def test_full_audit_categories_plain_string_finding_has_no_info_badge() -> None:
    data = {
        "categories": [
            {
                "name": "Technical SEO",
                "findings": ["Thin service pages"],
            }
        ]
    }

    html = google_report._build_full_audit_categories(data)

    assert "<h4>Thin service pages</h4>" in html
    assert "Info" not in html


def test_full_audit_categories_dict_finding_keeps_explicit_severity() -> None:
    data = {
        "categories": [
            {
                "name": "Technical SEO",
                "findings": [{"title": "Canonical mismatch", "severity": "Critical"}],
            }
        ]
    }

    html = google_report._build_full_audit_categories(data)

    assert '<h4>Canonical mismatch <span class="status-warn">Critical</span></h4>' in html


def test_pdf_falls_back_to_headless_browser(tmp_path: Path, monkeypatch) -> None:
    # Windows without GTK/Pango: WeasyPrint import fails, Chrome/Edge prints the PDF
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        out = next(c for c in cmd if c.startswith("--print-to-pdf=")).split("=", 1)[1]
        Path(out).write_bytes(b"%PDF-1.4 fake")

    import subprocess
    monkeypatch.setattr(subprocess, "run", fake_run)
    with patch.object(google_report, "HTML", None),          patch.object(google_report, "_find_browser", lambda: "chrome"):
        result = google_report.generate_report(
            "full", {"summary": {"health_score": 80}}, "example.com", tmp_path, output_format="pdf")
    assert result["error"] is None and result["engine"] == "chromium"
    assert calls[0][0] == "chrome" and "--headless=new" in calls[0]
    assert not list(tmp_path.glob("*.print.html"))  # temp HTML cleaned up


def test_yandex_report_russian_html(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    data = {
        "title": "SEO-аудит под Яндекс", "score": 120, "score_label": "ИКС",
        "metrics": [{"value": "6 195", "label": "страниц в поиске", "tone": "good"}],
        "summary": {"intro": "Сайт растёт.", "top_findings": [{"severity": "high", "title": "Трафик уходит в блог"}],
                    "quick_wins": ["Переотправить sitemap"]},
        "charts": {"traffic": {"engines": ["Яндекс", "Google"], "current": [1825, 937], "previous": [2334, 1148]},
                   "in_search": [{"date": "2026-09-10", "value": 3628}, {"date": "2026-12-02", "value": 6195}],
                   "queries": [{"query": "накладная розетка", "shows": 587, "clicks": 26}]},
        "queries_table": [{"query": "накладная розетка", "shows": 587, "clicks": 26, "ctr": 4.43, "pos": 10.0,
                           "page": "/catalog/rozetki/"}],
        "categories": [{"name": "Поиск по сайту", "what_works": ["Композит работает"],
                        "findings": [{"severity": "high", "title": "Поиск требует всех слов",
                                      "evidence": "реле времени 22, на дин рейку 1", "recommendation": "Нестрогий поиск"}]}],
        "action_plan": [{"name": "Сразу", "timeframe": "1 неделя", "items": ["sitemap"]}],
        "sources": [{"source": "Вебмастер", "description": "ИКС", "state": "доступен"}],
        "limits": ["Регион через API не проверить"],
    }
    result = google_report.generate_report("yandex", data, "example.ru", tmp_path, output_format="html")
    assert result["error"] is None
    html = Path(result["files"][0]).read_text(encoding="utf-8")
    assert '<html lang="ru">' in html and "Содержание" in html and "Главные проблемы" in html
    assert "Высокий" in html and "Рисунок 3" in html and "Стр. " in html
    assert "Executive Summary" not in html and "Google SEO Report" not in html
    assert len(list((tmp_path / "charts").glob("yandex_*.png"))) == 3
