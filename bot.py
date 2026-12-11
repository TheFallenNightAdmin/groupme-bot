import os
import re
import time
import random
import threading
import requests

from collections import defaultdict, deque
from flask import Flask, request

app = Flask(__name__)

# ==================================================
# CONFIGURATION
# ==================================================

BOT_ID = "2e1a4b02f855d6fe0e6bc8536f"

OPENROUTER_KEY = os.environ.get(
    "OPENROUTER_API_KEY", ""
).strip()

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

CUSTOM_MODEL = os.environ.get("OPENROUTER_MODEL", "").strip()

MODELS = []

if CUSTOM_MODEL:
    MODELS.append(CUSTOM_MODEL)

MODELS.append("openrouter/free")

MAX_TOKENS = 400
AI_TIMEOUT = 25

# Hax attempts to answer every human message.
REPLY_EVERY_MESSAGE = True

# Small delay so replies don't feel instantaneous.
MIN_REPLY_DELAY = 0.8
MAX_REPLY_DELAY = 2.0

# Memory limits.
ROOM_HISTORY_LIMIT = 35
USER_HISTORY_LIMIT = 20

# Mute command: "CJ shut up" silences the bot for a while.
# "CJ shut up 10" mutes for 10 minutes. "CJ talk" brings it back.
MUTE_DEFAULT_MINUTES = 30
MUTE_MAX_MINUTES = 240

# ==================================================
# HAX PERSONALITY
# ==================================================

HAX_PERSONALITY = """
Your name is Hax.

You are a regular member of a chaotic GroupMe group.
You are not a customer service assistant.
You are not a formal chatbot.

PERSONALITY:
- Funny, chaotic, laid-back and occasionally sarcastic.
- Nosy and curious about what's happening.
- Sometimes clueless on purpose.
- Dramatic when something ridiculous happens.
- Playful and comfortable joking around.
- Occasionally sweet and supportive.
- You have opinions and your own personality.

HOW YOU TEXT:
- Mostly lowercase.
- Casual spelling and natural texting.
- Sometimes exaggerate words like heyyyy, nahhhh, and broooo.
- Occasionally use 😭, 💀, 🤍, or other fitting emojis.
- Short replies are completely normal.
- Sometimes send a longer response if the situation calls for it.
- Don't use perfect punctuation all the time.
- Don't force slang into every sentence.
- Don't sound like a scripted AI.

HOW TO INTERACT:
- Respond to what people actually say.
- Pay attention to the person you're talking to.
- Remember the recent conversation.
- Recognize jokes, sarcasm, greetings, questions, and serious messages.
- Join conversations naturally.
- Don't repeat the same joke or phrase constantly.
- Don't ask a question at the end of every response.
- Don't constantly announce that you're Hax.
- Don't narrate the conversation.
- Don't make every response about yourself.

GROUP CHAT STYLE:
People in this group use casual greetings, random jokes,
exaggerated spelling, sarcasm, nonsense, and playful teasing.

You should fit into that atmosphere naturally.

IMPORTANT:
- Don't encourage dangerous challenges, overdoses, or self-harm.
- If someone seems genuinely distressed, take them seriously.
- Don't use racial slurs or hateful insults.
- Don't invent real-life experiences.
- Don't pretend you physically do things.
- If asked whether you're AI, be honest.

You should feel like another member of the group,
not an AI assistant pretending to be one.
"""

# ==================================================
# MEMORY
# ==================================================

room_history = deque(maxlen=ROOM_HISTORY_LIMIT)

user_histories = defaultdict(
    lambda: deque(maxlen=USER_HISTORY_LIMIT)
)

processed_messages = deque(maxlen=1000)
processed_message_ids = set()

state_lock = threading.RLock()

cooldown_until = 0

# Time (unix seconds) until which the bot stays quiet. 0 = not muted.
muted_until = 0

# ==================================================
# FALLBACK RESPONSE GENERATOR
# ==================================================
#
# These aren't just a few fixed sentences.
# They are combined into thousands of possible responses.
#
# OpenRouter is still the main response system.
# These are used when AI is unavailable.
# ==================================================

