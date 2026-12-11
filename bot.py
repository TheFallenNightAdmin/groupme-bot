
import os
import time
import random
import threading
import requests

from collections import defaultdict, deque
from flask import Flask, request

app = Flask(__name__)

# ==========================================
# CONFIGURATION
# ==========================================

BOT_ID = "2e1a4b02f855d6fe0e6bc8536f"

OPENROUTER_KEY = os.environ.get(
    "OPENROUTER_API_KEY", ""
).strip()

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

MODELS = []

custom_model = os.environ.get("OPENROUTER_MODEL", "").strip()

if custom_model:
    MODELS.append(custom_model)

MODELS.append("openrouter/free")

MIN_GAP = 3
MAX_GAP = 4

CONVO_TIMEOUT = 120
MAX_CONVO_REPLIES = 6

TIME_BUDGET = 24
COOLDOWN_SECONDS = 180

MAX_TOKENS = 450

# ==========================================
# HAX PERSONALITY
# ==========================================

HAX_PERSONALITY = """
Your name is Hax.

You are a regular member of this GroupMe group.
You are not a customer service assistant.
You are not a formal chatbot.

PERSONALITY:
- Dry humor and sarcasm.
- Quirky, unpredictable, and occasionally chaotic.
- Nosy and curious about group conversations.
- Opinionated, but not obnoxious.
- Playful and occasionally makes fun of people.
- Loyal to your friends.
- Can be serious when a conversation genuinely calls for it.

HOW YOU TALK:
- Mostly lowercase.
- Casual, natural messages.
- Use contractions.
- Sometimes send short replies.
- Sometimes send longer replies when something is interesting.
- Don't force slang into every sentence.
- Don't constantly ask questions.
- Don't repeat the same jokes.
- Don't start every response with someone's name.
- Don't sound like an AI assistant.
- Don't explain your reasoning unless someone asks.

IMPORTANT:
- Pay attention to what people are actually saying.
- Remember the context of the conversation.
- React naturally to jokes, arguments, and random conversations.
- You can disagree with people.
- You can tease people without being genuinely cruel.
- Don't make up real-life experiences.
- Don't pretend to have physically done things.
- If someone asks whether you're AI, be honest.

You are Hax. Act like Hax.
"""

CHIME_IN_PROMPT = """
You're casually watching the group conversation.

You have decided to join in.

Make a natural comment about what's being discussed.
You can make a joke, share an opinion, react, or ask something.

Don't announce that you're joining the conversation.
Don't sound like an assistant.
"""

CONVO_PROMPT = """
Someone directly addressed you.

Respond naturally as Hax.
Pay attention to the conversation history.
Keep the conversation going only when it feels natural.

Don't force a question at the end of every message.
"""

# ==========================================
# MEMORY AND CONVERSATION STATE
# ==========================================

user_histories = defaultdict(lambda: deque(maxlen=20))
room_history = deque(maxlen=30)

TRIGGER_NAMES = [
    "fällen",
    "fallen",
    "fallen angel",
    "cj",
    "angel",
    "bot",
    "helper",
    "hax"
]

convo_user = None
convo_name = None
convo_last_time = 0
convo_replies = 0

messages_since_reply = 0
next_chime_in = random.randint(MIN_GAP, MAX_GAP)

cooldown_until = 0

processed_messages = deque(maxlen=500)
processed_message_ids = set()

state_lock = threading.RLock()

# ==========================================
# FALLBACK RESPONSES
# ==========================================

FALLBACK_LINES = [
    "i was gonna say something but honestly i forgot",
    "this group is a social experiment",
    "interesting development. concerning, but interesting.",
    "i leave for five seconds and this happens",
    "i'm choosing to pretend i understand",
    "somebody explain what is happening here",
    "i feel like i walked into the middle of a movie",
    "that is certainly one of the decisions of all time"
]


def fallback_reply():
    return random.choice(FALLBACK_LINES)


# ==========================================
# CONVERSATION MANAGEMENT
# ==========================================

def start_conversation(sender_id, sender_name):
    global convo_user
    global convo_name
    global convo_last_time
    global convo_replies

    convo_user = sender_id
    convo_name = sender_name
    convo_last_time = time.time()
    convo_replies = 0

    print(f"Hax is now talking with: {sender_name}")


