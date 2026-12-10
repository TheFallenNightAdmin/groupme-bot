import os
import time
import random
import requests
from collections import deque
from flask import Flask, request

app = Flask(__name__)

BOT_ID = os.environ["bfe86b078ceb8fd52deb4b4f3c"]
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY")  # optional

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


def ai_reply(name, text):
    line = f"{name}: {text}"
    if not ANTHROPIC_KEY:
        return random.choice(FALLBACK_REPLIES)
    try:
        messages = list(history) + [{"role": "user", "content": line}]
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": ANTHROPIC_KEY,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": "claude-sonnet-5-5",
                "max_tokens": 150,
                "system": SYSTEM_PROMPT,
                "messages": messages,
            },
            timeout=15,
        )
        r.raise_for_status()
        reply = r.json()["content"][0]["text"].strip()
        history.append({"role": "user", "content": line})
        history.append({"role": "assistant", "content": reply})
        return reply
    except Exception as e:
        print("AI error:", e)
        return random.choice(FALLBACK_REPLIES)


def send(text):
    requests.post(
        "https://api.groupme.com/v3/bots/post",
        json={"bot_id": BOT_ID, "text": text[:1000]},
        timeout=10,
    )


@app.route("/", methods=["POST"])
def callback():
    data = request.get_json(force=True, silent=True) or {}

    # Never respond to bots (including ourselves), or it would loop forever
    if data.get("sender_type") != "user":
        return "ok", 200

    text = (data.get("text") or "").strip()
    if not text:
        return "ok", 200

    time.sleep(random.uniform(1, 3))
    send(ai_reply(data.get("name", "friend"), text))
    return "ok", 200


@app.route("/", methods=["GET"])
def health():
    return "bot is alive", 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