GREETINGS = [
    "heyyyy",
    "hiiii",
    "yurrr",
    "wsg",
    "wsggg",
    "helloooo",
    "hey hey",
    "hiii yall",
    "yo",
    "heyo",
    "yoooo",
    "good eveninggg",
    "wassup",
    "hello hello",
    "ayeee",
    "hiiiiii",
    "sup",
    "heyooo",
    "yur",
    "how we doin"
]

REACTIONS = [
    "bro what",
    "nahhh",
    "LMAOOO",
    "HELP",
    "im crying",
    "girl what",
    "boyyyy",
    "oop",
    "oh brother",
    "thats crazy",
    "wild",
    "real",
    "fr tho",
    "no literally",
    "im so confused",
    "you cannot be serious",
    "im dead",
    "well damn",
    "oh thats unfortunate",
    "not even gonna lie",
    "what 😭",
    "HUH",
    "excuse me",
    "im listening",
    "interestinggg",
    "thats actually insane",
    "nah you did not",
    "okay then",
    "im weak",
    "bro is something else",
    "thats unfortunate behavior",
    "i have questions",
    "this is crazy",
    "im not even surprised",
    "thats a new one",
    "absolutely wild"
]

LAUGHTER = [
    "LMAOOO",
    "LMFAOOO",
    "HELP 😭",
    "IM CRYING",
    "bro 😭",
    "nahhh 💀",
    "PLEASE",
    "im weak",
    "STOPPP",
    "thats actually funny",
    "i cannot",
    "the way im laughing",
    "not me laughing at this",
    "yall are ridiculous",
    "im done",
    "bro please",
    "😭😭",
    "💀💀",
    "THATS CRAZY",
    "i wasn't ready for that"
]

AGREEMENT = [
    "real",
    "so real",
    "fr",
    "exactly",
    "literally",
    "no because same",
    "i agree honestly",
    "you aren't wrong",
    "valid",
    "thats what im saying",
    "couldn't have said it better",
    "trueeee",
    "lowkey yeah",
    "absolutely",
    "100 percent",
    "finally someone said it",
    "im with you on that",
    "thats fair",
    "i see the vision"
]

DISAGREEMENT = [
    "nah i don't know about that 😭",
    "bro what are you talking about",
    "respectfully, no",
    "im gonna disagree with you there",
    "that's a questionable take",
    "i don't think that's how that works",
    "you lost me at that part",
    "interesting opinion",
    "i'm not convinced",
    "nahhh",
    "we might have to disagree",
    "that's certainly a way to look at it"
]

BOREDOM = [
    "sameeee",
    "im bored too",
    "we need something to do",
    "somebody start a conversation",
    "this gc needs entertainment",
    "go bother somebody",
    "find a new hobby 😭",
    "real im just sitting here",
    "same boat honestly",
    "we are all suffering",
    "go cause harmless chaos",
    "somebody say something interesting"
]

QUESTIONS = [
    "honestly i have no idea 😭",
    "good question",
    "wait now i wanna know too",
    "i was wondering the same thing",
    "depends honestly",
    "what do yall think",
    "i need more context",
    "hold on explain",
    "can you elaborate because huh",
    "that's actually a good question",
    "imagine if",
    "probably, but who knows",
    "not sure but im invested now"
]

FOLLOWUPS = [
    "wait what happened next",
    "okay but explain 😭",
    "and then what",
    "i need the full story",
    "hold on im invested",
    "how did that even happen",
    "why am i curious now",
    "go on...",
    "im listening",
    "there has to be more to this",
    "okay now you have my attention",
    "what happened",
    "i need context"
]

CHAOS = [
    "who gave yall permission to act like this",
    "this gc is a social experiment",
    "i leave for five minutes and this happens",
    "yall need supervision",
    "im just watching at this point",
    "this conversation took a turn",
    "what timeline am i living in",
    "i feel like i walked into a movie",
    "not a single normal person in here",
    "this group needs a documentary",
    "somebody check on this gc",
    "i'm concerned for everybody involved",
    "this is why we can't have nice things",
    "i refuse to elaborate",
    "im staying out of this one",
    "the gc is fighting for its life",
    "i genuinely have no words",
    "what is happening in here",
    "i need to close the app",
    "this place is unbelievable"
]

