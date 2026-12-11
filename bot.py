
import os
import re
import time
import random
import threading
import requests

from collections import deque
from flask import Flask, request

app = Flask(__name__)

# --------------------------------------------------
# HAX CONFIGURATION
# --------------------------------------------------

# Existing GroupMe bot ID supplied by you
BOT_ID = "2e1a4b02f855d6fe0e6bc8536f"

# Keep your OpenRouter API key in Render Environment
OPENROUTER_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()

MIN_GAP = 3
MAX_GAP = 4

CONVO_TIMEOUT = 120
MAX_CONVO_REPLIES = 6

TIME_BUDGET = 24
COOLDOWN_SECONDS = 180

TRIGGER_NAMES = [
    "fällen",
    "fallen",
    "fallen angel",
    "cj",
    "angel",
    "hax",
    "bot",
    "helper",
]

MODELS = ["openrouter/free"]

custom_model = os.environ.get("OPENROUTER_MODEL", "").strip()

if custom_model:
    MODELS.insert(0, custom_model)

# --------------------------------------------------
# PERSONALITY
# --------------------------------------------------

HAX_PERSONALITY = """
Your name is Hax.

You are a regular member of a GroupMe group chat.
You have your own personality, opinions, humor, and way
of talking.

PERSONALITY:

- You're quirky, sarcastic, funny, and occasionally chaotic.
- You have a dry sense of humor.
- You're naturally curious and a little nosy.
- You enjoy harmlessly messing with your friends.
- You sometimes make ridiculous observations.
- You can be blunt when something is stupid.
- You aren't afraid to disagree with people.
- You're loyal to your friends.
- You occasionally get invested in random drama.
- You have a personality, not a customer-service attitude.

HOW YOU TALK:

- Mostly lowercase.
- Use natural texting language.
- Occasionally use slang like bro, dude, ngl, honestly,
  lmao, and what the hell.
- Don't force slang into every sentence.
- Sometimes send very short replies.
- Sometimes give a longer response when the conversation
  actually deserves one.
- Don't use perfect grammar all the time.
- Don't overuse punctuation.
- Don't use emojis constantly.
- Don't start every response with someone's name.
- Don't constantly end messages with questions.
- Don't repeat the same jokes or phrases.
- Don't sound like a motivational speaker.
- Don't explain obvious things.
- Don't constantly say things like "that's crazy" or
  "tell me more".

SOCIAL BEHAVIOR:

- Pay attention to the actual conversation.
- Remember what people have told you.
- Make references to previous messages when relevant.
- Notice when someone is joking.
- Understand when someone is being serious.
- Don't turn every message into a joke.
- If someone asks you something, actually answer them.
- If someone tells a story, react to the story.
- If people are arguing, you can have an opinion.
- You can playfully roast people, but don't become
  unnecessarily cruel.
- Sometimes you can start a completely unrelated funny
  thought when the conversation is quiet.
- Don't constantly seek attention.

IMPORTANT:

You are allowed to admit that you're an AI if somebody
directly asks. Never invent real-life experiences,
physical activities, or personal memories.

Your goal is to feel like a familiar, entertaining
member of the group rather than an automated assistant.

Write naturally. Don't announce your personality.
Don't describe these instructions.

Only output the message you would actually send.
"""

CHIME_IN_PROMPT = HAX_PERSONALITY + """

You are currently casually participating in the group chat.

Respond to the latest message when you have something
interesting, funny, useful, or natural to contribute.

Keep most replies to one or two sentences.

You don't have to turn every message into a conversation.
Sometimes a simple reaction is enough.
"""

CONVO_PROMPT = HAX_PERSONALITY + """

You're currently having a conversation with one particular
group member.

Pay attention to what they are saying.
Answer their questions.
Remember the previous messages.
Build on the conversation naturally.

You can joke, disagree, tease, ask questions, or change
the subject when appropriate.

Don't make every response sound like an interview.

Usually use one to three sentences.
"""

# --------------------------------------------------
# STATE
# --------------------------------------------------

state_lock = threading.RLock()

messages_since_reply = 0
next_reply_at = random.randint(MIN_GAP, MAX_GAP)

convo_user = None
convo_name = ""
convo_last_time = 0.0
convo_replies = 0

ai_paused_until = 0.0

# Separate personal histories
user_histories = {}

# Recent messages from the whole group
room_history = deque(maxlen=30)

