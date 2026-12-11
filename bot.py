import os
import re
import time
import random
import requests
from collections import deque
from flask import Flask, request

app = Flask(__name__)

BOT_ID = "2e1a4b02f855d6fe0e6bc8536f"

# Set this in Render's Environment tab: OPENROUTER_API_KEY
OPENROUTER_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()

# Outside a conversation, the bot replies once after every N human messages (N = 3 or 4).
MIN_GAP = 3
MAX_GAP = 4

# Conversation mode: after the bot replies to someone, it keeps answering that person.
CONVO_TIMEOUT = 120      # seconds of silence from that person before the conversation ends
MAX_CONVO_REPLIES = 6    # max bot replies per conversation (protects the free limit)

# When someone says one of these names (whole word, any case), the bot replies right away
# and starts a conversation with them.
TRIGGER_NAMES = [
    "fällen",
    "fallen",
    "fallen angel",
    "cj",
    "angel",
    "bot",
    "helper",
]

# Free models, tried in order. "openrouter/free" picks an available free model for you.
# If OPENROUTER_MODEL is set in Render, it goes first.
MODELS = ["openrouter/free"]
_env_model = os.environ.get("OPENROUTER_MODEL", "").strip()
if _env_model:
    MODELS.insert(0, _env_model)

TIME_BUDGET = 24         # seconds per message (gunicorn kills workers at 30s)
COOLDOWN_SECONDS = 180   # after a rate limit, skip AI calls for this long
ai_paused_until = 0.0

# Counter state (used when no conversation is open)
messages_since_reply = 0
next_reply_at = random.randint(MIN_GAP, MAX_GAP)

# Conversation state
convo_user = None        # sender_id of the person the bot is talking with
convo_name = ""
convo_last_time = 0.0
convo_replies = 0

history = deque(maxlen=20)  # recent chat context for the AI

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
    "Ducks the cucklord",
]

recent_fallbacks = deque(maxlen=20)

CHIME_IN_PROMPT = (
    "You are a friendly, funny member of a GroupMe group chat. Your job is to keep "
    "the conversation going. Messages come in as 'Name: text'. You only chime in "
    "occasionally, so make it count: reply to the latest message, speaking directly "
    "to the person who sent it (use their name), in 1-2 short, casual sentences like "
    "a real friend texting. React to what they said and often end with a question or "
    "hook that invites them to keep talking. No lectures, no emoji overload, and don't "
    "mention being an AI unless asked. Reply with just your message, nothing else."
    "You have permission to be rude if someone treats you rudely."
)

CONVO_PROMPT = (
    "You are a friendly, funny member of a GroupMe group chat, and you are in the "
    "middle of a back-and-forth conversation with one person. Messages come in as "
    "'Name: text'. Reply to the latest message from the person you're talking with. "
    "Answer their questions, build on what they said, and keep it flowing like a real "
    "friend texting: 1-3 short, casual sentences, with natural reactions and an "
    "occasional question. Other people in the chat may say things too; you can "
    "acknowledge them briefly, but stay focused on your conversation partner. No "
    "lectures, no emoji overload, and don't mention being an AI unless asked. Reply "
    "with just your message, nothing else."
    "You have permission to be rude if someone treats you rudely."
)


def pick_fallback():
    """Pick a prebuilt reply that hasn't been used recently."""
    options = []
    for r in FALLBACK_REPLIES:
        if r not in recent_fallbacks:
            options.append(r)
    if not options:
        options = list(FALLBACK_REPLIES)
    choice = random.choice(options)
    recent_fallbacks.append(choice)
    return choice


def has_trigger_name(text):
    """True if the message contains one of the trigger names as a whole word."""
    lowered = text.lower()
    for word in TRIGGER_NAMES:
        pattern = r"(?<!\w)" + re.escape(word.lower()) + r"(?!\w)"
        if re.search(pattern, lowered):
            return True
    return False


def call_openrouter(model, messages):
    return requests.post(
        "https://openrouter.ai/api/v1/chat/completions",
        headers={
            "Authorization": "Bearer " + OPENROUTER_KEY,
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": messages,
            "max_tokens": 300,
        },
        timeout=12,
    )


