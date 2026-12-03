"""
Wendy's ears: microphone, wake word, follow-up command, and spoken yes/no.

    listener = Listener()                  # opens the mic once; it then records non-stop
    command = listener.wait_for_wake()     # blocks until "Wendy ..." is heard
                                           #   "Wendy, open Word" -> "open word"
                                           #   "Wendy"            -> ""  (caller says "Yes?")
    command = listener.listen_command()    # one phrase, "" if silence / not understood
    ok = listener.confirm("Are you sure?") # True only if you clearly say yes

Test:  python listener.py               (wake word + command loop)
       python listener.py --offline     (same, forced whisper)
       python listener.py --debug       (also show ignored speech + Google's other guesses)
       python listener.py --list-mics   (show microphones and their index)
"""
import difflib
import logging
import queue
import re
import threading
import time

import numpy as np
import speech_recognition as sr

import config
import stt
from speaker import is_speaking, last_spoke_at, say

log = logging.getLogger("wendy")


class MicError(Exception):
    """The microphone can't be used. Message is safe to say out loud."""


_NO_WORDS = {"no", "nope", "don't", "dont", "cancel", "stop", "wait", "not"}


def normalize(text: str) -> str:
    """lower-case, drop punctuation (keep apostrophes), squash spaces."""
    text = re.sub(r"[^\w\s']", " ", (text or "").lower())
    return " ".join(text.split())


def _is_wake_word(word: str) -> bool:
    if word in config.WAKE_WORD_VARIANTS:
        return True
    # catch near-misses like "wendey" / "wendee" without matching "wend", "when" or "windows"
    return len(word) >= 5 and difflib.SequenceMatcher(None, word, config.WAKE_WORD).ratio() >= 0.8


_GREETINGS = {"hey", "hi", "hello", "ok", "okay", "oh", "yo"}


def split_wake(text: str) -> str | None:
    """None if no wake word; otherwise the words after it ("" if nothing followed)."""
    words = normalize(text).split()
    for i, w in enumerate(words):
        if _is_wake_word(w):
            return " ".join(words[i + 1:])
    # Mishearings like "Andy goodbye" only count at the very start (after an optional "hey").
    start = 1 if words and words[0] in _GREETINGS else 0
    for variant in config.WAKE_WORD_START_VARIANTS:
        v = variant.split()
        if words[start:start + len(v)] == v:
            return " ".join(words[start + len(v):])
    # "Wendy open Word" said fast is often heard as "when they open Word".
    # Accept those only when a command word follows, so normal talk is ignored.
    for prefix in sorted(config.WAKE_WORD_SOFT_PREFIXES, key=len, reverse=True):
        p = prefix.split()
        if words[start:start + len(p)] == p:
            rest = words[start + len(p):]
            if rest and _starts_with_command(rest):
                return " ".join(rest)
    return None


def _starts_with_command(words: list[str]) -> bool:
    text = " ".join(words)
    return any(text == v or text.startswith(v + " ") for v in config.COMMAND_START_WORDS)


def _looks_like_command(text: str) -> bool:
    """A command word in the first 3 words, e.g. "open notepad...", "find the close notepad"."""
    words = normalize(text).split()
    return any(_starts_with_command(words[i:]) for i in range(min(3, len(words))))


def find_wake(alternatives: list[str]) -> tuple[str, str] | None:
    """Check every guess the speech engine made. Returns (guess, command) or None."""
    for alt in alternatives:
        command = split_wake(alt)
        if command is not None:
            return alt, command
    return None


def is_stop_command(command: str) -> bool:
    """"stop", "goodbye", "goodbye wendy", "ok bye now"... but not "stop the music in chrome"."""
    command = normalize(command)
    if command in config.STOP_COMMANDS:
        return True
    words = command.split()
    return 0 < len(words) <= 3 and any(
        (s in words) if " " not in s else (s in command) for s in config.STOP_COMMANDS
    ) and not any(w in ("music", "song", "video", "timer", "typing") for w in words)


def list_mics() -> list[str]:
    return sr.Microphone.list_microphone_names()


class _Phrase:
    """One recorded phrase and when you said it (monotonic clock, speech only)."""

    def __init__(self, audio: sr.AudioData, start: float, end: float):
        self.audio = audio
        self.start = start
        self.end = end


