"""Public vs local mode, what gets sent to Anthropic, and key handling. All API calls are mocked."""
import sys
from pathlib import Path
from types import SimpleNamespace

import anthropic
import pytest

try:                      # the SDK's HTTP library, whichever this version uses
    import httpx2 as httpx
except ImportError:       # pragma: no cover
    import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).parent))

from sim import settings  # noqa: E402
from sim.extract import Extracted, content_blocks, extract_one, prepare  # noqa: E402
import synthetic as syn  # noqa: E402

FAKE_KEY = "sk-ant-test-0000-NEVER-SHOW-THIS"


class FakeClient:
    def __init__(self, out=None, exc=None):
        self.out, self.exc, self.calls = out or Extracted(kind="other"), exc, []
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self._parse))

    def _parse(self, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return SimpleNamespace(parsed_output=self.out, stop_reason="end_turn")


@pytest.fixture()
def public(monkeypatch):
    monkeypatch.delenv(settings.MODE_VAR, raising=False)
    monkeypatch.setenv(settings.KEY_VAR, FAKE_KEY)       # a key is present, and must still be ignored


@pytest.fixture()
def local(monkeypatch):
    monkeypatch.setenv(settings.MODE_VAR, "local")
    monkeypatch.setenv(settings.KEY_VAR, FAKE_KEY)


@pytest.fixture()
def no_anthropic(monkeypatch):
    """Fail the test if anything constructs an Anthropic client."""
    def boom(*a, **k):
        raise AssertionError("Anthropic client was constructed")
    monkeypatch.setattr(anthropic, "Anthropic", boom)


def _auth_error():
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.AuthenticationError("invalid x-api-key", response=httpx.Response(401, request=req), body=None)


# ------------------------------------------------------------------ mode setting
def test_public_is_the_default_and_blocks_even_with_a_key(public, no_anthropic):
    assert settings.mode() == "public" and not settings.key_present()
    with pytest.raises(settings.ClaudeUnavailable) as e:
        settings.make_client()
    assert FAKE_KEY not in str(e.value)


@pytest.mark.parametrize("value", ["", "public", "LOCAL ", "yes", "true", "1"])
def test_only_the_exact_local_setting_enables_local(monkeypatch, value):
    monkeypatch.setenv(settings.MODE_VAR, value)
    assert settings.is_local() == (value.strip().lower() == "local")


def test_local_without_key_explains_without_calling(monkeypatch, no_anthropic):
    monkeypatch.setenv(settings.MODE_VAR, "local")
    monkeypatch.delenv(settings.KEY_VAR, raising=False)
    with pytest.raises(settings.ClaudeUnavailable) as e:
        settings.make_client()
    assert "ANTHROPIC_API_KEY is not set" in str(e.value)


def test_local_with_key_builds_client_from_environment(local, monkeypatch):
    seen = {}
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: seen.update(kw) or "client")
    assert settings.make_client() == "client" and seen == {"api_key": FAKE_KEY}


# ------------------------------------------------------------------ extraction refuses in public mode
def test_extract_one_never_calls_in_public_mode(public):
    fc = FakeClient()
    r = extract_one(fc, prepare("r.pdf", syn.text_pdf()))
    assert fc.calls == [] and "turned off" in r.error


def test_invalid_key_is_explained_without_echoing_it(local):
    fc = FakeClient(exc=_auth_error())
    r = extract_one(fc, prepare("r.pdf", syn.text_pdf()))
    assert "rejected the API key (401)" in r.error and FAKE_KEY not in r.error


