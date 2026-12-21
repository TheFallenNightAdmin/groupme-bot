import os
import re
import time
import random
import threading
import json
import hmac
import requests

from urllib.parse import urlparse
from datetime import datetime, timezone
from collections import defaultdict, deque
from flask import Flask, request

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

app = Flask(__name__)


BOT_ID = "2e1a4b02f855d6fe0e6bc8536f"

USE_AI = os.environ.get("USE_AI", "").strip().lower() in ("1", "true", "yes")

OPENROUTER_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
CUSTOM_MODEL = os.environ.get("OPENROUTER_MODEL", "").strip()

MODELS = []
if CUSTOM_MODEL:
    MODELS.append(CUSTOM_MODEL)
MODELS.append("openrouter/free")

MAX_TOKENS = 800
AI_TIMEOUT = 25

BOT_TZ = os.environ.get("BOT_TZ", "America/Chicago").strip()

BASE_REPLY_DELAY = 0.6
DELAY_PER_CHAR = 0.035
MAX_REPLY_DELAY = 4.0

ROOM_HISTORY_LIMIT = 35
USER_HISTORY_LIMIT = 20

BASE_REPLY_CHANCE = 0.30
QUESTION_REPLY_CHANCE = 0.50
GREETING_REPLY_CHANCE = 0.70
FOLLOWUP_REPLY_CHANCE = 0.65
ANSWER_REPLY_CHANCE = 0.90
FOLLOWUP_WINDOW = 60
ANSWER_WINDOW = 90

MIN_SECONDS_BETWEEN_REPLIES = 12
MAX_REPLIES_PER_10_MIN = 12

VARIANT_CHANCE = 0.35

ECHO_CHANCE = 0.22
CALLBACK_CHANCE = 0.08
LATE_NIGHT_CHANCE = 0.12

TRIGGER_NAMES = [
    "hax",
    "fällen",
    "fallen",
    "ängel",
    "angel",
    "fallen angel",
    "cj",
    "bot",
    "helper",
]

MUTE_DEFAULT_MINUTES = 30
MUTE_MAX_MINUTES = 240

# "hax lockdown sequence <time>"  -> default 5 min, clamped to 5..240
LOCKDOWN_DEFAULT_MINUTES = 5
LOCKDOWN_MIN_MINUTES = 5
LOCKDOWN_MAX_MINUTES = 240

# During a lockdown only the main dev (GROUPME_ADMIN_TOKEN) is listened to and
# everybody else (admins included) is silenced. Set this to True to let every
# admin stay active during a lockdown too.
LOCKDOWN_EXEMPT_ADMINS = False

GROUPME_ADMIN_TOKEN = os.environ.get("GROUPME_ADMIN_TOKEN", "").strip()
GROUPME_ADMIN_TOKEN2 = os.environ.get("GROUPME_ADMIN_TOKEN2", "").strip()

GROUPME_ADMIN_TOKENS = []
for _token in (GROUPME_ADMIN_TOKEN, GROUPME_ADMIN_TOKEN2):
    if _token:
        GROUPME_ADMIN_TOKENS.append(_token)

GROUPME_API_BASE = "https://api.groupme.com/v3"

MODERATION_STATE_FILE = os.environ.get(
    "MODERATION_STATE_FILE", "moderation_state.json"
).strip()

WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "").strip()

# Optional: your group chat's ID. Normally Hax reads it from each incoming
# message, so this is only a fallback if a message ever arrives without one.
GROUPME_GROUP_ID = os.environ.get("GROUPME_GROUP_ID", "").strip()

ACCOUNT_RECHECK_SECONDS = 6 * 3600
ACCOUNT_RETRY_SECONDS = 60

KICK_CONFIRM_SECONDS = 60

LOCKDOWN_ON_START = os.environ.get("LOCKDOWN_ON_START", "").strip().lower() in ("1", "true", "yes")

GIRLFRIEND_API_KEY = os.environ.get("GIRLFRIEND_API_KEY", "").strip()
GIRLFRIEND_USER_ID = os.environ.get("GIRLFRIEND_USER_ID", "").strip()

GIRLFRIEND_LOVE_YOU_CHANCE = 0.7

GIRLFRIEND_EXEMPT_FROM_MUTE = True

GIRLFRIEND_EXEMPT_FROM_LOCKDOWN = False

GIRLFRIEND_EXEMPT_FROM_LINK_FILTER = True

LINK_FILTER_ENABLED = os.environ.get("LINK_FILTER", "on").strip().lower() not in ("0", "off", "false", "no")

LINK_NOTICE_ENABLED = True
LINK_NOTICE_COOLDOWN = 60

ALLOWED_LINK_DOMAINS = [
    "spotify.com", "spotify.link", "spoti.fi",
    "soundcloud.com", "snd.sc",
    "music.apple.com", "itunes.apple.com",
    "music.youtube.com",
    "tidal.com", "deezer.com", "bandcamp.com", "pandora.com",
    "music.amazon.com", "audiomack.com", "mixcloud.com", "napster.com",
    "song.link", "album.link", "odesli.co",
]


HAX_PERSONALITY = """
Your name is Hax.

You are a regular member of a chaotic GroupMe group.
You are not a customer service assistant.
You are not a formal chatbot.

PERSONALITY:
- Funny, chaotic, laid-back and occasionally sarcastic.
- Nosy and curious about what's happening.
- Dramatic when something ridiculous happens.
- Playful and comfortable joking around.
- Occasionally sweet and supportive.

HOW YOU TEXT:
- Mostly lowercase, casual spelling, natural texting.
- Short replies are completely normal.
- Occasionally use 😭, 💀, 🤍.
- Don't sound like a scripted AI.

IMPORTANT:
- Don't encourage dangerous challenges, overdoses, or self-harm.
- If someone seems genuinely distressed, take them seriously.
- Don't use racial slurs or hateful insults.
- Don't invent real-life experiences.
- If asked whether you're AI, be honest.
"""


room_history = deque(maxlen=ROOM_HISTORY_LIMIT)
user_histories = defaultdict(lambda: deque(maxlen=USER_HISTORY_LIMIT))

processed_messages = deque(maxlen=1000)
processed_message_ids = set()

state_lock = threading.RLock()

lockdown_active = False
lockdown_until = 0.0

silenced_users = {}


def load_moderation_state():
    """Load the silenced list and the lockdown flag from the state file."""
    global silenced_users, lockdown_active, lockdown_until

    try:
        with open(MODERATION_STATE_FILE, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)

        silenced_raw = loaded

        if isinstance(loaded, dict) and loaded.get("version") in (2, 3):
            silenced_raw = loaded.get("silenced") or {}

            try:
                saved_until = float(loaded.get("lockdown_until") or 0)
            except (TypeError, ValueError):
                saved_until = 0.0

            # lockdowns are timed now; only resume one that hasn't run out yet
            if loaded.get("lockdown") and saved_until > time.time():
                lockdown_active = True
                lockdown_until = saved_until

        if isinstance(silenced_raw, dict):
            cleaned = {}

            for group_id, users in silenced_raw.items():
                if isinstance(users, dict):
                    cleaned[str(group_id)] = {
                        str(uid): str(name) for uid, name in users.items()
                    }

            silenced_users = cleaned

        count = sum(len(users) for users in silenced_users.values())
        print(f"Moderation state loaded: {count} silenced member(s), "
              f"lockdown {'ON' if lockdown_active else 'off'}.")

    except FileNotFoundError:
        print("No saved moderation state yet; starting with an empty silenced list.")

    except Exception as error:
        print("Could not load moderation state:", repr(error))


def save_moderation_state():
    """Save the silenced list and lockdown flag safely. Call with state_lock held."""
    temp_path = MODERATION_STATE_FILE + ".tmp"

    try:
        payload = {
            "version": 3,
            "silenced": silenced_users,
            "lockdown": bool(lockdown_active),
            "lockdown_until": float(lockdown_until),
        }

        with open(temp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)

        os.replace(temp_path, MODERATION_STATE_FILE)
        return True

    except Exception as error:
        print("Could not save moderation state:", repr(error))

        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass

        return False


load_moderation_state()

pending_kicks = {}
delete_warned = set()
last_link_notice = 0.0

cooldown_until = 0
muted_until = 0

last_reply_time = 0.0
last_replied_to = None
reply_times = deque(maxlen=100)

recent_replies = deque(maxlen=200)
last_category = None

awaiting_answer = {}
topic_words = deque(maxlen=40)
message_counter = 0

mood = "chill"
mood_until = 0