class Listener:
    """The mic is open the whole time. A background thread cuts the sound into
    phrases and queues them, so nothing you say is lost while an earlier phrase
    is being transcribed or Claude is thinking.

    While Wendy is talking, the recorder ignores all sound and starts fresh the
    moment she stops. So she never hears herself, and an answer like "yes" right
    after her question is always its own clean recording.
    """

    def __init__(self, stop_event: threading.Event | None = None):
        self.stop_event = stop_event or threading.Event()
        self.recognizer = sr.Recognizer()  # only used for calibration
        self.pause = config.WAKE_PAUSE_SECONDS  # silence that ends a phrase (changed per situation)
        self._phrases: queue.Queue[_Phrase] = queue.Queue()
        self._mic_error: Exception | None = None
        self._phrase_started: float | None = None  # set while you're mid-sentence
        try:
            self.mic = sr.Microphone(device_index=config.MIC_DEVICE_INDEX)
            with self.mic as source:
                log.info("[mic] calibrating for background noise, stay quiet...")
                self.recognizer.adjust_for_ambient_noise(source, duration=config.AMBIENT_CALIBRATION_SECONDS)
        except Exception as e:
            log.error("[mic] %s", e)
            raise MicError(
                "I can't find a working microphone. Check it's plugged in and that "
                "Windows allows apps to use it."
            ) from e
        self.threshold = max(self.recognizer.energy_threshold, config.MIN_ENERGY_THRESHOLD)
        log.info("[mic] ready (energy threshold %.0f)", self.threshold)
        self._thread = threading.Thread(target=self._capture, name="mic", daemon=True)
        self._thread.start()

    # -- background recording ------------------------------------------
    def _capture(self):
        try:
            with self.mic as source:
                self._capture_loop(source)
        except Exception as e:  # mic unplugged, driver error...
            log.error("[mic] %s", e)
            self._mic_error = e

    def _capture_loop(self, source):
        chunk, rate, width = source.CHUNK, source.SAMPLE_RATE, source.SAMPLE_WIDTH
        spc = chunk / rate                                   # seconds per chunk
        pad_chunks = max(1, round(config.PHRASE_PADDING_SECONDS / spc))
        preroll: list[bytes] = []                            # quiet audio just before you start
        frames: list[bytes] = []
        loud_chunks = quiet_chunks = 0
        start = 0.0
        damping = 0.15 ** spc                                # same adaptation as SpeechRecognition

        def reset():
            nonlocal frames, loud_chunks, quiet_chunks
            frames, loud_chunks, quiet_chunks = [], 0, 0
            self._phrase_started = None

        while not self.stop_event.is_set():
            buf = source.stream.read(chunk)
            now = time.monotonic()

            if is_speaking():
                # Wendy is talking: ignore everything and start clean afterwards.
                if frames:
                    log.debug("[mic] Wendy started talking; dropped what was being recorded")
                reset()
                preroll.clear()
                continue

            samples = np.frombuffer(buf, dtype=np.int16).astype(np.float32)
            energy = float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0
            loud = energy > self.threshold

            if not frames:                                   # waiting for you to start
                if not loud:
                    # follow slow changes in background noise (fan, traffic)
                    target = max(energy * 1.5, config.MIN_ENERGY_THRESHOLD)
                    self.threshold = self.threshold * damping + target * (1 - damping)
                    preroll.append(buf)
                    del preroll[:-pad_chunks]
                    continue
                frames = preroll + [buf]
                preroll = []
                loud_chunks, quiet_chunks = 1, 0
                start = now - spc
                self._phrase_started = start
                continue

            frames.append(buf)                               # you're talking
            if loud:
                loud_chunks += 1
                quiet_chunks = 0
            else:
                quiet_chunks += 1
            too_long = len(frames) * spc >= config.WAKE_PHRASE_LIMIT_SECONDS
            if quiet_chunks * spc < self.pause and not too_long:
                continue

            # phrase finished: keep `padding` of quiet at the end, drop the rest
            extra = max(0, quiet_chunks - pad_chunks)
            kept = frames[:len(frames) - extra] if extra else frames
            if loud_chunks * spc >= config.MIN_PHRASE_SECONDS:   # ignore clicks and bumps
                end = now - quiet_chunks * spc
                self._phrases.put(_Phrase(sr.AudioData(b"".join(kept), rate, width), start, end))
            reset()

    def _next_phrase(self, timeout: float | None, not_before: float = 0.0) -> _Phrase | None:
        """Next phrase you said. None if nothing within timeout."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.stop_event.is_set():
            if self._mic_error is not None:
                raise MicError("I lost the microphone. Check it's still connected.") from self._mic_error
            wait = 0.25 if deadline is None else min(0.25, deadline - time.monotonic())
            if wait <= 0:
                # time's up - unless you started talking before the deadline: then wait for you to finish
                started = self._phrase_started
                if started is None or started > deadline:
                    return None
                wait = 0.25
            try:
                phrase = self._phrases.get(timeout=wait)
            except queue.Empty:
                continue
            if phrase.end < not_before:
                log.debug("[mic] skipped a phrase said before the question")
                continue
            return phrase
        return None

    def _hear_until(self, seconds: float, accept, pause: float) -> str:
        """Wait up to `seconds` after Wendy stops talking for a phrase that accept(text)
        likes. Noise and not-understood clips don't end the wait; Google's misses get
        a second try with whisper, because speech is expected here."""
        self.pause = pause
        try:
            spoke = last_spoke_at()
            start = spoke if spoke != float("inf") else time.monotonic()
            not_before = start - 0.2
            deadline = max(start, time.monotonic()) + seconds
            while not self.stop_event.is_set():
                phrase = self._next_phrase(deadline - time.monotonic(), not_before=not_before)
                if phrase is None:
                    return ""
                text = normalize(stt.transcribe(phrase.audio, second_opinion=True))
                if text and accept(text):
                    return text
            return ""
        finally:
            self.pause = config.WAKE_PAUSE_SECONDS

    # -- public --------------------------------------------------------
    def wait_for_wake(self) -> str | None:
        """Block until the wake word is heard. Returns the command said with it ("" if none).
        Returns None if stop_event was set (so the app can shut down cleanly)."""
        self.pause = config.WAKE_PAUSE_SECONDS
        while not self.stop_event.is_set():
            phrase = self._next_phrase(timeout=1.0)
            if phrase is None:
                continue
            alternatives = stt.transcribe_alternatives(phrase.audio)  # may raise stt.STTError
            if not alternatives:
                continue
            found = find_wake(alternatives)
            if found is None and stt.is_online() and _looks_like_command(alternatives[0]):
                # Google sometimes drops "Wendy" entirely ("open notepad and type...").
                # It sounds like a command, so let whisper double-check the same clip.
                found = find_wake([stt.whisper_check(phrase.audio)])
                if found:
                    log.info("[wake] whisper heard the name Google missed")
            if found is None:
                log.debug("[ignored] %s", alternatives[0])
                continue
            guess, command = found
            log.info("[wake] heard: %s", guess)
            return command
        return None

    def listen_command(self, wait_seconds: float | None = None) -> str:
        """Listen for the command after "Yes?" (or the answer to Wendy's question).
        "" if nothing understood in time. "Wendy" said again on its own doesn't count."""
        text = self._hear_until(
            wait_seconds or config.COMMAND_WAIT_SECONDS,
            accept=lambda t: split_wake(t) != "",
            pause=config.COMMAND_PAUSE_SECONDS,
        )
        # people often repeat the name: "Yes?" -> "Wendy, open Word"
        after = split_wake(text)
        return after if after else text

    def complete_command(self, command: str) -> str:
        """If the command stops on a dangling word ("weather in", "hello from"), wait a
        little for the rest (the mic kept recording, so nothing said meanwhile is lost)."""
        words = command.split()
        if not words or words[-1] not in config.DANGLING_WORDS:
            return command
        log.info("[listen] '%s' sounds unfinished, listening for the rest...", command)
        rest = self._hear_until(config.CONTINUATION_WAIT_SECONDS, accept=bool, pause=config.COMMAND_PAUSE_SECONDS)
        return f"{command} {rest}".strip() if rest else command

    def confirm(self, question: str = "Are you sure?") -> bool:
        """Ask out loud; True only for a clear yes. Silence or anything else = no."""
        say(question)
        answer = ""
        for attempt in (1, 2):
            try:
                answer = self._hear_until(config.CONFIRM_WAIT_SECONDS, accept=bool,
                                          pause=config.PHRASE_PADDING_SECONDS)
            except stt.STTError:
                answer = ""
            if answer or attempt == 2:
                break
            log.info("[confirm] heard nothing, asking again")
            say("I didn't catch that. Yes or no?")
        words = set(answer.split())
        yes = any(
            (phrase in words) if " " not in phrase else (phrase in answer)
            for phrase in config.CONFIRM_YES
        )
        ok = yes and not (words & _NO_WORDS)
        log.info("[confirm] %r -> %s", answer, "YES" if ok else "no")
        return ok


# ====================================================================== self-test
if __name__ == "__main__":
    import sys

    debug = "--debug" in sys.argv  # also show Google's other guesses + ignored speech
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("wendy").setLevel(logging.DEBUG if debug else logging.INFO)

    if "--list-mics" in sys.argv:
        for i, name in enumerate(list_mics()):
            print(f"  [{i}] {name}")
        print("Put the number in config.MIC_DEVICE_INDEX to choose a mic (None = Windows default).")
        sys.exit()
    if "--offline" in sys.argv:
        config.FORCE_OFFLINE = True

    stt.start()
    try:
        listener = Listener()
    except MicError as e:
        say(str(e))
        sys.exit(1)

    say("Listener test. Say Wendy, then a command. Say Wendy, test confirm, to try the yes or no question.")
    try:
        while True:
            try:
                command = listener.wait_for_wake()
                if command == "":
                    say("Yes?")
                    command = listener.listen_command()
                if not command:
                    say("I didn't catch that.")
                    continue
                print(f"YOU: {command}")
                if is_stop_command(command):
                    say("Goodbye.")
                    break
                if "confirm" in command:
                    say("You said yes." if listener.confirm() else "Okay, cancelled.")
                else:
                    say(f"You said: {command}")
            except stt.STTError as e:
                say(str(e))
    except KeyboardInterrupt:
        print("\nStopped.")
