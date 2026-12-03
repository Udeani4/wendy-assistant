"""
Wendy's hands: the ONLY things Claude (or the offline fallback) can do on this PC.

Each tool is a plain function (easy to test) plus a thin Claude Agent SDK wrapper.

    open_app(name)    - open an app from config.ALLOWED_APPS
    close_app(name)   - close an allowed app (asks "Are you sure?" out loud first)
    type_text(text)   - paste text into the active window (never into a terminal)
    get_time()        - current time and date
    web_search(query) - Google search in the default browser

    build_server()            -> (sdk_mcp_server, allowed_tool_names) for Claude
    handle_offline(command)   -> spoken reply, or None if not understood offline
    set_confirm(fn)           -> how "Are you sure?" is asked (wendy.py plugs in the mic)

Test without Claude or a mic:  python tools.py   (type commands like "open notepad")
"""
import asyncio
import ctypes
import difflib
import logging
import os
import re
import subprocess
import time
import webbrowser
from ctypes import wintypes
from datetime import datetime
from typing import Callable
from urllib.parse import quote_plus

import config

log = logging.getLogger("wendy")

_NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: don't flash a console for tasklist/taskkill

# ====================================================================== confirmation hook
def _deny_by_default(question: str) -> bool:
    log.warning("[confirm] no way to ask the user -> treating as NO: %s", question)
    return False


_confirm: Callable[[str], bool] = _deny_by_default


def set_confirm(fn: Callable[[str], bool]) -> None:
    """fn(question) -> True only if the user clearly said yes."""
    global _confirm
    _confirm = fn


# ====================================================================== app name matching
_FILLER = r"\b(microsoft|ms|the|app|application|program|please|up|for me|a new|new)\b"


def resolve_app(name: str) -> str | None:
    """'Microsoft Word' / 'MS word' / 'word' -> 'word'. None if not on the allow-list."""
    raw = re.sub(r"[^\w\s]", " ", (name or "").lower()).strip()
    cleaned = " ".join(re.sub(_FILLER, " ", raw).split())
    lookup: dict[str, str] = {}
    for key, app in config.ALLOWED_APPS.items():
        lookup[key] = key
        for alias in app.get("aliases", []):
            lookup[alias] = key
    for candidate in (raw, cleaned):
        if candidate in lookup:
            return lookup[candidate]
    close = difflib.get_close_matches(cleaned, list(lookup), n=1, cutoff=0.8)
    return lookup[close[0]] if close else None


def _allowed_list() -> str:
    names = [k.title() if k != "powerpoint" else "PowerPoint" for k in config.ALLOWED_APPS]
    return ", ".join(names[:-1]) + " and " + names[-1]


def _pretty(key: str) -> str:
    return {"powerpoint": "PowerPoint", "file explorer": "File Explorer"}.get(key, key.title())


# ====================================================================== Windows helpers
def _running(processes: list[str]) -> bool:
    out = subprocess.run(["tasklist", "/NH", "/FO", "CSV"], capture_output=True, text=True,
                         creationflags=_NO_WINDOW).stdout.lower()
    return any(f'"{p.lower()}"' in out for p in processes)


def _explorer_window_count() -> int:
    ps = "(New-Object -ComObject Shell.Application).Windows().Count"
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                         text=True, creationflags=_NO_WINDOW).stdout.strip()
    return int(out) if out.isdigit() else 0


def _close_explorer_windows() -> None:
    ps = "(New-Object -ComObject Shell.Application).Windows() | ForEach-Object { $_.Quit() }"
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                   creationflags=_NO_WINDOW)


_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32


def foreground_process() -> str:
    """The .exe name of the window that currently has focus (lower-case), '' if unknown."""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return ""
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = _kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        _kernel32.CloseHandle(handle)


def _press_ctrl_v() -> None:
    VK_CONTROL, VK_V, KEYUP = 0x11, 0x56, 0x0002
    for vk in (0x10, 0x12, 0x5B):  # make sure Shift / Alt / Win aren't held down
        _user32.keybd_event(vk, 0, KEYUP, 0)
    _user32.keybd_event(VK_CONTROL, 0, 0, 0)
    _user32.keybd_event(VK_V, 0, 0, 0)
    _user32.keybd_event(VK_V, 0, KEYUP, 0)
    _user32.keybd_event(VK_CONTROL, 0, KEYUP, 0)