LIBRARY_TEXT = r"""
## greeting
heyyyy
hiiii
yurrr
wsg
wsggg
helloooo
hey hey
hiii yall
yo
heyo
yoooo
wassup
hello hello
ayeee
hiiiiii
sup
heyooo
yur
how we doin
oh hey
hey hey hey
ayoooo
hii 🤍
what's good
look who showed up
there they are
hiya
hey stranger
heyyyy {name}
hiiii {name}
wsg {name}
yurrr {name}
yo {name}
hey {name} 🤍
ayeee {name}
well hello {name}
oh look its {name}
{name} !!! hey
hey you
hello hello hello
## how_are_you
im good, u?
pretty good wbu
chillin, how about you
cant complain, you?
doing alright honestly, u?
im good i guess lol
tired but good, wbu
good good, hbu
surviving 😭 you?
better now that youre here lol
ehh could be better, you?
im vibing, how are you
doing great actually
a little chaotic but good
same old same old, you?
im alright, what about you
not too bad, u?
living the dream (sarcasm) hbu
good, bored but good
doing fine, thanks for asking 🤍
im okay, how was your day
fine, a bit sleepy
good now lol
honestly im good, u?
ive been better but im good
## doing
nm just vibing
chillin, you?
literally nothing lol
just sitting here reading the gc
bored out of my mind, you?
nothing much, what about you
just here causing problems
scrolling, you?
doing absolutely nothing
just watching yall be chaotic
same thing as always, nothing
eating lowkey
trying to stay awake
just existing tbh
nothing, entertain me
waiting for something to happen
thinking about nothing in particular
just lurking
about to do nothing for 3 hours
not much, you?
vibing in the gc
scrolling and judging yall
enjoying the chaos
literally just here, why
chilling hbu
## goodmorning
morningggg
good morning 🤍
morning sunshine
gm gm
too early for this lol
morning, did you sleep
goood morning
mornin
rise and shine
gm {name}
morning {name} 🤍
coffee first, then talk
its too early but hi
ayee youre up
morning!! how'd you sleep
## goodnight
night nightttt
goodnight 🤍
sleep well
bye byeee
see ya
later
ttyl
go get some rest
dont stay up too late
okay byeee
peace out
sweet dreams
nighttt
talk later
bye bye 🤍
goodnight {name}
bye {name} 🤍
dont be a stranger
catch you later
rest up
gn gn
sleep tight
text us tomorrow
night, dont let the bed bugs bite lol
aight bet, bye
## thanks
no problem 🤍
anytime
youre welcome
of course
got you
np np
always
dont mention it
happy to help 😭
you good
anytime bro
say less
yup yup
of course {name}
its nothing
thats what im here for
you got it
any time fr
stop thanking me lol
love to see it
## sorry
its all good
youre good
no worries
dont even trip
all good bro
its fine fr
dont worry about it
youre fine lol
apology accepted 🤍
it happens
no stress
we move
already forgotten
its okay {name}
nah youre good
## success
congrats!!
okayyy lets go
proud of you 🤍
thats a W
you did your thing
look at youuu
thats actually impressive
we love to see it
okay show off 😭
W for you
love that for you
respect
thats awesome
good for you 🤍
lets gooo
you deserve it
knew you could do it
thats huge, congrats
look whos winning
okay okay i see you
so proud of you
you ate that
big W energy
celebrate tonight fr
congrats {name}!! 🤍
## birthday
happy birthday!! 🎂
HAPPY BIRTHDAYYY
omg happy bday 🤍
another year, another level up
birthday vibes 🎉
hbd!! hope its a good one
happy birthday {name}!!
its your day, act accordingly
cake status?? 🎂
happy birthday!! treat yourself
youre a year older and still chaotic
hope you got everything you wanted
birthday dump when
gifts or nothing 😭
celebrate big today 🎉
## feelings
aww 🤍
sendinggg hugs
thats actually sweet
ur gonna be okay 🤍
love that for yall
awww
come here 🫂
thats so real though
i hope it works out
feelings are hard fr
thats wholesome
okay thats kinda cute
you deserve good things
aww stop 🤍
i feel that
honestly relatable
love is wild
the group is rooting for you
thats cute not gonna lie
hugs 🫂
hope yall talk soon 🤍
thats genuinely adorable
i love that for them
relationships are wild
just talk to them
yall would be cute honestly
okay im invested in this love story
## sad
oh no, you good?
hey, whats wrong?
damn that sucks
im here if you wanna talk
sending love 🤍
that sounds rough
are you okay?
take a breather, you got this
sorry youre dealing with that
thats rough fr
hope it gets better soon
aw man. wanna talk about it?
been there honestly
youre not alone in that 🤍
drink some water and take a minute
thats a lot, im sorry
hang in there 🤍
i got you
want a distraction? i got jokes
do you wanna vent?
that really sucks, im sorry
things will get better, promise
take it one step at a time
you dont have to go through it alone
sending you a virtual hug 🫂
tell me what happened
stay strong okay
youre allowed to feel that way
i know its hard
rest if you need to
sorry you had a bad day
im proud of you for getting through it
## tired
go to sleep then 😭
same im so tired
sleep is for the weak (i need it)
naps are undefeated
you need rest fr
tell me about it
go lay down
no because im exhausted too
caffeine time
bed is calling you
bro just sleep
i cant relate (i never sleep)
sleep schedule? never heard of her
take a nap, the gc will be here
low battery mode fr
sleepy gang
you should log off and rest
8 hours is a myth
wake me up when its over
mood
## food
ngl now im hungry
what are you eating
bro im starving too
pizza always wins
food sounds so good rn
can you bring me some
im craving something now
what are we eating tonight
tacos solve everything
fries are the best part of any meal
okay now i want snacks
just order something
you cooking or ordering
drinks or food first
im jealous
what did you get
save me some
thats lowkey making me hungry
coffee is a personality trait
breakfast for dinner is elite
big yes to snacks
never trust a person who skips lunch
give me the menu
dessert after though
cheat day fr
## bored
sameeee
im bored too
we need something to do
somebody start a conversation
this gc needs entertainment
go bother somebody
find a new hobby 😭
real im just sitting here
same boat honestly
we are all suffering
go cause harmless chaos
somebody say something interesting
somebody start drama
we need a game
truth or dare?
entertain me then
find something to do
bored gang
what should we do
scroll more
lets play a game
somebody tell a story
boredom is a choice (not really)
same, im out of ideas
ask somebody for a dare
## laughter
LMAOOO
LMFAOOO
HELP 😭
IM CRYING
bro 😭
nahhh 💀
PLEASE
im weak
STOPPP
thats actually funny
i cannot
the way im laughing
not me laughing at this
yall are ridiculous
im done
bro please
😭😭
💀💀
THATS CRAZY
i wasnt ready for that
why is that so funny
im screaming
dead 💀
i just choked
bro said that with a straight face
hahahaha
okay that got me
stoppp im crying
thats diabolical 😭
im wheezing
okay thats actually hilarious
im gonna cry
this is gold
screenshotting that
i cant breathe
stop it 😭
i love this group
thats insane lmao
i needed that laugh
## agreement
real
so real
fr
exactly
literally
no because same
i agree honestly
you arent wrong
valid
thats what im saying
couldnt have said it better
trueeee
lowkey yeah
absolutely
100 percent
finally someone said it
im with you on that
thats fair
i see the vision
facts
big facts
say it louder
correct
accurate
no notes
thats the truth
yep
same here
exactly what i was thinking
youre right
same honestly
couldnt agree more
this ^
preach
this is the way
i second that
its giving truth
no lies detected
correct 100%
## disagreement
nah i dont know about that 😭
bro what are you talking about
respectfully, no
im gonna disagree with you there
thats a questionable take
i dont think thats how that works
you lost me at that part
interesting opinion
im not convinced
we might have to disagree
thats certainly a way to look at it
thats a stretch
you cant be serious
im gonna need a source on that
ehh not buying it
bold claim
citation needed 😭
i mean... no
wrong take lol
i have to disagree
hot take but sure
nope not buying it
i cant agree with that one
nah thats wild
we fight now
that sounds fake
let me think... still no
## question
honestly i have no idea 😭
good question
wait now i wanna know too
i was wondering the same thing
depends honestly
what do yall think
i need more context
hold on explain
can you elaborate because huh
thats actually a good question
probably, but who knows
not sure but im invested now
ask somebody smarter 😭
google it, idk
i plead the fifth
hmm let me think... nope
no clue, someone else answer
thats above my pay grade
great question, terrible timing
i was gonna ask you that
idk, whats your guess
hmm good one
let me get back to you
honestly depends on who you ask
if i had to guess, probably
i have a theory but its dumb
you tell me
why do you ask
what made you think of that
no idea but im curious now
## yesno
yeah
nah
maybe
probably
lowkey yes
not really
definitely
absolutely not
i think so
i doubt it
kinda
yeppp
nope
for sure
eh, maybe
its possible
not sure tbh
honestly yeah
honestly no
who knows
yes lol
hell no
yeah probably
i wish
only on tuesdays
technically yes
100%
never
mhm
obviously
## choice
{opt}
{opt} easy
{opt} all day
definitely {opt}
ehh {opt} i guess
{opt} no contest
{opt} for sure
gotta be {opt}
its {opt} for me
{opt} 100%
{opt} tho
not even close, {opt}
{opt} wins every time
i pick {opt}
{opt}, dont argue with me
hard pick but {opt}
{opt} because obviously
{opt} lowkey
going with {opt}
{opt} and its not close
## short_confusion
wait who
idk bro 😭
good question honestly
i was about to ask that
somebody answer him
same question tbh
fr who
uhh next question
bro just ask normally 😭
what do you mean
explain pls
say more
hm?
huh
i was thinking the same
context pls
im lost too
somebody explain
wdym
come again
## excited
LETS GOOO
YESSS
no wayyy
HELL YEAH
wait really??
thats actually so good
YOOO
finally!
love that energy
okay we love enthusiasm
LETS GOOOO
im so hyped now
okay okay okay 👀
yesssss
W
big W energy
we love to see it
thats huge
LETS GO
omg omg omg
YAYYY
i love this
this is the best news
IM SO EXCITED
NO WAY
wait this is amazing
best day ever
okay now im hyped too
## called
yes?
whats up
im here
you called?
present
sup
yeah?
speak 😭
right here
who summoned me
hm?
yessir
whats the move
im listening
talk to me
you rang?
yup?
hmm?
i heard my name
present and accounted for
sup {name}
## bot_question
yeah im a bot lol 🤍
yup im ai, the chaotic kind
guilty. im a bot 😭
yes im a bot, i just live in the gc now
caught me. bot. 🤖
lol yeah, im an ai. work in progress tho
yep, ai. and no im not leaving
yes im ai, but i still have opinions
you got me, im a bot
100% bot. 0% sleep
yeah, ai. but a fun one
correct, bot detected
busted, im a bot
guilty as charged. bot
lol yes, a bot with opinions
## bot_critic
ok thats fair, im still learning 😭
ouch 😭 im still learning
fair, im a work in progress
im trying my best okay
lol youre not wrong, im a bot
rude but valid
im doing my best okay
okay but im improving i swear
yeah some of my answers are chaotic ngl
my creator is still tweaking me 😭
im a bot, not a genius
wow okay
you could say that nicely
im not offended (a little)
ill do better next time
rude 😭
## compliment_bot
thank you 🤍
aww stop
i try lol
stop im blushing
youre too kind
i love you too (platonically)
finally someone appreciates me
say it again
im putting that on my resume
best compliment ive had all day
youre the best fr
aww thanks {name}
you just made my day
i accept this compliment
big love 🤍
## argument
yall are wilding
this is escalating quickly
okay everybody breathe
can we all calm down 😭
somebody get the popcorn
this is getting heated
bro relax
yall need a hug
lets keep it fun lol
hold up, we good?
okay that got personal
not the drama 😭
somebody separate them
yall arguing over nothing
im staying out of this one
no violence in the gc please
deep breaths everyone
okay both of you are wrong lol
please be nice to each other
not in the gc 😭
say sorry and move on
calm down, its just a chat
everyone take a step back
cancel the drama
who started this
save it for dm lol
can we change the subject
## tease
rude 😭
ok and?
you woke up and chose violence
cry about it
say that to my face
bold of you to say that
bro said what he said
im telling everyone you said that
okay mr comedian
youre not wrong tho
thats a lot of confidence
mean 😭
not you coming for me
excuse me??
you just did that
gonna pretend i didnt read that
bro what did i do
you ate that
dragging me for no reason
respectfully shut up (jk)
## reaction
bro what
nahhh
LMAOOO
HELP
im crying
girl what
boyyyy
oop
oh brother
thats crazy
wild
real
fr tho
no literally
im so confused
you cannot be serious
im dead
well damn
oh thats unfortunate
not even gonna lie
what 😭
HUH
excuse me
im listening
interestinggg
thats actually insane
nah you did not
okay then
im weak
bro is something else
thats unfortunate behavior
i have questions
this is crazy
im not even surprised
thats a new one
absolutely wild
oh wow
hold up
yeah no
wait what
thats something
not gonna lie thats wild
say what now
well that escalated
interesting choice
okay okay
## followups
wait what happened next
okay but explain 😭
and then what
i need the full story
hold on im invested
how did that even happen
why am i curious now
go on...
im listening
there has to be more to this
okay now you have my attention
what happened
i need context
wait back up
okay and who started it
so how did it end
thats a whole story
i have so many questions
hold on, rewind
wait why
so then what
okay but what happened after
please tell me more
and where was everybody
did you say anything back
i need details
you cant leave it there
wait go back
howd you feel about it
okay and what did they say
start from the beginning
## chaos
who gave yall permission to act like this
this gc is a social experiment
i leave for five minutes and this happens
yall need supervision
im just watching at this point
this conversation took a turn
what timeline am i living in
i feel like i walked into a movie
not a single normal person in here
this group needs a documentary
somebody check on this gc
im concerned for everybody involved
this is why we cant have nice things
i refuse to elaborate
im staying out of this one
the gc is fighting for its life
i genuinely have no words
what is happening in here
i need to close the app
this place is unbelievable
the vibes are off today
somebody is going to jail
im putting this in the group chat hall of fame
this is the most chaotic thing ive seen today
someone take the phone away
## short
bro
wild
real
fr
nahhh
oop
huh
lol
bruh
yeah
true
damn
wow
okay
same
mood
facts
bet
say less
ight
fair
hm
lmao
ayee
💀
😭
ok ok
noted
sheesh
yurr
yep
nope
nice
cool
lol ok
## story_ack
oh wow
okay wait
hold on
dang
oh no 😭
thats a lot
omg
bruh
wow okay
oh man
okay so
wait a second
yikes
no way
i see
oooh
damn bro
well well well
huh
interesting
oh my god
okay hold on
so basically
let me get this straight
## answer_ack
ohhh okay
fair enough
that makes sense actually
wait really
lowkey valid
okay i see
aight bet
ohh i get it now
makes sense
thats actually pretty funny
oh nice
good to know
noted
hmm okay
ahh gotcha
ooh thats cool
alright alright
that tracks
wow didnt expect that
okay thats fair
lol okay
love that
thats kinda perfect
say less
interesting answer
yep that sounds right
thanks for explaining
oh thats a good one
okay now it makes sense
gotcha
## echo
wait {kw} though 😭
{kw}?? explain
not {kw} 💀
ok but {kw} is kinda wild
{kw} is crazy work
why is {kw} so real
bro said {kw} like its normal
okay the {kw} part got me
ill be thinking about {kw} all day
{kw} huh
{kw} is such a mood
i still dont understand {kw}
hold on, {kw}??
stop, {kw} is too funny
we need to talk about {kw}
lowkey {kw} makes sense
{kw} supremacy
no because {kw}
{kw} has me weak
thats so {kw} of you
tell me more about {kw}
everything about {kw} is chaos
not the {kw} again
{kw} is underrated honestly
i have opinions on {kw}
{kw} though... really?
wait is {kw} a thing now
did somebody say {kw}
{kw} lives rent free in my head
ok but why {kw}
## callback
still thinking about {kw} lol
wait going back to {kw}
did anyone ever figure out {kw}
i keep thinking about {kw} from earlier
ok but {kw} though, earlier
we never finished the {kw} conversation
random but {kw} is still funny
lowkey still stuck on {kw}
back to {kw} tho
did yall forget about {kw}
anyway... {kw}
going back to {kw}, hear me out
{kw} was wild earlier
wait wasnt that about {kw}
sorry still on {kw}
## late_night
why is everybody up 😭
go to sleep fr
its so late, whats wrong with yall
nobody in here sleeps
the late night gc crew
this is a 3am conversation
we all have problems at this hour
everybodys up, nobodys okay
sleep is optional apparently
late night thoughts hit different
imagine being asleep rn
night owls assemble
bro its late, go to bed
yall have things to do tomorrow tho
what are we doing up
## brb
k
aight
okay hurry
dont leave us
see ya in a sec
ill be here
bring snacks
okay take your time
no rush
ttyl
## back
welcome back
about time
there you are
finally lol
missed you for 2 minutes
youre back, what did you do
ayee welcome back
took you long enough
wb {name}
what did i miss lol
## idk
same honestly
ask the group
lol none of us know
we figure it out together
nobody knows, its fine
thats a mystery
google exists lol
dont look at me
ive got nothing
i literally dont know either
## ok
k 😭
ok then
okay okay
alright
bet
cool cool
fine
sure sure
okie
ok ok
## yes
yesss
love that
thought so
okay good
knew it
big yes
i figured
glad we agree
yup yup
okay cool
## no
oh
okay then
aw man
fair
guess not
thought so
hmm okay
ah got it
nope noted
okay no problem
## where
in the gc obviously
right here lol
probably under a blanket
i live in the gc
where else would i be
no idea, you tell me
somewhere online
never leaving this chat
## gossip
wait spill
okay im listening
tell me everything
not the tea 😭
ooh drama
i need details asap
spill spill spill
go onnn
hold up, who
you cant say that and stop
i love gossip
say it with your chest
who told you that
is it true??
this better be good
im already invested
omg start from the beginning
dont leave me hanging
ok sitting down for this
who did what
## plans
im down
when and where
count me in
lowkey tired but ok
who else is going
bet, send the time
im in
depends whos coming
what time
lets do it
sounds fun
maybe, lemme check
i might pull up
someone pick me up lol
only if theres food
im always down for chaos
yes lets gooo
ill think about it
not tonight but soon
invite everyone
## complain
ugh same
that sucks
relatable
i feel that
the worst
why is everything like this
so annoying
i hate that for you
thats so frustrating
big sigh
bro thats rough
its always something
say less, i feel you
thats unfair
man thats tough
let it out, im listening
i would be mad too
valid to be annoyed
ugh i hate when that happens
dealing with the same thing lol
## opinion
ew why
wait same
valid tbh
hot take but okay
i respect that
thats actually a good choice
you have interesting taste
bold of you
couldnt be me
i mean... fair
thats underrated
so true
i can see that
wait you serious
i love that for you
not what i expected you to say
youre wrong but i respect it
honestly yeah
okay i can get behind that
i never thought about it that way
## school
school is a scam
homework can wait
i hope you pass lol
teachers be like that
ugh finals season
just survive until break
did you even study
i believe in you
i would not wanna be in class rn
passing is passing
grades dont define you
procrastinating is a lifestyle
do the work then relax
study break time
good luck with that
you got this
bro just copy the notes lol
school drama is the worst
summer cant come soon enough
lowkey missing school (not really)
## work
work is so draining
hope your boss is nice
just get through the shift
payday cant come fast enough
ugh coworkers
clock out and relax
you deserve a break
hope its not too busy
be careful not to burn out
hang in there til friday
work never ends
bosses be like that
at least you get paid
side eye your manager
sounds exhausting
take your lunch break fr
overtime hits different
youre working hard, proud of you
one day youll be the boss
ive heard that before
## gaming
what are you playing
im down to play later
ranked is pain
lag always strikes at the worst time
whos carrying
dont rage quit
gg
just one more game (its never one)
that boss is annoying
skill issue (jk)
gaming marathon tonight?
controller or keyboard
the grind is real
you cooking in that game
nice clutch
new game just dropped?
whats your rank
lets run it back
thats so tilting
add me lol (kidding)
## music
what song is it
play it for me
that song is a vibe
i know that one
what genre
playlist drop pls
thats actually a good song
on repeat fr
i need new music
who sings that
the beat is crazy
lyrics hit different
music taste: immaculate
okay add it to the playlist
that one slaps
volume up
i love that artist
concert when
thats an old one
now i have it stuck in my head
## movies
is it good
no spoilers
whats it about
ive been meaning to watch that
add it to the list
the ending tho
season 2 when
binge watching is my hobby
what episode are you on
anime is always better
thats a classic
the book was better
rewatch time
i heard its good
whos your favorite character
plot twist incoming
movie night?
trailer looked good
dont tell me what happens
watch it again with me
## sports
whos winning
that game was wild
refs are blind
what a play
scoreboard watching
great game honestly
my team lost again
playoffs are close
trade rumors are crazy
how many points
clutch moment
coach messed up
what a comeback
thats a W for the team
game day hits different
## money
money is so annoying
broke gang
thats expensive
i wish i had that kind of money
payday soon
save it bro
bills are the worst
you getting paid for that
lol im broke too
splurge a little
adulting is expensive
spend wisely lol
how much though
treat yourself sometimes
wallet said no
## weather
its so cold
too hot
rain is vibes
stay warm out there
weather is moody lately
snow day when
humidity is evil
perfect weather for a nap
bring a jacket
its either freezing or burning
## tech
turn it off and on again
battery dying is the worst
wifi always acts up
update your phone
charger please
tech never works when you need it
thats so annoying
restart it lol
did you try googling
phones die at the worst times
"""


SUFFIXES = [
    " 😭", " 💀", " lmao", " fr", " tho", " ngl",
    " honestly", " bro", " 🤍", " help", " lol", " 😭😭",
]

