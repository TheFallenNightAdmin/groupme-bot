import os
import time
import random
import requests
from collections import deque
from flask import Flask, request

app = Flask(__name__)

BOT_ID = "bfe86b078ceb8fd52deb4b4f3c"

# Set this in Render's Environment tab: OPENROUTER_API_KEY
OPENROUTER_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()

# The bot replies once after every N human messages, where N is randomly 3 or 4.
MIN_GAP = 3
MAX_GAP = 4

# Words that make the bot reply right away (doesn't reset the counter). Empty = off.
# Example: ALWAYS_REPLY_WORDS = ["helper"]
ALWAYS_REPLY_WORDS = []

# Free models, tried in order. "openrouter/free" picks an available free model for you.
# If OPENROUTER_MODEL is set in Render, it goes first.
MODELS = ["openrouter/free", "openai/gpt-oss-20b:free"]
_env_model = os.environ.get("OPENROUTER_MODEL", "").strip()
if _env_model:
    MODELS.insert(0, _env_model)

TIME_BUDGET = 24         # seconds per message (gunicorn kills workers at 30s)
COOLDOWN_SECONDS = 180   # after a rate limit, skip AI calls for this long
ai_paused_until = 0.0

# Message counter state
messages_since_reply = 0
next_reply_at = random.randint(MIN_GAP, MAX_GAP)

history = deque(maxlen=16)  # recent chat context for the AI

FALLBACK_REPLIES = [
    "lol wait say more",
    "okay but why though",
    "no way, tell me everything",
    "that's actually wild",
    "hold on, I need context",
    "respectfully... what??",
    "I'm listening, keep going",
    "ok that's kind of a hot take",
    "and then what happened?",
    "valid. continue.",
    "bro what",
    "ok hold up, run that back",
    "I have so many questions right now",
    "you can't just say that and leave us hanging",
    "wait wait wait",
    "ngl I did not see that coming",
    "this chat never disappoints",
    "okay but who started it",
    "the plot thickens",
    "I'm gonna need the full story",
    "that's either genius or a terrible idea",
    "see this is why I check the chat",
    "go on, I'm invested now",
    "honestly? kind of fair",
    "not me reading this with popcorn",
    "okay that deserves a follow-up",
    "say that again but slower",
    "I can't tell if that's a joke or not",
    "plot twist",
    "someone else back me up here",
    "ok but zoom out, what's the bigger picture",
    "that took a turn",
    "I respect the confidence",
    "mmm tell me more",
    "wow ok",
    "now THAT'S a take",
    "and you're just telling us this now?",
    "hang on, rewinding the chat real quick",
    "who else is seeing this",
    "I need a minute to process that one",
    "accurate, unfortunately",
    "can we get a vote on this",
    "the lack of context is killing me",
    "nope, not letting that go, explain",
    "ok I'm hooked, what's next",
]

recent_fallbacks = deque(maxlen=20)

SYSTEM_PROMPT = (
    "You are a friendly, funny member of a GroupMe group chat. Your job is to keep "
    "the conversation going. Messages come in as 'Name: text'. You only chime in "
    "occasionally, so make it count: reply to the latest message, speaking directly "
    "to the person who sent it (use their name), in 1-2 short, casual sentences like "
    "a real friend texting. React to what they said and often end with a question or "
    "hook that invites them to keep talking. No lectures, no emoji overload, and don't "
    "mention being an AI unless asked. Reply with just your message, nothing else."
)


def pick_fallback():
    """Pick a prebuilt reply that hasn't been used recently."""
    options = [r for r in FALLBACK_REPLIES if r not in recent_fallbacks]
    if not options:
        options =
