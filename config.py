"""
All of Wendy's settings live here. Edit this file, not the other modules.
"""
import os

# ---------------------------------------------------------------- Wake word
WAKE_WORD = "wendy"
# Things speech engines often hear instead of "Wendy". Matched as whole words.
WAKE_WORD_VARIANTS = ["wendy", "wendi", "wendie", "wendee", "wendey", "windy", "wendys", "wendy's", "vendy"]
# Mishearings that only count as the wake word when they are the FIRST word(s)
# you say, e.g. Google hearing "Wendy goodbye" as "Andy goodbye". Kept to the
# start of the sentence so normal talk about Andy doesn't wake Wendy.
# Add "when did" here if Google keeps hearing that for you (it may cause false wakes).
WAKE_WORD_START_VARIANTS = ["andy", "auntie", "aunty", "endy", "bendy", "mendy"]
# "Wendy open Word" said quickly is often heard as "when they open Word".
# These count as the wake word ONLY at the start AND only if a command word follows.
WAKE_WORD_SOFT_PREFIXES = [
    "when they", "when they'd", "when the", "when did", "when de", "when he",
    "wendy's", "when do", "then they", "you", "find the", "when",
]
# Words a command can start with (used for the soft wake check above).
COMMAND_START_WORDS = [
    "open", "close", "clothes", "quit", "launch", "start", "run", "type", "write", "search",
    "google", "look up", "find", "what", "what's", "whats", "tell", "show",
    "stop", "goodbye", "good bye", "bye", "go bye", "exit", "shut down", "test",
]

# Saying "Wendy, <one of these>" shuts Wendy down.
STOP_COMMANDS = {"stop", "goodbye", "good bye", "go bye", "bye", "exit", "quit", "shut down", "shutdown"}

# Words that count as "yes" when Wendy asks "Are you sure?". Anything else = no.
CONFIRM_YES = {"yes", "yeah", "yep", "sure", "confirm", "do it", "go ahead", "ok", "okay"}

# ---------------------------------------------------------------- Allowed apps
# key: the canonical name Wendy uses
#   launch:        what to pass to Windows to start it
#   args:          optional start-up arguments
#   processes:     .exe names used to find/close it ([] = special handling)
#   confirm_close: ask "Are you sure?" before closing (apps that can hold unsaved work)
#   aliases:       extra names you might say
ALLOWED_APPS = {
    "word": {
        "launch": "winword.exe",
        "args": "/w",  # start with a blank document (not the start screen) so typing works
        "processes": ["WINWORD.EXE"],
        "confirm_close": True,
        "aliases": ["microsoft word", "ms word", "word document", "winword", "words"],
    },
    "excel": {
        "launch": "excel.exe",
        "processes": ["EXCEL.EXE"],
        "confirm_close": True,
        "aliases": ["microsoft excel", "ms excel", "spreadsheet", "excel sheet"],
    },
    "powerpoint": {
        "launch": "powerpnt.exe",
        "processes": ["POWERPNT.EXE"],
        "confirm_close": True,
        "aliases": ["microsoft powerpoint", "ms powerpoint", "power point", "slides", "presentation"],
    },
    "notepad": {
        "launch": "notepad.exe",
        "processes": ["notepad.exe"],
        "confirm_close": True,
        "aliases": ["note pad", "notes", "text editor"],
    },
    "calculator": {
        "launch": "calc.exe",
        "processes": ["Calculator.exe", "CalculatorApp.exe"],  # Windows 10 / Windows 11
        "confirm_close": False,
        "aliases": ["calc", "calculate"],
    },
    "chrome": {
        "launch": "chrome.exe",
        "processes": ["chrome.exe"],
        "confirm_close": True,  # closes every tab
        "aliases": ["google chrome", "browser", "the browser", "web browser"],
    },
    "file explorer": {
        "launch": "explorer.exe",
        "processes": [],  # never kill explorer.exe (it is also the taskbar); windows are closed one by one
        "confirm_close": False,
        "aliases": ["explorer", "files", "my files", "windows explorer", "folders", "file manager"],
    },
}

# type_text refuses to type into these (a pasted line + Enter in a terminal would RUN it).
NO_TYPE_PROCESSES = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe",
    "openconsole.exe", "wt.exe", "python.exe", "pythonw.exe", "code.exe", "bash.exe", "mintty.exe",
}
TYPE_TEXT_MAX_CHARS = 2000

