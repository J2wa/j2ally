"""Tests for ACES Ally branding, Aces Intelligence animated logo/splash, Partnership Meeting hub, and reading/UX upgrades."""
import json
import threading

import pytest

from compass.core import ApiConfig, CoachError
from compass.logo import (
    BODY_PATH_DATA,
    AcesLoadingBadge,
    AcesLogoWidget,
    AcesSplashScreen,
    build_logo_svg,
)
from compass.partnership import (
    ACES_COMPANY_TEMPLATE,
    BRIEF_SYSTEM_PROMPT,
    FOLLOWUP_SYSTEM_PROMPT,
    PARTNERSHIP_STYLES,
    PARTNERSHIP_SYSTEM_PROMPT,
    PartnershipContext,
    build_tactical_prompt,
    export_partnership_markdown,
    generate_meeting_followup,
    generate_partnership_brief,
    is_partnership_cue,
)
from compass.reading import estimate_speak_meta
from compass.ui import MainWindow
from conftest import pump
from test_ui import seed, window


CONFIG = ApiConfig("google-secret", "gemini-2.5-flash", "deepgram-secret")


def sample_partnership_context():
    return PartnershipContext(
        company_name="Aces Intelligence",
        company_profile="Aces Intelligence builds real-time AI assistants and enterprise workflow automation.",
        guardrails="No binding pricing discounts or exclusivity without leadership approval.",
        partner_name="Northstar Systems",
        partner_type="Strategic Alliance",
        partner_brief="Northstar serves 40 enterprise clients looking to add AI copilot workflows.",
        meeting_goal="Align on a 60-day joint enterprise pilot with clear success metrics.",
    )


def test_logo_svg_generation_and_geometry():
    light_svg = build_logo_svg("Light", wordmark=True)
    dark_svg = build_logo_svg("Dark", wordmark=True)
    favicon_svg = build_logo_svg("Dark", wordmark=False, favicon=True)
    assert BODY_PATH_DATA in light_svg
    assert "#0A3594" in light_svg
    assert "#FFFFFF" in dark_svg
    assert "Aces Intelligence" in light_svg
    assert BODY_PATH_DATA in favicon_svg
    assert "#2F7BFF" in favicon_svg


def test_logo_widget_intro_loading_click_and_reduced_motion(app):
    logo = AcesLogoWidget(size=180, theme="Dark", animate="intro")
    logo.show()
    app.processEvents()
    assert logo._mode == "intro"
    assert logo._timer.isActive()
    pix = logo.grab()
    assert not pix.isNull() and pix.width() > 0

    logo.set_theme("Light")
    logo.set_loading(True)
    assert logo.loading
    logo.pulse()
    assert logo._ripples

    finished = []
    logo.introFinished.connect(lambda: finished.append(True))
    logo.set_reduced_motion(True)
    assert logo._mode == "ready"
    assert finished == [True]
    assert not logo._timer.isActive()
    logo.close()


def test_splash_screen_progress_and_completion(app):
    splash = AcesSplashScreen(reduced_motion=False)
    splash.show()
    splash.set_progress(65, "Loading Aces Intelligence modules…")
    app.processEvents()
    assert splash.progress.value() == 65
    assert "Aces Intelligence" in splash.status_label.text()
    pix = splash.grab()
    assert not pix.isNull() and pix.width() == 540
    done = []
    splash.finished.connect(lambda: done.append(True))
    splash.complete()
    assert done == [True]