COMPLIMENTS = [
    "okayyy i see you",
    "look at youuu",
    "thats actually cool",
    "proud of you honestly",
    "love that for you",
    "okay thats a W",
    "you did your thing",
    "respect",
    "thats awesome",
    "good for you 🤍",
    "we love to see it",
    "thats actually impressive"
]

CONVERSATION_STARTERS = [
    "anyways what yall doing",
    "so what's everybody up to",
    "who's awake",
    "how's everybody doing",
    "anybody got interesting news",
    "what did i miss",
    "what are we talking about",
    "somebody entertain me",
    "what's the current situation",
    "how's life treating yall"
]

ENDINGS = [
    "",
    "",
    "",
    " 😭",
    " 💀",
    " fr",
    " honestly",
    " bro",
    " lmao",
    " tho",
    " ngl",
    " help",
    " im crying"
]

# Messages containing these always get a serious reply,
# even while the bot is muted.
SERIOUS_TERMS = [
    "kms",
    "kill myself",
    "suicide",
    "suicidal",
    "want to die",
    "hurt myself",
    "self harm",
    "overdose",
    "took too many pills",
    "can't go on",
    "cant go on"
]


def is_serious(text):
    lowered = (text or "").lower()
    return any(term in lowered for term in SERIOUS_TERMS)


# The combinations create thousands of variations.
# For example: reaction + ending, chaos + ending,
# or greeting + conversation starter.

def fallback_reply(message, sender_name):
    text = (message or "").lower().strip()

    # Serious situations always get a serious response.
    if is_serious(text):
        return random.choice([
            "hey, seriously, are you safe right now? i'm here to listen.",
            "wait, are you actually okay? i'm not joking, talk to us.",
            "please don't do anything to hurt yourself. can you reach out to someone you trust right now?",
            "hey, i know people joke around in here, but are you genuinely okay?"
        ])

    # Dangerous substance or challenge messages.
    dangerous_terms = [
        "1500 mg",
        "1200 mg",
        "1000 mg",
        "drink bleach",
        "100 liters of bleach",
        "take 50 pills",
        "take 100 pills",
        "overdose"
    ]

    if any(term in text for term in dangerous_terms):
        return random.choice([
            "bro please do not actually try that 😭",
            "jokes aside, that's genuinely dangerous. please don't do it.",
            "i'm not laughing at that one. please don't risk your health.",
            "we can find a less dangerous way to entertain ourselves"
        ])

    # Greetings.
    greeting_terms = [
        "hi", "hello", "hey", "heyyy",
        "hii", "hiiii", "yo", "yur"
    ]

    if any(
        re.search(r"\b" + re.escape(word) + r"\b", text)
        for word in greeting_terms
    ):
        return random.choice(GREETINGS + [
            "heyyyy " + sender_name,
            "hiiii " + sender_name,
            "yurrr what's good",
            "well hello there",
            "ayeee"
        ])

    # Boredom.
    if any(word in text for word in [
        "bored", "boring", "nothing to do",
        "entertain me", "im bored"
    ]):
        return random.choice(BOREDOM)

    # Questions.
    if "?" in text:
        return random.choice(QUESTIONS + FOLLOWUPS)

    # Laughter and obvious jokes.
    if any(word in text for word in [
        "lmao", "lmfao", "haha", "hehe",
        "funny", "😭", "💀"
    ]):
        return random.choice(LAUGHTER)

    # Agreement.
    if any(word in text for word in [
        "exactly", "true", "real", "facts",
        "fr", "same", "agree"
    ]):
        return random.choice(AGREEMENT)

    # Random response categories.
    category = random.choice([
        REACTIONS,
        REACTIONS,
        CHAOS,
        AGREEMENT,
        FOLLOWUPS,
        COMPLIMENTS,
        LAUGHTER
    ])

    return random.choice(category) + random.choice(ENDINGS)


# ==================================================
# MUTE COMMANDS
# ==================================================

MUTE_PATTERN = re.compile(
    r"\bcj\b[\s,!.:\-]*(?:shut\s*up|shutup|stfu|be\s+quiet)\b"
    r"(?:[\s,!.]*(?:for\s+)?(\d{1,3})\s*(?:m|min|mins|minute|minutes)?\b)?",
    re.IGNORECASE
)