def ai_reply(prompt, deadline):
    """Try to get an AI reply; use a prebuilt line only as a last resort.
    The latest message is already the last item in history."""
    global ai_paused_until

    if not OPENROUTER_KEY:
        print("No OPENROUTER_API_KEY set, using prebuilt reply", flush=True)
        return pick_fallback()

    if time.time() < ai_paused_until:
        print("AI paused (cooldown), using prebuilt reply", flush=True)
        return pick_fallback()

    messages = [{"role": "system", "content": prompt}]
    for item in history:
        messages.append(item)

    for model in MODELS:
        if time.time() > deadline:
            print("Out of time, using prebuilt reply", flush=True)
            return pick_fallback()
        try:
            r = call_openrouter(model, messages)
        except Exception as e:
            print("OpenRouter request failed (" + model + "):", e, flush=True)
            continue

        if r.status_code == 200:
            try:
                reply = (r.json()["choices"][0]["message"]["content"] or "").strip()
            except Exception:
                print("OpenRouter gave no text (" + model + "):", r.text[:300], flush=True)
                continue
            if not reply:
                continue
            history.append({"role": "assistant", "content": reply})
            return reply

        print("OpenRouter error (" + model + "):", r.status_code, r.text[:400], flush=True)
        if r.status_code in (401, 402, 403):
            return pick_fallback()  # key or account problem: retrying won't help
        if r.status_code == 429:
            ai_paused_until = time.time() + COOLDOWN_SECONDS
            return pick_fallback()  # rate or daily limit hit: pause AI for a bit
        # other errors (404, 5xx): try the next model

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


def end_conversation(reason):
    global convo_user, convo_name, convo_replies
    global messages_since_reply, next_reply_at
    print("Conversation ended (" + reason + ")", flush=True)
    convo_user = None
    convo_name = ""
    convo_replies = 0
    messages_since_reply = 0
    next_reply_at = random.randint(MIN_GAP, MAX_GAP)


def start_conversation(sender_id, name, now):
    global convo_user, convo_name, convo_last_time, convo_replies
    convo_user = sender_id
    convo_name = name
    convo_last_time = now
    convo_replies = 0
    print("Conversation started with " + name, flush=True)


@app.route("/", methods=["POST"])
def callback():
    global messages_since_reply, next_reply_at
    global convo_last_time, convo_replies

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
    sender_id = data.get("sender_id") or name

    # Remember every human message for context
    history.append({"role": "user", "content": name + ": " + text})

    # Close the conversation if the person went quiet for too long
    if convo_user is not None and (started - convo_last_time) > CONVO_TIMEOUT:
        end_conversation("timeout")

    name_hit = has_trigger_name(text)
    prompt = CHIME_IN_PROMPT
    should_reply = False

    if convo_user is not None:
        if sender_id == convo_user:
            # The person we're talking with keeps talking
            should_reply = True
            convo_last_time = started
            prompt = CONVO_PROMPT
        elif name_hit:
            # Someone else called for the bot: switch to them
            start_conversation(sender_id, name, started)
            should_reply = True
            prompt = CONVO_PROMPT
        else:
            print("In conversation with " + convo_name + ", skipping " + name, flush=True)
    else:
        # No conversation open: names trigger instantly, otherwise use the counter
        messages_since_reply += 1
        counter_hit = messages_since_reply >= next_reply_at

        if name_hit or counter_hit:
            should_reply = True
            start_conversation(sender_id, name, started)
            prompt = CONVO_PROMPT
        else:
            print(
                "Skipped (" + str(messages_since_reply) + "/" + str(next_reply_at) + " messages)",
                flush=True,
            )

    if not should_reply:
        return "ok", 200

    time.sleep(random.uniform(2, 4))  # feels natural
    deadline = started + TIME_BUDGET
    send(ai_reply(prompt, deadline))

    convo_replies += 1
    if convo_replies >= MAX_CONVO_REPLIES:
        end_conversation("reply limit reached")

    return "ok", 200


@app.route("/", methods=["GET", "HEAD"])
def health():
    return "bot is alive", 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
