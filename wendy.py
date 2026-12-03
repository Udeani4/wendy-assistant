"""
WENDY - a voice assistant for your Windows PC, powered by Claude (Agent SDK).

Say "Wendy" -> she says "Yes?" -> say a command.  Or in one breath: "Wendy, open Word".
"Wendy, goodbye" (or "Wendy, stop") shuts her down.

Run:
    python wendy.py              normal (voice)
    python wendy.py --offline    pretend there's no internet (tests offline mode)
    python wendy.py --text       type commands instead of speaking (tests Claude + tools, no mic)
    python wendy.py --debug      extra log detail (ignored speech, Google's other guesses)

Needs ANTHROPIC_API_KEY set as a Windows environment variable (never printed).
"""
import asyncio
import logging
import os
import sys
import threading
import time

import config
import stt
import tools
from listener import Listener, MicError, is_stop_command
from speaker import say

log = logging.getLogger("wendy")

OFFLINE_REPLY = "I'm offline, I can't reach my brain right now."

SYSTEM_PROMPT = f"""You are Wendy, a voice assistant running on the user's Windows PC.
Everything you write is read aloud by a text-to-speech voice.

How to reply:
- Reply in ONE short, friendly sentence. No markdown, lists, emoji, or code.
- Act, don't ask: if the request is clear, call the tool straight away.
- The user's words come from speech recognition and may be slightly wrong
  (e.g. "world" for "Word", "clothes" for "close") or have the last word cut short
  (e.g. "Wend" for "Wendy"). Pick the obvious meaning.

What you can do:
- Only use the tools you have: open_app, close_app, type_text, get_time, web_search.
- Allowed apps: {", ".join(config.ALLOWED_APPS)}. If asked to open or close anything else,
  say you're not allowed to yet.
- "Open Word and type X": call open_app, then type_text with X.
- close_app asks the user "Are you sure?" by itself. Never ask for confirmation yourself,
  and if the tool says the user declined, just accept it.
- Anything else that would change the PC (deleting, sending, installing, settings, files):
  say "I can't do that yet."
{"- Short general-knowledge questions: answer in one sentence from your own knowledge."
 if config.ALLOW_GENERAL_QUESTIONS else
 "- For anything the tools don't cover, say you can't do that yet."}
- For things that need live information (news, weather, prices), use web_search.
"""

# Plain-words messages for Claude errors.
_API_ERRORS = {
    "authentication_failed": "My Claude API key was rejected. Please check ANTHROPIC_API_KEY.",
    "billing_error": "My Claude account has a billing problem, so I can't think right now.",
    "rate_limit": "Claude is busy right now. Please try again in a moment.",
    "server_error": "Claude's servers had a problem. Please try again.",
    "invalid_request": "Claude didn't accept that request.",
}


def _cli_stderr(line: str) -> None:
    """Claude Code's background messages: hidden unless --debug, but real errors still show."""
    line = line.strip()
    if not line:
        return
    if "connectors are disabled" in line:  # expected: Wendy deliberately uses the API key
        log.debug("[claude-cli] %s", line)
    elif any(w in line.lower() for w in ("error", "failed", "invalid", "denied")):
        log.warning("[claude-cli] %s", line)
    else:
        log.debug("[claude-cli] %s", line)