# Remember what was opened last, so "open Word and type hello" waits for Word.
_last_opened: dict = {"processes": [], "at": 0.0}


# ====================================================================== the tools (plain functions)
def open_app(name: str) -> str:
    key = resolve_app(name)
    if key is None:
        return f"Sorry, I'm not allowed to open {name}. I can open {_allowed_list()}."
    app = config.ALLOWED_APPS[key]
    try:
        if app.get("args"):
            os.startfile(app["launch"], arguments=app["args"])
        else:
            os.startfile(app["launch"])
    except OSError as e:
        log.error("[tool] could not start %s: %s", app["launch"], e)
        return f"I couldn't open {_pretty(key)}. It may not be installed."
    _last_opened.update(processes=[p.lower() for p in app["processes"]], at=time.monotonic())
    return f"Opened {_pretty(key)}."


def close_app(name: str) -> str:
    key = resolve_app(name)
    if key is None:
        return f"Sorry, I'm not allowed to close {name}. I can only close {_allowed_list()}."
    app = config.ALLOWED_APPS[key]
    pretty = _pretty(key)

    if key == "file explorer":
        if _explorer_window_count() == 0:
            return "No File Explorer windows are open."
        _close_explorer_windows()
        return "Closed the File Explorer windows."

    if not _running(app["processes"]):
        return f"{pretty} isn't open."

    if app.get("confirm_close", True):
        question = f"Close {pretty}? Unsaved work could be lost. Are you sure?"
        if not _confirm(question):
            return f"Not closed: the user did not say yes, so {pretty} was left open as they asked."

    # Polite close (no /F): apps get to show their own "Save changes?" box.
    for proc in app["processes"]:
        args = ["taskkill", "/IM", proc]
        if not app.get("confirm_close", True):
            args.insert(1, "/F")  # nothing to lose (e.g. Calculator), and UWP apps ignore polite close
        subprocess.run(args, capture_output=True, creationflags=_NO_WINDOW)
    time.sleep(1.0)
    if _running(app["processes"]):
        return f"I asked {pretty} to close. If it asks to save, answer on screen."
    return f"Closed {pretty}."


def type_text(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return "There was nothing to type."
    if len(text) > config.TYPE_TEXT_MAX_CHARS:
        return f"That's too long to type in one go. The limit is {config.TYPE_TEXT_MAX_CHARS} characters."

    # If an app was just opened, give it time to come to the front.
    if _last_opened["processes"] and time.monotonic() - _last_opened["at"] < 20:
        deadline = time.monotonic() + 12
        while foreground_process() not in _last_opened["processes"] and time.monotonic() < deadline:
            time.sleep(0.3)
        time.sleep(0.8)  # let the document finish loading

    target = foreground_process()
    if not target:
        return "I can't tell which window is active, so I didn't type anything."
    if target in config.NO_TYPE_PROCESSES:
        return "The active window is a terminal or code editor, so I didn't type there for safety. Click the window you want first."
    if target == "explorer.exe":  # desktop, taskbar or a folder window: typing there does nothing useful
        return "The desktop or a folder window is active, so I didn't type. Click the window you want first."

    import pyperclip

    try:
        previous = pyperclip.paste()
    except Exception:
        previous = None
    try:
        pyperclip.copy(text)
        time.sleep(0.1)
        _press_ctrl_v()
        time.sleep(0.4)  # let the app read the clipboard before we restore it
    finally:
        if previous is not None:
            try:
                pyperclip.copy(previous)
            except Exception:
                pass
    log.info("[tool] typed %d characters into %s", len(text), target)
    return "Done, I typed it."


def get_time() -> str:
    now = datetime.now()
    hour = now.strftime("%I").lstrip("0")
    return f"It's {hour}:{now:%M %p} on {now:%A, %B} {now.day}, {now.year}."


def web_search(query: str) -> str:
    query = (query or "").strip()
    if not query:
        return "What should I search for?"
    url = "https://www.google.com/search?q=" + quote_plus(query)
    if not webbrowser.open(url):
        return "I couldn't open your browser."
    return f"Searching Google for {query}."


# ====================================================================== Claude Agent SDK wrappers
def _result(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}]}