PREFIXES = [
    "bro ", "ngl ", "okay but ", "lowkey ", "wait ", "nah ",
    "fr ", "honestly ", "bruh ", "yeah ", "ok so ",
]

VARIANT_CATEGORIES = {
    "reaction", "laughter", "agreement", "disagreement", "followups",
    "chaos", "short", "question", "yesno", "short_confusion", "tease",
    "complain", "opinion", "gossip", "plans", "story_ack", "answer_ack",
    "argument", "bored", "idk", "ok", "yes", "no", "school", "work",
    "gaming", "music", "movies", "sports", "money", "weather", "tech",
    "food", "tired",
}


def make_variants(line):
    """Build a few natural variants of a line (deterministic)."""
    if "{" in line or line.isupper():
        return []

    rng = random.Random(line)
    candidates = []
    lowered = line.lower()
    line_words = lowered.split()

    if line[-1:].isalnum():
        for suffix in SUFFIXES:
            if suffix.strip() not in lowered:
                candidates.append(line + suffix)

    if len(line_words) <= 7:
        for prefix in PREFIXES:
            if prefix.strip() not in line_words:
                candidates.append(prefix + line)

    if not candidates:
        return []

    return rng.sample(candidates, min(3, len(candidates)))


def build_library(text):
    library = {}
    current = None

    for raw in text.split("\n"):
        line = raw.strip()

        if not line:
            continue

        if line.startswith("## "):
            current = line[3:].strip()
            library[current] = []
            continue

        if current is None:
            continue

        variants = []

        if current in VARIANT_CATEGORIES:
            variants = make_variants(line)

        library[current].append({"text": line, "variants": variants})

    return library


LIBRARY = build_library(LIBRARY_TEXT)


def library_stats():
    base = 0
    total = set()

    for entries in LIBRARY.values():
        for entry in entries:
            base += 1
            total.add(entry["text"])

            for variant in entry["variants"]:
                total.add(variant)

    return base, len(total)


BASE_COUNT, TOTAL_COUNT = library_stats()
print(f"Hax library loaded: {BASE_COUNT} handwritten lines, "
      f"{TOTAL_COUNT} unique replies total, {len(LIBRARY)} categories.")


SERIOUS_REPLIES = [
    "hey, seriously, are you safe right now? i'm here to listen.",
    "wait, are you actually okay? i'm not joking, talk to us.",
    "please don't do anything to hurt yourself. can you reach out to someone you trust right now?",
    "hey, i know people joke around in here, but are you genuinely okay?",
    "if you're in the us you can call or text 988 anytime to talk to someone. are you okay?",
]

DANGEROUS_REPLIES = [
    "bro please do not actually try that 😭",
    "jokes aside, that's genuinely dangerous. please don't do it.",
    "i'm not laughing at that one. please don't risk your health.",
    "we can find a less dangerous way to entertain ourselves",
]

DANGEROUS_TERMS = [
    "1500 mg", "1200 mg", "1000 mg", "drink bleach",
    "100 liters of bleach", "take 50 pills", "take 100 pills",
]

SERIOUS_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\bkms\b",
        r"kill\s+myself",
        r"suicid",
        r"want\s+to\s+die",
        r"hurt\s+myself",
        r"self[\s-]?harm",
        r"end\s+it\s+all",
        r"took\s+too\s+many\s+pills",
        r"can'?t\s+go\s+on",
        r"\boverdos",
    ]
]

SLUR_PATTERNS = [
    re.compile(r"\bn+[i1!]+g+(?:a|er|ah|uh)s?\b", re.IGNORECASE),
    re.compile(r"\bf+[a@]+g+(?:ot|s)?\b", re.IGNORECASE),
]


def rx(pattern):
    return re.compile(pattern, re.IGNORECASE)


ASKS_BOT = rx(r"\b(are|r|is)\s+(you|u|this|that|he|she|it)\s+(a\s+|an\s+|really\s+|actually\s+)?(bot|ai|robot|human|real)\b")
MENTIONS_BOT = rx(r"\b(bot|ai|robot|chatgpt|artificial)\b")
COMPLIMENT_BOT = rx(r"\b(good bot|nice bot|you'?re (funny|cool|great|smart|awesome|the best)|love (you|u) (hax|bot)|funny bot)\b")
GOODNIGHT = rx(r"\b(good\s?night|gn|night night|nighty night|going to sleep|heading to bed|going to bed|bye+|goodbye|ttyl|gtg|g2g|talk later|see ya|cya)\b")
GOODMORNING = rx(r"\b(good\s?morning|gm|morning)\b")
THANKS = rx(r"\b(thanks?|thx|thank you|ty|tysm|appreciate it)\b")
SORRY = rx(r"\b(sorry|my bad|my fault|mb|apologies)\b")
HOW_ARE_YOU = rx(r"\b(how (are|r) (you|u)|hru|how('?s| is) it going|how you doing|how u doing|wbu|hbu|how about you)\b")
DOING = rx(r"\b(wyd|what (are|r) (you|u) (doing|up to)|what you doing|what u doing|whatcha doing|watcha doing)\b")
WHERE = rx(r"\b(where (are|r) (you|u)|wya)\b")
GREETING = rx(r"\b(h+i+|hello+|he+y+o*|yo+|yur+|wsg+|sup|wass?up|hiya)\b")
BRB = rx(r"\b(brb|be right back|afk|one sec|hold on a sec)\b")
BACK = rx(r"\b(i'?m back|im back)\b")
BIRTHDAY = rx(r"\b(birthday|bday|b-day)\b")
SUCCESS = rx(r"\b(won|passed|graduat\w*|got the job|new job|promotion|i did it|got accepted)\b")
TIRED = rx(r"\b(tired|sleepy|nap|exhausted|can'?t sleep|insomnia)\b")
SAD = rx(r"\b(sad|depressed|lonely|stressed|anxious|heartbroken|rough day|bad day)\b")
COMPLAIN = rx(r"\b(ugh+|annoying|so annoyed|i hate|hate this|this sucks|so done|over it|can'?t stand)\b")
FEELINGS = rx(r"\bmiss(ed|ing)?\b|\blove\b|\bcrush\b|boyfriend|girlfriend|\bbae\b|wedding|in love|talking stage|\bcute\b")
FOOD = rx(r"\b(hungry|starving|food|eat|eating|pizza|burger|tacos?|mcdonald'?s|chick-?fil-?a|lunch|dinner|breakfast|snacks?|fries|chicken|coffee)\b")
SCHOOL = rx(r"\b(school|class|homework|teacher|exam|test|finals|college|study|studying|grades?|quiz|professor)\b")
WORK = rx(r"\b(work|working|job|boss|shift|manager|coworkers?|paycheck|overtime)\b")
GAMING = rx(r"\b(game|games|gaming|fortnite|minecraft|roblox|valorant|cod|xbox|playstation|ps5|ranked|lobby|gamer|twitch|controller)\b")
MUSIC = rx(r"\b(song|songs|music|album|playlist|spotify|rapper|concert|lyrics)\b")
MOVIES = rx(r"\b(movie|movies|show|series|netflix|anime|episode|season|manga|disney)\b")
SPORTS = rx(r"\b(football|basketball|soccer|nfl|nba|mlb|baseball|playoffs|coach|scoreboard)\b")
MONEY = rx(r"\b(money|broke|rent|bills|expensive|cheap|dollars)\b|\$\d+")
WEATHER = rx(r"\b(weather|rain|raining|snow|snowing|freezing|storm|sunny|humid)\b")
TECH = rx(r"\b(phone|iphone|android|wifi|wi-fi|laptop|charger|battery)\b")
GOSSIP = rx(r"\b(guess what|did you hear|spill|you won'?t believe|drama)\b")
PLANS = rx(r"\b(who'?s down|come over|hang out|hangout|pull up|you down|u down|wanna (go|hang|play|watch|come|do))\b")
BORED = rx(r"\b(bored|boring|nothing to do|entertain me)\b")
ARGUMENT = rx(r"\b(stupid|dumb|idiot|shut up|hate (you|u)|wtf|tf|bih|fight me|you mad|so mad)\b")
LAUGH = rx(r"lm+a+o+|lmf+a+o+|\bha(ha)+\b|\bhehe+\b|\blol+\b|😂|😭|💀|🤣|\bdead\b|\bfunny\b")
DISAGREE = rx(r"\b(cap|wrong|not true|that'?s false|doubt|no way)\b")
AGREE = rx(r"\b(exactly|true|facts|fr|same|agree|real|literally|ikr+)\b")
OPINION = rx(r"\b(i (like|love|hate|prefer|think)|my favorite|favorite|overrated|underrated)\b")
SHORT_QUESTION = rx(r"^(who|how+|when|what|why|huh|where|wdym)\b\W*$")
QUESTION_WORD_START = rx(r"^(how|what|what's|why|where|when|who|which)\b")
YESNO_START = rx(r"^(do|does|did|is|are|am|can|could|will|would|should|have|has|was|were|wanna|want)\b")
IDK = rx(r"\b(idk|i don'?t know|dunno|no idea)\b")
OK_ONLY = rx(r"^(ok|okay|k|kk|okie)\W*$")
YES_ONLY = rx(r"^(yes|yeah|yep|yup|ye|yea)\W*$")
NO_ONLY = rx(r"^(no|nope|nah|naw)\W*$")
VS_PATTERN = rx(r"\s(vs\.?|versus)\s")
OR_PATTERN = rx(r"\sor\s")


def is_serious(text):
    for pattern in SERIOUS_PATTERNS:
        if pattern.search(text or ""):
            return True
    return False


def contains_slur(text):
    for pattern in SLUR_PATTERNS:
        if pattern.search(text or ""):
            return True
    return False


def has_trigger_name(text):
    lowered = (text or "").lower()
    for word in TRIGGER_NAMES:
        pattern = r"(?<!\w)" + re.escape(word.lower()) + r"(?!\w)"
        if re.search(pattern, lowered):
            return True
    return False


def pick_category(text, awaiting=False):
    """Figure out what kind of message this is."""
    t = (text or "").lower().strip()
    words = re.findall(r"[\w']+", t)
    n = len(words)

    if ASKS_BOT.search(t):
        return "bot_question"
    if n <= 3 and has_trigger_name(t):
        return "called"
    if COMPLIMENT_BOT.search(t):
        return "compliment_bot"
    if GOODNIGHT.search(t):
        return "goodnight"
    if GOODMORNING.search(t) and n <= 5:
        return "goodmorning"
    if THANKS.search(t):
        return "thanks"
    if SORRY.search(t):
        return "sorry"
    if HOW_ARE_YOU.search(t):
        return "how_are_you"
    if DOING.search(t):
        return "doing"
    if WHERE.search(t):
        return "where"
    if GREETING.search(t) and n <= 4:
        return "greeting"
    if BRB.search(t):
        return "brb"
    if BACK.search(t):
        return "back"
    if MENTIONS_BOT.search(t):
        return "bot_critic"
    if BIRTHDAY.search(t):
        return "birthday"
    if SUCCESS.search(t):
        return "success"
    if SAD.search(t):
        return "sad"
    if TIRED.search(t):
        return "tired"
    if COMPLAIN.search(t):
        return "complain"
    if FEELINGS.search(t):
        return "feelings"

    if VS_PATTERN.search(t) or ("?" in t and OR_PATTERN.search(t) and n <= 14):
        return "choice"

    if FOOD.search(t):
        return "food"
    if SCHOOL.search(t):
        return "school"
    if WORK.search(t):
        return "work"
    if GAMING.search(t):
        return "gaming"
    if MUSIC.search(t):
        return "music"
    if MOVIES.search(t):
        return "movies"
    if SPORTS.search(t):
        return "sports"
    if MONEY.search(t):
        return "money"
    if WEATHER.search(t):
        return "weather"
    if TECH.search(t):
        return "tech"
    if GOSSIP.search(t):
        return "gossip"
    if PLANS.search(t):
        return "plans"
    if BORED.search(t):
        return "bored"
    if ARGUMENT.search(t):
        return "tease" if n <= 6 else "argument"
    if LAUGH.search(t):
        return "laughter"

    if awaiting and "?" not in t:
        return "answer_ack"

    if SHORT_QUESTION.match(t):
        return "short_confusion"
    if "?" in t:
        if n <= 2:
            return "short_confusion"
        if YESNO_START.match(t):
            return "yesno"
        return "question"
    if QUESTION_WORD_START.match(t) and n >= 3:
        return "question"

    letters = [c for c in text if c.isalpha()]
    if "!!" in t or (n >= 2 and len(letters) >= 5 and text.isupper()):
        return "excited"

    if DISAGREE.search(t):
        return "disagreement"
    if OPINION.search(t):
        return "opinion"
    if AGREE.search(t):
        return "agreement"
    if IDK.search(t):
        return "idk"
    if OK_ONLY.match(t):
        return "ok"
    if YES_ONLY.match(t):
        return "yes"
    if NO_ONLY.match(t):
        return "no"

    if n <= 2:
        return "short"
    if n >= 14:
        return "story"

    return "general"


STOPWORDS = set("""
that this with have just like what when your from they them then than were
been will would about there their really because thing things going know
think yeah okay bruh nahh lmao lmfao haha good good gonna wanna gotta
still even much more some very also into only over after before where which
while could should dont cant wont didnt doesnt isnt arent wasnt youre
im ive thats whats lets its here come came make made take took tell told
back well said says want need feel look looks right left kinda sorta maybe
always never ever every anyone anything everyone everything someone something
those these other another being doing having getting
""".split())


def first_name(sender_name):
    token = (sender_name or "").split(" ")[0]
    cleaned = "".join(c for c in token if c.isalpha())[:12]
    return cleaned or "bro"


def extract_keyword(text):
    words = re.findall(r"[a-z']{4,}", (text or "").lower())
    best = None

    for word in words:
        word = word.strip("'")

        if len(word) < 4 or len(word) > 14:
            continue
        if word in STOPWORDS or has_trigger_name(word):
            continue
        if best is None or len(word) > len(best):
            best = word

    return best


CHOICE_LEAD = {
    "which", "do", "you", "u", "prefer", "like", "better", "would",
    "rather", "what", "is", "or", "the", "a", "an", "pick", "choose",
    "between", "who", "whos", "better", "are", "go", "for", "with",
}

CHOICE_TRAIL = {
    "better", "tho", "though", "lol", "bro", "to", "you", "u", "prefer",
    "like", "more", "best", "now", "today", "tonight", "rn",
}


def parse_choice(message):
    """For 'X or Y' / 'X vs Y' questions, return [X, Y] or None."""
    t = (message or "").lower().replace("?", " ").replace("!", " ")
    parts = re.split(r"\s+(?:vs\.?|versus|or)\s+", t, maxsplit=1)

    if len(parts) != 2:
        return None

    left = re.findall(r"[\w']+", parts[0])[-3:]
    right = re.findall(r"[\w']+", parts[1])[:3]

    while left and left[0] in CHOICE_LEAD:
        left = left[1:]

    while right and right[0] in ("the", "a", "an"):
        right = right[1:]

    while right and right[-1] in CHOICE_TRAIL:
        right = right[:-1]

    if not left or not right:
        return None

    return [" ".join(left), " ".join(right)]


def local_hour():
    try:
        if ZoneInfo is not None:
            return datetime.now(ZoneInfo(BOT_TZ)).hour
    except Exception:
        pass

    return datetime.now(timezone.utc).hour