class Brain:
    """One persistent Claude session, reset every few commands to keep cost down."""

    def __init__(self):
        self.client = None
        self._lock = asyncio.Lock()       # warm-up and first command must not both connect
        self._session_cost = 0.0
        self.commands_in_session = 0
        self.last_used = 0.0
        self._server, self._allowed = tools.build_server()

    def _options(self):
        from claude_agent_sdk import ClaudeAgentOptions

        return ClaudeAgentOptions(
            system_prompt=SYSTEM_PROMPT,
            model=config.CLAUDE_MODEL,
            # --- lock-down: Claude can ONLY use Wendy's tools ---
            tools=[],                      # no built-in tools at all (no shell, files, web)
            mcp_servers={"pc": self._server},
            allowed_tools=self._allowed,   # our 5 tools run without a permission prompt
            permission_mode="dontAsk",     # anything else is denied, never prompted
            strict_mcp_config=True,        # ignore any other MCP servers on this PC
            setting_sources=[],            # ignore ~/.claude settings, hooks, CLAUDE.md
            # --- cost / runaway limits ---
            max_turns=config.MAX_AGENT_TURNS,
            max_budget_usd=config.MAX_BUDGET_USD_PER_SESSION,
            cwd=os.path.dirname(os.path.abspath(__file__)),
            stderr=_cli_stderr,            # route Claude Code's own messages into our log
        )

    async def _connect(self):
        from claude_agent_sdk import ClaudeSDKClient

        if self.client is not None:
            idle = time.monotonic() - self.last_used
            if (self.commands_in_session >= config.CONTEXT_RESET_AFTER_COMMANDS
                    or idle > config.CONTEXT_RESET_AFTER_IDLE_SECONDS):
                log.info("[claude] starting a fresh conversation")
                await self.close()
        if self.client is None:
            log.info("[claude] connecting...")
            started = time.monotonic()
            client = ClaudeSDKClient(options=self._options())
            await client.connect()
            self.client = client
            self.commands_in_session = 0
            self._session_cost = 0.0
            self.last_used = time.monotonic()
            log.info("[claude] connected (%.1fs)", time.monotonic() - started)

    async def warm_up(self):
        """Connect in the background at start-up so the first command is quick."""
        try:
            async with self._lock:
                await self._connect()
        except Exception as e:
            log.warning("[claude] couldn't connect yet (%s: %s); will retry on the first command.",
                        type(e).__name__, e)

    async def close(self):
        if self.client is not None:
            client, self.client = self.client, None
            try:
                await client.disconnect()
            except Exception as e:
                log.debug("[claude] disconnect: %s", e)

    async def ask(self, command: str) -> str:
        """Send one command to Claude; return the sentence to speak."""
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock

        async with self._lock:
            await self._connect()
        self.commands_in_session += 1
        self.last_used = time.monotonic()

        texts: list[str] = []
        api_error = None
        result = None

        async def run():
            nonlocal api_error, result
            await self.client.query(command)
            async for msg in self.client.receive_response():
                if isinstance(msg, AssistantMessage):
                    if msg.error:
                        api_error = msg.error
                    for block in msg.content:
                        if isinstance(block, TextBlock) and block.text.strip():
                            texts.append(block.text.strip())
                        elif isinstance(block, ToolUseBlock):
                            log.info("[claude] calls %s %s", block.name.replace("mcp__pc__", ""), block.input)
                elif isinstance(msg, ResultMessage):
                    result = msg

        try:
            await asyncio.wait_for(run(), timeout=config.CLAUDE_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            log.error("[claude] no answer after %ss", config.CLAUDE_TIMEOUT_SECONDS)
            await self.close()
            return "Claude took too long to answer, so I gave up on that one."

        if result is not None:
            cost = "?"
            if result.total_cost_usd is not None:  # SDK reports a running total for the session
                cost = f"${result.total_cost_usd - self._session_cost:.4f}"
                self._session_cost = result.total_cost_usd
            log.info("[claude] done: %s, %d turn(s), cost %s", result.subtype, result.num_turns, cost)
            if result.subtype == "error_max_turns":
                done_so_far = (texts[-1] + " ") if texts else ""
                return done_so_far + "That took too many steps, so I stopped."
            if result.subtype == "error_max_budget_usd":
                await self.close()
                return "That was getting too expensive, so I stopped."
        if api_error:
            log.error("[claude] API error: %s", api_error)
            await self.close()
            return _API_ERRORS.get(api_error, "Something went wrong talking to Claude.")
        if result is not None and result.is_error:
            log.error("[claude] error result: %s %s", result.subtype, (result.result or "")[:300])
            await self.close()
            return "Something went wrong talking to Claude."

        # Speak only the final sentence(s): earlier texts are usually "Let me open Word..."
        return texts[-1] if texts else "Done."


async def handle(command: str, brain: Brain) -> str:
    """Decide who answers: Claude when online, simple keyword matching when offline."""
    if not stt.is_online():
        log.info("[route] offline -> keyword matching")
        reply = await asyncio.to_thread(tools.handle_offline, command)
        return reply or OFFLINE_REPLY

    try:
        return await brain.ask(command)
    except Exception as e:
        # CLI missing, connection dropped, process crashed... say it plainly, then try offline.
        log.error("[claude] %s: %s", type(e).__name__, e)
        await brain.close()
        reply = await asyncio.to_thread(tools.handle_offline, command)
        if reply:
            return reply
        return "I couldn't reach Claude just now. Please try again."


def _setup_logging(debug: bool):
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    log.setLevel(logging.DEBUG if debug else logging.INFO)


async def main():
    args = set(sys.argv[1:])
    _setup_logging("--debug" in args)
    if "--offline" in args:
        config.FORCE_OFFLINE = True
    text_mode = "--text" in args

    if not os.environ.get("ANTHROPIC_API_KEY"):
        log.warning("[setup] ANTHROPIC_API_KEY is not set. Online commands will fail; "
                    "offline commands still work. (Set it, then open a NEW terminal.)")

    stt.start()
    stop_event = threading.Event()

    # ---- ears (or keyboard in --text mode) ----
    listener = None
    if text_mode:
        tools.set_confirm(lambda q: (say(q), input("   (yes/no) > ").strip().lower() in config.CONFIRM_YES)[1])
    else:
        try:
            listener = await asyncio.to_thread(Listener, stop_event)
        except MicError as e:
            say(str(e))
            return
        tools.set_confirm(listener.confirm)

    brain = Brain()
    status = "" if stt.is_online() else " I'm offline, so I can only do simple things like opening apps."
    await asyncio.to_thread(say, "Wendy is ready." + status)
    if text_mode:
        print("Type commands as if you said them after 'Wendy' (blank line or 'goodbye' to quit).")

    def first_input():
        if text_mode:
            return asyncio.to_thread(input, "YOU> ")
        return asyncio.to_thread(listener.wait_for_wake)

    # Start listening right away (in a thread) while Claude connects here in the
    # main task, so the slow first connection is hidden behind your first command.
    pending = asyncio.create_task(first_input())
    awaiting_answer = False  # True right after Wendy asked YOU a question
    try:
        if stt.is_online():
            await brain.warm_up()

        while True:
            # ---------- 1. wait for a command ----------
            try:
                if awaiting_answer and not text_mode:
                    # Wendy just asked a question ("Which city?"): answer without "Wendy".
                    awaiting_answer = False
                    log.info("[listen] waiting for your answer (no need to say Wendy)...")
                    raw = await asyncio.to_thread(listener.listen_command, config.FOLLOWUP_WAIT_SECONDS)
                    if not raw:
                        continue  # no answer: go back to waiting for "Wendy"
                elif pending is not None:
                    raw, pending = await pending, None
                elif text_mode:
                    raw = await asyncio.to_thread(input, "YOU> ")
                else:
                    raw = await asyncio.to_thread(listener.wait_for_wake)

                if text_mode:
                    command = (raw or "").strip().lower()
                    if not command:
                        command = "goodbye"
                else:
                    command = raw
                    if command is None:
                        break
                    if command == "":
                        await asyncio.to_thread(say, "Yes?")
                        command = await asyncio.to_thread(listener.listen_command)
                    if not command:
                        await asyncio.to_thread(say, "I didn't catch that.")
                        continue
                    command = await asyncio.to_thread(listener.complete_command, command)
            except EOFError:  # --text mode and the keyboard input ended
                command = "goodbye"
            except stt.STTError as e:
                await asyncio.to_thread(say, str(e))
                await asyncio.sleep(3)  # don't repeat the same error in a tight loop
                continue
            except MicError as e:
                await asyncio.to_thread(say, str(e))
                await asyncio.sleep(5)
                try:
                    listener = await asyncio.to_thread(Listener, stop_event)
                    tools.set_confirm(listener.confirm)
                except MicError:
                    pass
                continue

            log.info("YOU: %s", command)

            # ---------- 2. stop? ----------
            if is_stop_command(command):
                await asyncio.to_thread(say, "Goodbye.")
                break

            # ---------- 3. act + 4. speak ----------
            try:
                reply = await handle(command, brain)
            except Exception:
                log.exception("[error] unexpected problem handling %r", command)
                reply = "Sorry, something went wrong with that one."
            await asyncio.to_thread(say, reply)
            awaiting_answer = reply.rstrip().endswith("?")
    finally:
        stop_event.set()
        await brain.close()
        log.info("[wendy] stopped")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopped.")