@pytest.mark.parametrize("exc,words", [
    (anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com")), "Could not reach"),
    (RuntimeError("secret detail " + FAKE_KEY), "failed (RuntimeError)"),
])
def test_other_errors_are_explained_safely(local, exc, words):
    r = extract_one(FakeClient(exc=exc), prepare("r.pdf", syn.text_pdf()))
    assert words in r.error and FAKE_KEY not in r.error


# ------------------------------------------------------------------ what is sent
def test_text_pdf_sends_text_only_and_preview_matches(local):
    doc = prepare("report.pdf", syn.text_pdf())
    assert [p.kind for p in doc.parts] == ["text"] and "INV-5001" in doc.parts[0].text
    fc = FakeClient()
    extract_one(fc, doc, "sales_report")
    sent = fc.calls[0]["messages"][0]["content"]
    assert sent[:-1] == content_blocks(doc)                 # exactly what the preview showed
    assert all(b["type"] == "text" for b in sent)            # no PDF bytes, no images
    assert "document" not in {b["type"] for b in sent}


def test_scanned_pdf_without_ocr_needs_image_confirmation(local):
    doc = prepare("scan.pdf", syn.scanned_pdf(), ocr=None)
    assert [p.kind for p in doc.parts] == ["image"] and doc.parts[0].label == "page 1"
    fc = FakeClient()
    r = extract_one(fc, doc)                                 # not confirmed
    assert fc.calls == [] and "not sent" in r.error
    extract_one(fc, doc, images_confirmed=True)
    assert [b["type"] for b in fc.calls[0]["messages"][0]["content"]].count("image") == 1


def test_scanned_pdf_uses_local_ocr_when_available(local):
    fake_ocr = lambda img: "INV-5001 2026-06-03 7,500.00 read by local OCR"  # noqa: E731
    doc = prepare("scan.pdf", syn.scanned_pdf(), ocr=fake_ocr)
    assert [p.kind for p in doc.parts] == ["text"] and "OCR" in doc.parts[0].how
    fc = FakeClient()
    extract_one(fc, doc)                                     # no images, so no image confirmation needed
    assert len(fc.calls) == 1


def test_mixed_pdf_sends_images_only_for_scanned_pages(local):
    doc = prepare("mixed.pdf", syn.mixed_pdf(), ocr=None)
    assert [(p.kind, p.label) for p in doc.parts] == [("text", "page 1"), ("image", "page 2")]


def test_photo_is_downscaled_png(local):
    from PIL import Image
    import io
    doc = prepare("photo.jpg", syn.photo_png(), ocr=None)
    img = Image.open(io.BytesIO(doc.parts[0].png))
    assert doc.parts[0].kind == "image" and max(img.size) <= 1600


def test_word_and_workbook_are_text(local):
    w = prepare("credits.docx", syn.word_doc())
    x = prepare("ledger.xlsx", syn.workbook())
    assert "CRN-0101 | 2026-06-20 | 1,000.00" in w.parts[0].text
    assert "Sheet: Ledger" in x.parts[0].text and "INV-5002" in x.parts[0].text


def test_unreadable_files_are_not_sent(local):
    fc = FakeClient()
    for name, data in (("a.zip", b"x"), ("a.csv", b"   "), ("a.docx", b"not a docx"), ("a.pdf", b"not a pdf")):
        r = extract_one(fc, prepare(name, data))
        assert r.error
    assert fc.calls == []


def test_role_hint_and_fallback_are_sent(local):
    fc = FakeClient()
    r = extract_one(fc, prepare("r.pdf", syn.text_pdf()), role="invoices")
    kw = fc.calls[0]
    assert r.role == "invoices" and kw["fallbacks"] == "default"
    assert "Invoices from the billing system" in kw["messages"][0]["content"][-1]["text"]


# ------------------------------------------------------------------ the running app (Streamlit AppTest)
def _page(fn: str):
    from streamlit.testing.v1 import AppTest
    script = (f"import sys; sys.path.insert(0, {str(ROOT)!r})\n"
              f"import app\napp.ensure_data()\napp.ui.style()\napp.{fn}()\n")
    at = AppTest.from_string(script, default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    return at


def _html(at) -> str:
    return " ".join(str(getattr(h, "proto", h)) for h in at.get("html"))


def test_public_demo_runs_all_three_reports_without_anthropic(public, no_anthropic):
    at = _page("demo_page")
    outcomes = {}
    for label in ("Report A", "Report B", "Report C"):
        at.session_state["case_label"] = label
        at.run()
        at.button[0].click().run()
        assert not at.exception
        html = _html(at)
        import re
        outcomes[label] = re.search(r"class=\\?'o\\?'>([^<]+)<", html).group(1)
    assert outcomes == {"Report A": "Publish", "Report B": "Hold (needs correction)", "Report C": "Needs more evidence"}
    assert not any("Run live" in b.label for b in at.button)     # no live AI button in public mode


def test_public_template_page_has_no_ai_path(public, no_anthropic):
    at = _page("template_page")
    assert "Nothing is sent" in _html(at)


def test_public_documents_page_is_unavailable_even_with_a_key(public, no_anthropic):
    at = _page("documents_page")
    assert "Not available on the public version" in _html(at)
    assert len(at.get("file_uploader")) == 0 and len(at.button) == 0
    assert FAKE_KEY not in _html(at)


def test_local_documents_page_never_shows_the_key(local, no_anthropic):
    at = _page("documents_page")
    html = _html(at)
    assert "API key found" in html and FAKE_KEY not in html
    assert len(at.get("file_uploader")) == 1


def test_local_documents_page_without_key(monkeypatch, no_anthropic):
    monkeypatch.setenv(settings.MODE_VAR, "local")
    monkeypatch.delenv(settings.KEY_VAR, raising=False)
    assert "not set (ANTHROPIC_API_KEY)" in _html(_page("documents_page"))


def test_key_never_in_source_or_logs():
    for p in list(ROOT.rglob("*.py")) + list(ROOT.rglob("*.toml")) + list(ROOT.rglob("*.md")):
        if "tests" in p.parts:
            continue
        assert "sk-ant-" not in p.read_text(errors="ignore"), p


def test_start_over_clears_files_and_choices():
    import app
    from streamlit.testing.v1 import AppTest

    def page():
        import streamlit as st
        import app as a
        st.session_state.setdefault("map::abc::x.csv", "src_invoices")
        st.session_state.setdefault("go::abc", True)
        st.session_state.setdefault("handoff", {"files": [], "frames": {}})
        st.session_state.setdefault("keep_me", 1)
        a.start_over()
    at = AppTest.from_function(page).run()
    assert at.session_state["upload_round"] == 1
    for k in ("map::abc::x.csv", "go::abc", "handoff"):
        assert k not in at.session_state
    assert at.session_state["keep_me"] == 1
