import json
import queue
import struct
import threading
from urllib.parse import parse_qs, urlparse

import pytest
import websocket

from compass.audio import AudioCapture, LiveSession, deepgram_url, level
from compass.core import ApiConfig, CoachError


CONFIG = ApiConfig("g", "gemini-test", "d", "nova-3", "multi")
DEVICE = {"index": 1, "name": "Speakers", "rate": 48000, "channels": 2, "loopback": True}


def test_audio_format_and_auth_not_in_url():
    params = parse_qs(urlparse(deepgram_url(CONFIG, DEVICE)).query)
    assert params["encoding"] == ["linear16"]
    assert params["sample_rate"] == ["48000"]
    assert params["channels"] == ["2"]
    assert params["language"] == ["multi"]
    assert "key" not in params
    assert level(bytes(20)) == 0
    assert level(struct.pack("<4h", 10000, -10000, 10000, -10000)) > 0


class FakeSocket:
    def __init__(self, disconnect=False):
        self.events = queue.Queue()
        self.sent = []
        self.closed = False
        self.disconnect = disconnect

    def settimeout(self, _):
        pass

    def send(self, payload):
        self.sent.append(json.loads(payload)["type"])
        if self.sent[-1] == "Finalize":
            self.events.put(json.dumps({"type": "Results", "is_final": True, "from_finalize": True, "start": 0, "duration": 1,
                                       "channel": {"alternatives": [{"transcript": "Tell me about yourself?"}]}}))
        if self.sent[-1] == "CloseStream":
            self.events.put("")

    def send_binary(self, data):
        self.sent.append(data)

    def recv(self):
        if self.disconnect:
            return ""
        try:
            return self.events.get(timeout=0.05)
        except queue.Empty:
            raise websocket.WebSocketTimeoutException()

    def close(self, **_):
        self.closed = True


class FakeCapture:
    last = None

    def __init__(self, device):
        self.buffer = queue.Queue()
        self.buffer.put(bytes(64))
        self.failed = threading.Event()
        self.closed = False
        FakeCapture.last = self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True


def test_stream_uses_binary_audio_flushes_and_cleans_up(monkeypatch):
    socket = FakeSocket()
    calls = []
    def connect(url, **kwargs):
        calls.append(kwargs)
        return socket
    monkeypatch.setattr("compass.audio.websocket.create_connection", connect)
    monkeypatch.setattr("compass.audio.AudioCapture", FakeCapture)
    events = []
    session = LiveSession(CONFIG, DEVICE, lambda k, v: events.append((k, v)), duration=0.01)
    assert session.run() == "Tell me about yourself?"
    assert any(isinstance(v, bytes) for v in socket.sent)
    assert socket.sent[-2:] == ["Finalize", "CloseStream"]
    assert ("final", "Tell me about yourself?") in events
    assert socket.closed and FakeCapture.last.closed
    assert calls[0]["header"] == ["Authorization: Token d"]


def test_disconnect_is_failure_not_false_success(monkeypatch):
    socket = FakeSocket(disconnect=True)
    monkeypatch.setattr("compass.audio.websocket.create_connection", lambda *_a, **_k: socket)
    monkeypatch.setattr("compass.audio.AudioCapture", FakeCapture)
    session = LiveSession(CONFIG, DEVICE, lambda *_: None, duration=0.01)
    with pytest.raises(CoachError, match="disconnected"):
        session.run()
    assert socket.closed


def test_http_handshake_error_omits_sensitive_headers(monkeypatch):
    def fail(*_a, **_k):
        raise websocket.WebSocketBadStatusException("secret response", status_code=401)
    monkeypatch.setattr("compass.audio.websocket.create_connection", fail)
    with pytest.raises(CoachError, match="HTTP 401") as caught:
        LiveSession(CONFIG, DEVICE, lambda *_: None).run()
    assert "secret response" not in str(caught.value)


def test_audio_callback_signals_loss_instead_of_silently_dropping():
    capture = AudioCapture.__new__(AudioCapture)
    capture.buffer = queue.Queue(maxsize=1)
    capture.failed = threading.Event()
    capture.pa = type("PA", (), {"paContinue": 0})
    capture.callback(bytes(8), 4, {}, 0)
    capture.callback(bytes(8), 4, {}, 0)
    assert capture.failed.is_set()


def test_microphone_rejected_before_network(monkeypatch):
    monkeypatch.setattr('compass.audio.websocket.create_connection', lambda *_a, **_k: pytest.fail('Must reject before connecting'))
    with pytest.raises(CoachError, match='system audio only'):
        LiveSession(CONFIG, dict(DEVICE, loopback=False), lambda *_: None).run()


def test_continuous_reconnect_preserves_stop(monkeypatch):
    from compass.audio import ContinuousSession, LiveSession
    calls = []
    statuses = []
    session = ContinuousSession(None, {}, lambda kind, value: statuses.append((kind, value)))
    class Stop:
        stopped = False
        def is_set(self): return self.stopped
        def set(self): self.stopped = True
        def wait(self, delay): return self.stopped
    session.stop_event = Stop()
    def run(inner):
        calls.append(inner.duration)
        if len(calls) == 1:
            raise OSError('Temporary disconnect')
        session.stop()
    monkeypatch.setattr(LiveSession, 'run', run)
    session.run()
    assert calls == [None, None]
    assert any('reconnecting' in value for kind, value in statuses)