# ---------------------------------------------------------------- Speech-to-text
# Set to True (or set the env var WENDY_FORCE_OFFLINE=1) to test offline mode
# without turning off Wi-Fi.
FORCE_OFFLINE = False
if os.environ.get("WENDY_FORCE_OFFLINE") == "1":
    FORCE_OFFLINE = True

# faster-whisper (offline engine). "tiny" = fastest, "base" = balanced, "small" = most accurate.
WHISPER_MODEL_SIZE = "base"
WHISPER_DEVICE = "cpu"
WHISPER_COMPUTE_TYPE = "int8"
WHISPER_LANGUAGE = "en"

# Google speech (online engine)
GOOGLE_LANGUAGE = "en-US"
GOOGLE_TIMEOUT_SECONDS = 6  # give up on Google after this and fall back to whisper

# Internet check: a tiny socket connection to public DNS servers.
CONNECTIVITY_HOSTS = [("8.8.8.8", 53), ("1.1.1.1", 53)]
CONNECTIVITY_TIMEOUT_SECONDS = 1.5
CONNECTIVITY_CHECK_INTERVAL_SECONDS = 10

# ---------------------------------------------------------------- Microphone
MIC_DEVICE_INDEX = None          # None = Windows default mic. Run `python listener.py --list-mics` to see others.
AMBIENT_CALIBRATION_SECONDS = 1.0
WAKE_PHRASE_LIMIT_SECONDS = 12   # longest "Wendy, open Word and type ..." sentence
COMMAND_WAIT_SECONDS = 6         # after "Yes?", how long to wait for you to start talking
COMMAND_PHRASE_LIMIT_SECONDS = 10
WAKE_PAUSE_SECONDS = 1.0         # silence that ends a "Wendy, ..." phrase
COMMAND_PAUSE_SECONDS = 1.2      # after "Yes?": allows a short pause mid-sentence
CONFIRM_WAIT_SECONDS = 6         # after "Are you sure?" (asked twice if nothing is heard)
FOLLOWUP_WAIT_SECONDS = 8        # when Wendy asks YOU a question ("Which city?"), answer without saying "Wendy"
CONTINUATION_WAIT_SECONDS = 3    # extra listening when a command ends on a word like "in" or "from"
# A command ending on one of these sounds unfinished ("weather in ..."), so Wendy listens a bit longer.
DANGLING_WORDS = {
    "in", "for", "from", "to", "and", "the", "a", "an", "of", "with", "about", "at",
    "on", "type", "write", "search", "open", "close", "is", "my", "called", "named", "say",
}

# ---------------------------------------------------------------- Voice (text-to-speech)
PHRASE_PADDING_SECONDS = 0.8    # quiet audio kept around each phrase (must be <= the pause settings above)
MIN_PHRASE_SECONDS = 0.15       # sounds shorter than this (clicks, bumps) are ignored; a quick "yes" is ~0.3s
MIN_ENERGY_THRESHOLD = 30       # never treat sound quieter than this as speech
SPEAKER_TAIL_SECONDS = 0.35     # pause after speaking so the mic doesn't hear the end of Wendy's own voice
SPEECH_RATE = 180              # words per minute
VOICE_NAME_HINT = "zira"         # picks a voice whose name contains this (Zira = female US voice). "" = default.

# ---------------------------------------------------------------- Claude
CLAUDE_MODEL = "claude-haiku-5-5"  # fast + cheap, good for short commands. None = Claude Code's default.
MAX_AGENT_TURNS = 4              # stops a misheard command from looping
MAX_BUDGET_USD_PER_SESSION = 0.05  # spending cap per conversation (conversations reset every few commands)
CLAUDE_TIMEOUT_SECONDS = 45
# Short general-knowledge questions ("how many feet in a mile?") get a one-sentence
# answer. Set False to make Wendy refuse anything her tools don't cover.
ALLOW_GENERAL_QUESTIONS = True
# Wendy remembers the last few commands ("close it", "type that again").
# Memory is cleared after this many commands or this much idle time, to keep cost low.
CONTEXT_RESET_AFTER_COMMANDS = 8
CONTEXT_RESET_AFTER_IDLE_SECONDS = 600
