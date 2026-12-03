# Wendy – a voice assistant for your Windows PC

Say **"Wendy"** → she answers **"Yes?"** → say a command. Or in one breath: **"Wendy, open Word"**.
Claude (via the Claude Agent SDK) decides what to do, using **only** Wendy's own tools.
Say **"Wendy, goodbye"** or **"Wendy, stop"** to shut her down.

## What she can do

| Say | Tool |
|---|---|
| "open Word / Excel / PowerPoint / Notepad / Calculator / Chrome / File Explorer" | `open_app` |
| "close Word" (asks **"Are you sure?"** first for apps that may hold unsaved work) | `close_app` |
| "open Word and type Dear John" / "type hello world" | `type_text` |
| "what time is it" / "what's the date" | `get_time` |
| "search for the weather in Lagos" | `web_search` |
| short questions, e.g. "how many centimetres in an inch" | Claude's own knowledge |

Anything else ("delete a file", "run a command"): *"I can't do that yet."*

## Setup (once)

1. Windows, Python 3.10+, a microphone.
2. Set your Claude API key as a Windows environment variable, then open a **new** terminal:
   ```cmd
   setx ANTHROPIC_API_KEY "sk-ant-..."
   ```
3. Install the packages (from this folder):
   ```cmd
   venv\python.exe -m pip install -r requirements.txt
   ```
   (or `conda activate .\venv` once, then just `pip install -r requirements.txt`)
4. **Run Wendy once while online.** That downloads the offline speech model
   (faster-whisper "base", ~150 MB). After that, offline mode works.

## Run

```cmd
conda activate %USERPROFILE%\Downloads\wendy_assistant\venv
cd %USERPROFILE%\Downloads\wendy_assistant
python wendy.py
```

| Option | What it does |
|---|---|
| `python wendy.py` | normal voice mode |
| `python wendy.py --offline` | pretend there's no internet (tests offline mode without turning off Wi-Fi) |
| `python wendy.py --text` | type commands instead of speaking (tests Claude + tools without the mic) |
| `python wendy.py --debug` | also log ignored speech and Google's alternative guesses |

You can also set `FORCE_OFFLINE = True` in `config.py`, or `set WENDY_FORCE_OFFLINE=1` before running.

## Talking to Wendy

- **Wake her:** "Wendy, open Word" in one breath, or "Wendy" → *"Yes?"* → "open Word".
  Common mishearings ("when they open Word", "Andy goodbye") are accepted at the start of a sentence.
- **Answer her questions directly:** if she asks something ("Which city?"), just answer ("Lagos"), no need to say "Wendy".
- **"Are you sure?":** wait until she finishes asking, then say "yes" or "no". Silence counts as no (she asks once more first).
- **Pauses are fine:** a command that ends on a word like "in" or "from" makes her wait a moment for the rest.
- The mic stays on the whole time, so nothing you say is lost while she's thinking; sound is ignored only while she is talking.

## Online and offline

- **Online:** speech is recognised by Google; commands go to Claude.
- **Offline:** speech is recognised locally by faster-whisper (CPU). Claude needs the internet, so
  Wendy handles simple commands herself (open/close apps, type, time) and otherwise says
  *"I'm offline, I can't reach my brain right now."*
- The connection is re-checked every 10 seconds; Wendy switches automatically.
- If Google fails mid-request, the same recording is re-tried with faster-whisper.
- The log shows which engine heard you: `[google] ...` or `[whisper] ...`.

## Safety

- Claude has **no** built-in tools (no shell, files, or web). Only the 5 tools above are available,
  everything else is denied without prompting, and your personal Claude Code settings/plugins are ignored.
- Apps are an allow-list in `config.py`. `explorer.exe` (your taskbar) is never killed.
- Closing Word/Excel/PowerPoint/Notepad/Chrome asks "Are you sure?" out loud and needs a clear "yes".
  Apps are closed politely, so they still show their own "Save changes?" box.
- `type_text` refuses to type into terminals, VS Code, or the desktop.
- Each command is limited to a few agent turns, with a small spending cap per conversation.
  A typical command costs well under $0.001 with the default `claude-haiku-5-5` model.

## Testing each part on its own

| Command | What you should see/hear |
|---|---|
| `python speaker.py` | three spoken sentences |
| `python stt.py` / `python stt.py --offline` | `[google] ...` / `[whisper] ...` for each sentence you say |
| `python listener.py --debug` | "Wendy, open Word" → *"You said: open word"* |
| `python listener.py --list-mics` | numbered list of microphones (put one in `MIC_DEVICE_INDEX`) |
| `python tools.py` | type `open notepad`, `close notepad`, `what time is it`... |

## Settings (`config.py`)

- `WHISPER_MODEL_SIZE`: `"tiny"` (fastest) · `"base"` (default) · `"small"` (most accurate, slower).
- `WAKE_WORD_VARIANTS`, `WAKE_WORD_START_VARIANTS`, `WAKE_WORD_SOFT_PREFIXES`: what counts as "Wendy".
- `ALLOWED_APPS`: add apps here.
- `CLAUDE_MODEL`, `MAX_AGENT_TURNS`, `MAX_BUDGET_USD_PER_SESSION`.
- `VOICE_NAME_HINT` (`"zira"` = female, `"david"` = male), `SPEECH_RATE`.

## Troubleshooting

| Problem | Fix |
|---|---|
| "I can't find a working microphone" | Settings → Privacy → Microphone → allow desktop apps. Try `python listener.py --list-mics`. |
| She doesn't wake up | Run with `--debug` and see what Google heard; add that word to `WAKE_WORD_START_VARIANTS`. |
| She wakes up by accident | Remove words from `WAKE_WORD_SOFT_PREFIXES`. |
| "My Claude API key was rejected" | Check `ANTHROPIC_API_KEY`, then open a new terminal. |
| "My offline speech model isn't downloaded yet" | Run Wendy once while online. |
| A warning about "claude.ai connectors are disabled" | Harmless: Wendy uses your API key on purpose. |

## Files

`wendy.py` main loop · `listener.py` mic + wake word · `stt.py` Google/whisper switching ·
`speaker.py` text-to-speech · `tools.py` the tools · `config.py` settings
