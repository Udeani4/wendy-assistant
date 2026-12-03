"""
Wendy's mouth: text-to-speech.

Uses the Windows speech engine (SAPI) directly through comtypes, which is
reliable for many sentences in a row. Falls back to pyttsx3 if that fails.
One dedicated thread owns the engine; say() hands it work and waits.

Test:  python speaker.py
"""
import logging
import queue
import threading
import time

import config

log = logging.getLogger("wendy")
logging.getLogger("comtypes").setLevel(logging.WARNING)  # hide COM cache chatter


class _SapiVoice:
    """Windows SAPI voice via COM (same engine pyttsx3 uses underneath)."""

    def __init__(self):
        import comtypes.client

        self.voice = comtypes.client.CreateObject("SAPI.SpVoice")
        # SAPI rate is -10..10 where 0 is roughly 180 words per minute.
        self.voice.Rate = max(-10, min(10, round((config.SPEECH_RATE - 180) / 20)))

        voices = self.voice.GetVoices()
        names = [voices.Item(i).GetDescription() for i in range(voices.Count)]
        log.info("[voice] installed: %s", ", ".join(names))
        hint = (config.VOICE_NAME_HINT or "").lower()
        chosen = None
        if hint:
            for i, name in enumerate(names):
                if hint in name.lower():
                    self.voice.Voice = voices.Item(i)
                    chosen = name
                    break
        log.info("[voice] using: %s (SAPI)", chosen or "system default")

    def speak(self, text: str) -> None:
        self.voice.Speak(text, 0)  # 0 = speak synchronously


class _Pyttsx3Voice:
    """Fallback engine."""

    def __init__(self):
        import pyttsx3

        self.engine = pyttsx3.init()
        self.engine.setProperty("rate", config.SPEECH_RATE)
        hint = (config.VOICE_NAME_HINT or "").lower()
        for v in self.engine.getProperty("voices"):
            if hint and hint in (v.name or "").lower():
                self.engine.setProperty("voice", v.id)
                break
        log.info("[voice] using pyttsx3 fallback")

    def speak(self, text: str) -> None:
        self.engine.say(text)
        self.engine.runAndWait()


def _make_engine():
    for engine_cls in (_SapiVoice, _Pyttsx3Voice):
        try:
            return engine_cls()
        except Exception as e:
            log.warning("[voice] %s failed to start: %s", engine_cls.__name__, e)
    log.error("[voice] No text-to-speech available. Replies will only be printed.")
    return None


class Speaker:
    def __init__(self):
        self._jobs: queue.Queue = queue.Queue()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="tts", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=10)

    def _run(self):
        # SAPI is a COM API; a non-main thread must initialise COM itself.
        try:
            import comtypes

            comtypes.CoInitialize()
        except Exception:
            pass

        engine = _make_engine()
        self._ready.set()

        while True:
            text, done = self._jobs.get()
            try:
                for attempt in (1, 2):  # the audio device can be briefly busy: retry once
                    try:
                        if engine is not None:
                            engine.speak(text)
                        break
                    except Exception as e:
                        log.warning("[voice] speech error (%s); restarting voice engine.", e)
                        time.sleep(0.3)
                        engine = _make_engine()
            finally:
                done.set()

    def say(self, text: str) -> None:
        """Print and speak text. Blocks until finished speaking."""
        text = (text or "").strip()
        if not text:
            return
        print(f"WENDY: {text}", flush=True)
        done = threading.Event()
        _mark_speaking_start()
        try:
            self._jobs.put((text, done))
            done.wait(timeout=60)
            # The sound card is still playing the last bit when SAPI returns.
            time.sleep(config.SPEAKER_TAIL_SECONDS)
        finally:
            _mark_speaking_end()


# ---------------------------------------------------------------- when was Wendy talking?
# The mic is always on, so the listener uses this to throw away recordings of
# Wendy's own voice.
_speech_lock = threading.Lock()
_speaking_since: float | None = None
_spoken: list[tuple[float, float]] = []  # recent (start, end) times, monotonic clock


def _mark_speaking_start() -> None:
    global _speaking_since
    with _speech_lock:
        _speaking_since = time.monotonic()


def _mark_speaking_end() -> None:
    global _speaking_since
    with _speech_lock:
        if _speaking_since is not None:
            _spoken.append((_speaking_since, time.monotonic()))
            del _spoken[:-20]
        _speaking_since = None






def is_speaking() -> bool:
    """True while Wendy is talking (including the short tail after)."""
    with _speech_lock:
        return _speaking_since is not None


def last_spoke_at() -> float:
    """Monotonic time Wendy last finished speaking (inf while speaking, 0 if never)."""
    with _speech_lock:
        if _speaking_since is not None:
            return float("inf")
        return _spoken[-1][1] if _spoken else 0.0


_speaker: Speaker | None = None


def say(text: str) -> None:
    global _speaker
    if _speaker is None:
        _speaker = Speaker()
    _speaker.say(text)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    say("Hello, I'm Wendy.")
    say("This is the second sentence.")
    say("And this is the third. If you heard all three, my voice works.")
    print("Done.")