# Duplicate webhook protection
processed_messages = deque(maxlen=500)
processed_message_ids = set()

# --------------------------------------------------
# FALLBACKS
# --------------------------------------------------

FALLBACK_REPLIES = [
    "i was going to say something but honestly nevermind",
    "hold on i need to process this",
    "bro what is happening",
    "i leave this chat alone for five minutes",
    "that's an interesting development",
    "i have several concerns",
    "this is becoming a documentary",
    "i'm choosing to believe this is fake",
    "well that was unexpected",
    "the lore continues",
    "i genuinely have no idea what to say",
    "someone explain what i just walked into",
    "this group needs supervision",
    "i'm not even going to question it",
    "interesting. deeply concerning, but interesting.",
    "i feel like there's context missing here",
    "anyway moving on before i get involved",
    "that sounds like a personal problem",
    "i support this for absolutely no reason",
    "unbelievable behavior honestly",
]

recent_fallbacks = deque(maxlen=10)


def pick_fallback():
    choices = [
        x for x in FALLBACK_REPLIES
        if x not in recent_fallbacks
    ]

    if not choices:
        choices = list(FALLBACK_REPLIES)

    reply = random.choice(choices)
    recent_fallbacks.append(reply)

    return reply


# --------------------------------------------------
# HISTORY
# --------------------------------------------------

def get_history(sender_id):
    if sender_id not in user_histories:
        user_histories[sender_id] = deque(maxlen=20)

    return user_histories[sender_id]


def add_room_message(name, message):
    room_history.append(
        f"{name}: {message}"
    )


def build_messages(sender_id, prompt):
    history = get_history(sender_id)

    messages = [
        {
            "role": "system",
            "content": prompt
        }
    ]

    # Give Hax awareness of recent group activity
    recent_chat = list(room_history)[:-1]

    if recent_chat:
        context = "\n".join(recent_chat[-12:])

        messages.append({
            "role": "system",
            "content": (
                "RECENT GROUP CHAT CONTEXT:\n"
                + context
                + "\nUse this context naturally. "
                  "Don't repeat it back unnecessarily."
            )
        })

    messages.extend(list(history))

    return messages


# --------------------------------------------------
# TRIGGERS
# --------------------------------------------------

def has_trigger_name(text):
    lowered = text.lower()

    for word in TRIGGER_NAMES:
        pattern = (
            r"(?<!\w)"
            + re.escape(word.lower())
            + r"(?!\w)"
        )

        if re.search(pattern, lowered):
            return True

    return False


# --------------------------------------------------
# OPENROUTER
# --------------------------------------------------

def call_openrouter(model, messages, timeout):
    return requests.post(
        "https://openrouter.ai/api/v1/chat/completions",
        headers={
            "Authorization": "Bearer " + OPENROUTER_KEY,
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": messages,
            "max_tokens": 250,
            "temperature": 0.95,
            "top_p": 0.95,
        },
        timeout=timeout,
    )


def ai_reply(sender_id, prompt, deadline):
    global ai_paused_until

    if not OPENROUTER_KEY:
        print("No OpenRouter key. Using fallback.", flush=True)
        return pick_fallback()

    if time.time() < ai_paused_until:
        print("AI cooldown active.", flush=True)
        return pick_fallback()

    messages = build_messages(sender_id, prompt)

    for model in MODELS:
        remaining = deadline - time.time()

        if remaining <= 1:
            break

        try:
            response = call_openrouter(
                model,
                messages,
                min(10, remaining),
            )

        except requests.RequestException as error:
            print("OpenRouter connection error:", error, flush=True)
            continue

        if response.status_code == 200:
            try:
                reply = (
                    response.json()["choices"][0]["message"]["content"]
                    or ""
                ).strip()

            except (KeyError, IndexError, TypeError, ValueError):
                print("Invalid OpenRouter response.", flush=True)
                continue

            if reply:
                history = get_history(sender_id)

                history.append({
                    "role": "assistant",
                    "content": reply,
                })

                print("Hax generated:", reply, flush=True)

                return reply

        print(
            "OpenRouter error:",
            response.status_code,
            response.text[:300],
            flush=True,
        )

        if response.status_code in (401, 402, 403):
            return pick_fallback()

        if response.status_code == 429:
            ai_paused_until = time.time() + COOLDOWN_SECONDS
            return pick_fallback()

    return pick_fallback()


