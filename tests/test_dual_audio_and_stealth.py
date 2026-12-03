"""Tests for simultaneous System + Microphone capture, 1-test dual approval,
and Ghostly-inspired Stealth HUD, 8-edge resizing, and global hotkey parsing.
"""
from __future__ import annotations

import json
import os
import time

import pytest
from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtWidgets import QApplication

from compass.audio import ContinuousSession, DualAudioSession, LiveSession
from compass.core import ApiConfig, Preflight
from compass.hotkeys import MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, parse_win32_hotkey
from compass.overlay import OVERLAY_SIZE_PRESETS

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

CFG = ApiConfig("g-key", "gemini-2.5-flash-lite", "dg-key", "nova-3", "en")
SYS_DEV = {"index": 1, "name": "Speakers (Loopback)", "rate": 48000, "channels": 2, "loopback": True, "default": True}
MIC_DEV = {"index": 2, "name": "USB Studio Mic", "rate": 48000, "channels": 1, "loopback": False, "default": True}


def _wait_until(app, predicate, timeout=4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


# ---------------- DualAudioSession & Preflight Approval ----------------


def test_dual_audio_session_approves_when_only_mic_speaks(monkeypatch):
    seen_sources = []
    events = []

    def fake_run(self):
        seen_sources.append((self.source, self.device["name"]))
        if self.source == "system":
            self.emit("level", 4)
            return ""
        self.emit("level", 65)
        self.emit("interim", "testing mic")
        return "Hello from my microphone"

    monkeypatch.setattr(LiveSession, "run", fake_run)
    sess = DualAudioSession(CFG, SYS_DEV, MIC_DEV, lambda k, v: events.append((k, v)), duration=4)
    text = sess.run()
    assert set(seen_sources) == {("system", "Speakers (Loopback)"), ("microphone", "USB Studio Mic")}
    assert "Hello from my microphone" in text
    assert "both system & mic approved" in text
    assert ("level", 4) in events
    assert ("mic_level", 65) in events
    assert ("mic_interim", "testing mic") in events


def test_dual_audio_session_approves_when_only_system_speaks(monkeypatch):
    def fake_run(self):
        return "Tell me about your background" if self.source == "system" else ""

    monkeypatch.setattr(LiveSession, "run", fake_run)
    sess = DualAudioSession(CFG, SYS_DEV, MIC_DEV, lambda *_: None, duration=4)
    text = sess.run()
    assert "Tell me about your background" in text
    assert "both system & mic approved" in text


def test_dual_audio_session_captures_both_together(monkeypatch):
    def fake_run(self):
        return "What is your architecture?" if self.source == "system" else "We built a modular copilot."

    monkeypatch.setattr(LiveSession, "run", fake_run)
    sess = DualAudioSession(CFG, SYS_DEV, MIC_DEV, lambda *_: None, duration=4)
    text = sess.run()
    assert "What is your architecture?" in text
    assert "We built a modular copilot." in text


def test_preflight_one_test_approves_both_inputs():
    pf = Preflight()
    assert not pf.is_audio_approved(CFG, SYS_DEV, MIC_DEV)
    pf.approve_audio(CFG, SYS_DEV, MIC_DEV)
    # Approved for both together, system alone, or mic alone!
    assert pf.is_audio_approved(CFG, SYS_DEV, MIC_DEV)
    assert pf.is_audio_approved(CFG, SYS_DEV)
    assert pf.is_audio_approved(CFG, MIC_DEV)
    # Changing Deepgram credentials invalidates approval
    other_cfg = ApiConfig("g-key", "gemini-2.5-flash-lite", "new-dg-key", "nova-3", "en")
    assert not pf.is_audio_approved(other_cfg, SYS_DEV, MIC_DEV)


def test_continuous_session_runs_system_and_mic_concurrently(monkeypatch):
    started = []
    events = []

    def fake_run(self):
        started.append(self.source)
        if self.source == "microphone":
            self.emit("level", 55)
            self.emit("final", "My own voice")
        else:
            self.emit("level", 42)
            self.emit("final", "Interviewer question")
        self.stop_event.wait(0.2)
        return ""

    monkeypatch.setattr(LiveSession, "run", fake_run)
    cs = ContinuousSession(CFG, SYS_DEV, lambda k, v: events.append((k, v)), mic_device=MIC_DEV)
    import threading
    t = threading.Thread(target=cs.run, daemon=True)
    t.start()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and len(started) < 2:
        time.sleep(0.02)
    cs.stop()
    t.join(timeout=2.0)
    assert set(started) == {"system", "microphone"}
    assert ("final", "Interviewer question") in events
    assert ("mic_final", "My own voice") in events
    assert ("mic_level", 55) in events


# ---------------- Global Hotkey Parsing ----------------


def test_parse_win32_hotkey():
    assert parse_win32_hotkey("Ctrl+B") == (MOD_NOREPEAT | MOD_CONTROL, ord("B"))
    assert parse_win32_hotkey("Ctrl+Shift+S") == (MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT, ord("S"))
    assert parse_win32_hotkey("Ctrl+Alt+Up") == (MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, 0x26)
    assert parse_win32_hotkey("Ctrl+Alt+M") == (MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, ord("M"))
    assert parse_win32_hotkey("") is None
    assert parse_win32_hotkey("Ctrl+UnknownKey") is None


# ---------------- UI: Dual Audio Testing & Ghostly Stealth HUD ----------------


def test_ui_dual_audio_one_test_approves_both_and_speaker_labels(monkeypatch, tmp_path):
    from compass import ui

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(ui.MainWindow, "refresh_devices", lambda self: None)

    app = QApplication.instance() or QApplication([])
    w = ui.MainWindow(app)
    try:
        # Device discovery separates system loopback into devices and mic into mic_devices
        w.on_done("devices", [SYS_DEV, MIC_DEV])
        assert w.devices.count() == 1
        assert w.devices.currentData()["loopback"] is True
        assert w.mic_devices.count() == 2  # None + MIC_DEV
        assert w.active_mic_device() == MIC_DEV

        w.google_key.setText("g-key")
        w.deepgram_key.setText("dg-key")
        w.resume.setPlainText("Aces Intelligence lead engineer.")
        w.job.setPlainText("AI Systems Architect.")
        w.consent.setChecked(True)

        # Mock LiveSession.run: ONLY microphone speaks during the 4-second dual test
        def fake_run(self):
            if self.source == "microphone":
                self.emit("level", 72)
                return "Mic check one two"
            self.emit("level", 0)
            return ""

        monkeypatch.setattr(LiveSession, "run", fake_run)
        w.test_audio()
        assert _wait_until(app, lambda: "audio_test" not in w.busy and w.preflight.is_audio_approved(w.config(), SYS_DEV, MIC_DEV))
        assert "system + mic approved" in w.audio_status.text()
        assert w.start_btn.text() == "Start coach"
        assert w.start_btn.isEnabled()

        # Toggling dual_audio off still keeps system audio approved without another test
        w.dual_audio.setChecked(False)
        assert w.start_btn.text() == "Start coach"
        w.dual_audio.setChecked(True)
        assert w.start_btn.text() == "Start coach"

        # Dual transcript speaker labeling
        w.on_event("final", "How do you scale LLM inference?")
        w.on_event("mic_final", "We use pooled streaming and bounded fallbacks.")
        assert any("Interviewer: How do you scale LLM inference?" in line for line in w.transcript)
        assert any("You: We use pooled streaming and bounded fallbacks." in line for line in w.transcript)

        # Partnership mode uses Partner: label
        w.set_session_mode("partnership")
        w.on_event("final", "What SLA can Aces Intelligence commit to?")
        assert any("Partner: What SLA can Aces Intelligence commit to?" in line for line in w.transcript)
    finally:
        w.closed = True
        w.close()


def test_ui_ghostly_stealth_resizing_presets_and_hide(monkeypatch, tmp_path):
    from compass import ui

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(ui.MainWindow, "refresh_devices", lambda self: None)

    app = QApplication.instance() or QApplication([])
    w = ui.MainWindow(app)
    try:
        w.set_shell("Overlay")
        app.processEvents()
        o = w.overlay

        # 1. Exact toolbar height preserved + flexible minimum size
        assert o.toolbar.height() == 54
        assert w.minimumWidth() == 460 and w.minimumHeight() == 220

        # 2. 8-edge hit testing across all borders & corners
        w.resize(700, 480)
        app.processEvents()
        assert o._hit_edges(QPointF(2, 2)) == (Qt.Edge.LeftEdge | Qt.Edge.TopEdge)
        assert o._hit_edges(QPointF(o.width() - 2, o.height() - 2)) == (Qt.Edge.RightEdge | Qt.Edge.BottomEdge)
        assert o._hit_edges(QPointF(2, o.height() / 2)) == Qt.Edge.LeftEdge
        assert o._hit_edges(QPointF(o.width() / 2, o.height() - 2)) == Qt.Edge.BottomEdge
        assert o._hit_edges(QPointF(o.width() / 2, o.height() / 2)) == Qt.Edge(0)

        # Manual resize fallback works smoothly
        o._resize_edges = Qt.Edge.RightEdge | Qt.Edge.BottomEdge
        o._resize_origin = QPoint(100, 100)
        o._resize_geom = QRect(w.x(), w.y(), 700, 480)
        o._apply_manual_resize(QPoint(160, 140))
        assert w.width() == 760 and w.height() == 520
        o._resize_edges = Qt.Edge(0)

        # 3. Quick size presets & snap
        o.apply_size_preset("Small")
        assert (w.width(), w.height()) == OVERLAY_SIZE_PRESETS["Small"]
        o.snap_to("Top-Right")
        o.apply_size_preset("Medium")
        assert (w.width(), w.height()) == OVERLAY_SIZE_PRESETS["Medium"]

        # 4. Ghostly Ctrl+B zero-opacity hide & restore
        w.opacity.setValue(80)
        assert abs(w.windowOpacity() - 0.80) < 0.02
        w.toggle_stealth_visibility()
        assert w.stealth_hidden is True
        assert w.windowOpacity() == 0.0
        w.toggle_stealth_visibility()
        assert w.stealth_hidden is False
        assert abs(w.windowOpacity() - 0.80) < 0.02

        # 5. Inline opacity slider & mode toggle & Ghost click-through badge
        o.opacity_slider.setValue(60)
        assert w.opacity.value() == 60
        o.toggle_session_mode()
        assert w.session_mode == "partnership"
        assert o.mode_toggle.text() == "Partner"
        w.set_click_through_mode(True)
        assert w.click_through is True
        assert "Ghost" in o.stealth_badge.text()

        # 6. Window nudging (Ctrl+Alt+Arrows)
        w.move(0, 0)
        w.nudge_window(20, 20)
        assert w.x() == 20 and w.y() == 20

        # 7. Settings persistence of dual_audio, hide_taskbar, global_hotkeys
        w.dual_audio.setChecked(False)
        w.hide_taskbar.setChecked(False)
        w.global_hotkeys_enabled.setChecked(False)
        w.save_settings()
        saved = json.loads(w.config_path.read_text(encoding="utf-8"))
        assert saved["dual_audio"] is False
        assert saved["hide_taskbar"] is False
        assert saved["global_hotkeys"] is False
    finally:
        w.closed = True
        w.close()


def test_ui_audio_test_reentry_and_close_safety(monkeypatch, tmp_path):
    import threading
    from compass import ui

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(ui.MainWindow, "refresh_devices", lambda self: None)

    app = QApplication.instance() or QApplication([])
    w = ui.MainWindow(app)
    gate = threading.Event()
    calls = []
    try:
        w.on_done("devices", [SYS_DEV, MIC_DEV])
        w.deepgram_key.setText("dg-key")

        def blocking_run(self):
            calls.append(self.source)
            gate.wait(2.0)
            return "Audio check passed" if self.source == "system" else ""

        monkeypatch.setattr(LiveSession, "run", blocking_run)
        w.test_audio()
        first_session = w.test_session
        # Re-invoking test_audio while already running must not overwrite test_session.
        w.test_audio()
        assert w.test_session is first_session

        # Out-of-range meter values clamp cleanly.
        w.on_event("test_level", 140)
        w.on_event("test_mic_level", -10)
        assert w.test_meter.value() == 100
        assert w.mic_test_meter.value() == 0

        # Closing while audio test is active must not raise on late worker events.
        w.closed = True
        w._emit_event("test_level", 50)
        w.on_event("test_level", 25)
        assert w.test_meter.value() == 100
    finally:
        gate.set()
        w.closed = True
        w.close()