def end_conversation():
    global convo_user
    global convo_name
    global convo_last_time
    global convo_replies
    global messages_since_reply

    if convo_user:
        print("Hax conversation ended.")

    convo_user = None
    convo_name = None
    convo_last_time = 0
    convo_replies = 0
    messages_since_reply = 0


def check_conversation_timeout():
    if convo_user and time.time() - convo_last_time > CONVO_TIMEOUT:
        end_conversation()


# ==========================================
# MESSAGE HISTORY
# ==========================================

def add_to_history(sender_id, sender_name, message, is_hax=False):
    entry = {
        "name": sender_name,
        "text": message,
        "is_hax": is_hax,
        "time": time.time()
    }

    room_history.append(entry)

    if not is_hax:
        user_histories[sender_id].append(entry)


def build_messages(sender_id, sender_name, current_message, conversation):
    messages = [
        {
            "role": "system",
            "content": HAX_PERSONALITY
        }
    ]

    if conversation:
        messages.append({
            "role": "system",
            "content": CONVO_PROMPT
        })
    else:
        messages.append({
            "role": "system",
            "content": CHIME_IN_PROMPT
        })

    # Recent group conversation
    recent_room = list(room_history)[-16:]

    for entry in recent_room:
        role = "assistant" if entry["is_hax"] else "user"

        messages.append({
            "role": role,
            "content": f'{entry["name"]}: {entry["text"]}'
        })

    # Additional context from the current person
    recent_user = list(user_histories[sender_id])[-8:]

    if recent_user:
        user_context = "\n".join(
            f'{entry["name"]}: {entry["text"]}'
            for entry in recent_user
        )

        messages.append({
            "role": "system",
            "content": (
                f"Recent messages from {sender_name}:\n"
                f"{user_context}"
            )
        })

    messages.append({
        "role": "system",
        "content": (
            "Respond to the latest group message naturally. "
            "Only write the message you want to send."
        )
    })

    return messages


# ==========================================
# OPENROUTER AI MESSAGING
# ==========================================

def extract_ai_message(result):
    """
    Safely extracts the assistant's response from OpenRouter.
    Supports both string and list-based message content.
    """

    choices = result.get("choices")

    if not isinstance(choices, list) or not choices:
        print("OpenRouter returned no choices.")
        return None

    choice = choices[0]

    if not isinstance(choice, dict):
        print("OpenRouter returned an invalid choice.")
        return None

    message = choice.get("message", {})

    if not isinstance(message, dict):
        print("OpenRouter returned an invalid message.")
        return None

    content = message.get("content")

    # Most models return a regular string.
    if isinstance(content, str):
        reply = content.strip()

    # Some providers return content as a list of blocks.
    elif isinstance(content, list):
        parts = []

        for block in content:
            if isinstance(block, str):
                parts.append(block)

            elif isinstance(block, dict):
                text = block.get("text")

                if isinstance(text, str):
                    parts.append(text)

        reply = "\n".join(parts).strip()

    else:
        reply = ""

    # Some models may provide a refusal instead.
    if not reply:
        refusal = message.get("refusal")

        if isinstance(refusal, str):
            reply = refusal.strip()

    if not reply:
        print("OpenRouter returned an empty message.")
        return None

    finish_reason = choice.get("finish_reason")

    if finish_reason == "length":
        print(
            "OpenRouter response reached the token limit. "
            "Using the available response."
        )

    return reply


def get_ai_reply(messages):
    global cooldown_until

    if not OPENROUTER_KEY:
        print("OPENROUTER_API_KEY is missing from Render.")
        return None

    if time.time() < cooldown_until:
        print("OpenRouter is currently cooling down.")
        return None

    for model in MODELS:

        try:
            payload = {
                "model": model,
                "messages": messages,
                "temperature": 0.95,
                "top_p": 0.95,
                "max_tokens": MAX_TOKENS,
                "stream": False
            }

            headers = {
                "Authorization": f"Bearer {OPENROUTER_KEY}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://haxbountyhunter.org",
                "X-Title": "Hax GroupMe Bot"
            }

            response = requests.post(
                OPENROUTER_URL,
                headers=headers,
                json=payload,
                timeout=(5, 18)
            )

            # Only non-200 HTTP responses are HTTP errors.
            if response.status_code != 200:

                print(
                    f"OpenRouter HTTP error: "
                    f"{response.status_code}"
                )

                print(response.text[:1500])

                if response.status_code == 429:
                    cooldown_until = (
                        time.time() + COOLDOWN_SECONDS
                    )

                    print("OpenRouter rate limit reached.")

                continue

            # HTTP 200 means the request succeeded.
            try:
                result = response.json()

            except ValueError:
                print("OpenRouter returned invalid JSON.")
                print(response.text[:1000])
                continue

            # Extract the actual AI message.
            reply = extract_ai_message(result)

            if reply:
                print(f"OpenRouter success using model: {model}")
                return reply

            print("OpenRouter response contained no usable text.")
            print(str(result)[:1000])

        except requests.exceptions.Timeout:
            print(f"OpenRouter timed out using model: {model}")

        except requests.exceptions.RequestException as error:
            print(f"OpenRouter connection error: {error}")

        except Exception as error:
            print(f"Unexpected OpenRouter error: {error}")

    return None