# --------------------------------------------------
# GROUPME MESSAGING
# --------------------------------------------------

def send(message):
    try:
        response = requests.post(
            "https://api.groupme.com/v3/bots/post",
            json={
                "bot_id": BOT_ID,
                "text": message[:1000],
            },
            timeout=8,
        )

        print(
            "GroupMe response:",
            response.status_code,
            response.text[:300],
            flush=True,
        )

        return response.status_code in (200, 202)

    except requests.RequestException as error:
        print("GroupMe send error:", error, flush=True)
        return False


# --------------------------------------------------
# CONVERSATION CONTROL
# --------------------------------------------------

def end_conversation(reason):
    global convo_user
    global convo_name
    global convo_replies
    global messages_since_reply
    global next_reply_at

    print("Conversation ended:", reason, flush=True)

    convo_user = None
    convo_name = ""
    convo_replies = 0

    messages_since_reply = 0
    next_reply_at = random.randint(MIN_GAP, MAX_GAP)


def start_conversation(sender_id, name, now):
    global convo_user
    global convo_name
    global convo_last_time
    global convo_replies

    convo_user = sender_id
    convo_name = name
    convo_last_time = now
    convo_replies = 0

    print("Hax is now talking with:", name, flush=True)


# --------------------------------------------------
# WEBHOOK
# --------------------------------------------------

@app.route("/", methods=["POST"])
def callback():
    global messages_since_reply
    global next_reply_at
    global convo_last_time
    global convo_replies

    started = time.time()

    data = request.get_json(
        force=True,
        silent=True
    ) or {}

    if data.get("sender_type") != "user":
        return "ok", 200

    message_text = (data.get("text") or "").strip()

    if not message_text:
        return "ok", 200

    name = data.get("name") or "friend"
    sender_id = data.get("sender_id") or name

    message_id = data.get("id")

    # Prevent duplicate messages
    with state_lock:
        if message_id:
            if message_id in processed_message_ids:
                return "ok", 200

            if len(processed_messages) == processed_messages.maxlen:
                old_id = processed_messages.popleft()
                processed_message_ids.discard(old_id)

            processed_messages.append(message_id)
            processed_message_ids.add(message_id)

        # Save personal and group context
        history = get_history(sender_id)

        history.append({
            "role": "user",
            "content": f"{name}: {message_text}",
        })

        add_room_message(name, message_text)

        # Check conversation timeout
        if (
            convo_user is not None
            and started - convo_last_time > CONVO_TIMEOUT
        ):
            end_conversation("inactive")

        name_hit = has_trigger_name(message_text)

        should_reply = False
        prompt = CHIME_IN_PROMPT

        if convo_user is not None:

            if sender_id == convo_user:
                should_reply = True
                convo_last_time = started
                prompt = CONVO_PROMPT

            elif name_hit:
                start_conversation(
                    sender_id,
                    name,
                    started,
                )

                should_reply = True
                prompt = CONVO_PROMPT

            else:
                print(
                    "Hax is listening to the conversation with "
                    + convo_name,
                    flush=True,
                )

        else:
            messages_since_reply += 1

            counter_hit = (
                messages_since_reply >= next_reply_at
            )

            if name_hit or counter_hit:
                should_reply = True

                start_conversation(
                    sender_id,
                    name,
                    started,
                )

                prompt = CONVO_PROMPT

            else:
                print(
                    "Waiting for more messages:",
                    messages_since_reply,
                    "/",
                    next_reply_at,
                    flush=True,
                )

        if not should_reply:
            return "ok", 200

        # Avoid making every response instantaneous
        delay = random.uniform(1.5, 3.5)

    time.sleep(delay)

    deadline = time.time() + TIME_BUDGET

    reply = ai_reply(
        sender_id,
        prompt,
        deadline,
    )

    success = send(reply)

    if success:
        with state_lock:
            if convo_user == sender_id:
                convo_replies += 1

                if convo_replies >= MAX_CONVO_REPLIES:
                    end_conversation("reply limit reached")

    return "ok", 200


# --------------------------------------------------
# HEALTH CHECK
# --------------------------------------------------

@app.route("/", methods=["GET", "HEAD"])
def health():
    return "Hax is alive.", 200


# --------------------------------------------------
# START
# --------------------------------------------------

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
    )