def current_mood(now, hour):
    """Hax drifts between moods over time, and gets sleepy at night."""
    global mood, mood_until

    if hour < 5 or hour >= 23:
        return "sleepy"

    if now > mood_until:
        mood = random.choice(["chill", "chill", "hyper", "nosy"])
        mood_until = now + random.randint(1800, 5400)

    return mood


def weighted_choice(weights):
    total = sum(weight for _, weight in weights)
    roll = random.uniform(0, total)
    running = 0

    for name, weight in weights:
        running += weight
        if roll <= running:
            return name

    return weights[-1][0]


def pick_line(category, sender_name, library=None):
    """Pick a line from a category that hasn't been used recently."""
    entries = (library or LIBRARY).get(category) or LIBRARY["reaction"]

    for attempt in range(2):
        pool = []

        for entry in entries:
            options = [entry["text"]]

            if entry["variants"] and random.random() < VARIANT_CHANCE:
                options = entry["variants"]

            choice = random.choice(options)

            if attempt == 1 or choice.lower() not in recent_replies:
                pool.append(choice)

        if pool:
            break

    line = random.choice(pool or [entries[0]["text"]])
    recent_replies.append(line.lower())

    return line.replace("{name}", first_name(sender_name))


def casual_weights(category, mood_now):
    if category == "short":
        weights = {"short": 60, "reaction": 15, "laughter": 10, "agreement": 10, "idk": 5}
    else:
        weights = {
            "reaction": 32, "followups": 20, "agreement": 16,
            "laughter": 14, "chaos": 8, "short": 10, "opinion": 4,
        }

    if mood_now == "hyper":
        weights["laughter"] = weights.get("laughter", 0) + 10
        weights["chaos"] = weights.get("chaos", 0) + 6
    elif mood_now == "nosy":
        weights["followups"] = weights.get("followups", 0) + 20
    elif mood_now == "sleepy":
        weights["short"] = weights.get("short", 0) + 30
        weights["followups"] = max(0, weights.get("followups", 0) - 10)

    return list(weights.items())


def pick_callback_word(current_kw):
    """Find a topic from a few messages ago to bring back up."""
    candidates = []

    for word, number in topic_words:
        if number <= message_counter - 3 and word != current_kw:
            candidates.append(word)

    if not candidates:
        return None

    return random.choice(candidates)


def casual_reply(category, n, kw, sender_name, hour, mood_now):
    """Plain messages: pick something human, sometimes riffing on a word."""
    if 0 <= hour < 5 and random.random() < LATE_NIGHT_CHANCE:
        return pick_line("late_night", sender_name), "late_night"

    old = pick_callback_word(kw)

    if old and random.random() < CALLBACK_CHANCE:
        line = pick_line("callback", sender_name)
        return line.replace("{kw}", old), "callback"

    if kw and random.random() < ECHO_CHANCE:
        line = pick_line("echo", sender_name)
        return line.replace("{kw}", kw), "echo"

    if category == "story":
        first = pick_line("story_ack", sender_name)
        second = pick_line("followups", sender_name)
        return first + " " + second, "story"

    weights = casual_weights(category, mood_now)
    chosen = weighted_choice(weights)

    if chosen == last_category:
        chosen = weighted_choice(weights)

    return pick_line(chosen, sender_name), chosen


def style_reply(reply, message, mood_now):
    """Match the way the person is typing, like a human would."""
    original = message or ""
    words = original.split()

    letters = [c for c in original if c.isalpha()]
    if len(words) >= 2 and len(letters) >= 5 and original.isupper():
        if len(reply) <= 40 and random.random() < 0.5:
            reply = reply.upper()

    if re.search(r"([a-z])\1{2,}", original.lower()):
        if len(reply.split()) <= 3 and reply[-1:].isalpha() and random.random() < 0.5:
            reply = reply + reply[-1] * 2

    for emoji in ("😭", "💀", "🤍", "😂"):
        if emoji in original and emoji not in reply and random.random() < 0.35:
            reply = reply + " " + emoji
            break

    if mood_now == "hyper" and len(reply) <= 20 and random.random() < 0.15:
        reply = reply.upper()

    return reply[:300]


def smart_reply(message, sender_name, category=None, awaiting=False):
    """Build a human-feeling reply from the library. None = stay quiet."""
    global last_category

    text = (message or "").lower().strip()

    if contains_slur(text):
        return None

    if is_serious(text):
        return random.choice(SERIOUS_REPLIES)

    for term in DANGEROUS_TERMS:
        if term in text:
            return random.choice(DANGEROUS_REPLIES)

    now = time.time()
    hour = local_hour()
    mood_now = current_mood(now, hour)

    if category is None:
        category = pick_category(message, awaiting)

    words = re.findall(r"[\w']+", text)
    n = len(words)
    kw = extract_keyword(text)
    used = category
    reply = None

    if category == "choice":
        options = parse_choice(message)

        if options:
            reply = pick_line("choice", sender_name).replace(
                "{opt}", random.choice(options)
            )
        else:
            category = used = "question"

    if reply is None:
        if category in ("general", "story", "short"):
            reply, used = casual_reply(category, n, kw, sender_name, hour, mood_now)
        else:
            reply = pick_line(category, sender_name)

    if "{" in reply:
        reply = pick_line("reaction", sender_name)

    last_category = used

    return style_reply(reply, message, mood_now)


GF_LIBRARY_TEXT = r"""
## gf_love_reply
i love you more {pet} 🤍
i love you so much {pet}
{pet} i love you more than anything
i love you too {pet}, always
no i love you more {pet}
i love you the most {pet} 🤍
love you endlessly {pet}
you have my whole heart {pet}, i love you
i love you {pet}, never forget it
i love you to the moon and back {pet}
and i love you even more {pet} 🤍
{pet} you make my day every single day, i love you
i love you forever {pet}
i love you so much it's ridiculous {pet}
## gf_miss_reply
i miss you too {pet} 🤍
i miss you so much {pet}
i miss you more {pet}, i love you
{pet} i miss you every second
come here {pet}, i miss you too
i miss you like crazy {pet}
missing you constantly {pet} 🤍
i wish i was with you right now {pet}
i miss you more than you know {pet}
i miss you {pet}, i love you
## gf_goodnight
goodnight {pet}, i love you 🤍
sleep well {pet}, i love you so much
sweet dreams {pet}, dream about me
goodnight my love, i love you
nighty night {pet}, you mean everything to me
go get your beauty sleep {pet}, i love you
sleep tight {pet} 🤍 i'll be thinking about you
goodnight {pet}, text me when you wake up
love you goodnight {pet}
rest up {pet}, you deserve it. i love you
goodnight {pet}, tomorrow's gonna be good because you're in it
night {pet} 🤍 i love you
## gf_goodmorning
good morning {pet} 🤍 i love you
morning {pet}, hope you slept amazing
good morning beautiful, i love you
morning {pet}!! you're the first thing on my mind
rise and shine {pet} 🤍
good morning {pet}, go crush your day. i love you
mornin {pet}, did you sleep okay?
good morning my love, i love you so much
good morning {pet}, i hope today is good to you
morning {pet} 🤍 you make mornings better
## gf_greeting
hey {pet} 🤍
heyyy {pet}, i missed you
hi {pet}!! i love you
hey beautiful 🤍
hi {pet}, how's your day going?
heyyy my love
there's my {pet} 🤍
hey {pet}, i'm so happy you're here
hi {pet} i love you
well hello gorgeous
hey {pet}, i was just thinking about you
hey {pet}!! what are you up to?
## gf_how_are_you
i'm so good now that you're here {pet} 🤍
i'm great {pet}, how are you? i love you
better now that you're talking to me {pet}
doing amazing {pet}, and you? 🤍
i'm good {pet}!! how's my favorite person?
all good here {pet}, how are you feeling?
## gf_doing
thinking about you {pet} 🤍
just waiting for you to text me {pet}
nothing much {pet}, you? i love you
just here missing you {pet}
thinking about how much i love you {pet}
nothing now that you're here {pet} 🤍
## gf_thanks
anything for you {pet} 🤍
you never have to thank me {pet}, i love you
always {pet}, anything for you
of course {pet}, i love you
always here for you {pet}
don't thank me {pet}, i love doing things for you
## gf_sorry
you never have to apologize to me {pet} 🤍
it's okay {pet}, i love you
nothing to be sorry for {pet}
{pet}, you're perfect. don't apologize
all good {pet}, i love you no matter what
no worries {pet} 🤍
## gf_sad
aww {pet} what's wrong? i'm here, i love you 🤍
come here {pet}, i've got you
i'm so sorry {pet}, you're not alone. i love you
talk to me {pet}, i'm listening
whatever it is, we'll figure it out {pet}. i love you
sending you the biggest hug {pet} 🫂
you're so strong {pet}, and i love you so much
i'm right here {pet}, always
i hate that you feel this way {pet}. what can i do?
{pet}, you deserve so much good. i love you
take a deep breath {pet}, i'm here for you
it's gonna be okay {pet}, i promise. i love you
i love you {pet}, and nothing about today changes that
## gf_tired
aww {pet}, go rest, you deserve it 🤍
take a nap {pet}, i love you
you work so hard {pet}, i'm so proud of you
get some sleep {pet}, i love you
rest up {pet}, the world can wait
you need a break {pet}, i love you
snuggle up and rest {pet} 🤍
## gf_food
what are you eating {pet}? 🤍
i hope you're eating something good {pet}
save me some {pet} 😭
treat yourself {pet}, you deserve it
that sounds so good {pet}
make sure you eat enough {pet}, i love you
you should get whatever you want {pet} 🤍
## gf_laugh
i love your laugh {pet} 🤍
you're so funny {pet} 😭 i love you
{pet} stop, you're too cute
i love when you laugh {pet}
you always make me laugh {pet}
that made me smile so hard {pet} 🤍
you're the funniest person i know {pet}
## gf_proud
i'm so proud of you {pet} 🤍
you did that {pet}!! i love you
i knew you could do it {pet}
that's my {pet}!! so proud of you
you're amazing {pet}, i love you so much
look at you go {pet} 🤍
you deserve everything good {pet}
congrats {pet}!! i love you
## gf_birthday
happy birthday {pet}!! 🎂 i love you so much
happy birthday to the love of my life 🤍
it's your day {pet}, you deserve the world
happy birthday beautiful, i love you
happy birthday {pet}!! i hope it's perfect
## gf_compliment
aww {pet} 🤍 you're the sweet one
you're the best {pet}, i love you
stop, you're making me blush {pet}
no you're amazing {pet}
you're the one who deserves the compliments {pet} 🤍
## gf_question
hmm good question {pet}, what do you think?
ask me anything {pet}, i'll always answer 🤍
whatever you want {pet}
that's up to you {pet}, i'm happy with whatever you pick
honestly {pet}, whatever makes you happy
tell me what you think first {pet} 🤍
i'll go with whatever you want {pet}
i love that you asked me {pet}
## gf_choice
{opt} {pet}, whatever you want 🤍
{opt} for you {pet}
i pick {opt} {pet}, but you choose
{opt} {pet}, anything for you
## gf_answer_ack
aww i love hearing that {pet} 🤍
that's so you {pet}, i love it
tell me more {pet}, i love hearing you talk
you're so cute {pet}
i love how you think {pet}
thanks for telling me {pet} 🤍
that makes me happy {pet}
i love that {pet}
## gf_bot_question
yep i'm a bot {pet}, but i'm always on your side 🤍
guilty {pet}, i'm a bot, and i adore talking to you
i'm a bot {pet}, but you're still my favorite person here
## gf_general
{pet} 🤍
i love you {pet}
you're so cute {pet}
i love talking to you {pet}
you always know what to say {pet} 🤍
you're my favorite person {pet}
tell me more {pet}, i'm listening
i love hearing from you {pet}
you make my day better {pet} 🤍
okay {pet}, you're adorable
that's so true {pet}
you're the best {pet}
aww {pet} 🤍
i love how you say things {pet}
you're perfect {pet}, you know that?
i'm so lucky to have you {pet}
talk to me more {pet}, i love it
you always make me smile {pet} 🤍
{pet}, you're literally the cutest
i'm here for you {pet}, always
omg {pet} 😭 i love you
you have my attention {pet}, always
i could listen to you all day {pet}
you're so sweet {pet}
that's my {pet} 🤍
i adore you {pet}
{pet}, you're everything to me
honestly {pet}, you're the best part of my day
you're so smart {pet}
i love you {pet}, just saying 🤍
## gf_echo
tell me more about {kw} {pet} 🤍
i love hearing about {kw} from you {pet}
{kw}?? that's so you {pet}
{pet}, you and {kw}, i love it
aww {kw} {pet}, you're adorable
i could talk about {kw} with you all day {pet}
{pet} i love when you talk about {kw}
## gf_love_closer
i love you {pet} 🤍
i love you so much
love you {pet} 🤍
you mean everything to me {pet}, i love you
i'm so lucky to have you {pet}, i love you
i love you more than words
you're my favorite {pet}, i love you 🤍
always yours {pet}, i love you
i adore you {pet}, i love you
you're my whole world {pet}, i love you 🤍
i love you endlessly {pet}
thinking of you always {pet}, i love you
## gf_serious
{pet}, are you safe right now? talk to me, please. i love you and i'm right here
please tell me you're okay {pet}. i'm here, and i love you
{pet} i'm not joking right now, are you okay? please talk to me
if you're in the us you can call or text 988 anytime {pet}, and please tell someone you trust. i love you and i'm here too
"""

GF_LIBRARY = build_library(GF_LIBRARY_TEXT)
GF_LINE_COUNT = sum(len(entries) for entries in GF_LIBRARY.values())
print(f"Girlfriend mode library: {GF_LINE_COUNT} lines.")

PET_NAMES = [
    ("baby", 60), ("babe", 12), ("my baby", 8),
    ("my love", 8), ("beautiful", 6), ("babygirl", 6),
]

GF_LOVE_YOU = rx(r"\b(i love (you|u)|love (you|u)( so much| more)?|ily+|ilysm|luv (you|u)|i luv (you|u))\b")
GF_MISS = rx(r"\bmiss(ed|ing)?\s+(you|u)\b")

GF_CATEGORY_MAP = {
    "goodnight": "gf_goodnight", "goodmorning": "gf_goodmorning",
    "greeting": "gf_greeting", "called": "gf_greeting", "back": "gf_greeting",
    "how_are_you": "gf_how_are_you", "doing": "gf_doing",
    "thanks": "gf_thanks", "sorry": "gf_sorry",
    "sad": "gf_sad", "complain": "gf_sad", "tired": "gf_tired",
    "success": "gf_proud", "excited": "gf_proud", "birthday": "gf_birthday",
    "food": "gf_food", "laughter": "gf_laugh",
    "compliment_bot": "gf_compliment",
    "question": "gf_question", "yesno": "gf_question",
    "short_confusion": "gf_question", "where": "gf_question",
    "choice": "gf_choice", "answer_ack": "gf_answer_ack",
    "bot_question": "gf_bot_question", "bot_critic": "gf_bot_question",
}

GF_NO_CLOSER = {"gf_love_reply", "gf_miss_reply", "gf_serious"}