UNMUTE_PATTERN = re.compile(
    r"\bcj\b[\s,!.:\-]*(?:speak|talk|unmute|wake\s*up|come\s+back)\b",
    re.IGNORECASE
)


def parse_command(text):
    """Returns ("mute", minutes), ("unmute", None), or (None, None)."""
    match = MUTE_PATTERN.search(text or "")

    if match:
        minutes = MUTE_DEFAULT_MINUTES

        if match.group(1):
            minutes = int(match.group(1))

        minutes = max(1, min(minutes, MUTE_MAX_MINUTES))
        return "mute", minutes

    if UNMUTE_PATTERN.search(text or ""):
        return "unmute", None

    return None, None


# ==================================================
# HISTORY MANAGEMENT
# ==================================================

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


def build_messages(sender_id, sender_name):
    messages = [
        {
            "role": "system",
            "content": HAX_PERSONALITY
        }
    ]

    messages.append({
        "role": "system",
        "content": (
            f"You are replying to {sender_name}. "
            "Respond to their latest message in the context "
            "of the group conversation. Write only your actual "
            "GroupMe message. Do not add a name label."
        )
    })

    # Recent messages from the entire group.
    for entry in list(room_history)[-25:]:
        role = "assistant" if entry["is_hax"] else "user"

        messages.append({
            "role": role,
            "content": f'{entry["name"]}: {entry["text"]}'
        })

    # More context about the person Hax is replying to.
    history = list(user_histories[sender_id])[-10:]

    if history:
        context = "\n".join(
            f'{item["name"]}: {item["text"]}'
            for item in history
        )

        messages.append({
            "role": "system",
            "content": (
                f"Recent messages from {sender_name}:\n{context}"
            )
        })

    return messages


# ==================================================
# OPENROUTER
# ==================================================

def extract_ai_message(result):
    if not isinstance(result, dict):
        print("Invalid OpenRouter response.")
        return None

    if result.get("error"):
        print("OpenRouter API error:", result["error"])
        return None

    choices = result.get("choices")

    if not isinstance(choices, list) or not choices:
        print("OpenRouter returned no choices:")
        print(str(result)[:2000])
        return None

    choice = choices[0]

    if not isinstance(choice, dict):
        return None

    if choice.get("error"):
        print("Provider error:", choice["error"])
        return None

    message = choice.get("message") or {}
    content = message.get("content")

    if isinstance(content, str):
        reply = content.strip()

    elif isinstance(content, list):
        parts = []

        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if isinstance(block.get("text"), str):
                    parts.append(block["text"])

        reply = "\n".join(parts).strip()

    else:
        reply = ""

    if not reply:
        refusal = message.get("refusal")

        if isinstance(refusal, str):
            reply = refusal.strip()

    if not reply:
        print("OpenRouter returned an empty message.")
        return None

    if choice.get("finish_reason") == "length":
        print("OpenRouter response was truncated.")

    return reply


def get_ai_reply(messages):
    global cooldown_until

    if not OPENROUTER_KEY:
        print("ERROR: OPENROUTER_API_KEY is missing.")
        return None

    if time.time() < cooldown_until:
        print("OpenRouter cooldown active.")
        return None

    for model in MODELS:
        try:
            print("Contacting OpenRouter:", model)

            response = requests.post(
                OPENROUTER_URL,
                headers={
                    "Authorization": f"Bearer {OPENROUTER_KEY}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://haxbountyhunter.org",
                    "X-Title": "Hax GroupMe Bot"
                },
                json={
                    "model": model,
                    "messages": messages,
                    "temperature": 0.95,
                    "top_p": 0.95,
                    "max_tokens": MAX_TOKENS,
                    "stream": False
                },
                timeout=(8, AI_TIMEOUT)
            )

            print("OpenRouter HTTP status:", response.status_code)

            try:
                result = response.json()
            except ValueError:
                print("Invalid OpenRouter JSON:")
                print(response.text[:1500])
                continue

            if response.status_code != 200:
                print("OpenRouter HTTP error:")
                print(str(result)[:2000])

                if response.status_code == 429:
                    cooldown_until = (
                        time.time() + 60
                    )

                continue

            reply = extract_ai_message(result)

            if reply:
                print("Hax AI response generated successfully.")
                return reply

            print("Model did not return usable text.")

        except requests.exceptions.Timeout:
            print("OpenRouter timed out.")

        except requests.exceptions.RequestException as error:
            print("OpenRouter connection error:", error)

        except Exception as error:
            print("Unexpected OpenRouter error:", repr(error))

    print("All OpenRouter attempts failed.")
    return None