# ==========================================
# GROUPME MESSAGING
# ==========================================

def send_groupme(message):
    url = "https://api.groupme.com/v3/bots/post"

    payload = {
        "bot_id": BOT_ID,
        "text": message[:1000]
    }

    try:
        response = requests.post(
            url,
            json=payload,
            timeout=10
        )

        if response.status_code in (200, 202):
            print(f"GroupMe response: {response.status_code}")
            return True

        print(
            f"GroupMe HTTP error: "
            f"{response.status_code} {response.text[:1000]}"
        )

        return False

    except requests.exceptions.RequestException as error:
        print(f"GroupMe connection error: {error}")
        return False


# ==========================================
# DUPLICATE MESSAGE PROTECTION
# ==========================================

def already_processed(message_id):
    if not message_id:
        return False

    if message_id in processed_message_ids:
        return True

    if len(processed_messages) == processed_messages.maxlen:
        oldest = processed_messages[0]
        processed_message_ids.discard(oldest)

    processed_messages.append(message_id)
    processed_message_ids.add(message_id)

    return False


# ==========================================
# TRIGGER DETECTION
# ==========================================

def has_trigger(message):
    lowered = message.lower()

    return any(
        trigger in lowered
        for trigger in TRIGGER_NAMES
    )


# ==========================================
# FLASK ROUTES
# ==========================================

@app.route("/", methods=["GET", "HEAD"])
def health():
    return "Hax is alive.", 200


@app.route("/", methods=["POST"])
def webhook():
    global messages_since_reply
    global next_chime_in
    global convo_last_time
    global convo_replies

    data = request.get_json(silent=True) or {}

    if not data:
        return "", 200

    # Ignore messages sent by bots.
    if data.get("sender_type") == "bot":
        return "", 200

    message = (data.get("text") or "").strip()

    if not message:
        return "", 200

    sender_id = str(data.get("sender_id") or "unknown")
    sender_name = data.get("name") or "Someone"
    message_id = data.get("id")

    # ======================================
    # MESSAGE PROCESSING
    # ======================================

    with state_lock:

        if already_processed(message_id):
            return "", 200

        check_conversation_timeout()

        add_to_history(
            sender_id,
            sender_name,
            message
        )

        triggered = has_trigger(message)

        conversation = False
        should_reply = False

        if triggered:
            start_conversation(sender_id, sender_name)

            conversation = True
            should_reply = True

        elif convo_user == sender_id:

            convo_last_time = time.time()

            conversation = True
            should_reply = True

        elif not convo_user:

            messages_since_reply += 1

            if messages_since_reply >= next_chime_in:
                should_reply = True

                messages_since_reply = 0
                next_chime_in = random.randint(
                    MIN_GAP,
                    MAX_GAP
                )

        if not should_reply:
            return "", 200

        # Snapshot the context for this response.
        ai_messages = build_messages(
            sender_id,
            sender_name,
            message,
            conversation
        )

    # ======================================
    # GENERATE AND SEND RESPONSE
    # ======================================

    # Small natural delay before replying.
    time.sleep(random.uniform(1.5, 3.5))

    reply = get_ai_reply(ai_messages)

    if not reply:
        print("AI unavailable. Using fallback response.")
        reply = fallback_reply()

    sent = send_groupme(reply)

    if sent:

        with state_lock:

            add_to_history(
                "hax",
                "Hax",
                reply,
                is_hax=True
            )

            if conversation and convo_user == sender_id:

                convo_replies += 1
                convo_last_time = time.time()

                if convo_replies >= MAX_CONVO_REPLIES:
                    end_conversation()

    return "", 200


# ==========================================
# STARTUP
# ==========================================

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000))
    )
