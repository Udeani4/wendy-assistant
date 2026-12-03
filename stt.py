"""
Wendy's understanding: speech-to-text with automatic online/offline switching.

    ONLINE  -> Google (SpeechRecognition.recognize_google)
    OFFLINE -> faster-whisper on CPU (int8)
    Google fails mid-request -> the SAME clip is retried with faster-whisper.

The rest of the app only calls:
    start()            - begin internet checks + load whisper in the background
    is_online()        - current connection state
    transcribe(audio)  - sr.AudioData -> str  (raises STTError with a plain-words message)

Test:  python stt.py            (normal)
       python stt.py --offline  (force whisper)
"""
import logging
import os
import re
import socket
import threading
import time

import speech_recognition as sr

import config

log = logging.getLogger("wendy")
for _noisy in ("httpx", "huggingface_hub", "faster_whisper"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

# Quiet the Hugging Face "symlinks not supported" warning on Windows.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


class STTError(Exception):
    """A problem Wendy should say out loud, in plain words."""


# ====================================================================== internet check
class _Connectivity:
    def __init__(self):
        self._online = False
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    @staticmethod
    def _probe() -> bool:
        for host, port in config.CONNECTIVITY_HOSTS:
            try:
                with socket.create_connection((host, port), timeout=config.CONNECTIVITY_TIMEOUT_SECONDS):
                    return True
            except OSError:
                continue
        return False

    def check_now(self) -> bool:
        online = False if config.FORCE_OFFLINE else self._probe()
        with self._lock:
            changed = online != self._online
            self._online = online
        if changed or self._thread is None:
            reason = " (FORCE_OFFLINE is on)" if config.FORCE_OFFLINE else ""
            log.info("[%s]%s", "online" if online else "offline", reason)
        return online

    def _loop(self):
        while True:
            self._wake.wait(config.CONNECTIVITY_CHECK_INTERVAL_SECONDS)
            self._wake.clear()
            self.check_now()

    def start(self):
        if self._thread is None:
            self.check_now()
            self._thread = threading.Thread(target=self._loop, name="net-check", daemon=True)
            self._thread.start()

    def recheck_soon(self):
        """Ask the background thread to check right away (e.g. after a Google error)."""
        self._wake.set()

    @property
    def online(self) -> bool:
        with self._lock:
            return self._online


_net = _Connectivity()


def is_online() -> bool:
    return _net.online


# ====================================================================== faster-whisper
_whisper_model = None
_whisper_ready = threading.Event()
_whisper_error: str | None = None
_whisper_thread: threading.Thread | None = None


def _load_whisper():
    global _whisper_model, _whisper_error
    size = config.WHISPER_MODEL_SIZE
    started = time.time()
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        _whisper_error = "Offline speech isn't installed. Run: pip install faster-whisper"
        log.error("[whisper] %s", _whisper_error)
        _whisper_ready.set()
        return

    kwargs = dict(device=config.WHISPER_DEVICE, compute_type=config.WHISPER_COMPUTE_TYPE)
    try:
        # Use the cached copy if we have one (fast, works offline).
        _whisper_model = WhisperModel(size, local_files_only=True, **kwargs)
    except Exception:
        if _net.online:
            log.info("[whisper] downloading the '%s' model (first run only)...", size)
            try:
                _whisper_model = WhisperModel(size, **kwargs)
            except Exception as e:
                _whisper_error = "I couldn't download my offline speech model."
                log.error("[whisper] download failed: %s", e)
        else:
            _whisper_error = (
                "My offline speech model isn't downloaded yet. "
                "Run me once while you're online so I can fetch it."
            )
            log.error("[whisper] model '%s' not downloaded and no internet.", size)

    if _whisper_model is not None:
        log.info("[whisper] '%s' model ready (%.1fs)", size, time.time() - started)
    _whisper_ready.set()


def _whisper_transcribe(audio: sr.AudioData, hint: bool = True) -> str:
    import numpy as np

    if not _whisper_ready.is_set():
        log.info("[whisper] still loading, waiting...")
        _whisper_ready.wait(timeout=120)
    if _whisper_model is None:
        raise STTError(_whisper_error or "My offline speech model isn't ready.")

    # 16 kHz mono 16-bit -> float32 in [-1, 1], which is what whisper expects.
    raw = audio.get_raw_data(convert_rate=16000, convert_width=2)
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

    segments, _info = _whisper_model.transcribe(
        samples,
        language=config.WHISPER_LANGUAGE,
        beam_size=1,                      # fastest; fine for short commands
        vad_filter=True,                  # skip silence -> fewer made-up words
        condition_on_previous_text=False,
        # nudges the spelling of the wake word; off for wake double-checks so
        # whisper can't "invent" a Wendy that wasn't said
        initial_prompt="Wendy, open Word." if hint else None,
    )
    parts = [s.text for s in segments if s.no_speech_prob < 0.6 and s.avg_logprob > -1.0]
    text = " ".join(p.strip() for p in parts).strip()
    # Whisper "hears" these in silence or noise (it learned them from video subtitles).
    if re.sub(r"[^\w\s]", "", text.lower()).strip() in _WHISPER_PHANTOMS:
        log.debug("[whisper] ignored phantom phrase %r (probably just noise)", text)
        return ""
    return text


_WHISPER_PHANTOMS = {
    "thank you", "thank you very much", "thank you so much", "thanks for watching",
    "thank you for watching", "thanks for watching and see you next time", "you",
    "bye", "bye bye", "subtitles by the amaraorg community", "please subscribe",
}


# ====================================================================== Google
_recognizer = sr.Recognizer()
_recognizer.operation_timeout = config.GOOGLE_TIMEOUT_SECONDS


def _google_alternatives(audio: sr.AudioData) -> list[str]:
    """All of Google's guesses for the clip, best first. Raises sr.UnknownValueError if none."""
    result = _recognizer.recognize_google(audio, language=config.GOOGLE_LANGUAGE, show_all=True)
    alts = [a["transcript"] for a in (result or {}).get("alternative", []) if a.get("transcript")]
    if not alts:
        raise sr.UnknownValueError()
    return alts


# ====================================================================== public API
def start() -> None:
    """Start the internet checker and load whisper in the background. Safe to call twice."""
    global _whisper_thread
    _net.start()
    if _whisper_thread is None:
        _whisper_thread = threading.Thread(target=_load_whisper, name="whisper-load", daemon=True)
        _whisper_thread.start()


def transcribe_alternatives(audio: sr.AudioData, second_opinion: bool = False) -> list[str]:
    """Like transcribe(), but returns every guess the engine offers (best first).

    Google often returns several guesses; the wake-word check looks at all of
    them, because "Wendy" is sometimes only the 2nd guess (behind "Andy").
    second_opinion=True: if Google hears sound but no words, ask whisper about
    the same clip (good for short answers like "yes"). Use it when speech is
    expected, not for background listening (it costs ~1s of CPU).
    Returns [] if no words were understood.
    """
    start()

    if _net.online:
        try:
            alts = _google_alternatives(audio)
            log.info("[google] %s", alts[0])
            if len(alts) > 1:
                log.debug("[google] other guesses: %s", " | ".join(alts[1:]))
            return [a.lower().strip() for a in alts]
        except sr.UnknownValueError:
            log.debug("[google] (sound, but no words)")
            if not (second_opinion and _whisper_model is not None):
                return []
            log.debug("[google] no words -> asking whisper")
        except (sr.RequestError, socket.timeout, TimeoutError, OSError) as e:
            log.warning("[google] failed (%s) -> retrying this clip with whisper", e)
            _net.recheck_soon()

    text = _whisper_transcribe(audio)
    if text:
        log.info("[whisper] %s", text)
        return [text.lower().strip()]
    return []


def whisper_check(audio: sr.AudioData) -> str:
    """Ask whisper alone about a clip (no spelling hint). "" if not ready or nothing heard."""
    if _whisper_model is None:
        return ""
    text = _whisper_transcribe(audio, hint=False)
    log.debug("[whisper-check] %s", text or "(nothing)")
    return text.lower().strip()


def transcribe(audio: sr.AudioData, second_opinion: bool = False) -> str:
    """Turn a recorded clip into lower-case text. Returns "" if no words were understood."""
    alts = transcribe_alternatives(audio, second_opinion=second_opinion)
    return alts[0] if alts else ""


# ====================================================================== self-test
if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if "--offline" in sys.argv:
        config.FORCE_OFFLINE = True

    start()
    try:
        mic = sr.Microphone(device_index=config.MIC_DEVICE_INDEX)
    except Exception as e:
        sys.exit(f"Microphone not found: {e}")

    rec = sr.Recognizer()
    with mic as source:
        print("Calibrating for background noise, stay quiet...")
        rec.adjust_for_ambient_noise(source, duration=config.AMBIENT_CALIBRATION_SECONDS)
        print("Speak a sentence (Ctrl+C to quit).")
        while True:
            try:
                audio = rec.listen(source, phrase_time_limit=config.COMMAND_PHRASE_LIMIT_SECONDS)
                text = transcribe(audio)
                print(f"  -> {text!r}" if text else "  -> (nothing understood)")
            except STTError as e:
                print("  ERROR:", e)
            except KeyboardInterrupt:
                break