async def _run(name: str, fn, *args) -> dict:
    """Run a blocking tool off the event loop; log it; never let an exception escape."""
    shown = ", ".join(repr(a) for a in args)
    log.info("[tool] %s(%s)", name, shown)
    try:
        text = await asyncio.to_thread(fn, *args)
    except Exception as e:
        log.exception("[tool] %s crashed", name)
        text = f"The {name} tool failed: {e}"
    log.info("[tool] -> %s", text)
    return _result(text)


def build_server():
    """Return (mcp_server, allowed_tool_names) for ClaudeAgentOptions."""
    from claude_agent_sdk import create_sdk_mcp_server, tool

    apps = _allowed_list()

    @tool("open_app", f"Open an application on this Windows PC. Only these are allowed: {apps}. "
          "Pass the app name as the user said it (e.g. 'Microsoft Word').", {"name": str})
    async def t_open_app(args):
        return await _run("open_app", open_app, args.get("name", ""))

    @tool("close_app", f"Close an application. Only these are allowed: {apps}. "
          "The tool itself asks the user 'Are you sure?' out loud when needed, so do NOT ask first.",
          {"name": str})
    async def t_close_app(args):
        return await _run("close_app", close_app, args.get("name", ""))

    @tool("type_text", "Type text into the window that is currently active (e.g. a Word document "
          "just opened with open_app). Use the exact words the user wants typed, with normal "
          "capitalisation and punctuation.", {"text": str})
    async def t_type_text(args):
        return await _run("type_text", type_text, args.get("text", ""))

    @tool("get_time", "Get the current local time and date.", {})
    async def t_get_time(args):
        return await _run("get_time", get_time)

    @tool("web_search", "Open the user's default browser with a Google search for the query.",
          {"query": str})
    async def t_web_search(args):
        return await _run("web_search", web_search, args.get("query", ""))

    tools = [t_open_app, t_close_app, t_type_text, t_get_time, t_web_search]
    server = create_sdk_mcp_server(name="pc", version="1.0.0", tools=tools)
    allowed = [f"mcp__pc__{n}" for n in ("open_app", "close_app", "type_text", "get_time", "web_search")]
    return server, allowed


# ====================================================================== offline fallback (no Claude)
_OPEN = r"^(?:please )?(?:open|launch|start|run)(?: up)? (.+)$"
_CLOSE = r"^(?:please )?(?:close|quit|exit|shut)(?: down)? (.+)$"
_TYPE = r"^(?:please )?type(?: out)? (.+)$"  # not "write": "write me a poem" isn't a typing request
_TIME = r"\b(time|date|day is it|what day|today's date)\b"
_SEARCH = r"^(?:search|google|look up)(?: for)? (.+)$"


def handle_offline(command: str) -> str | None:
    """Simple keyword matching for when Claude can't be reached. None = not understood."""
    c = " ".join(re.sub(r"[^\w\s']", " ", command.lower()).split())
    if m := re.match(_OPEN, c):
        log.info("[offline] open_app(%r)", m.group(1))
        return open_app(m.group(1))
    if m := re.match(_CLOSE, c):
        log.info("[offline] close_app(%r)", m.group(1))
        return close_app(m.group(1))
    if m := re.match(_TYPE, command.strip(), flags=re.IGNORECASE):  # keep original casing/punctuation
        log.info("[offline] type_text(...)")
        return type_text(m.group(1))
    if re.search(_TIME, c):
        log.info("[offline] get_time()")
        return get_time()
    if re.match(_SEARCH, c):
        return "I'm offline, so I can't search the web right now."
    return None


# ====================================================================== self-test (keyboard, no mic, no Claude)
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    set_confirm(lambda q: input(f"WENDY: {q} (yes/no) > ").strip().lower() in config.CONFIRM_YES)

    print("Type a command, e.g.  open notepad | type hello there | what time is it | "
          "close notepad | search for weather | open photoshop     (blank line to quit)")
    print("Tip: for 'type ...', the text goes into whatever window is in front after 3 seconds.")
    while True:
        cmd = input("YOU> ").strip()
        if not cmd:
            break
        if cmd.lower().startswith(("type ", "write ")):
            print("   (click the target window now... 3 seconds)")
            time.sleep(3)
        if cmd.lower().startswith(("search", "google", "look up")):  # online-only tool; test it directly
            reply = web_search(re.sub(r"^(search|google|look up)( for)?\s*", "", cmd, flags=re.I))
        else:
            reply = handle_offline(cmd)
        print("WENDY:", reply or "Sorry, I can't do that yet.")