def test_aces_ally_branding_and_legacy_settings_migration(app, monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr("compass.ui.list_devices", lambda: [])
    monkeypatch.setattr("compass.ui.set_capture_protection", lambda *_: (True, "OK"))
    monkeypatch.setattr("compass.ui.GeminiTransport.prewarm", lambda _: None)

    legacy = tmp_path / "ALLY" / "settings.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({"opacity": 80, "theme": "Light", "answer_font": 26}), encoding="utf-8")

    w = MainWindow(app)
    try:
        pump(app, lambda: not w.busy)
        assert "ACES Ally" in w.windowTitle()
        assert w.config_path == tmp_path / "ACES Ally" / "settings.json"
        assert w.opacity.value() == 80
        assert w.answer_font.value() == 26
        assert w.theme_choice.currentText() == "Light"
        w.save_settings()
        assert w.config_path.exists()
    finally:
        w.closed = True
        w.close()
        app.processEvents()


def test_partnership_context_validation_and_serialization():
    ctx = sample_partnership_context()
    parts = ctx.build("How does pricing work?", "Partner: hello\nUs: hi", PARTNERSHIP_STYLES[0], "English", "Fast")
    assert len(parts) == 2
    ref = json.loads(parts[0])
    dyn = json.loads(parts[1])
    assert ref["your_company_name"] == "Aces Intelligence"
    assert ref["partner_company_name"] == "Northstar Systems"
    assert dyn["latest_partner_statement_or_question"] == "How does pricing work?"

    roundtrip = PartnershipContext.from_dict(ctx.to_dict())
    assert roundtrip == ctx

    bad = PartnershipContext("Aces Intelligence", "", "", "Partner", "Strategic Alliance", "Brief", "Goal")
    with pytest.raises(CoachError):
        bad.validate()


def test_partnership_cue_detection():
    assert is_partnership_cue("Our main concern is pricing and exclusivity in APAC.")
    assert is_partnership_cue("We need SOC 2 compliance before moving to a pilot.")
    assert is_partnership_cue("What would a joint integration timeline look like?")
    assert not is_partnership_cue("Good morning everyone")
    assert not is_partnership_cue("Thanks for joining today.")


def test_partnership_tactics_brief_followup_and_export(monkeypatch):
    ctx = sample_partnership_context()
    q, style = build_tactical_prompt("objection", "Pricing feels too high for a pilot.")
    assert "objection" in q.lower() and "Pricing feels too high" in q
    assert style == "Negotiation & objection handling"

    seen = []

    def fake_stream(config, prompt, on_text, cancel=None, transport=None, system_prompt=None, **kwargs):
        seen.append((system_prompt, prompt))
        text = "## Generated Partnership Output\n- Grounded bullet"
        on_text(text)
        return text

    monkeypatch.setattr("compass.partnership.stream_google", fake_stream)
    brief = generate_partnership_brief(CONFIG, ctx, lambda _: None)
    assert "Grounded bullet" in brief
    assert seen[0][0] == BRIEF_SYSTEM_PROMPT

    with pytest.raises(CoachError):
        generate_meeting_followup(CONFIG, ctx, [], [], [], lambda _: None)

    followup = generate_meeting_followup(
        CONFIG,
        ctx,
        ["[10:00:00] Partner asked about a 60-day pilot."],
        [{"owner": "Aces Intelligence", "text": "Send pilot scope", "done": False}],
        ["[10:05:00] Confirm SLA internally"],
        lambda _: None,
    )
    assert "Grounded bullet" in followup
    assert seen[1][0] == FOLLOWUP_SYSTEM_PROMPT

    md = export_partnership_markdown(
        ctx,
        brief,
        followup,
        [{"owner": "Aces Intelligence", "text": "Send pilot scope", "done": True}],
        ["[10:00:00] Transcript line"],
        [("Pricing?", "Confirm internally before committing.")],
    )
    assert "# ACES Ally — Partnership Meeting Report" in md
    assert "Aces Intelligence" in md and "Northstar Systems" in md
    assert "[x] **[Aces Intelligence]** Send pilot scope" in md


def test_partnership_mode_live_copilot_and_tactics_ui(window, app, monkeypatch):
    seed(window)
    window.partnership.partner_name.setText("Northstar Systems")
    window.partnership.partner_brief.setPlainText("Enterprise cloud partner seeking AI integration.")
    window.partnership.launchLiveRequested.emit()
    app.processEvents()

    assert window.session_mode == "partnership"
    assert window.stack.currentIndex() == 2
    assert window.tactical_bar.isVisible()
    assert window.mode_pill.text() == "PARTNERSHIP MODE"
    assert window.style.currentText() in PARTNERSHIP_STYLES

    captured = []

    def fake_stream(config, prompt, on_text, cancel, **kwargs):
        captured.append((kwargs.get("system_prompt"), prompt))
        on_text("We can structure a focused 60-day pilot.\n\n## Key points\n- Clear KPIs")
        return "We can structure a focused 60-day pilot.\n\n## Key points\n- Clear KPIs"

    monkeypatch.setattr("compass.ui.stream_google", fake_stream)
    window.question.setPlainText("We are worried about exclusivity terms.")
    window.run_partnership_tactic("objection")
    pump(app, lambda: "answer" not in window.busy)

    assert captured and captured[0][0] == PARTNERSHIP_SYSTEM_PROMPT
    assert "Aces Intelligence" in captured[0][1][0]
    assert "60-day pilot" in window.answer_view.toPlainText()
    assert not window.brand_logo.loading
    assert window.answer_loading.isHidden()

    # Screenshot in partnership mode uses partnership prompt
    from PySide6.QtGui import QColor, QPixmap
    sent_shots = []
    monkeypatch.setattr(window, "generate", lambda q, screenshot=None: sent_shots.append((q, screenshot)))

    class Screen:
        def grabWindow(self, _):
            pm = QPixmap(200, 120)
            pm.fill(QColor("white"))
            return pm

    window.capturing = True
    window.hide()
    window.finish_capture(Screen())
    assert sent_shots and "commercial guardrails" in sent_shots[0][0]


def test_partnership_hub_battlecard_commitments_and_followup_ui(window, app, monkeypatch):
    seed(window)
    page = window.partnership
    window.go(5)
    assert page.company_name.text() == ACES_COMPANY_TEMPLATE["company_name"]

    page.partner_name.setText("Vanguard Retail")
    page.partner_brief.setPlainText("Regional retail group exploring AI analytics.")
    page.commitment_input.setText("Share technical architecture deck by Friday")
    page.add_commitment()
    assert len(page.commitments) == 1
    assert page.commitments[0]["text"] == "Share technical architecture deck by Friday"

    monkeypatch.setattr(
        "compass.partnership_ui.generate_partnership_brief",
        lambda config, ctx, on_text, **kw: (on_text("## Executive opening\nPartner value.") or "## Executive opening\nPartner value."),
    )
    page.generate_brief()
    pump(app, lambda: not page.busy)
    assert "Partner value" in page.brief_view.toPlainText()

    monkeypatch.setattr(
        "compass.partnership_ui.generate_meeting_followup",
        lambda config, ctx, tr, cm, nt, on_text, **kw: (on_text("## Executive summary\nAligned on pilot.") or "## Executive summary\nAligned on pilot."),
    )
    page.generate_followup()
    pump(app, lambda: not page.busy)
    assert "Aligned on pilot" in page.followup_view.toPlainText()

    page.commitment_list.setCurrentRow(0)
    page.remove_selected_commitment()
    assert len(page.commitments) == 0


def test_loading_logo_animates_while_answer_streams(window, app, monkeypatch):
    seed(window)
    entered, release = threading.Event(), threading.Event()

    def slow_stream(config, prompt, on_text, cancel, **kwargs):
        entered.set()
        release.wait(2)
        on_text("Done")
        return "Done"

    monkeypatch.setattr("compass.ui.stream_google", slow_stream)
    window.go(2)
    window.generate("Tell me about your projects")
    pump(app, entered.is_set)
    try:
        assert window.brand_logo.loading is True
        assert not window.answer_loading.isHidden()
    finally:
        release.set()
    pump(app, lambda: "answer" not in window.busy)
    assert window.brand_logo.loading is False
    assert window.answer_loading.isHidden()


def test_pinning_speak_time_search_notes_markdown_copy_and_export(window, app, monkeypatch, tmp_path):
    seed(window)
    ws = window.answer_workspace
    ws.begin(1, "First question")
    ws.update_answer(1, "I built **scalable Python services** for production analytics.", "done")
    ws.begin(2, "Second question")
    ws.update_answer(2, "We focus on **reliability and fast observability**.", "done")

    assert "words" in ws.speak_meta.text() and "speak" in ws.speak_meta.text()
    assert estimate_speak_meta("one two three four five").startswith("5 words")

    ws.pin_btn.click()
    assert ws.entries[1].pinned is True
    assert ws.history.itemText(1).startswith("★ ")

    ws.search_input.setText("scalable")
    assert ws.selected == 0
    assert ws.search_count.text() == "1/1"

    window.copy_answer_markdown()
    assert "**scalable Python services**" in app.clipboard().text()

    # Transcript note + filter
    window.on_event("final", "How do you handle scale?")
    window.on_event("utterance", "How do you handle scale?")
    window.note_input.setText("Follow up on latency SLA")
    window.add_session_note()
    assert len(window.session_notes) == 1
    assert "Follow up on latency SLA" in window.transcript_view.toPlainText()
    window.transcript_search.setText("SLA")
    assert "Follow up on latency SLA" in window.transcript_view.toPlainText()
    assert "How do you handle scale?" not in window.transcript_view.toPlainText()
    window.transcript_search.clear()

    # Export notes
    out = tmp_path / "notes.md"
    window.answers = [("Second question", "We focus on reliability.")]
    monkeypatch.setattr(window, "file_dialog", lambda *a, **kw: str(out))
    window.export_notes()
    exported = out.read_text(encoding="utf-8")
    assert "# ACES Ally session notes" in exported
    assert "Follow up on latency SLA" in exported
    assert "### ★ Question" in exported

    # Refinement chip calls generate with refinement instruction
    refined = []
    monkeypatch.setattr(window, "generate", lambda q: refined.append(q))
    ws.refine_buttons[0].click()
    assert refined and "Refinement request:" in refined[0]
