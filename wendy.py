"""
WENDY - a voice assistant that runs Claude (Agent SDK) on your Windows PC.

Setup:
  pip install claude-agent-sdk SpeechRecognition pyaudio pyttsx3
  setx ANTHROPIC_API_KEY "sk-ant-..."   (then open a new terminal)
Run:
  python wendy.py
Say "Wendy", wait for "Yes?", then say e.g. "open Microsoft Word".
"""
import asyncio
import os

import pyttsx3
import speech_recognition as sr
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    TextBlock,
    create_sdk_mcp_server,
    tool,
)

WAKE_WORD = "wendy"

# Only these apps can be opened. Add more as you like.
ALLOWED_APPS = {
    "word": "winword",
    "excel": "excel",
    "powerpoint": "powerpnt",
    "notepad": "notepad",
    "calculator": "calc",
    "chrome": "chrome",
    "file explorer": "explorer",
}

# ---------- Mouth ----------
voice = pyttsx3.init()


def say(text: str):
    print(f"WENDY: {text}")
    voice.say(text)
    voice.runAndWait()


# ---------- Ears ----------
recognizer = sr.Recognizer()
mic = sr.Microphone()


def listen(timeout=None, phrase_limit=6) -> str:
    with mic as source:
        recognizer.adjust_for_ambient_noise(source, duration=0.3)
        try:
            audio = recognizer.listen(source, timeout=timeout, phrase_time_limit=phrase_limit)
            return recognizer.recognize_google(audio).lower()  # free, needs internet
        except (sr.WaitTimeoutError, sr.UnknownValueError):
            return ""
        except sr.RequestError as e:
            print("Speech service error:", e)
            return ""


# ---------- Hands (tools Claude may call) ----------
@tool("open_app", "Open an application on this Windows PC.", {"name": str})
async def open_app(args):
    name = args["name"].lower().replace("microsoft ", "").strip()
    exe = ALLOWED_APPS.get(name)
    if not exe:
        return {"content": [{"type": "text", "text": f"'{name}' is not allowed. Allowed: {', '.join(ALLOWED_APPS)}"}]}
    os.startfile(exe)
    return {"content": [{"type": "text", "text": f"Opened {name}."}]}


pc_tools = create_sdk_mcp_server(name="pc", version="1.0.0", tools=[open_app])

options = ClaudeAgentOptions(
    system_prompt=(
        "You are Wendy, a voice assistant on the user's Windows PC. "
        "Use your tools to carry out commands. Replies are spoken aloud, "
        "so answer in one short sentence with no markdown."
    ),
    mcp_servers={"pc": pc_tools},
    allowed_tools=["mcp__pc__open_app"],  # Claude can use ONLY this tool
    max_turns=3,
)


# ---------- Brain ----------
async def main():
    async with ClaudeSDKClient(options=options) as claude:
        say("Wendy is ready.")
        while True:
            heard = await asyncio.to_thread(listen, None, 3)
            if WAKE_WORD not in heard:
                continue

            # Allow "Wendy, open Word" in one breath
            command = heard.split(WAKE_WORD, 1)[1].strip(" ,.")
            if not command:
                say("Yes?")
                command = await asyncio.to_thread(listen, 5, 8)
            if not command:
                say("I didn't catch that.")
                continue
            if command in ("stop", "goodbye", "exit"):
                say("Goodbye.")
                break

            print(f"YOU: {command}")
            await claude.query(command)
            reply = ""
            async for msg in claude.receive_response():
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, TextBlock):
                            reply += block.text
            say(reply.strip() or "Done.")


if __name__ == "__main__":
    asyncio.run(main())
