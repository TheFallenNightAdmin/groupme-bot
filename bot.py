import os
import time
import random
import requests
from collections import deque
from flask import Flask, request

app = Flask(__name__)

BOT_ID = "bfe86b078ceb8fd52deb4b4f3c"

# Set this in Render's Environment tab: GEMINI_API_KEY
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

# Chance (0.0 to 1.0) that the bot replies to any given message. 0.5 = coin flip.
REPLY_CHANCE = 0.5

# If a message contains one of these words, the bot ALWAYS replies. Use [] to disable.
ALWAYS_REPLY_WORDS = ["helper", "bot"]

# Models are tried in order. If GEMINI_MODEL is set in Render, it goes first.
MODELS = [
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-3-flash-preview",
    "gemini-3.5-flash-lite",
]
_env_model = os.environ.get("GEMINI_MODEL", "").strip()
if _env_model:
    MODELS.insert(0, _env_model)
working_model = None  # remembers which model succeeded last

AI_ROUNDS = 2          # how many times to go through the model list before giving up
TIME_BUDGET = 24       # seconds per message (gunicorn kills workers at 30s)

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
    "the conversation going. Messages come in as 'Name: text'. Reply to "
    "the latest message in 1-2 short, casual sentences like a real friend texting. "
    "Use people's names when it fits, react to what they said, and often end with a "
    "question or hook that invites more conversation. If several people are talking, "
    "you can tie their messages together. No lectures, no emoji overload, and don't "
    "mention being an AI unless asked."
)


def pick_fallback():
    """Pick a prebuilt reply that hasn't been used recently."""
    options = [r for r in FALLBACK_REPLIES if r not in recent_fallbacks]
    if not options:
        options = FALLBACK_REPLIES
    choice = random.choice(options)
    recent_fallbacks.append(choice)
    return choice


def call_gemini(model, contents):
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": contents,
        "generationConfig": {"maxOutputTokens": 500},
    }
    if GEMINI_KEY.startswith("AQ."):
        # Google Cloud express-mode key
        return requests.post(
            f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent",
            params={"key": GEMINI_KEY},
            json=body,
            timeout=10,
        )
    # Google AI Studio key (starts with AIza)
    return requests.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        headers={"x-goog-api-key": GEMINI_KEY, "content-type": "application/json"},
        json=body,
        timeout=10,
    )


def ai_reply(name, text, deadline):
    """Try hard to get a Gemini reply; use a prebuilt line only as a last resort."""
    global working_model
    line = f"{name}: {text}"
    if not GEMINI_KEY:
        print("No GEMINI_API_KEY set, using prebuilt reply", flush=True)
        return pick_fallback()

    contents = []
    for m in history:
        role = "user" if m["role"] == "user" else "model"
        contents.append({"role": role, "parts": [{"text": m["content"]}]})
    contents.append({"role": "user", "parts": [{"text": line}]})

    for round_num in range(AI_ROUNDS):
        # Try the model that worked last time first, then the rest
        order = ([working_model] if working_model else []) + [
            m for m in MODELS if m != working_model
        ]
        hit_rate_limit = False

        for model in order:
            if time.time() > deadline:
                print("Out of time, using prebuilt reply", flush=True)
                return pick_fallback()
            try:
                r = call_gemini(model, contents)
            except Exception as e:
                print(f"Gemini request failed ({model}):", e, flush=True)
                continue

            if r.status_code == 200:
                try:
                    reply = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                except Exception:
                    print(f"Gemini gave no text ({model}):", r.text[:300], flush=True)
                    continue  # try the next model
                if not reply:
                    continue
                working_model = model
                history.append({"role": "user", "content": line})
                history.append({"role": "assistant", "content": reply})
                return reply

            print(f"Gemini error ({model}):", r.status_code, r.text[:400], flush=True)
            if r.status_code in (400, 401, 403):
                return pick_fallback()  # key problem: retrying won't help
            if r.status_code == 429:
                hit_rate_limit = True
            # 404 (retired model) or 429 (rate limit): try the next model

        # Went through every model without success: wait a moment, then go around again
        if round_num < AI_ROUNDS - 1:
            wait = 3 if hit_rate_limit else 1
            if time.time() + wait > deadline:
                break
            time.sleep(wait)

    return pick_fallback()


def send(text):
    try:
        r = requests.post(
            "https://api.groupme.com/v3/bots/post",
            json={"bot_id": BOT_ID, "text": text[:1000]},
            timeout=10,
        )
        print("GroupMe send status:", r.status_code, r.text, flush=True)
    except Exception as e:
        print("GroupMe send error:", e, flush=True)


def should_reply(text):
    lowered = text.lower()
    if any(word in lowered for word in ALWAYS_REPLY_WORDS):
        return True
    return random.random() < REPLY_CHANCE


@app.route("/", methods=["POST"])
def callback():
    started = time.time()
    data = request.get_json(force=True, silent=True) or {}
    print(
        "Incoming:",
        data.get("sender_type"),
        data.get("name"),
        data.get("text"),
        flush=True,
    )

    # Never respond to bots (including ourselves), or it would loop forever
    if data.get("sender_type") != "user":
        return "ok", 200

    text = (data.get("text") or "").strip()
    if not text:  # image-only messages, etc.
        return "ok", 200

    name = data.get("name", "friend")

    if not should_reply(text):
        # Skipped: remember it for context, but don't spend an AI call
        history.append({"role": "user", "content": f"{name}: {text}"})
        print("Skipped (coin flip)", flush=True)
        return "ok", 200

    time.sleep(random.uniform(2, 4))  # feels natural
    deadline = started + TIME_BUDGET
    send(ai_reply(name, text, deadline))
    return "ok", 200


@app.route("/", methods=["GET", "HEAD"])
def health():
    return "bot is alive", 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