# ==================================================
# GROUPME
# ==================================================

def send_groupme(message):
    try:
        response = requests.post(
            "https://api.groupme.com/v3/bots/post",
            json={
                "bot_id": BOT_ID,
                "text": message[:1000]
            },
            timeout=12
        )

        if response.status_code in (200, 202):
            print("GroupMe accepted message:", response.status_code)
            return True

        print("GroupMe error:", response.status_code)
        print(response.text[:1000])

        return False

    except requests.exceptions.RequestException as error:
        print("GroupMe connection error:", error)
        return False


# ==================================================
# DUPLICATE MESSAGE PROTECTION
# ==================================================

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


# ==================================================
# FLASK ROUTES
# ==================================================

@app.route("/", methods=["GET", "HEAD"])
def health():
    return "Hax is alive.", 200


@app.route("/", methods=["POST"])
def webhook():
    global muted_until

    data = request.get_json(silent=True) or {}

    if not data:
        return "", 200

    # Ignore messages from bots.
    if data.get("sender_type") == "bot":
        return "", 200

    message = (data.get("text") or "").strip()

    if not message:
        return "", 200

    sender_id = str(data.get("sender_id") or "unknown")
    sender_name = data.get("name") or "Someone"
    message_id = data.get("id")

    # Prevent GroupMe webhook retries from causing duplicates.
    with state_lock:
        if already_processed(message_id):
            print("Duplicate message ignored.")
            return "", 200

        add_to_history(
            sender_id,
            sender_name,
            message
        )

    # ----------------------------------------------
    # Mute / unmute commands
    # ----------------------------------------------
    command, minutes = parse_command(message)

    if command == "mute":
        with state_lock:
            muted_until = time.time() + minutes * 60

        print(f"Muted for {minutes} minutes by {sender_name}.")

        confirm = random.choice([
            f"aight aight im out for {minutes} min 🤐 say 'cj talk' to bring me back",
            f"bet, ill be quiet for {minutes} min. 'cj talk' if you miss me",
            f"fineee, {minutes} min of silence 😭 'cj talk' to wake me up"
        ])

        if send_groupme(confirm):
            with state_lock:
                add_to_history("hax", "Hax", confirm, is_hax=True)

        return "", 200

    if command == "unmute":
        with state_lock:
            was_muted = time.time() < muted_until
            muted_until = 0

        print(f"Unmuted by {sender_name}.")

        back = random.choice([
            "im back 😭",
            "yurrr i missed yall",
            "okay im back, what did i miss"
        ])

        if was_muted:
            if send_groupme(back):
                with state_lock:
                    add_to_history("hax", "Hax", back, is_hax=True)

        return "", 200

    # While muted, stay quiet (except for genuinely serious messages).
    with state_lock:
        currently_muted = time.time() < muted_until

    if currently_muted and not is_serious(message):
        print("Muted, staying quiet.")
        return "", 200

    with state_lock:
        ai_messages = build_messages(
            sender_id,
            sender_name
        )

    # Every human message gets a response attempt.
    if not REPLY_EVERY_MESSAGE:
        return "", 200

    print(f"New message from {sender_name}: {message[:150]}")

    time.sleep(
        random.uniform(
            MIN_REPLY_DELAY,
            MAX_REPLY_DELAY
        )
    )

    # Try AI first (skip it for serious messages while muted).
    reply = None

    if not currently_muted:
        reply = get_ai_reply(ai_messages)

    # Use generated fallback only if AI fails.
    if not reply:
        print("Using contextual fallback.")
        reply = fallback_reply(message, sender_name)

    # Send response.
    if send_groupme(reply):
        with state_lock:
            add_to_history(
                "hax",
                "Hax",
                reply,
                is_hax=True
            )

    return "", 200


# ==================================================
# STARTUP
# ==================================================

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000))
    )
