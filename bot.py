import os
import time
import random
import requests
from collections import deque
from flask import Flask, request

app = Flask(__name__)

BOT_ID = "bfe86b078ceb8fd52deb4b4f3c"

# Render's Environment tab overrides the key below if you set GEMINI_API_KEY there.
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip() or "AQ.Ab8RN6IJVCEmKYLkSq2QIHx-CUIFku8PpBuphypLM5_aS5Khog"

# Models are tried in this order. If GEMINI_MODEL is set in Render, it goes first.
MODELS = ["gemini-2.5-flash-lite", "gemini-3.5-flash-lite", "gemini-2.5-flash"]
_env_model = os.environ.get("GEMINI_MODEL", "").strip()
if _env_model:
    MODELS.insert(0, _env_model)
working_model = None  # remembers which model succeeded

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
]

SYSTEM_PROMPT = (
    "You are a friendly, funny member of a GroupMe group chat. Your job is to keep "
    "the conversation going at all times. Messages come in as 'Name: text'. Reply to "
    "the latest message in 1-2 short, casual sentences like a real friend texting. "
    "Use people's names when it fits, react to what they said, and often end with a "
    "question or hook that invites more conversation. If several people are talking, "
    "you can tie their messages together. No lectures, no emoji overload, and don't "
    "mention being an AI unless asked."
)


def call_gemini(model, contents):
    return requests.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        headers={"x-goog-api-key": GEMINI_KEY, "content-type": "application/json"},
        json={
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": contents,
            "generationConfig": {"maxOutputTokens": 400},
        },
        timeout=15,
    )


def ai_reply(name, text):
    """Generate a reply with Gemini; fall back to canned lines on any failure."""
    global working_model
    line = f"{name}: {text}"
    if not GEMINI_KEY:
        print("No Gemini key set, using canned reply", flush=True)
        return random.choice(FALLBACK_REPLIES)

    contents = []
    for m in history:
        role = "user" if m["role"] == "user" else "model"
        contents.append({"role": role, "parts": [{"text": m["content"]}]})
    contents.append({"role": "user", "parts": [{"text": line}]})

    # Try the model that worked last time first, then the rest
    order = ([working_model] if working_model else []) + [
        m for m in MODELS if m != working_model
    ]

    for model in order:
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
                return random.choice(FALLBACK_REPLIES)
            working_model = model
            history.append({"role": "user", "content": line})
            history.append({"role": "assistant", "content": reply})
            return reply

        print(f"Gemini error ({model}):", r.status_code, r.text[:300], flush=True)
        if r.status_code in (400, 401, 403, 429):
            # Key problem or rate limit: another model won't help
            break
        # 404 etc: this model may be retired, try the next one

    return random.choice(FALLBACK_REPLIES)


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


@app.route("/", methods=["POST"])
def callback():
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

    time.sleep(random.uniform(1, 3))  # feels less robotic
    send(ai_reply(data.get("name", "friend"), text))
    return "ok", 200


@app.route("/", methods=["GET", "HEAD"])
def health():
    return "bot is alive", 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