def test_continuous_auth_error_stops_without_test(monkeypatch):
    import pytest
    from compass.audio import ContinuousSession, LiveSession
    from compass.core import CoachError
    def run(inner): raise CoachError('Deepgram connection rejected (HTTP 401).')
    monkeypatch.setattr(LiveSession, 'run', run)
    with pytest.raises(CoachError):
        ContinuousSession(None, {}, lambda *_: None).run()


def _make_strict_portaudio(devices, host_apis=None, default_loopback=1, default_mic=2, default_wasapi_mic=None, stop_raises=False):
    """Fake PyAudioWPatch module that enforces PortAudio/WASAPI single-thread invariants.

    Raises AssertionError if:
    - More than one PyAudio instance is initialized concurrently
    - Any PortAudio control call runs on a different OS thread than Pa_Initialize
    - terminate() is called while any stream is still open
    """
    state = {
        "init_count": 0,
        "terminate_count": 0,
        "active_instances": 0,
        "owner_thread": None,
        "open_streams": set(),
        "max_concurrent_streams": 0,
        "threads_seen": set(),
        "violations": [],
    }

    def _record_thread(op):
        tid = threading.get_ident()
        state["threads_seen"].add(tid)
        if state["owner_thread"] is not None and tid != state["owner_thread"]:
            msg = f"PortAudio {op} called on thread {tid}, expected owner thread {state['owner_thread']}"
            state["violations"].append(msg)
            raise AssertionError(msg)
        return tid

    class FakeStream:
        def __init__(self, idx, callback):
            self.idx = idx
            self.callback = callback
            self.stopped = False
            self.closed = False
            self._feeder = threading.Thread(target=self._feed, daemon=True)
            self._feeder.start()

        def _feed(self):
            import time
            while not self.stopped and not self.closed:
                _, status = self.callback(bytes(64), 16, {}, 0)
                if status != 0:
                    break
                time.sleep(0.01)

        def is_stopped(self):
            return self.stopped

        def stop_stream(self):
            _record_thread("stop_stream")
            self.stopped = True
            if stop_raises:
                raise OSError("Simulated stop_stream error")

        def close(self):
            _record_thread("close")
            self.stopped = True
            self.closed = True
            state["open_streams"].discard(self)

    class FakePyAudio:
        def __init__(self):
            tid = _record_thread("PyAudio()")
            if state["active_instances"] > 0:
                msg = "Concurrent PyAudio() / Pa_Initialize() detected"
                state["violations"].append(msg)
                raise AssertionError(msg)
            state["owner_thread"] = tid
            state["active_instances"] += 1
            state["init_count"] += 1

        def get_default_wasapi_loopback(self):
            _record_thread("get_default_wasapi_loopback")
            return {"index": default_loopback}

        def get_default_input_device_info(self):
            _record_thread("get_default_input_device_info")
            return {"index": default_mic}

        def get_host_api_info_by_type(self, api_type):
            _record_thread("get_host_api_info_by_type")
            if host_apis is None:
                raise OSError("No host APIs")
            for api in host_apis:
                if api.get("type") == api_type:
                    return api
            raise OSError("Host API not found")

        def get_host_api_info_generator(self):
            _record_thread("get_host_api_info_generator")
            return iter(host_apis or [])

        def get_device_info_generator(self):
            _record_thread("get_device_info_generator")
            return iter(devices)

        def get_device_info_by_index(self, index):
            _record_thread("get_device_info_by_index")
            for d in devices:
                if d["index"] == index:
                    return d
            raise OSError("Invalid device index")

        def open(self, *, format, input, input_device_index, channels, rate, frames_per_buffer, stream_callback):
            _record_thread("open")
            stream = FakeStream(input_device_index, stream_callback)
            state["open_streams"].add(stream)
            state["max_concurrent_streams"] = max(state["max_concurrent_streams"], len(state["open_streams"]))
            return stream

        def terminate(self):
            _record_thread("terminate")
            if state["open_streams"]:
                msg = "Pa_Terminate() called while streams are still open"
                state["violations"].append(msg)
                raise AssertionError(msg)
            state["active_instances"] -= 1
            state["terminate_count"] += 1
            state["owner_thread"] = None

    pa_mod = type("FakePAModule", (), {
        "PyAudio": FakePyAudio,
        "paInt16": 8,
        "paContinue": 0,
        "paComplete": 1,
        "paAbort": 2,
        "paWASAPI": 13,
    })
    return pa_mod, state


