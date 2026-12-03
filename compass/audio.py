from __future__ import annotations

import json
import math
import queue
import struct
import sys
import threading
import time
from urllib.parse import urlencode

import websocket

from .turns import SPEEDS
from .core import ApiConfig, CoachError, Utterances


def audio_module():
    if sys.platform != "win32":
        raise CoachError("Live Windows audio is available on Windows. Manual questions work here.")
    try:
        import pyaudiowpatch as pa
        return pa
    except ImportError as exc:
        raise CoachError("Windows audio component missing. Run Setup.cmd again.") from exc


class _PortAudioHost:
    """Single-thread owner for all PortAudio / WASAPI control calls.

    PortAudio's Pa_Initialize, Pa_Terminate, Pa_OpenStream, Pa_StopStream,
    Pa_CloseStream, and device enumeration are NOT thread-safe, and Windows
    WASAPI ties COM initialization/teardown to the thread that called
    Pa_Initialize(). Running every PortAudio control call on one dedicated
    thread with a reference-counted shared PyAudio instance eliminates
    concurrent init/terminate races and cross-thread COM crashes during
    simultaneous System + Microphone testing and live capture.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._tasks: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._pa_mod = None
        self._instance = None
        self._active_streams = 0

    def _ensure_thread(self):
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._loop,
                    daemon=True,
                    name="portaudio-host",
                )
                self._thread.start()

    def _loop(self):
        while True:
            fn, done, box = self._tasks.get()
            try:
                box["value"] = fn()
            except BaseException as exc:
                box["error"] = exc
            finally:
                done.set()

    def call(self, fn):
        if threading.current_thread() is self._thread:
            return fn()
        self._ensure_thread()
        done = threading.Event()
        box: dict = {}
        self._tasks.put((fn, done, box))
        done.wait()
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _acquire_instance(self, pa):
        if self._instance is not None and self._pa_mod is not pa and self._active_streams == 0:
            self._terminate_instance()
        if self._instance is None:
            self._instance = pa.PyAudio()
            self._pa_mod = pa
        return self._instance

    def _terminate_instance(self):
        inst = self._instance
        self._instance = None
        self._pa_mod = None
        if inst is not None:
            try:
                inst.terminate()
            except Exception:
                pass

    def list_devices(self, pa, sources: tuple[str, ...]) -> list[dict]:
        def _work():
            if self._active_streams > 0 and self._instance is not None and self._pa_mod is pa:
                return _enumerate_devices(self._instance, pa, sources)
            # Re-initialize fresh when idle so newly plugged-in devices are discovered.
            self._terminate_instance()
            p = pa.PyAudio()
            try:
                return _enumerate_devices(p, pa, sources)
            finally:
                try:
                    p.terminate()
                except Exception:
                    pass

        return self.call(_work)

    def open_stream(self, pa, device: dict, callback):
        def _work():
            p = self._acquire_instance(pa)
            try:
                try:
                    actual = p.get_device_info_by_index(device["index"])
                except (OSError, ValueError, KeyError, IndexError) as exc:
                    raise CoachError("Audio devices changed. Refresh devices and restart the coach.") from exc
                if actual["name"] != device["name"]:
                    raise CoachError("Audio devices changed. Refresh devices and restart the coach.")
                try:
                    stream = p.open(
                        format=pa.paInt16,
                        input=True,
                        input_device_index=device["index"],
                        channels=device["channels"],
                        rate=device["rate"],
                        frames_per_buffer=max(256, int(device["rate"]) // 20),
                        stream_callback=callback,
                    )
                except OSError as exc:
                    raise CoachError(
                        f"Could not open audio device “{device['name']}”. Refresh devices or check Windows sound settings."
                    ) from exc
            except Exception:
                if self._active_streams == 0:
                    self._terminate_instance()
                raise
            self._active_streams += 1
            return p, stream

        return self.call(_work)

    def close_stream(self, stream):
        def _work():
            if stream is not None:
                try:
                    if not hasattr(stream, "is_stopped") or not stream.is_stopped():
                        stream.stop_stream()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            self._active_streams = max(0, self._active_streams - 1)
            if self._active_streams == 0:
                self._terminate_instance()

        self.call(_work)


_audio_host = _PortAudioHost()


def _enumerate_devices(p, pa, sources: tuple[str, ...]) -> list[dict]:
    try:
        default_loop = int(p.get_default_wasapi_loopback()["index"])
    except (OSError, ValueError, KeyError, AttributeError):
        default_loop = -1

    wasapi_api_index = None
    wasapi_default_mic = -1
    wdmks_api_indices: set[int] = set()
    pa_wasapi = getattr(pa, "paWASAPI", None)
    if pa_wasapi is not None and hasattr(p, "get_host_api_info_by_type"):
        try:
            wasapi_info = p.get_host_api_info_by_type(pa_wasapi)
            wasapi_api_index = int(wasapi_info["index"])
            wasapi_default_mic = int(wasapi_info.get("defaultInputDevice", -1))
        except (OSError, ValueError, KeyError, TypeError):
            wasapi_api_index = None
    if hasattr(p, "get_host_api_info_generator"):
        try:
            for api_info in p.get_host_api_info_generator():
                if "WDM-KS" in str(api_info.get("name", "")).upper():
                    wdmks_api_indices.add(int(api_info["index"]))
        except (OSError, ValueError, KeyError, TypeError):
            pass

    try:
        default_mic = int(p.get_default_input_device_info()["index"])
    except (OSError, ValueError, KeyError, AttributeError):
        default_mic = -1

    want_system = "system" in sources
    want_mic = "microphone" in sources
    system_devices: list[dict] = []
    all_mics: list[tuple[int | None, dict]] = []

    for info in p.get_device_info_generator():
        if int(info.get("maxInputChannels", 0)) < 1:
            continue
        loopback = bool(info.get("isLoopbackDevice"))
        if loopback:
            if not want_system:
                continue
            system_devices.append({
                "index": int(info["index"]),
                "name": info["name"],
                "rate": int(info["defaultSampleRate"]),
                "channels": min(2, int(info["maxInputChannels"])),
                "loopback": True,
                "default": int(info["index"]) == default_loop,
            })
        else:
            if not want_mic:
                continue
            host_api = info.get("hostApi")
            host_api_int = int(host_api) if host_api is not None else None
            all_mics.append((
                host_api_int,
                {
                    "index": int(info["index"]),
                    "name": info["name"],
                    "rate": int(info["defaultSampleRate"]),
                    "channels": min(2, int(info["maxInputChannels"])),
                    "loopback": False,
                    "default": False,
                },
            ))

    mic_devices: list[dict] = []
    if want_mic and all_mics:
        # Prefer WASAPI microphones so system loopback and mic share the same stable
        # Windows audio subsystem and avoid duplicate MME/DirectSound/WDM-KS entries.
        wasapi_mics = [d for api, d in all_mics if wasapi_api_index is not None and api == wasapi_api_index]
        if wasapi_mics:
            chosen_default = wasapi_default_mic if wasapi_default_mic >= 0 else default_mic
            for d in wasapi_mics:
                d["default"] = d["index"] == chosen_default
            mic_devices = wasapi_mics
        else:
            # Exclude WDM-KS kernel-streaming endpoints which frequently fail or crash in shared mode.
            safe_mics = [d for api, d in all_mics if api not in wdmks_api_indices]
            chosen = safe_mics or [d for _, d in all_mics]
            for d in chosen:
                d["default"] = d["index"] == default_mic
            mic_devices = chosen

    result = system_devices + mic_devices
    return sorted(result, key=lambda d: (not d["loopback"], not d["default"], d["name"]))


def list_devices(source="system") -> list[dict]:
    pa = audio_module()
    return _audio_host.list_devices(pa, (source,))


def list_microphones():
    return list_devices("microphone")


def list_all_devices() -> list[dict]:
    """Return both system loopback and microphone devices in a single PortAudio pass."""
    pa = audio_module()
    return _audio_host.list_devices(pa, ("system", "microphone"))


def deepgram_url(config: ApiConfig, device: dict) -> str:
    return "wss://api.deepgram.com/v1/listen?" + urlencode({
        "model": config.deepgram_model, "language": config.language,
        "encoding": "linear16", "sample_rate": device["rate"],
        "channels": device["channels"], "smart_format": "true",
        "interim_results": "true", "endpointing": SPEEDS[config.speed][0],
        "utterance_end_ms": 1000, "vad_events": "true",
    })


class AudioCapture:
    _closing: threading.Event | None = None

    def __init__(self, device: dict):
        self.device = device
        self.buffer: queue.Queue[bytes] = queue.Queue(maxsize=80)
        self.failed = threading.Event()
        self._closing = threading.Event()
        self._opened = False
        self.p = None
        self.stream = None
        self.pa = audio_module()

    def callback(self, data, _frames, _time_info, status):
        closing = self._closing
        if closing is not None and closing.is_set():
            return None, getattr(self.pa, "paComplete", 1)
        try:
            if status:
                self.failed.set()
            if data:
                self.buffer.put_nowait(data)
        except queue.Full:
            self.failed.set()
        except Exception:
            self.failed.set()
            return None, getattr(self.pa, "paAbort", 2)
        return None, self.pa.paContinue

    def __enter__(self):
        self._closing.clear()
        self.p, self.stream = _audio_host.open_stream(self.pa, self.device, self.callback)
        self._opened = True
        return self

    def __exit__(self, *_args):
        if self._closing is not None:
            self._closing.set()
        if not self._opened:
            return
        self._opened = False
        stream = self.stream
        self.stream = None
        self.p = None
        _audio_host.close_stream(stream)


def level(data: bytes) -> int:
    if not data or len(data) < 2:
        return 0
    count = len(data) // 2
    samples = struct.unpack(f"<{count}h", data[:count * 2])
    rms = math.sqrt(sum(v * v for v in samples) / max(1, len(samples)))
    return min(100, int(rms / 32768 * 500))


class LiveSession:
    """One PCM source, one authenticated WebSocket, bounded audio queue.

    Call run() on a worker thread. emit(kind, value) must be thread-safe.
    Test and live modes use this identical audio/transport path.
    """

    def __init__(self, config: ApiConfig, device: dict, emit, duration: float | None = None, *, source="system"):
        self.source = source
        self.config, self.device, self.emit = config, device, emit
        self.duration = duration
        self.stop_event = threading.Event()
        self.ws = None

    def stop(self):
        self.stop_event.set()

    def run(self) -> str:
        if self.source not in ("system", "microphone", "practice_microphone"):
            raise CoachError("Unknown audio source.")
        if self.source == "system" and not self.device.get("loopback"):
            raise CoachError("ACES Ally captures system audio only. Choose your meeting's speaker/headphone output.")
        if self.source in ("microphone", "practice_microphone") and self.device.get("loopback"):
            raise CoachError("Microphone capture requires a microphone, not system audio.")
        if not self.config.deepgram_key.strip():
            raise CoachError("Paste your Deepgram API key first.")
        parser = Utterances()
        committed: list[str] = []
        receiver_error: list[Exception] = []
        remote_closed = threading.Event()
        finished = threading.Event()
        closing = threading.Event()
        receiver = None

        def receive():
            last_text_at = 0.0
            try:
                while not finished.is_set():
                    try:
                        message = self.ws.recv()
                    except websocket.WebSocketTimeoutException:
                        if parser.pending and last_text_at and (time.monotonic() - last_text_at) >= 1.5:
                            flushed = parser.flush()
                            if flushed:
                                self.emit("utterance", flushed)
                        continue
                    if not message:
                        if not closing.is_set():
                            raise CoachError("Deepgram disconnected. Stop and restart the session.")
                        break
                    event = json.loads(message)
                    for flag, stage in (("is_final", "deepgram_final"), ("speech_final", "speech_final")):
                        if event.get(flag):
                            self.emit("timing", (stage, time.monotonic()))
                    if event.get("type") == "Error":
                        raise CoachError("Deepgram rejected the stream. Check model and audio settings.")
                    if event.get("type") == "SpeechStarted":
                        self.emit("speaking", "")
                    final, interim, utterance = parser.accept(event)
                    if final or interim:
                        last_text_at = time.monotonic()
                    if interim:
                        self.emit("hypothesis", " ".join(parser.pending + [interim]))
                    if final:
                        committed.append(final)
                        self.emit("final", final)
                    if interim:
                        self.emit("interim", interim)
                    if utterance:
                        self.emit("utterance", utterance)
            except Exception as exc:
                if not finished.is_set():
                    receiver_error.append(exc)
                    self.stop_event.set()
            finally:
                remote_closed.set()

        try:
            self.emit("status", "Connecting to Deepgram…")
            self.ws = websocket.create_connection(
                deepgram_url(self.config, self.device),
                header=[f"Authorization: Token {self.config.deepgram_key}"],
                timeout=10, enable_multithread=True,
            )
            self.ws.settimeout(1.5)
            receiver = threading.Thread(target=receive, daemon=True)
            receiver.start()
            with AudioCapture(self.device) as capture:
                start, last_audio, last_meter = time.monotonic(), time.monotonic(), 0.0
                self.emit("status", "Listening · " + self.device["name"])
                while not self.stop_event.is_set():
                    now = time.monotonic()
                    if self.duration is not None and now - start >= self.duration:
                        break
                    if capture.failed.is_set():
                        raise CoachError("Audio overflow or device error. Close heavy apps if this keeps happening.")
                    try:
                        chunk = capture.buffer.get(timeout=0.15)
                    except queue.Empty:
                        if now - last_audio > 3:
                            self.ws.send(json.dumps({"type": "KeepAlive"}))
                            last_audio = now
                        continue
                    if level(chunk) > 2:
                        self.emit("timing", ("last_speech", time.monotonic()))
                    self.ws.send_binary(chunk)
                    last_audio = now
                    if now - last_meter > 0.2:
                        self.emit("level", level(chunk))
                        last_meter = now
            # Stop hardware capture before draining Deepgram finals so PortAudio callbacks
            # halt immediately rather than piling up during up to 2.5s of network flush.
            closing.set()
            try:
                self.ws.send(json.dumps({"type": "Finalize"}))
                self.ws.send(json.dumps({"type": "CloseStream"}))
            except Exception:
                pass
            remote_closed.wait(2.5)
            if receiver_error:
                raise receiver_error[0]
            return " ".join(committed)
        except websocket.WebSocketBadStatusException as exc:
            code = getattr(exc, "status_code", "unknown")
            raise CoachError(f"Deepgram connection rejected (HTTP {code}). Check key, model, language and billing.") from exc
        finally:
            finished.set()
            if self.ws is not None:
                try:
                    self.ws.close(timeout=1)
                except Exception:
                    pass
            if receiver is not None:
                receiver.join(timeout=2)


class DualAudioSession:
    """Simultaneous System Audio + Microphone capture (testing & live).

    During a bounded test (duration != None), listens to both inputs concurrently:
    speech detected on EITHER system audio OR microphone passes the test and approves both.
    """

    def __init__(self, config: ApiConfig, system_device: dict | None, mic_device: dict | None, emit, duration: float | None = None):
        self.config = config
        self.system_device = system_device
        self.mic_device = mic_device
        self.emit = emit
        self.duration = duration
        self.stop_event = threading.Event()
        self.system_session: LiveSession | None = None
        self.mic_session: LiveSession | None = None

    def stop(self):
        self.stop_event.set()
        if self.system_session is not None:
            self.system_session.stop()
        if self.mic_session is not None:
            self.mic_session.stop()

    def run(self) -> str:
        if self.system_device is None and self.mic_device is None:
            raise CoachError("Select a system audio output or microphone first.")
        if self.mic_device is None:
            self.system_session = LiveSession(self.config, self.system_device, self.emit, duration=self.duration, source="system")
            if self.stop_event.is_set():
                self.system_session.stop()
            return self.system_session.run()
        if self.system_device is None:
            self.mic_session = LiveSession(self.config, self.mic_device, self.emit, duration=self.duration, source="microphone")
            if self.stop_event.is_set():
                self.mic_session.stop()
            return self.mic_session.run()

        results: dict[str, str] = {"system": "", "mic": ""}
        errors: dict[str, Exception] = {}

        def emit_sys(kind, value):
            self.emit(kind, value)

        def emit_mic(kind, value):
            if kind in ("level", "interim", "final", "utterance"):
                self.emit("mic_" + kind, value)

        self.system_session = LiveSession(self.config, self.system_device, emit_sys, duration=self.duration, source="system")
        self.mic_session = LiveSession(self.config, self.mic_device, emit_mic, duration=self.duration, source="microphone")
        if self.stop_event.is_set():
            self.system_session.stop()
            self.mic_session.stop()

        def run_one(key: str, sess: LiveSession):
            try:
                results[key] = sess.run()
            except Exception as exc:
                errors[key] = exc

        t_sys = threading.Thread(target=run_one, args=("system", self.system_session), daemon=True, name="audio:system")
        t_mic = threading.Thread(target=run_one, args=("mic", self.mic_session), daemon=True, name="audio:mic")
        t_sys.start()
        t_mic.start()
        t_sys.join()
        t_mic.join()

        sys_text = results["system"].strip()
        mic_text = results["mic"].strip()
        if sys_text and mic_text:
            return f"System: “{sys_text}” · Mic: “{mic_text}”"
        if sys_text:
            return f"System: “{sys_text}” (both system & mic approved)"
        if mic_text:
            return f"Mic: “{mic_text}” (both system & mic approved)"
        # Neither input produced speech: surface auth/network error if both failed or one failed critically.
        for key in ("system", "mic"):
            if key in errors:
                raise errors[key]
        return ""


class ContinuousSession:
    """Reconnect live capture without invoking the optional preflight test.

    Supports system-only capture (default) or simultaneous System + Microphone capture
    when mic_device is provided.
    """
    def __init__(self, config, device, emit, mic_device=None):
        self.config, self.device, self.emit = config, device, emit
        self.mic_device = mic_device
        self.stop_event = threading.Event()
        self.current = None
        self.mic_current = None

    def stop(self):
        self.stop_event.set()
        if self.current is not None:
            self.current.stop()
        if self.mic_current is not None:
            self.mic_current.stop()

    def _run_loop(self, device: dict, source: str, emit_fn, attr_name: str, report_status: bool):
        attempts = 0
        while not self.stop_event.is_set():
            sess = LiveSession(self.config, device, emit_fn, source=source)
            setattr(self, attr_name, sess)
            if self.stop_event.is_set():
                break
            started = time.monotonic()
            try:
                sess.run()
            except Exception as exc:
                if self.stop_event.is_set():
                    break
                # Invalid credentials/settings need a correction, never another test.
                if any(f"HTTP {code}" in str(exc) for code in (400, 401, 402, 403, 404, 422)) or "rejected the stream" in str(exc):
                    raise
            if self.stop_event.is_set():
                break
            attempts = 0 if time.monotonic() - started > 30 else attempts + 1
            delay = min(15, 2 ** min(attempts, 4))
            if report_status:
                self.emit("status", f"Audio interrupted · reconnecting in {delay}s (no test needed)")
                self.emit("interim", "")
            if self.stop_event.wait(delay):
                break
        return ""

    def run(self):
        if self.mic_device is None:
            return self._run_loop(self.device, "system", self.emit, "current", report_status=True)
        if self.device is None:
            return self._run_loop(self.mic_device, "microphone", self.emit, "current", report_status=True)

        # Dual simultaneous mode: run system audio on primary thread and microphone alongside it.
        mic_errors: list[Exception] = []

        def emit_mic(kind, value):
            if kind in ("level", "interim", "final", "utterance"):
                self.emit("mic_" + kind, value)

        def mic_worker():
            try:
                self._run_loop(self.mic_device, "microphone", emit_mic, "mic_current", report_status=False)
            except Exception as exc:
                if not self.stop_event.is_set():
                    mic_errors.append(exc)

        mic_thread = threading.Thread(target=mic_worker, daemon=True, name="audio:mic-live")
        mic_thread.start()
        try:
            self._run_loop(self.device, "system", self.emit, "current", report_status=True)
        finally:
            self.stop()
            mic_thread.join(timeout=3)
        if mic_errors and not self.stop_event.is_set():
            raise mic_errors[0]
        return ""