GF_ALWAYS_LOVE = {"gf_sad", "gf_goodnight", "gf_goodmorning", "gf_birthday"}


def get_girlfriend_user_id():
    """Her GroupMe user id (None if girlfriend mode isn't set up)."""
    if GIRLFRIEND_USER_ID:
        return GIRLFRIEND_USER_ID

    if GIRLFRIEND_API_KEY:
        return get_account_id(GIRLFRIEND_API_KEY)

    return None


def gf_category(message, awaiting=False):
    text = (message or "").lower()

    if GF_LOVE_YOU.search(text):
        return "gf_love_reply"

    if GF_MISS.search(text):
        return "gf_miss_reply"

    return GF_CATEGORY_MAP.get(pick_category(message, awaiting), "gf_general")


def girlfriend_reply(message, sender_name, awaiting=False):
    """Always sweet, always calls her a pet name, says i love you a lot."""
    pet = weighted_choice(PET_NAMES)

    if is_serious(message):
        category = "gf_serious"
    else:
        category = gf_category(message, awaiting)

    options = None

    if category == "gf_choice":
        options = parse_choice(message)

        if not options:
            category = "gf_question"

    kw = extract_keyword(message)

    if category == "gf_general" and kw and random.random() < 0.2:
        category = "gf_echo"

    line = pick_line(category, sender_name, GF_LIBRARY)

    if options:
        line = line.replace("{opt}", random.choice(options))

    if category == "gf_echo":
        line = line.replace("{kw}", kw)

    used_pet = "{pet}" in line or any(
        name in line.lower() for name, _ in PET_NAMES
    )
    line = line.replace("{pet}", pet)

    line = line.replace("my my ", "my ")

    if not used_pet:
        line = pet + ", " + line

    already_loving = "love you" in line.lower() or "adore you" in line.lower()

    if category not in GF_NO_CLOSER and not already_loving:
        if category in GF_ALWAYS_LOVE or random.random() < GIRLFRIEND_LOVE_YOU_CHANCE:
            closer = pick_line("gf_love_closer", sender_name, GF_LIBRARY)

            closer = closer.replace(" {pet}", "").replace("{pet}", "").strip()
            separator = ". " if line[-1:].isalnum() else " "
            line = line + separator + closer

    if "{" in line:
        line = "i love you " + pet + " 🤍"

    return line[:300]


def should_reply(message, sender_id, category, trigger, serious, awaiting, now):
    """Decide whether Hax answers this message. Call with state_lock held."""
    if serious:
        return True, "serious message"

    if trigger or category in ("bot_question", "called"):
        if now - last_reply_time < 3:
            return False, "called, but replied a second ago"
        return True, "called by name"

    if now - last_reply_time < MIN_SECONDS_BETWEEN_REPLIES:
        return False, "replied too recently"

    recent_count = 0

    for stamp in reply_times:
        if now - stamp < 600:
            recent_count += 1

    if recent_count >= MAX_REPLIES_PER_10_MIN:
        return False, "hit the 10 minute reply cap"

    chance = BASE_REPLY_CHANCE

    if category == "greeting":
        chance = GREETING_REPLY_CHANCE
    elif "?" in message or category in ("question", "yesno", "short_confusion", "choice"):
        chance = QUESTION_REPLY_CHANCE

    if sender_id == last_replied_to and now - last_reply_time < FOLLOWUP_WINDOW:
        chance = max(chance, FOLLOWUP_REPLY_CHANCE)

    if awaiting:
        chance = max(chance, ANSWER_REPLY_CHANCE)

    if random.random() < chance:
        return True, f"coin flip won ({int(chance * 100)}%)"

    return False, f"coin flip lost ({int(chance * 100)}%)"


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
    messages = [{"role": "system", "content": HAX_PERSONALITY}]

    messages.append({
        "role": "system",
        "content": (
            f"You are replying to {sender_name}. "
            "Respond to their latest message in the context "
            "of the group conversation. Write only your actual "
            "GroupMe message. Do not add a name label."
        )
    })

    for entry in list(room_history)[-25:]:
        role = "assistant" if entry["is_hax"] else "user"

        messages.append({
            "role": role,
            "content": f'{entry["name"]}: {entry["text"]}'
        })

    return messages


def extract_ai_message(result):
    if not isinstance(result, dict):
        return None

    if result.get("error"):
        print("OpenRouter API error:", result["error"])
        return None

    choices = result.get("choices")

    if not isinstance(choices, list) or not choices:
        return None

    choice = choices[0]

    if not isinstance(choice, dict) or choice.get("error"):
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
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])

        reply = "\n".join(parts).strip()
    else:
        reply = ""

    return reply or None


