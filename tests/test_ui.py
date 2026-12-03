import json

import pytest

from compass.core import CoachError
from compass.ui import MainWindow, STYLE
from conftest import pump


DEVICE = {"index": 1, "name": "Test headphones", "rate": 48000, "channels": 2, "loopback": True, "default": True}


@pytest.fixture
def window(app, monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr("compass.ui.list_devices", lambda: [DEVICE.copy()])
    monkeypatch.setattr("compass.ui.set_capture_protection", lambda *_: (True, "Capture exclusion requested · verify in your meeting app"))
    app.setStyleSheet(STYLE)
    monkeypatch.setattr("compass.ui.GeminiTransport.prewarm", lambda _: None)
    w = MainWindow(app)
    w.show()
    pump(app, lambda: not w.busy)
    yield w
    w.closed = True
    w.close()
    app.processEvents()


def seed(window):
    window.google_key.setText("g-key")
    window.google_model.setCurrentText("gemini-test")
    window.deepgram_key.setText("d-key")
    window.resume.setPlainText("Candidate has Python experience.")
    window.job.setPlainText("Role requires Python.")


def test_fallback_enabled_by_default_and_persisted(window):
    assert window.fallback_enabled.isChecked()
    window.fallback_enabled.setChecked(False)
    window.save_settings()
    assert json.loads(window.config_path.read_text())["automatic_answer_fallback"] is False
    window.fallback_enabled.setChecked(True)
    window.load_settings()
    assert not window.fallback_enabled.isChecked()


def test_fallback_updates_one_history_entry_and_stale_status_ignored(window, app, monkeypatch):
    from compass.core import GenerationError
    seed(window)
    window.available_models = ["gemini-3.5-flash-lite"]
    window.available_models_key = "g-key"
    calls = []
    def stream(config, prompt, on_text, cancel, **kwargs):
        calls.append(config.google_model)
        if len(calls) == 1:
            on_text("old draft")
            raise GenerationError("cutoff", "output_limit")
        assert kwargs["simple"]
        on_text("Complete recovered answer")
        return "Complete recovered answer"
    monkeypatch.setattr("compass.ui.stream_google", stream)
    window.generate("Explain your experience")
    pump(app, lambda: "answer" not in window.busy)
    assert calls == ["gemini-test", "gemini-3.5-flash-lite"]
    assert len(window.answer_workspace.entries) == len(window.answers) == 1
    assert window.answer_workspace.entries[0].text == "Complete recovered answer"
    assert "gemini-3.5-flash-lite" in window.recovery_status.text()
    status = window.recovery_status.text()
    window.on_event("answer_recovery", (window.answer_epoch - 1,
                    {"state": "failed", "number": 3, "model": "stale"}))
    assert window.recovery_status.text() == status


def test_cancel_during_fallback_frees_slot_and_no_more_models(window, app, monkeypatch):
    import threading
    from compass.core import GenerationError
    seed(window)
    window.available_models = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    window.available_models_key = "g-key"
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    calls = []
    def stream(config, prompt, on_text, cancel, **kwargs):
        calls.append(config.google_model)
        if len(calls) == 1:
            raise GenerationError("model error")
        entered.set()
        release.wait(2)
        try:
            on_text("late fallback text")
        finally:
            finished.set()
        return "late fallback text"
    monkeypatch.setattr("compass.ui.stream_google", stream)
    window.generate("Question?")
    pump(app, entered.is_set)
    try:
        window.cancel_answer()
        assert "answer" not in window.busy and window.ask_btn.isEnabled()
    finally:
        release.set()
    pump(app, finished.is_set)
    app.processEvents()
    assert len(calls) == 2 and not window.answers
    assert "late fallback" not in window.answer_view.toPlainText()


def test_exhausted_partial_draft_marked_incomplete_in_ui(window, app, monkeypatch):
    from compass.core import GenerationError
    seed(window)
    window.available_models = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    window.available_models_key = "g-key"
    def stream(config, prompt, on_text, cancel, **kwargs):
        on_text("A partial draft")
        raise GenerationError("cutoff", "output_limit")
    monkeypatch.setattr("compass.ui.stream_google", stream)
    window.generate("Question?")
    pump(app, lambda: "answer" not in window.busy)
    assert len(window.answers) == 1
    assert window.answer_workspace.entries[0].state == "incomplete"
    assert "Incomplete draft" in window.footer.text()


def test_context_consent_and_single_audio_check(window, app, monkeypatch):
    seed(window)
    assert window.consent.isChecked()
    assert window.start_btn.isEnabled()
    assert window.start_btn.text() == "Start coach"
    window.consent.setChecked(False)
    assert not window.start_btn.isEnabled()
    def answer(_config, _prompt, on_text, *_):
        on_text("Ready")
        return "Ready"
    monkeypatch.setattr("compass.ui.stream_google", answer)
    window.test_google()
    pump(app, lambda: "google_test" not in window.busy)
    assert window.preflight.google
    assert window.ask_btn.isEnabled()
    assert not window.start_btn.isEnabled()
    monkeypatch.setattr("compass.ui.LiveSession.run", lambda _: "Test interview question")
    window.test_audio()
    pump(app, lambda: "audio_test" not in window.busy)
    assert window.preflight.audio
    assert not window.start_btn.isEnabled()
    window.consent.setChecked(True)
    assert window.start_btn.isEnabled()
    window.audio_language.setCurrentText("multi")
    assert window.start_btn.isEnabled()
    assert window.start_btn.text() == "Start coach"
    assert window.preflight.audio is None


def test_no_speech_does_not_pass_preflight(window, app, monkeypatch):
    seed(window)
    monkeypatch.setattr("compass.ui.LiveSession.run", lambda _: "")
    window.test_audio()
    pump(app, lambda: "audio_test" not in window.busy)
    assert window.preflight.audio is None
    assert "No speech recognized" in window.audio_status.text()
    # Optional audio test failure does not lock out starting the live coach session.
    assert window.start_btn.isEnabled()


def test_google_stale_success_ignored(window):
    seed(window)
    sig = window.config().google_signature()
    window.google_key.setText("new-key")
    window.on_done("google_test", (sig, "Ready"))
    assert window.preflight.google is None


def test_manual_question_context_and_streaming(window, app, monkeypatch):
    seed(window)
    window.preflight.google = window.config().google_signature()
    window.update_ready()
    seen = []
    def generate(config, prompt, on_text, cancel, screenshot=None, **kwargs):
        seen.append(json.loads(prompt[0]))
        on_text("## Suggested answer\nI use Python.")
        return "## Suggested answer\nI use Python."
    monkeypatch.setattr("compass.ui.stream_google", generate)
    window.question.setPlainText("Tell me about your skills")
    window.ask()
    pump(app, lambda: "answer" not in window.busy)
    assert "I use Python" in window.answer_view.toPlainText()
    assert seen[0]["candidate_resume_and_notes"] == "Candidate has Python experience."
    assert window.answers[0][0] == "Tell me about your skills"
    assert not window.session


def test_settings_never_save_plaintext_keys_or_resume(window):
    seed(window)
    window.save_settings()
    data = window.config_path.read_text()
    assert "g-key" not in data and "d-key" not in data
    assert "Candidate has Python" not in data
    assert "encrypted_keys" not in data
    assert "google_model" in data


def test_capture_applies_after_topmost_toggle(window, app, monkeypatch):
    calls = []
    monkeypatch.setattr("compass.ui.set_capture_protection", lambda hwnd, enabled: (calls.append((hwnd, enabled)) or (True, "OK")))
    window.protection.setChecked(False)
    app.processEvents()
    assert calls and calls[-1][1] is False
    window.protection.setChecked(True)
    window.on_top.setChecked(True)
    app.processEvents()
    assert calls[-1][1] is True


def test_capture_protects_app_dialogs(window, app, monkeypatch):
    from PySide6.QtWidgets import QDialog
    calls = []
    monkeypatch.setattr("compass.ui.set_capture_protection", lambda hwnd, enabled: (calls.append((hwnd, enabled)) or (True, "OK")))
    dialog = QDialog(window)
    dialog.show()
    app.processEvents()
    assert (int(dialog.winId()), True) in calls
    dialog.close()


def test_cancellation_prevents_stale_answer_overwrite(window):
    seed(window)
    window.answer_epoch = 1
    window.cancel_answer()
    window.on_event("answer_chunk", (1, "obsolete"))
    window.on_done("answer", (1, "old question", "obsolete"))
    assert "obsolete" not in window.answer_view.toPlainText()
    assert not window.answers


def test_auto_turns_merge_and_wait_while_busy(window):
    seed(window)
    window.session = object()
    window.auto.setChecked(True)
    window.on_event("utterance", "Tell me")
    window.on_event("speaking", "")
    assert not window.timer.isActive()
    window.on_event("utterance", "about yourself?")
    assert window.pending_auto == "Tell me about yourself?"
    window.busy.add("answer")
    window.auto_answer()
    assert window.pending_auto == "Tell me about yourself?"
    window.busy.clear()
    window.session = None


def test_start_stop_session_releases_controls(window, app, monkeypatch):
    import threading
    from compass.audio import LiveSession
    seed(window)
    config = window.config()
    window.preflight.google = config.google_signature()
    window.preflight.audio = config.audio_signature(DEVICE)
    window.consent.setChecked(True)
    def run(session):
        session.emit("status", "Listening")
        session.stop_event.wait(2)
        return ""
    monkeypatch.setattr(LiveSession, "run", run)
    window.update_ready()
    assert window.start_btn.isEnabled()
    window.start_session()
    assert window.session
    assert not window.devices.isEnabled()
    window.stop_session()
    pump(app, lambda: window.session is None)
    assert window.devices.isEnabled()
    assert window.start_btn.isEnabled()


def test_stop_does_not_start_another_auto_answer_from_flushed_audio(window):
    seed(window)
    window.auto.setChecked(True)
    window.stopping = True
    window.session = object()
    window.on_event("utterance", "A final trailing sentence")
    assert not window.timer.isActive()
    assert not window.pending_auto
    window.session = None


def test_one_audio_test_then_reuse_for_start_stop(window, app, monkeypatch):
    seed(window)
    calls = []
    def run(session):
        calls.append(session.duration)
        session.stop_event.wait(2)
        return ''
    monkeypatch.setattr('compass.ui.LiveSession.run', run)
    assert window.preflight.google is None  # no mandatory separate Google test
    assert window.preflight.audio is None   # no mandatory preflight audio test
    window.start_session()
    pump(app, lambda: window.session is not None and calls == [None])
    assert calls == [None]
    window.stop_session()
    pump(app, lambda: window.session is None)
    window.start_session()
    pump(app, lambda: calls == [None, None])
    window.stop_session()
    pump(app, lambda: window.session is None)


def test_start_interview_directly_without_context_or_test_and_auto_answers(window, app, monkeypatch):
    window.google_key.setText("g-key")
    window.deepgram_key.setText("d-key")
    window.on_done("devices", [DEVICE.copy()])
    # No resume, no job description, no audio test run — Start coach is enabled immediately.
    assert window.resume.toPlainText() == ""
    assert window.job.toPlainText() == ""
    assert window.start_btn.isEnabled()
    assert window.start_btn.text() == "Start coach"
    assert window.auto.isChecked()

    answered = []
    def fake_stream(_config, prompt, on_text, *_args, **_kwargs):
        q = json.loads(prompt[1])["latest_question"]
        reply = f"Answer for: {q}"
        on_text(reply)
        answered.append(q)
        return reply

    def fake_run(session):
        session.emit("status", "Listening · Speakers (loopback)")
        session.stop_event.wait(4)
        return ""

    monkeypatch.setattr("compass.ui.stream_google", fake_stream)
    monkeypatch.setattr("compass.ui.LiveSession.run", fake_run)

    window.start_session()
    pump(app, lambda: window.session is not None)
    # First arriving question auto-answers without any prior audio test.
    window.on_event("utterance", "Tell me about your debugging workflow?")
    pump(app, lambda: len(answered) == 1)
    # Second distinct question arriving even without SpeechStarted also auto-answers.
    window.on_event("utterance", "How do you handle tight production deadlines?")
    pump(app, lambda: len(answered) == 2)
    assert answered == [
        "Tell me about your debugging workflow?",
        "How do you handle tight production deadlines?",
    ]
    window.stop_session()
    pump(app, lambda: window.session is None)


def test_opacity_font_persist_and_focus_expands_answer(window, app):
    window.opacity.setValue(65)
    assert abs(window.windowOpacity() - 0.65) < .01
    window.answer_font.setValue(28)
    window.save_settings()
    stored = json.loads(window.config_path.read_text())
    assert stored['opacity'] == 65 and stored['answer_font'] == 28
    window.go(2)
    app.processEvents()
    width = window.answer_view.width()
    window.toggle_answer_focus()
    app.processEvents()
    assert not window.transcript_panel.isVisible()
    assert window.answer_view.width() > width


def test_screenshot_capture_restores_window_and_sends_png(window, app, monkeypatch):
    from PySide6.QtGui import QPixmap, QColor
    seed(window)
    sent = []
    monkeypatch.setattr(window, 'generate', lambda question, screenshot=None: sent.append((question, screenshot)))
    class Screen:
        def grabWindow(self, handle):
            assert handle == 0
            image = QPixmap(300, 200)
            image.fill(QColor('white'))
            return image
    window.capturing = True
    window.hide()
    window.finish_capture(Screen())
    assert window.isVisible() and not window.capturing
    assert sent[0][1].startswith(b'\x89PNG')
    assert 'job description and my resume' in sent[0][0]


def test_failed_screenshot_restores_window(window, monkeypatch):
    from PySide6.QtGui import QPixmap
    class Screen:
        def grabWindow(self, _): return QPixmap()
    monkeypatch.setattr(window, 'generate', lambda *_a, **_k: pytest.fail('Should not send blank capture'))
    window.hide()
    window.capturing = True
    window.finish_capture(Screen())
    assert window.isVisible() and not window.capturing
    assert 'could not be captured' in window.footer.text()


def test_microphone_devices_never_shown(window):
    window.on_done('devices', [dict(DEVICE, loopback=False), DEVICE])
    assert window.devices.count() == 1
    assert window.devices.currentData()['loopback']


def test_started_coach_does_not_retest_after_error(window, monkeypatch):
    seed(window)
    window.consent.setChecked(True)
    window.coach_started = True
    window.on_failed('session', 'Connection failed')
    monkeypatch.setattr(window, 'test_audio', lambda **kw: pytest.fail('Repeated test'))
    monkeypatch.setattr(window, 'launch', lambda *args: None)
    window.start_session()
    assert window.session is not None
    assert window.start_btn.text() == 'Start coach'
    window.session = None


def test_layout_modes_and_small_window(window, app):
    from PySide6.QtCore import Qt
    window.go(2)
    window.resize(720, 650)
    pump(app, lambda: window.coach_splitter.orientation() == Qt.Orientation.Vertical)
    assert window.width() == 720
    assert window.sidebar.isHidden()
    assert window.coach_splitter.orientation() == Qt.Orientation.Vertical
    window.layout_mode.setCurrentIndex(1)
    assert window.coach_splitter.orientation() == Qt.Orientation.Horizontal
    window.layout_mode.setCurrentIndex(2)
    assert window.coach_splitter.orientation() == Qt.Orientation.Vertical
    assert window.transcript_panel.maximumWidth() > 310


def test_speculative_final_match_keeps_one_answer(window, app, monkeypatch):
    import threading
    seed(window)
    window.session = object()
    window.audio_stamps['last_speech'] = 0
    window.hypothesis_at = 0
    window.hypothesis = 'How do you test software?'
    calls = []
    def stream(config, prompt, on_text, cancel, **kwargs):
        calls.append(prompt)
        on_text('I test incrementally.')
        return 'I test incrementally.'
    monkeypatch.setattr('compass.ui.stream_google', stream)
    window.maybe_speculate()
    pump(app, lambda: 'answer' not in window.busy)
    assert not window.answers  # unconfirmed speculation is not committed
    window.on_event('utterance', 'How do you test software?')
    window.on_event('utterance', 'How do you test software?')
    assert len(calls) == len(window.answers) == 1
    window.session = None


def test_cancelled_worker_cannot_release_new_slot(window, app, monkeypatch):
    import threading
    seed(window)
    window.session = object()
    window.audio_stamps['last_speech'] = 0
    window.hypothesis_at = 0
    window.hypothesis = 'How do you test software?'
    release = threading.Event()
    calls = []
    def stream(config, prompt, on_text, cancel, **kwargs):
        calls.append(prompt)
        if len(calls) == 1:
            release.wait(2)  # deliberately ignores cancellation to test stale worker isolation
            on_text('Obsolete')
            return 'Obsolete'
        on_text('Corrected answer')
        return 'Corrected answer'
    monkeypatch.setattr('compass.ui.stream_google', stream)
    window.maybe_speculate()
    pump(app, lambda: len(calls) == 1)
    old_epoch = window.answer_epoch
    window.on_event('utterance', 'How do you test software without specifications?')
    assert 'answer' not in window.busy  # slot freed before old worker exits
    window.auto_answer()
    pump(app, lambda: len(window.answers) == 1)
    release.set()
    window.on_failed(f'answer:{old_epoch}', 'late error')
    app.processEvents()
    assert window.answers[0][1] == 'Corrected answer'
    assert window.latency.speculative_cancelled == 1
    assert 'Obsolete' not in window.answer_view.toPlainText()
    window.session = None


def test_fast_skips_smalltalk_and_cancel_suppresses_final(window, monkeypatch):
    seed(window)
    window.session = object()
    window.pending_auto = 'Thanks for your time.'
    window.auto_answer()
    assert 'Skipped' in window.skip_status.text()
    window.cancel_answer()
    window.on_event('utterance', 'How do you test software?')
    assert not window.timer.isActive()
    assert not window.pending_auto
    window.session = None


def test_first_render_is_recorded_after_paint(window, app, monkeypatch):
    seed(window)
    window.go(2)
    def stream(config, prompt, on_text, cancel, **kwargs):
        kwargs['timing']('request_sent')
        kwargs['timing']('first_response_byte')
        on_text('A direct opening.')
        kwargs['timing']('answer_complete')
        return 'A direct opening.'
    monkeypatch.setattr('compass.ui.stream_google', stream)
    window.question.setPlainText('How do you test software?')
    window.ask()
    pump(app, lambda: window.turn_timing and 'first_render' in window.turn_timing.stamps)
    assert 'Time to first words:' in window.latency_status.text()
    assert window.latency.report()['rolling']['count'] == 1


def test_ui_dual_gemini_chatgpt_fallback(window, app, monkeypatch):
    from compass.core import GenerationError
    seed(window)
    # Configure BOTH Gemini API key and OpenAI API key simultaneously.
    window.google_key.setText("g-secret-1")
    window.openai_key.setText("sk-openai-secret-2")
    window.update_ready()
    assert "Dual AI fallback active" in window.dual_ai_status.text()
    assert len(window.fallback_configs()) == 1
    assert window.fallback_configs()[0].provider == "openai_api"

    seen_providers = []
    def fail_gemini(config, prompt, on_text, cancel, **kwargs):
        seen_providers.append(config.provider)
        raise GenerationError("Google AI: HTTP 429.", "http_429", True)

    def ok_openai(config, prompt, on_text, cancel, **kwargs):
        seen_providers.append(config.provider)
        on_text("Recovered answer from OpenAI.")
        return "Recovered answer from OpenAI."

    monkeypatch.setattr("compass.ui.stream_google", fail_gemini)
    monkeypatch.setattr("compass.ui.stream_openai", ok_openai)
    window.question.setPlainText("Tell me about your architecture?")
    window.ask()
    pump(app, lambda: "answer" not in window.busy)
    assert seen_providers == ["gemini_api", "openai_api"]
    assert window.answers[-1][1] == "Recovered answer from OpenAI."


def test_speaking_noise_and_mic_utterance_fallback(window, app, monkeypatch):
    seed(window)
    answered = []
    def ok_stream(config, prompt, on_text, cancel, **kwargs):
        q = json.loads(prompt[1])["latest_question"]
        answered.append(q)
        on_text("Direct answer")
        return "Direct answer"

    monkeypatch.setattr("compass.ui.stream_google", ok_stream)
    window.session = object()
    window._last_system_speech_at = 0.0
    # When system audio is silent, a clear question picked up by mic_utterance auto-answers.
    window.on_event("mic_utterance", "Great, tell me about your experience with Python.")
    # A stray VAD 'speaking' blip must NOT cancel the armed auto-answer timer.
    window.on_event("speaking", "")
    assert window.timer.isActive()
    pump(app, lambda: len(answered) == 1)
    assert answered == ["Great, tell me about your experience with Python."]
    # Once system audio is active, mic_utterance (user's own answer) is ignored.
    window.on_event("final", "Interviewer speaking on system audio")
    window.on_event("mic_utterance", "What did I build next?")
    assert not window.pending_auto
    window.session = None