def test_dual_audio_test_serializes_portaudio_on_single_host_thread(monkeypatch):
    from compass.audio import DualAudioSession, list_devices

    raw_devices = [
        {"index": 1, "name": "Speakers (Loopback)", "defaultSampleRate": 48000, "maxInputChannels": 2, "isLoopbackDevice": True, "hostApi": 2},
        {"index": 2, "name": "USB Mic", "defaultSampleRate": 48000, "maxInputChannels": 1, "isLoopbackDevice": False, "hostApi": 2},
    ]
    pa_mod, state = _make_strict_portaudio(raw_devices)
    monkeypatch.setattr("compass.audio.audio_module", lambda: pa_mod)
    monkeypatch.setattr("compass.audio.websocket.create_connection", lambda *_a, **_k: FakeSocket())

    sys_dev = {"index": 1, "name": "Speakers (Loopback)", "rate": 48000, "channels": 2, "loopback": True}
    mic_dev = {"index": 2, "name": "USB Mic", "rate": 48000, "channels": 1, "loopback": False}

    events = []
    sess = DualAudioSession(CONFIG, sys_dev, mic_dev, lambda k, v: events.append((k, v)), duration=0.08)
    text = sess.run()

    assert not state["violations"]
    assert state["init_count"] == 1
    assert state["terminate_count"] == 1
    assert state["active_instances"] == 0
    assert not state["open_streams"]
    assert state["max_concurrent_streams"] == 2
    assert len(state["threads_seen"]) == 1
    assert "Tell me about yourself?" in text


def test_list_devices_prefers_wasapi_mics_and_excludes_wdmks(monkeypatch):
    from compass.audio import list_all_devices

    host_apis = [
        {"index": 0, "type": 2, "name": "MME", "defaultInputDevice": 10},
        {"index": 1, "type": 1, "name": "Windows DirectSound", "defaultInputDevice": 11},
        {"index": 2, "type": 13, "name": "Windows WASAPI", "defaultInputDevice": 12},
        {"index": 3, "type": 11, "name": "Windows WDM-KS", "defaultInputDevice": 13},
    ]
    raw_devices = [
        {"index": 1, "name": "Speakers [Loopback]", "defaultSampleRate": 48000, "maxInputChannels": 2, "isLoopbackDevice": True, "hostApi": 2},
        {"index": 10, "name": "Mic (MME)", "defaultSampleRate": 44100, "maxInputChannels": 1, "isLoopbackDevice": False, "hostApi": 0},
        {"index": 11, "name": "Mic (DirectSound)", "defaultSampleRate": 44100, "maxInputChannels": 1, "isLoopbackDevice": False, "hostApi": 1},
        {"index": 12, "name": "Mic (WASAPI)", "defaultSampleRate": 48000, "maxInputChannels": 1, "isLoopbackDevice": False, "hostApi": 2},
        {"index": 13, "name": "Mic (WDM-KS)", "defaultSampleRate": 48000, "maxInputChannels": 1, "isLoopbackDevice": False, "hostApi": 3},
    ]
    pa_mod, state = _make_strict_portaudio(raw_devices, host_apis=host_apis, default_loopback=1, default_mic=10)
    monkeypatch.setattr("compass.audio.audio_module", lambda: pa_mod)

    devices = list_all_devices()
    assert state["init_count"] == 1
    assert state["terminate_count"] == 1
    assert [d["name"] for d in devices] == ["Speakers [Loopback]", "Mic (WASAPI)"]
    assert devices[0]["loopback"] is True and devices[0]["default"] is True
    assert devices[1]["loopback"] is False and devices[1]["default"] is True


def test_list_devices_while_stream_open_does_not_terminate_active_portaudio(monkeypatch):
    from compass.audio import list_devices

    raw_devices = [
        {"index": 1, "name": "Speakers (Loopback)", "defaultSampleRate": 48000, "maxInputChannels": 2, "isLoopbackDevice": True, "hostApi": 2},
    ]
    pa_mod, state = _make_strict_portaudio(raw_devices)
    monkeypatch.setattr("compass.audio.audio_module", lambda: pa_mod)

    sys_dev = {"index": 1, "name": "Speakers (Loopback)", "rate": 48000, "channels": 2, "loopback": True}
    with AudioCapture(sys_dev):
        found = list_devices("system")
        assert len(found) == 1
        assert state["init_count"] == 1
        assert state["terminate_count"] == 0
    assert state["terminate_count"] == 1
    assert not state["violations"]


def test_audio_capture_exit_is_idempotent_and_safe_when_stop_stream_fails(monkeypatch):
    raw_devices = [
        {"index": 1, "name": "Speakers (Loopback)", "defaultSampleRate": 48000, "maxInputChannels": 2, "isLoopbackDevice": True, "hostApi": 2},
    ]
    pa_mod, state = _make_strict_portaudio(raw_devices, stop_raises=True)
    monkeypatch.setattr("compass.audio.audio_module", lambda: pa_mod)

    sys_dev = {"index": 1, "name": "Speakers (Loopback)", "rate": 48000, "channels": 2, "loopback": True}
    cap = AudioCapture(sys_dev)
    with cap:
        assert cap.callback(bytes(8), 2, {}, 0) == (None, pa_mod.paContinue)
    # Calling __exit__ a second time must be a safe no-op and callback must return paComplete once closing.
    cap.__exit__(None, None, None)
    assert cap.callback(bytes(8), 2, {}, 0) == (None, pa_mod.paComplete)
    assert state["terminate_count"] == 1
    assert not state["open_streams"]
    assert not state["violations"]