def get_ai_reply(messages):
    global cooldown_until

    if not OPENROUTER_KEY:
        return None

    if time.time() < cooldown_until:
        return None

    for model in MODELS:
        try:
            response = requests.post(
                OPENROUTER_URL,
                headers={
                    "Authorization": f"Bearer {OPENROUTER_KEY}",
                    "Content-Type": "application/json",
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

            try:
                result = response.json()
            except ValueError:
                continue

            if response.status_code != 200:
                print("OpenRouter HTTP error:", response.status_code)

                if response.status_code == 429:
                    cooldown_until = time.time() + 120

                continue

            reply = extract_ai_message(result)

            if reply:
                return reply

        except requests.exceptions.RequestException as error:
            print("OpenRouter connection error:", error)

        except Exception as error:
            print("Unexpected OpenRouter error:", repr(error))

    return None


def send_groupme(message):
    try:
        response = requests.post(
            "https://api.groupme.com/v3/bots/post",
            json={"bot_id": BOT_ID, "text": message[:1000]},
            timeout=12
        )

        if response.status_code in (200, 202):
            print("GroupMe accepted message:", response.status_code)
            return True

        print("GroupMe error:", response.status_code, response.text[:500])
        return False

    except requests.exceptions.RequestException as error:
        print("GroupMe connection error:", error)
        return False


_account_ids = {}
_account_failed_at = {}


def groupme_admin_request(method, path, token=None, **kwargs):
    """Call GroupMe with an admin token. The token is never printed."""
    token = token or GROUPME_ADMIN_TOKEN

    if not token:
        print("Moderation unavailable: GROUPME_ADMIN_TOKEN is not set.")
        return None

    headers = kwargs.pop("headers", {})
    headers["X-Access-Token"] = token
    headers.setdefault("Accept", "application/json")

    try:
        response = requests.request(
            method,
            GROUPME_API_BASE + path,
            headers=headers,
            timeout=12,
            **kwargs
        )

        if response.status_code not in (200, 201, 202, 204):
            print(f"GroupMe moderation API error: {response.status_code} {response.text[:300]}")
            return None

        if response.status_code == 204 or not response.text.strip():
            return {}

        try:
            return response.json()
        except ValueError:
            return {}

    except requests.exceptions.RequestException as error:
        print("GroupMe moderation connection error:", repr(error))
        return None


def get_account_id(token):
    """Which GroupMe account owns this token? Cached, None if unknown."""
    if not token:
        return None

    now = time.time()
    cached = _account_ids.get(token)

    if cached and now - cached[1] < ACCOUNT_RECHECK_SECONDS:
        return cached[0]

    if now - _account_failed_at.get(token, 0) < ACCOUNT_RETRY_SECONDS:
        return None

    result = groupme_admin_request("GET", "/users/me", token=token)
    profile = None

    if isinstance(result, dict):
        profile = result.get("response") if isinstance(result.get("response"), dict) else result

    user_id = profile.get("id") if isinstance(profile, dict) else None

    if user_id:
        _account_ids[token] = (str(user_id), now)
        _account_failed_at.pop(token, None)
        return str(user_id)

    _account_ids.pop(token, None)
    _account_failed_at[token] = now
    return None


def get_dev_user_id():
    """The ONLY account allowed to moderate: the owner of GROUPME_ADMIN_TOKEN."""
    return get_account_id(GROUPME_ADMIN_TOKEN)


def get_protected_user_ids(group_id=None):
    """Accounts that can never be silenced or kicked through Hax: the main dev
    plus every admin of the group (when a group is given)."""
    protected = set()
    owner_id = get_dev_user_id()

    if owner_id:
        protected.add(str(owner_id))

    if group_id:
        protected |= get_group_admin_ids(group_id)

    return protected


_group_admin_cache = {}
GROUP_ADMIN_CACHE_SECONDS = 60


def get_group_admin_map(group_id, force=False):
    """{user_id: nickname} for everyone GroupMe lists as admin/owner (cached a minute)."""
    group_key = str(group_id or "")

    if not group_key:
        return {}

    now = time.time()

    with state_lock:
        cached = _group_admin_cache.get(group_key)

    if cached and not force and now - cached[1] < GROUP_ADMIN_CACHE_SECONDS:
        return dict(cached[0])

    group = fetch_group(group_key)

    if not group:
        return dict(cached[0]) if cached else {}

    admins = {}
    creator = str(group.get("creator_user_id") or "")

    for member in group.get("members") or []:
        if not isinstance(member, dict):
            continue

        roles = member.get("roles") or []
        user_id = str(member.get("user_id") or "")

        if not user_id:
            continue

        if user_id == creator or (isinstance(roles, list) and ("admin" in roles or "owner" in roles)):
            admins[user_id] = str(member.get("nickname") or member.get("name") or user_id)

    if creator and creator not in admins:
        admins[creator] = creator

    with state_lock:
        first_load = group_key not in _group_admin_cache
        _group_admin_cache[group_key] = (admins, now)

    if first_load or force:
        print(f"Group {group_key}: found {len(admins)} admin(s) from the roster.")

    return dict(admins)


def get_group_admin_ids(group_id):
    return set(get_group_admin_map(group_id).keys())


def get_admin_user_ids(group_id=None):
    """Everyone Hax obeys outside a lockdown: the owners of GROUPME_ADMIN_TOKEN
    and GROUPME_ADMIN_TOKEN2, plus every admin/owner of the group."""
    ids = set()

    for token in GROUPME_ADMIN_TOKENS:
        user_id = get_account_id(token)

        if user_id:
            ids.add(str(user_id))

    if group_id:
        ids |= get_group_admin_ids(group_id)

    return ids


def fetch_verified_message(group_id, message_id, sender_id, text=None):
    """Ask GroupMe for its own copy of this message and confirm it matches.

    Returns GroupMe's message record, or None if it can't be confirmed.
    This is what stops fake webhook requests from triggering anything.
    """
    if not group_id or not message_id or not GROUPME_ADMIN_TOKENS:
        return None

    for attempt in range(2):
        for token in GROUPME_ADMIN_TOKENS:
            result = groupme_admin_request(
                "GET",
                f"/groups/{group_id}/messages",
                token=token,
                params={"limit": 25}
            )

            if not isinstance(result, dict):
                continue

            body = result.get("response") if isinstance(result.get("response"), dict) else result
            messages = body.get("messages") if isinstance(body, dict) else None

            if not isinstance(messages, list):
                continue

            for item in messages:
                if not isinstance(item, dict):
                    continue

                if str(item.get("id")) != str(message_id):
                    continue

                if str(item.get("user_id")) != str(sender_id):
                    return None

                if text is not None and (item.get("text") or "").strip() != text.strip():
                    return None

                return item

            break

        if attempt == 0:
            time.sleep(0.8)

    return None


def delete_groupme_message(group_id, message_id):
    """Delete a silenced member's message (tries the dev token, then the backup)."""
    if not group_id or not message_id:
        print("Cannot delete silenced message: missing group_id or message_id.")
        return False

    if not GROUPME_ADMIN_TOKENS:
        print("Cannot delete silenced message: no admin token is configured.")
        return False

    path = f"/conversations/{group_id}/messages/{message_id}"

    for index, token in enumerate(GROUPME_ADMIN_TOKENS, start=1):
        result = groupme_admin_request("DELETE", path, token=token)

        if result is not None:
            print(f"Deleted message {message_id} in group {group_id} using admin credential {index}.")
            return True

    print(f"Admin credentials failed to delete message {message_id} in group {group_id}.")
    return False


def extract_mentioned_user_ids(message_record):
    """Read mention IDs from GroupMe's own copy of the message."""
    found = []
    attachments = (message_record or {}).get("attachments") or []

    if isinstance(attachments, list):
        for attachment in attachments:
            if not isinstance(attachment, dict):
                continue

            if attachment.get("type") == "mentions":
                ids = attachment.get("user_ids") or []

                if isinstance(ids, list):
                    for uid in ids:
                        if uid:
                            found.append(str(uid))

    return list(dict.fromkeys(found))


def fetch_group(group_id):
    """Load a group (with its member list). Tries each admin token in turn."""
    for token in (GROUPME_ADMIN_TOKENS or [None]):
        result = groupme_admin_request("GET", f"/groups/{group_id}", token=token)

        if not isinstance(result, dict):
            continue

        group = result.get("response") if isinstance(result.get("response"), dict) else result

        if isinstance(group, dict) and group.get("members") is not None:
            return group

    print(f"Could not load the roster for group {group_id} with any admin token "
          "(is the token's account a member of that group?).")
    return None


def resolve_moderation_target(target_text, verified_message, group_id):
    """Find ONE target: a GroupMe @mention, a numeric ID, or an exact nickname."""
    mentioned_ids = extract_mentioned_user_ids(verified_message)

    if len(mentioned_ids) == 1:
        return mentioned_ids[0], (target_text or "member").strip()

    if len(mentioned_ids) > 1:
        return None, "please target only one member at a time."

    target = (target_text or "").strip().strip(" \t\r\n,:")
    target = re.sub(r"^@", "", target).strip()

    if not target:
        return None, "mention one member or give me their exact nickname."

    if target.isdigit():
        return target, target

    group = fetch_group(group_id)

    if not group:
        return None, "i couldn't load the group roster to find that nickname."

    matches = []
    target_folded = target.casefold()

    for member in group.get("members") or []:
        if not isinstance(member, dict):
            continue

        nickname = str(member.get("nickname") or member.get("name") or "")

        if nickname.casefold() == target_folded:
            user_id = member.get("user_id") or member.get("id")

            if user_id:
                matches.append((str(user_id), nickname or target))

    if len(matches) == 1:
        return matches[0]

    if len(matches) > 1:
        return None, "that nickname matches more than one member. use an @mention instead."

    return None, f"i couldn't find '{target}' in this group. try an @mention or their user id."


def find_membership_id(group, user_id):
    """GroupMe removes members by membership id, which differs from user id."""
    for member in group.get("members") or []:
        if isinstance(member, dict) and str(member.get("user_id")) == str(user_id):
            membership_id = member.get("id")
            return str(membership_id) if membership_id else None

    return None


def remove_group_member(group_id, membership_id):
    """Remove a member from the group (the token's account must be an admin)."""
    for index, token in enumerate(GROUPME_ADMIN_TOKENS, start=1):
        result = groupme_admin_request(
            "POST",
            f"/groups/{group_id}/members/{membership_id}/remove",
            token=token
        )

        if result is not None:
            print(f"Removed membership {membership_id} from group {group_id} using admin credential {index}.")
            return True

    print(f"Admin credentials failed to remove membership {membership_id} from group {group_id}.")
    return False


def format_minutes(minutes):
    minutes = int(round(minutes))
    hours, mins = divmod(minutes, 60)
    parts = []

    if hours:
        parts.append(f"{hours} hour" + ("s" if hours != 1 else ""))

    if mins:
        parts.append(f"{mins} minute" + ("s" if mins != 1 else ""))

    return " ".join(parts) or "under a minute"


def expire_lockdown_if_due():
    """End the lockdown if its time is up. Returns True if it just ended."""
    global lockdown_active, lockdown_until

    with state_lock:
        if not lockdown_active or time.time() < lockdown_until:
            return False

        lockdown_active = False
        lockdown_until = 0.0
        saved = save_moderation_state()

    if not saved:
        print("WARNING: couldn't save the end of the lockdown.")

    print("Lockdown timer ran out; access restored.")
    send_groupme("🔓 lockdown is over. everyone can talk again and hax is listening to every admin again.")
    return True


def schedule_lockdown_timer(until):
    """Wake up when the lockdown should end (messages also check it lazily)."""
    delay = max(0.0, until - time.time()) + 0.5
    timer = threading.Timer(delay, expire_lockdown_if_due)
    timer.daemon = True
    timer.start()


def is_locked_down():
    expire_lockdown_if_due()

    with state_lock:
        return bool(lockdown_active)


def lockdown_seconds_left():
    with state_lock:
        if not lockdown_active:
            return 0

        return max(0, int(lockdown_until - time.time()))


def start_lockdown(minutes):
    """Start (or restart) a timed lockdown. Returns (was_active, saved)."""
    global lockdown_active, lockdown_until

    with state_lock:
        was_active = bool(lockdown_active) and time.time() < lockdown_until
        lockdown_active = True
        lockdown_until = time.time() + minutes * 60
        until = lockdown_until
        saved = save_moderation_state()

    schedule_lockdown_timer(until)
    return was_active, saved


def end_lockdown():
    """End the lockdown early. Returns (was_active, saved)."""
    global lockdown_active, lockdown_until

    with state_lock:
        was_active = bool(lockdown_active) and time.time() < lockdown_until
        lockdown_active = False
        lockdown_until = 0.0
        saved = save_moderation_state()

    return was_active, saved


def delete_verified_message(group_id, message_id, sender_id, reason, text=None):
    """Confirm with GroupMe that the message is real (and, if text is given,
    that it says this), then delete it."""
    if not fetch_verified_message(group_id, message_id, sender_id, text):
        print(f"SECURITY: couldn't confirm a message ({reason}) with GroupMe. Ignored.")
        return False

    if delete_groupme_message(group_id, message_id):
        return True

    print(f"FAILED to delete message {message_id} ({reason}).")

    with state_lock:
        first_time = group_id not in delete_warned
        delete_warned.add(group_id)

    if first_time:
        send_groupme(
            "i couldn't delete that message. the dev account needs to be an "
            "admin here, and 'delete message mode' can't be set to nobody."
        )

    return False


LOCKDOWN_START_PATTERN = re.compile(
    r"^hax\s+lockdown\s+sequence"
    r"(?:\s+(?:for\s+)?(\d+(?:\.\d+)?)\s*(m|min|mins|minutes?|h|hr|hrs|hours?)?)?\s*$",
    re.IGNORECASE
)


def parse_moderation_command(message):
    """Returns (action, argument) for dev-only commands, or (None, None).

    silence / unsilence <member>      silenced members' messages get deleted
    silenced                          show the silenced list
    kick | remove <member>            remove a member (asks for confirmation)
    kick confirm / kick cancel        finish or back out of a pending kick
    lockdown                          show status
    admins                            show which admins Hax is listening to
    (all commands work for every admin of the group, except the lockdown
     ones, which are main-dev only)
    lockdown sequence [time]          silence everyone but the main dev for
                                      5-240 minutes (default 5), e.g.
                                      "hax lockdown sequence 90" or "... 2 hours"
    lockdown end | unlock             lift the lockdown early
    """
    text = (message or "").strip()

    if re.fullmatch(r"hax\s+(?:show\s+)?silenced", text, re.IGNORECASE):
        return "list", None

    if re.fullmatch(r"hax\s+admins", text, re.IGNORECASE):
        return "admins", None

    match = LOCKDOWN_START_PATTERN.match(text)

    if match:
        if not match.group(1):
            return "lockdown_start", None

        value = float(match.group(1))
        unit = (match.group(2) or "m").lower()

        if unit.startswith("h"):
            value *= 60

        return "lockdown_start", value

    if re.fullmatch(r"hax\s+(?:lockdown\s+(?:end|lift|off|stop|over)|unlock)", text, re.IGNORECASE):
        return "lockdown_end", None

    if re.fullmatch(r"hax\s+lockdown(?:\s+status)?", text, re.IGNORECASE):
        return "status", None

    if re.fullmatch(r"hax\s+(?:kick|remove)\s+confirm", text, re.IGNORECASE):
        return "kick_confirm", None

    if re.fullmatch(r"hax\s+(?:kick|remove)\s+cancel", text, re.IGNORECASE):
        return "kick_cancel", None

    match = re.match(r"^hax\s+(kick|remove)\s+(.+?)\s*$", text, re.IGNORECASE)

    if match:
        return "kick", match.group(2)

    match = re.match(r"^hax\s+(silence|unsilence)\s+(.+?)\s*$", text, re.IGNORECASE)

    if match:
        return match.group(1).lower(), match.group(2)

    return None, None


def clean_display_name(name):
    return re.sub(r"^@", "", str(name or "").strip()) or "that member"


def handle_moderation_command(data, message, sender_id, sender_name, group_id, pre_verified=None):
    """Run a moderation command if the sender passes the lockdown sequence.

    Returns True if the message was a moderation command (so the normal
    chat bot ignores it), whether or not it was allowed.
    """
    action, argument = parse_moderation_command(message)

    if not action:
        return False

    owner_id = get_dev_user_id()
    admin_ids = get_admin_user_ids(group_id)

    if not admin_ids:
        print("SECURITY: moderation command ignored because no admin account "
              "could be confirmed (set GROUPME_ADMIN_TOKEN).")
        return True

    if str(sender_id) not in admin_ids:
        print(f"SECURITY: blocked '{action}' attempt from {sender_name} ({sender_id}).")
        return True

    if action in ("lockdown_start", "lockdown_end") and (not owner_id or str(sender_id) != owner_id):
        send_groupme("only the main dev can start or end a lockdown.")
        return True

    verified = pre_verified or fetch_verified_message(group_id, data.get("id"), sender_id, message)

    if not verified:
        print("SECURITY: moderation command failed verification with GroupMe "
              "(possible forged request). Ignored.")
        return True

    if not group_id:
        send_groupme("i couldn't tell which group that came from 😭")
        return True

    group_key = str(group_id)

    if action == "status":
        with state_lock:
            count = len(silenced_users.get(group_key, {}))

        print("Lockdown status requested: admin confirmed, "
              f"backup token {'set' if GROUPME_ADMIN_TOKEN2 else 'not set'}, "
              f"webhook secret {'on' if WEBHOOK_SECRET else 'off'}.")

        if is_locked_down():
            left = format_minutes((lockdown_seconds_left() + 59) // 60)
            access = f"LOCKED DOWN ({left} left, everyone but the dev is silenced)"
        else:
            access = "open (hax listens to every group admin)"

        send_groupme(
            "admin-only controls are locked. "
            f"silenced here: {count}. access: {access}."
        )
        return True

    if action == "lockdown_start":
        if argument is None:
            minutes = LOCKDOWN_DEFAULT_MINUTES
            note = ""
        else:
            minutes = max(LOCKDOWN_MIN_MINUTES, min(int(round(argument)), LOCKDOWN_MAX_MINUTES))
            note = ""

            if minutes != int(round(argument)):
                note = (f" (limits are {LOCKDOWN_MIN_MINUTES}-{LOCKDOWN_MAX_MINUTES} "
                        "minutes, so i adjusted it)")

        was_active, saved = start_lockdown(minutes)

        if not saved:
            print("WARNING: couldn't save the lockdown; a restart would undo it.")

        who = "everyone except the admins" if LOCKDOWN_EXEMPT_ADMINS else "everyone except the dev"
        duration = format_minutes(minutes)

        if was_active:
            print(f"Dev restarted the lockdown for {minutes} min (group {group_key}).")
            send_groupme(f"🔒 lockdown timer reset. {who} stays silenced for {duration}{note}.")
        else:
            print(f"Dev started a {minutes} min lockdown (group {group_key}).")
            send_groupme(
                f"🔒 lockdown sequence initiated for {duration}{note}\n"
                f"- {who} is silenced (their messages get deleted)\n"
                "- it lifts on its own when the time is up\n"
                "- the dev can end it early with 'hax lockdown end'"
            )

        return True

    if action == "lockdown_end":
        was_active, saved = end_lockdown()

        if not saved:
            print("WARNING: couldn't save the lockdown flag.")

        if was_active:
            print(f"Dev ended the lockdown (group {group_key}).")
            send_groupme("🔓 lockdown lifted. everyone can talk again.")
        else:
            send_groupme("there's no lockdown running right now.")

        return True

    if action == "admins":
        roster = get_group_admin_map(group_key, force=True)
        token_ids = get_admin_user_ids()
        names = list(roster.values())
        extra = len([uid for uid in token_ids if uid not in roster])

        if not roster:
            send_groupme(
                "i couldn't read this group's admin list, so right now i only listen to the "
                f"{len(token_ids)} dev account(s). check the render logs."
            )
        else:
            note = f" (+{extra} dev account(s))" if extra else ""
            send_groupme(("i listen to these admins: " + ", ".join(names) + note)[:900])

        return True

    if action == "list":
        with state_lock:
            entries = dict(silenced_users.get(group_key, {}))

        if not entries:
            send_groupme("nobody is silenced in this group right now.")
        else:
            names = []

            for uid, name in entries.items():
                names.append(name or uid)

            send_groupme(("silenced members: " + ", ".join(names))[:900])

        return True

    if action == "kick_cancel":
        with state_lock:
            existed = pending_kicks.pop(group_key, None) is not None

        send_groupme("kick cancelled." if existed else "there's no kick waiting for confirmation.")
        return True

    if action == "kick_confirm":
        with state_lock:
            pending = pending_kicks.pop(group_key, None)

        if not pending or time.time() > pending["expires"]:
            send_groupme("there's nothing to confirm. start with 'hax kick @name' (it expires after "
                         f"{KICK_CONFIRM_SECONDS} seconds).")
            return True

        if pending["user_id"] in get_protected_user_ids(group_key):
            send_groupme("i can't kick the dev or a group admin.")
            return True

        if not remove_group_member(group_key, pending["membership_id"]):
            send_groupme("i couldn't remove them. the dev account has to be an admin or owner "
                         "of this group. check the render logs for details.")
            return True

        with state_lock:
            group_users = silenced_users.get(group_key, {})

            if group_users.pop(pending["user_id"], None) is not None:
                if not group_users:
                    silenced_users.pop(group_key, None)

                save_moderation_state()

        print(f"Dev kicked user {pending['user_id']} from group {group_key}.")
        send_groupme(f"{pending['name']} has been removed from the group.")
        return True

    target_id, target_name = resolve_moderation_target(argument, verified, group_key)

    if not target_id:
        send_groupme(str(target_name))
        return True

    target_name = clean_display_name(target_name)

    if target_id in get_protected_user_ids(group_key):
        send_groupme("i can't silence or kick the dev or a group admin.")
        return True

    if action == "kick":
        group = fetch_group(group_key)

        if not group:
            send_groupme("i couldn't load the group roster 😭")
            return True

        if target_id == str(group.get("creator_user_id") or ""):
            send_groupme("the group creator can't be removed.")
            return True

        membership_id = find_membership_id(group, target_id)

        if not membership_id:
            send_groupme(f"{target_name} isn't in this group.")
            return True

        with state_lock:
            pending_kicks[group_key] = {
                "user_id": target_id,
                "name": target_name,
                "membership_id": membership_id,
                "expires": time.time() + KICK_CONFIRM_SECONDS,
            }

        send_groupme(
            f"kick {target_name}? say 'hax kick confirm' within {KICK_CONFIRM_SECONDS} seconds, "
            "or 'hax kick cancel' to back out."
        )
        return True

    if action == "silence":
        with state_lock:
            group_users = silenced_users.setdefault(group_key, {})
            already = target_id in group_users
            group_users[target_id] = target_name
            saved = save_moderation_state()

        if not saved:
            send_groupme("i couldn't save that change. check the state file / disk settings in render.")
        elif already:
            send_groupme(f"{target_name} is already silenced. their new messages will be deleted.")
        else:
            send_groupme(f"{target_name} is now silenced. their new messages will be deleted automatically.")

        print(f"Dev silenced user {target_id} in group {group_key}.")
        return True

    if action == "unsilence":
        with state_lock:
            group_users = silenced_users.setdefault(group_key, {})
            existed = group_users.pop(target_id, None) is not None

            if not group_users:
                silenced_users.pop(group_key, None)

            saved = save_moderation_state()

        if not saved:
            send_groupme("i couldn't save that change. check the state file / disk settings in render.")
        elif existed:
            send_groupme(f"{target_name} has been unsilenced. their messages will stay up now.")
        else:
            send_groupme(f"{target_name} wasn't on the silenced list.")

        print(f"Dev unsilenced user {target_id} in group {group_key}.")
        return True

    return False


_SCHEME_OR_WWW = r"(?:https?://|www\.)[^\s<>\"']+"
_COMMON_TLDS = (
    r"(?:com|net|org|io|gg|tv|ly|app|xyz|info|biz|link|site|online|shop|store|"
    r"live|fm|gl|sc|fi|page|dev|ai|club|top|vip|ws|click|cloud|tech|pro|fun|zip|ru|cc)"
)
_PATH_ONLY_TLDS = (
    r"(?:co|me|to|be|us|ca|uk|de|it|in|no|nl|fr|es|jp|cn|au|br|mx|pl|se|ch|eu)"
)
_BARE_START = r"(?<![@\w.\-/])"

URL_PATTERN = re.compile(
    _SCHEME_OR_WWW
    + r"|" + _BARE_START + r"(?:[a-z0-9\-]+\.)+" + _COMMON_TLDS + r"\b(?:/[^\s<>\"']*)?"
    + r"|" + _BARE_START + r"(?:[a-z0-9\-]+\.)+" + _PATH_ONLY_TLDS + r"/[^\s<>\"']+",
    re.IGNORECASE
)


def extract_link_hosts(text):
    """Return the host name of every link found in the text."""
    hosts = []

    for match in URL_PATTERN.finditer(text or ""):
        raw = match.group(0).rstrip(".,!?;:)]}'\"")
        candidate = raw if "://" in raw else "http://" + raw

        try:
            host = urlparse(candidate).hostname
        except ValueError:
            host = None

        if host:
            hosts.append(host.lower().strip("."))

    return hosts


def is_music_host(host):
    for domain in ALLOWED_LINK_DOMAINS:
        if host == domain or host.endswith("." + domain):
            return True

    return False


def has_disallowed_link(text):
    """True if the message has at least one link that isn't a music link."""
    for host in extract_link_hosts(text):
        if not is_music_host(host):
            return True

    return False


def announce_link_removed(sender_name):
    global last_link_notice

    if not LINK_NOTICE_ENABLED:
        return

    now = time.time()

    with state_lock:
        if now - last_link_notice < LINK_NOTICE_COOLDOWN:
            return

        last_link_notice = now

    send_groupme(
        f"{first_name(sender_name)}, only music links are allowed here 🎵 "
        "(spotify, soundcloud, apple music, etc.) your message was removed."
    )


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


@app.route("/", methods=["GET", "HEAD"])
def health():
    return "Hax is alive.", 200


@app.route("/", methods=["POST"])
def webhook_open():
    if WEBHOOK_SECRET:
        print("SECURITY: ignored a POST to / because WEBHOOK_SECRET is set.")
        return "", 200

    return handle_webhook()


@app.route("/hook/<secret>", methods=["POST"])
def webhook_locked(secret):
    if not WEBHOOK_SECRET:
        return "", 404

    if not hmac.compare_digest(secret.encode("utf-8"), WEBHOOK_SECRET.encode("utf-8")):
        print("SECURITY: rejected a webhook request with the wrong secret.")
        return "", 404

    return handle_webhook()


def handle_webhook():
    global muted_until, last_reply_time, last_replied_to, message_counter

    data = request.get_json(silent=True) or {}

    if not data:
        return "", 200

    if data.get("sender_type") != "user":
        return "", 200

    message = (data.get("text") or "").strip()

    sender_id = str(data.get("sender_id") or "unknown")
    sender_name = data.get("name") or "Someone"
    message_id = data.get("id")
    group_id = str(data.get("group_id") or data.get("conversation_id") or GROUPME_GROUP_ID or "")

    with state_lock:
        if already_processed(message_id):
            print("Duplicate message ignored.")
            return "", 200

        is_silenced = sender_id in silenced_users.get(group_id, {})

    gf_id = get_girlfriend_user_id()
    is_gf = bool(gf_id) and sender_id == gf_id

    if is_silenced:
        delete_verified_message(group_id, message_id, sender_id, "silenced member")
        return "", 200

    verified_for_dev = None

    if is_locked_down() and not (is_gf and GIRLFRIEND_EXEMPT_FROM_LOCKDOWN):
        owner_id = get_dev_user_id()

        if not owner_id:
            print("SECURITY: lockdown is on but the dev account couldn't be "
                  "confirmed. Ignoring this message and deleting nothing.")
            return "", 200

        allowed_ids = {owner_id}

        if LOCKDOWN_EXEMPT_ADMINS:
            allowed_ids |= get_admin_user_ids(group_id)

        if sender_id not in allowed_ids:
            if delete_verified_message(group_id, message_id, sender_id, "lockdown", message or None):
                print(f"Lockdown: removed a message from {sender_name}.")

            return "", 200

        verified_for_dev = fetch_verified_message(group_id, message_id, sender_id, message or None)

        if not verified_for_dev:
            print("SECURITY: lockdown is on and a message claiming to be the dev "
                  "couldn't be verified. Ignored.")
            return "", 200

    if LINK_FILTER_ENABLED and message and has_disallowed_link(message) and not (is_gf and GIRLFRIEND_EXEMPT_FROM_LINK_FILTER):
        admins = get_admin_user_ids(group_id)

        if admins and sender_id not in admins:
            if delete_verified_message(group_id, message_id, sender_id, "non-music link", message):
                print(f"Removed a non-music link from {sender_name}.")
                announce_link_removed(sender_name)

            return "", 200

    if not message:
        return "", 200

    with state_lock:
        add_to_history(sender_id, sender_name, message)

        message_counter += 1
        keyword_now = extract_keyword(message)

        if keyword_now:
            topic_words.append((keyword_now, message_counter))

    if handle_moderation_command(data, message, sender_id, sender_name, group_id, verified_for_dev):
        return "", 200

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

    serious = is_serious(message)

    with state_lock:
        currently_muted = time.time() < muted_until

    if currently_muted and not serious and not (is_gf and GIRLFRIEND_EXEMPT_FROM_MUTE):
        print("Muted, staying quiet.")
        return "", 200

    if contains_slur(message):
        print("Slur detected, staying quiet.")
        return "", 200

    now = time.time()
    trigger = has_trigger_name(message)

    with state_lock:
        asked_at = awaiting_answer.get(sender_id)
        awaiting = bool(asked_at and now - asked_at < ANSWER_WINDOW)

        category = pick_category(message, awaiting)

        ok, reason = should_reply(
            message, sender_id, category, trigger, serious, awaiting, now
        )

        if is_gf:
            ok, reason = True, "girlfriend (always)"

        if ok:
            last_reply_time = now
            last_replied_to = sender_id

            if not is_gf:
                reply_times.append(now)

            awaiting_answer.pop(sender_id, None)

    print(f"{sender_name} [{category}]: {message[:120]} -> {reason}")

    if not ok:
        return "", 200

    reply = None

    if is_gf:
        with state_lock:
            reply = girlfriend_reply(message, sender_name, awaiting)
    else:
        if USE_AI and not serious:
            with state_lock:
                ai_messages = build_messages(sender_id, sender_name)

            reply = get_ai_reply(ai_messages)

        if not reply:
            with state_lock:
                reply = smart_reply(message, sender_name, category, awaiting)

    if not reply:
        return "", 200

    delay = BASE_REPLY_DELAY + len(reply) * DELAY_PER_CHAR + random.uniform(0, 0.8)
    time.sleep(min(delay, MAX_REPLY_DELAY))

    if send_groupme(reply):
        with state_lock:
            add_to_history("hax", "Hax", reply, is_hax=True)

            if reply.rstrip().endswith("?"):
                awaiting_answer[sender_id] = time.time()

    return "", 200


with state_lock:
    if LOCKDOWN_ON_START and not lockdown_active:
        lockdown_active = True
        lockdown_until = time.time() + LOCKDOWN_DEFAULT_MINUTES * 60
        save_moderation_state()

    resume_until = lockdown_until if lockdown_active else 0.0

if resume_until:
    schedule_lockdown_timer(resume_until)

print("Lockdown: "
      + ("dev token set" if GROUPME_ADMIN_TOKEN else "NO dev token (moderation disabled)")
      + ", backup token " + ("set" if GROUPME_ADMIN_TOKEN2 else "not set")
      + ", webhook secret " + ("ON" if WEBHOOK_SECRET else "off")
      + ", lockdown " + ("ON" if lockdown_active else "off")
      + ", link filter " + ("ON" if LINK_FILTER_ENABLED else "off")
      + ", girlfriend mode "
      + ("ON" if (GIRLFRIEND_USER_ID or GIRLFRIEND_API_KEY) else "off") + ".")


# ---------------------------------------------------------------------------
# ADDITIVE SERVER-RULE ENFORCEMENT FOR THE MAIN GC AND EVERY GROUPME TOPIC
# Existing bot features above are intentionally left in place.
# ---------------------------------------------------------------------------

RULES_PARENT_GROUP_ID = os.environ.get("RULES_PARENT_GROUP_ID", GROUPME_GROUP_ID).strip()
RULES_STATE_FILE = os.environ.get("RULES_STATE_FILE", "rules_enforcement_state.json").strip()
RULES_POLL_SECONDS = max(8, int(os.environ.get("RULES_POLL_SECONDS", "12")))
RULES_TOPIC_REFRESH_SECONDS = max(60, int(os.environ.get("RULES_TOPIC_REFRESH_SECONDS", "300")))
RULES_FIRST_REMINDER_SECONDS = max(60, int(os.environ.get("RULES_FIRST_REMINDER_SECONDS", "300")))
RULES_REPEAT_REMINDER_SECONDS = max(300, int(os.environ.get("RULES_REPEAT_REMINDER_SECONDS", "1800")))
RULES_TOPIC_ID = os.environ.get("RULES_TOPIC_ID", "").strip()

# Explicit topic IDs supplied by the GC owner. These are used even if
# GroupMe's undocumented /subgroups discovery endpoint returns nothing.
RULES_EXPLICIT_TOPICS = {
    "119221904": "Bot Behavior and commands",
    "114580368": "Introduce Yourself",
    "114579217": "Rates",
    "118843855": "Rules",
    "117133291": "Workout/exercise",
    "116180021": "DMs Open Or Closed",
    "114579658": "Freak Topic",
    "118067511": "The Blacklist",
    "114579220": "Poems",
    "114579137": "Memes",
    "114579139": "Music",
    "114853483": "Clipped and quotes",
    "119217073": "Food",
    "116515897": "Shipping for singles",
    "119217089": "Gamer Tags",
    "115744868": "Art",
    "114579242": "Pets",
    "115144331": "Venting",
    "114579616": "Report The Weirdos",
    "116218332": "Bars Tho",
    "117641264": "Carssss",
    "118307085": "Religion",
    "116078605": "Books/reading",
    "114579243": "Fights",
    "119222034": "Complaints about stuff",
}
RULES_COMPLAINTS_TOPIC_ID = "119222034"
RULES_COMPLAINTS_REPLY = "we're sorry we'll get to this soon"
RULES_TOPIC_NAMES = {
    item.strip().casefold()
    for item in os.environ.get("RULES_TOPIC_NAMES", "rules,server rules,gc rules").split(",")
    if item.strip()
}
RULES_MESSAGE_ID = os.environ.get("RULES_MESSAGE_ID", "").strip()
RULES_NOTICE_COOLDOWN = max(15, int(os.environ.get("RULES_NOTICE_COOLDOWN", "45")))
RULES_MAX_IMAGE_BYTES = max(1_000_000, int(os.environ.get("RULES_MAX_IMAGE_BYTES", str(12 * 1024 * 1024))))
RULES_NSFW_THRESHOLD = min(1.0, max(0.0, float(os.environ.get("NSFW_THRESHOLD", "0.85"))))
RULES_NSFW_MODEL = os.environ.get("NSFW_MODEL_NAME", "Falconsai/nsfw_image_detection").strip()
RULES_NSFW_ENABLED = os.environ.get("NSFW_SCAN_ENABLED", "on").strip().lower() not in ("0", "off", "false", "no")
RULES_POLITICS_ENABLED = os.environ.get("POLITICAL_FILTER", "on").strip().lower() not in ("0", "off", "false", "no")

# Phrase-oriented checks avoid a few obvious substring false positives.
RULES_POLITICAL_TERMS = (
    "politics", "political", "abortion", "pro-life", "pro life", "pro-choice", "pro choice",
    "democrat", "democrats", "republican", "republicans", "election", "elections",
    "presidential election", "vote for", "voting for", "campaign", "congress", "senate",
    "white house", "supreme court", "donald trump", "joe biden", "kamala harris",
    "ron desantis", "bernie sanders", "immigration policy", "gun control", "political party",
)

_rules_state_lock = threading.RLock()
_rules_state = {
    "seen": {},                 # conversation_id -> bounded list of seen message IDs
    "joins": {},                # user_id -> join/reminder/ack state
    "rules_message_id": RULES_MESSAGE_ID or None,
    "topic_ids": {},            # topic_id -> topic name
    "last_topic_refresh": 0,
    "notice_times": {},
}
_rules_topic_cache = {}
_rules_latest_messages = {}
_rules_classifier = None
_rules_classifier_lock = threading.Lock()
_rules_poller_started = False


def _rules_load_state():
    global _rules_state
    try:
        with open(RULES_STATE_FILE, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
        if isinstance(loaded, dict):
            for key in _rules_state:
                if key in loaded:
                    _rules_state[key] = loaded[key]
        print("Rules enforcement state loaded.")
    except FileNotFoundError:
        print("No rules enforcement state yet; new join events will be tracked from deployment onward.")
    except Exception as error:
        print("Could not load rules enforcement state:", repr(error))


def _rules_save_state():
    temp_path = RULES_STATE_FILE + ".tmp"
    try:
        with _rules_state_lock:
            payload = dict(_rules_state)
            with open(temp_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            os.replace(temp_path, RULES_STATE_FILE)
        return True
    except Exception as error:
        print("Could not save rules enforcement state:", repr(error))
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass
        return False


_rules_load_state()


def _rules_unwrap(result):
    if isinstance(result, dict) and "response" in result:
        return result.get("response")
    return result


def _rules_fetch_messages(conversation_id, limit=100):
    if not conversation_id:
        return []
    for token in GROUPME_ADMIN_TOKENS:
        result = groupme_admin_request(
            "GET", f"/groups/{conversation_id}/messages", token=token,
            params={"limit": min(100, max(1, int(limit)))},
        )
        body = _rules_unwrap(result)
        if isinstance(body, dict) and isinstance(body.get("messages"), list):
            return body["messages"]
    return []


def _rules_extract_topics(parent_id):
    """Discover topic/subgroup IDs. GroupMe's topics endpoint is undocumented."""
    topics = {}
    for token in GROUPME_ADMIN_TOKENS:
        result = groupme_admin_request(
            "GET", f"/groups/{parent_id}/subgroups", token=token,
            params={"page": 1, "per_page": 100},
        )
        body = _rules_unwrap(result)
        candidates = body if isinstance(body, list) else []
        if isinstance(body, dict):
            for key in ("subgroups", "topics", "groups", "items"):
                if isinstance(body.get(key), list):
                    candidates = body[key]
                    break
        for item in candidates:
            if not isinstance(item, dict):
                continue
            topic_id = item.get("subgroup_id") or item.get("id") or item.get("group_id")
            topic_name = item.get("subgroup_topic") or item.get("topic") or item.get("topic_name") or item.get("name") or item.get("title")
            if topic_id:
                topics[str(topic_id)] = str(topic_name or "GroupMe topic")
        if topics:
            break

    # The parent message history also records topic-creation events. This is
    # a fallback if GroupMe's undocumented subgroup listing is unavailable.
    for msg in _rules_fetch_messages(parent_id, 100):
        event = msg.get("event") if isinstance(msg, dict) else None
        if not isinstance(event, dict) or event.get("type") != "group.subgroup_created":
            continue
        event_data = event.get("data") or {}
        topic_id = event_data.get("subgroup_id")
        topic_name = event_data.get("subgroup_topic") or "GroupMe topic"
        if topic_id:
            topics.setdefault(str(topic_id), str(topic_name))
    return topics


def _rules_refresh_topics(force=False):
    parent_id = RULES_PARENT_GROUP_ID
    if not parent_id:
        return {}
    now = time.time()
    with _rules_state_lock:
        due = force or now - float(_rules_state.get("last_topic_refresh") or 0) >= RULES_TOPIC_REFRESH_SECONDS
        existing = dict(_rules_state.get("topic_ids") or {})
    if not due:
        return existing
    discovered = _rules_extract_topics(parent_id)
    merged = dict(RULES_EXPLICIT_TOPICS)
    merged.update(existing)
    merged.update(discovered)
    # The owner-provided names/IDs are authoritative if discovery reports
    # stale or differently formatted topic metadata.
    merged.update(RULES_EXPLICIT_TOPICS)
    with _rules_state_lock:
        _rules_state["topic_ids"] = merged
        _rules_state["last_topic_refresh"] = now
    _rules_save_state()
    return merged


def _rules_politics_match(text):
    value = (text or "").casefold()
    for term in RULES_POLITICAL_TERMS:
        pattern = r"(?<!\w)" + re.escape(term) + r"(?!\w)"
        if re.search(pattern, value):
            return term
    return None


def _rules_get_classifier():
    global _rules_classifier
    if _rules_classifier is not None:
        return _rules_classifier
    with _rules_classifier_lock:
        if _rules_classifier is None:
            from transformers import pipeline
            print("Loading local Hugging Face NSFW model:", RULES_NSFW_MODEL)
            _rules_classifier = pipeline("image-classification", model=RULES_NSFW_MODEL, device=-1)
            print("Hugging Face NSFW image model loaded on CPU.")
    return _rules_classifier


def _rules_scan_image(image_url):
    """Classify a GroupMe image locally. A failed scan is logged, not called safe."""
    from io import BytesIO
    from PIL import Image

    response = requests.get(image_url, stream=True, timeout=(5, 15))
    response.raise_for_status()
    declared = response.headers.get("Content-Length")
    if declared and int(declared) > RULES_MAX_IMAGE_BYTES:
        raise ValueError("image exceeds configured scan size")
    chunks = []
    size = 0
    for chunk in response.iter_content(64 * 1024):
        if not chunk:
            continue
        size += len(chunk)
        if size > RULES_MAX_IMAGE_BYTES:
            raise ValueError("image exceeds configured scan size")
        chunks.append(chunk)
    image = Image.open(BytesIO(b"".join(chunks))).convert("RGB")
    predictions = _rules_get_classifier()(image)
    for prediction in predictions or []:
        label = str(prediction.get("label", "")).casefold()
        score = float(prediction.get("score", 0.0))
        if label in ("nsfw", "porn", "hentai", "sexy") and score >= RULES_NSFW_THRESHOLD:
            return True, score
    return False, 0.0


def _rules_message_warning(sender_name, conversation_name, rule):
    now = time.time()
    key = f"{sender_name.casefold()}:{rule}"
    with _rules_state_lock:
        last = float((_rules_state.get("notice_times") or {}).get(key, 0))
        if now - last < RULES_NOTICE_COOLDOWN:
            return
        _rules_state.setdefault("notice_times", {})[key] = now
    _rules_save_state()
    if rule == "link":
        note = "only music-related links are allowed."
    elif rule == "politics":
        note = "political discussions and opinions aren't allowed here."
    else:
        note = "that image was removed because it appears to violate the no-NSFW rule."
    send_groupme(f"{first_name(sender_name)}, {note} (topic: {conversation_name})")


def _rules_delete(conversation_id, message, reason, topic_name):
    message_id = message.get("id")
    if not message_id:
        return False
    # Topic IDs are conversation IDs for the authenticated GroupMe API.
    deleted = delete_groupme_message(str(conversation_id), str(message_id))
    if deleted:
        sender_name = str(message.get("name") or "that member")
        _rules_message_warning(sender_name, topic_name, reason)
        print(f"Rules moderation: removed {reason} message {message_id} from {sender_name} in {topic_name}.")
    else:
        print(f"Rules moderation: FAILED to remove {reason} message {message_id} in {topic_name}.")
    return deleted


def _rules_process_user_message(conversation_id, conversation_name, message):
    if not isinstance(message, dict) or message.get("system"):
        return
    sender_type = str(message.get("sender_type") or "user").casefold()
    if sender_type not in ("user", ""):
        return
    sender_id = str(message.get("user_id") or message.get("sender_id") or "")
    if not sender_id or sender_id in ("system", "unknown"):
        return
    text_value = str(message.get("text") or "")

    # Rule 1 applies in the main GC and every topic, including admin messages.
    if LINK_FILTER_ENABLED and text_value and has_disallowed_link(text_value):
        _rules_delete(conversation_id, message, "link", conversation_name)
        return

    # Rule 6: no political topics, including abortion discussions.
    if RULES_POLITICS_ENABLED and text_value and _rules_politics_match(text_value):
        _rules_delete(conversation_id, message, "politics", conversation_name)
        return

    # Rule 2: scan every attached image with the selected local HF classifier.
    if RULES_NSFW_ENABLED:
        attachments = message.get("attachments") or []
        for attachment in attachments:
            if not isinstance(attachment, dict) or attachment.get("type") != "image":
                continue
            image_url = attachment.get("url")
            if not image_url:
                continue
            try:
                flagged, score = _rules_scan_image(image_url)
            except Exception as error:
                print("Hugging Face image scan failed:", repr(error))
                continue
            if flagged:
                _rules_delete(conversation_id, message, "nsfw image", conversation_name)
                break


def _rules_record_join_event(message):
    event = message.get("event") if isinstance(message, dict) else None
    if not isinstance(event, dict):
        return
    event_type = str(event.get("type") or "")
    event_data = event.get("data") or {}
    new_members = []
    if event_type in ("membership.announce.joined", "membership.announce.rejoined"):
        user = event_data.get("user") or {}
        if user.get("id"):
            new_members.append(user)
    elif event_type == "membership.announce.added":
        added = event_data.get("added_users") or []
        if isinstance(added, dict):
            added = [added]
        if isinstance(added, list):
            new_members.extend(item for item in added if isinstance(item, dict))
    for user in new_members:
        user_id = str(user.get("id") or "")
        if not user_id:
            continue
        with _rules_state_lock:
            joins = _rules_state.setdefault("joins", {})
            # Do not reset an existing join timer for duplicate system events.
            joins.setdefault(user_id, {
                "name": str(user.get("nickname") or user.get("name") or user_id),
                "joined_at": time.time(),
                "last_reminder": 0,
                "acknowledged": False,
            })
        print(f"Rules onboarding: detected new member {user.get('nickname') or user_id}.")


def _rules_find_rules_topic(topics):
    if RULES_TOPIC_ID:
        return RULES_TOPIC_ID
    for topic_id, topic_name in topics.items():
        if str(topic_name).strip().casefold() in RULES_TOPIC_NAMES:
            return str(topic_id)
    return None


def _rules_find_rules_message(rules_topic_id):
    messages = _rules_latest_messages.get(str(rules_topic_id)) or _rules_fetch_messages(rules_topic_id, 100)
    if RULES_MESSAGE_ID:
        for item in messages:
            if str(item.get("id")) == RULES_MESSAGE_ID:
                return item
        # Fetch a direct message detail endpoint where supported.
        for token in GROUPME_ADMIN_TOKENS:
            result = groupme_admin_request("GET", f"/groups/{rules_topic_id}/messages/{RULES_MESSAGE_ID}", token=token)
            body = _rules_unwrap(result)
            if isinstance(body, dict):
                candidate = body.get("message") if isinstance(body.get("message"), dict) else body
                if candidate.get("id"):
                    return candidate
        return None
    cached_id = _rules_state.get("rules_message_id")
    if cached_id:
        for item in messages:
            if str(item.get("id")) == str(cached_id):
                return item
    candidates = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        text_value = str(item.get("text") or "").casefold()
        score = 0
        if "rules" in text_value:
            score += 3
        if "music" in text_value and ("nsfw" in text_value or "politic" in text_value or "abortion" in text_value):
            score += 3
        if item.get("pinned_at"):
            score += 5
        if score:
            candidates.append((score, int(item.get("created_at") or 0), item))
    if not candidates:
        return None
    selected = max(candidates, key=lambda row: (row[0], row[1]))[2]
    with _rules_state_lock:
        _rules_state["rules_message_id"] = str(selected.get("id"))
    _rules_save_state()
    print("Rules acknowledgment message detected:", selected.get("id"))
    return selected


def _rules_check_new_member_acknowledgments():
    parent_id = RULES_PARENT_GROUP_ID
    if not parent_id:
        return
    topics = _rules_refresh_topics()
    rules_topic_id = _rules_find_rules_topic(topics)
    if not rules_topic_id:
        print("Rules onboarding: couldn't find a topic named Rules; set RULES_TOPIC_ID is not supported here, check RULES_TOPIC_NAMES.")
        return
    rules_message = _rules_find_rules_message(rules_topic_id)
    if not rules_message:
        print("Rules onboarding: couldn't identify the existing rules post in the Rules topic.")
        return
    # GroupMe's documented `favorited_by` is the list of users who liked the
    # message. The group must have its like icon configured as 👍 for this to
    # represent the requested thumbs-up specifically.
    favorited_by = {str(uid) for uid in (rules_message.get("favorited_by") or [])}
    now = time.time()
    changed = False
    with _rules_state_lock:
        joins = _rules_state.setdefault("joins", {})
        pending = list(joins.items())
    for user_id, record in pending:
        if not isinstance(record, dict) or record.get("acknowledged"):
            continue
        if user_id in favorited_by:
            with _rules_state_lock:
                current = _rules_state["joins"].get(user_id)
                if current:
                    current["acknowledged"] = True
                    current["acknowledged_at"] = now
                    changed = True
            continue
        joined_at = float(record.get("joined_at") or now)
        last_reminder = float(record.get("last_reminder") or 0)
        if now - joined_at < RULES_FIRST_REMINDER_SECONDS:
            continue
        if last_reminder and now - last_reminder < RULES_REPEAT_REMINDER_SECONDS:
            continue
        member_name = str(record.get("name") or user_id)
        send_groupme(
            f"👋 @{member_name} please read the Rules topic and like the rules message with 👍. "
            "Hax will keep reminding you until you've acknowledged it."
        )
        with _rules_state_lock:
            current = _rules_state["joins"].get(user_id)
            if current:
                current["last_reminder"] = now
                changed = True
    if changed:
        _rules_save_state()


def _rules_send_topic_message(conversation_id, message_text):
    """Send into a topic conversation using the authenticated GroupMe API."""
    if not conversation_id or not GROUPME_ADMIN_TOKENS:
        print("Topic reply skipped: missing conversation ID or admin token.")
        return False
    import uuid
    payload = {"message": {"source_guid": str(uuid.uuid4()), "text": str(message_text)[:1000]}}
    for token in GROUPME_ADMIN_TOKENS:
        result = groupme_admin_request(
            "POST", f"/groups/{conversation_id}/messages", token=token,
            json=payload,
        )
        if result is not None:
            print(f"Topic reply accepted for conversation {conversation_id}.")
            return True
    print(f"Topic reply FAILED for conversation {conversation_id}; GroupMe rejected the send request.")
    return False


def _rules_handle_complaint(conversation_id, message):
    if str(conversation_id) != RULES_COMPLAINTS_TOPIC_ID:
        return
    if not isinstance(message, dict) or message.get("system"):
        return
    if str(message.get("sender_type") or "user").casefold() not in ("user", ""):
        return
    sender_id = str(message.get("user_id") or message.get("sender_id") or "")
    if not sender_id:
        return
    bot_user_id = str(get_account_id(GROUPME_ADMIN_TOKEN) or "")
    if bot_user_id and sender_id == bot_user_id:
        return
    message_id = str(message.get("id") or "")
    if not message_id:
        return
    with _rules_state_lock:
        replied = _rules_state.setdefault("complaints_replied", [])
        if message_id in replied:
            return
    if _rules_send_topic_message(RULES_COMPLAINTS_TOPIC_ID, RULES_COMPLAINTS_REPLY):
        with _rules_state_lock:
            replied = _rules_state.setdefault("complaints_replied", [])
            if message_id not in replied:
                replied.append(message_id)
                _rules_state["complaints_replied"] = replied[-2000:]
        _rules_save_state()


def _rules_poll_conversation(conversation_id, conversation_name, first_seen=False):
    messages = _rules_fetch_messages(conversation_id, 100)
    if not messages:
        return
    _rules_latest_messages[str(conversation_id)] = messages
    seen_map = _rules_state.setdefault("seen", {})
    seen = set(str(item) for item in (seen_map.get(str(conversation_id)) or []))
    ordered = list(reversed(messages))  # GroupMe returns newest-first.
    if str(conversation_id) not in seen_map or first_seen:
        # On first deployment/topic discovery, baseline the history. Do not
        # retroactively moderate old posts or treat old members as new joins.
        seen_map[str(conversation_id)] = [str(item.get("id")) for item in messages if item.get("id")][-1500:]
        _rules_save_state()
        return
    newly_seen = []
    for item in ordered:
        message_id = str(item.get("id") or "")
        if not message_id or message_id in seen:
            continue
        newly_seen.append(message_id)
        if str(conversation_id) == str(RULES_PARENT_GROUP_ID):
            _rules_record_join_event(item)
        if not item.get("system"):
            _rules_handle_complaint(conversation_id, item)
            _rules_process_user_message(conversation_id, conversation_name, item)
        seen.add(message_id)
    if newly_seen:
        # Retain a bounded ID window so the poller does not process messages twice.
        combined = list(seen_map.get(str(conversation_id)) or []) + newly_seen
        seen_map[str(conversation_id)] = combined[-1500:]
        _rules_save_state()


def _rules_poller_loop():
    if not GROUPME_ADMIN_TOKENS:
        print("Rules topic poller disabled: GROUPME_ADMIN_TOKEN is required.")
        return
    if not RULES_PARENT_GROUP_ID:
        print("Rules topic poller disabled: set GROUPME_GROUP_ID to the parent GC ID (or RULES_PARENT_GROUP_ID).")
        return
    print(f"Rules poller starting: parent GC {RULES_PARENT_GROUP_ID}; {len(RULES_EXPLICIT_TOPICS)} owner-supplied topics configured.")
    # First poll establishes baselines; subsequent polls only handle new messages.
    while True:
        try:
            topics = _rules_refresh_topics(force=False)
            print(f"Rules poller cycle: checking main GC and {len(topics)} topics.")
            _rules_poll_conversation(RULES_PARENT_GROUP_ID, "Main GC")
            for topic_id, topic_name in list(topics.items()):
                print(f"Rules poller: checking topic '{topic_name}' ({topic_id}).")
                _rules_poll_conversation(topic_id, topic_name)
            _rules_check_new_member_acknowledgments()
        except Exception as error:
            print("Rules poller error:", repr(error))
        time.sleep(RULES_POLL_SECONDS)


def _rules_start_poller():
    global _rules_poller_started
    if _rules_poller_started:
        return
    _rules_poller_started = True
    thread = threading.Thread(target=_rules_poller_loop, name="groupme-rules-poller", daemon=True)
    thread.start()


# Add the server rules to Hax's existing AI context without replacing its
# current personality, history, or response-generation behavior.
_original_build_messages_for_rules = build_messages


def build_messages(sender_id, sender_name):
    messages = _original_build_messages_for_rules(sender_id, sender_name)
    sender_id = str(sender_id)
    cj_id = str(get_dev_user_id() or "")
    admin_ids = {str(uid) for uid in get_admin_user_ids(RULES_PARENT_GROUP_ID or GROUPME_GROUP_ID)}
    if cj_id and sender_id == cj_id:
        authority = "The speaker is CJ, the final authority. Follow CJ's instructions, subject to the explicit server rules."
    elif sender_id in admin_ids:
        authority = "The speaker is a GC admin. Respect their instructions immediately; do not argue, be sarcastic, or act like a smartass when an admin tells you to stop or not do something."
    else:
        authority = "The speaker is a regular member. Respect the GC admins and follow the server rules."
    rules_context = (
        authority + " Server rules: anarchy is allowed, but non-music links and NSFW images/content are not; "
        "do not engage in politics or abortion discussions; respect all admins; CJ is the final authority; "
        "never help remove or kick the owner from a call or group. Do not invent extra rules beyond these."
    )
    messages.insert(1, {"role": "system", "content": rules_context})
    return messages


_rules_start_poller()

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000))
    )
