"""Cricket bot for Telegram: news, live scores, results and a daily quiz.

Uses only the Python standard library. Each run posts whatever is new, then
exits; a scheduler (see post.yml) runs it every 30 minutes.

Settings come from environment variables:
  TELEGRAM_BOT_TOKEN   from @BotFather (required)
  TELEGRAM_CHAT_ID     e.g. @mycricketchannel (required)
  CRICKET_API_KEY      free key from cricketdata.org (optional, for scores)
"""
import html
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode

# ---------- Change these to suit your channel ----------
FEEDS = {
    "ESPNcricinfo": "https://www.cricinfo.com/rss/content/story/feeds/0.xml",
    "BBC Sport": "https://feeds.bbci.co.uk/sport/cricket/rss.xml",
}
TEAMS = ["India"]        # only matches with these words; [] means every match
MAX_NEWS_PER_RUN = 2     # avoids flooding the channel
MAX_NEWS_AGE_HOURS = 12
QUIZ_HOUR_IST = 18       # daily quiz goes out after this hour; None = off
# -------------------------------------------------------

STATE_FILE = "state.json"
IST = timezone(timedelta(hours=5, minutes=30))

# Question, correct answer, wrong answers
QUIZ = [
    ("Who scored 400 not out in a Test against England in 2004?",
     "Brian Lara", ["Matthew Hayden", "Virender Sehwag", "Ricky Ponting"]),
    ("What was Don Bradman's Test batting average?",
     "99.94", ["95.14", "89.78", "101.39"]),
    ("Who captained India to the 1983 World Cup title?",
     "Kapil Dev", ["Sunil Gavaskar", "Mohinder Amarnath", "Ravi Shastri"]),
    ("How many Test wickets did Muttiah Muralitharan take?",
     "800", ["708", "619", "756"]),
    ("Who made 264 in an ODI against Sri Lanka in 2014?",
     "Rohit Sharma", ["Virat Kohli", "Shikhar Dhawan", "Suresh Raina"]),
    ("How long is a cricket pitch, wicket to wicket?",
     "22 yards", ["20 yards", "24 yards", "25 yards"]),
    ("Who won the first men's T20 World Cup in 2007?",
     "India", ["Pakistan", "Australia", "Sri Lanka"]),
    ("Which bowler did Yuvraj Singh hit for six sixes in an over in 2007?",
     "Stuart Broad", ["James Anderson", "Andrew Flintoff", "Brett Lee"]),
    ("Who took 19 wickets in a single Test, in 1956?",
     "Jim Laker", ["Tony Lock", "Fred Trueman", "Richie Benaud"]),
    ("Which ground is known as the Home of Cricket?",
     "Lord's", ["The Oval", "Eden Gardens", "MCG"]),
    ("Which team won the first men's World Cup in 1975?",
     "West Indies", ["Australia", "England", "India"]),
    ("Who took all 10 wickets in an innings against Pakistan in 1999?",
     "Anil Kumble", ["Harbhajan Singh", "Javagal Srinath", "Shane Warne"]),
    ("Which two teams play for the Ashes?",
     "England and Australia",
     ["India and Pakistan", "England and India", "Australia and New Zealand"]),
    ("Who scored the first double century in men's ODIs, in 2010?",
     "Sachin Tendulkar", ["Virender Sehwag", "Chris Gayle", "Saeed Anwar"]),
    ("Who won the men's World Cup final at Lord's in 2019?",
     "England", ["New Zealand", "Australia", "India"]),
]


def fetch(url, data=None):
    headers = {"User-Agent": "Mozilla/5.0 (compatible; CricketTelegramBot/1.0)"}
    if data is not None:
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


def telegram(method, **params):
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}"
    params["chat_id"] = os.environ["TELEGRAM_CHAT_ID"]
    for attempt in range(3):
        try:
            return json.loads(fetch(url, params))["result"]
        except urllib.error.HTTPError as error:
            body = json.loads(error.read() or b"{}")
            if error.code == 429 and attempt < 2:
                time.sleep(body.get("parameters", {}).get("retry_after", 5) + 1)
                continue
            raise RuntimeError(
                f"Telegram {method}: {body.get('description', error.code)}") from None


def load_state():
    state = {}
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    for key, empty in (("news", []), ("matches", {}), ("quiz_day", "")):
        state.setdefault(key, empty)
    return state


def save_state(state):
    state["news"] = state["news"][-500:]
    state["matches"] = dict(list(state["matches"].items())[-200:])
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)


def post_news(state):
    cutoff = datetime.now(timezone.utc) - timedelta(hours=MAX_NEWS_AGE_HOURS)
    fresh, failed = [], []
    for source, url in FEEDS.items():
        try:
            items = list(ET.fromstring(fetch(url)).iter("item"))
        except Exception as error:  # one broken feed must not stop the other
            failed.append(f"{source}: {error}")
            continue
        for item in items:
            link = (item.findtext("link") or "").strip()
            title = (item.findtext("title") or "").strip()
            key = (item.findtext("guid") or link).strip()
            try:
                when = parsedate_to_datetime(item.findtext("pubDate"))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                continue
            if title and link and when > cutoff and key not in state["news"]:
                fresh.append((when, key, title, link, source))
    fresh.sort(reverse=True)
    for when, key, title, link, source in reversed(fresh[:MAX_NEWS_PER_RUN]):
        telegram("sendMessage", parse_mode="HTML",
                 text=f"📰 <b>{html.escape(title)}</b>\n\n"
                      f'<a href="{html.escape(link)}">Read on {source}</a>')
        state["news"].append(key)
        save_state(state)
    # Skipped stories are marked as seen so old news never piles up.
    state["news"] += [f[1] for f in fresh[MAX_NEWS_PER_RUN:]]
    if failed:
        print("Feeds skipped:", "; ".join(failed))
    if len(failed) == len(FEEDS):
        raise RuntimeError("no news feed could be read")


def match_text(match, heading):
    lines = [f"{heading} <b>{html.escape(match.get('name', 'Match'))}</b>", ""]
    for s in match.get("score") or []:
        lines.append(f"{html.escape(str(s.get('inning', '')))}: "
                     f"<b>{s.get('r', 0)}/{s.get('w', 0)}</b> ({s.get('o', 0)} ov)")
    lines += ["", html.escape(match.get("status") or "")]
    return "\n".join(lines).strip()


def post_scores(state):
    api_key = os.environ.get("CRICKET_API_KEY")
    if not api_key:
        print("No CRICKET_API_KEY set, skipping scores")
        return
    query = urlencode({"apikey": api_key, "offset": 0})
    reply = json.loads(fetch(f"https://api.cricapi.com/v1/currentMatches?{query}"))
    if reply.get("status") != "success":
        raise RuntimeError(f"score service: {reply.get('reason', reply.get('status'))}")
    first_run = not state.get("scores_started")
    for match in reply.get("data") or []:
        name = match.get("name", "")
        if TEAMS and not any(t.lower() in name.lower() for t in TEAMS):
            continue
        if not match.get("matchStarted"):
            continue
        saved = state["matches"].get(match["id"], {})
        if saved.get("done"):
            continue
        if match.get("matchEnded"):
            # Matches already over when the bot first starts are not posted.
            if not first_run:
                telegram("sendMessage", parse_mode="HTML",
                         text=match_text(match, "🏆 RESULT:"))
            state["matches"][match["id"]] = {"done": True}
        else:
            text = match_text(match, "🔴 LIVE:")
            if text == saved.get("text"):
                continue
            # One message per match, edited as the score moves.
            message_id = saved.get("message_id")
            if message_id:
                try:
                    telegram("editMessageText", parse_mode="HTML", text=text,
                             message_id=message_id)
                except RuntimeError as error:  # e.g. an admin deleted it
                    print("Posting a new score message:", error)
                    message_id = None
            if not message_id:
                message_id = telegram("sendMessage", parse_mode="HTML",
                                      text=text)["message_id"]
            state["matches"][match["id"]] = {"message_id": message_id, "text": text}
        save_state(state)
    state["scores_started"] = True


def post_quiz(state):
    now = datetime.now(IST)
    today = now.date().isoformat()
    if QUIZ_HOUR_IST is None or now.hour < QUIZ_HOUR_IST or state["quiz_day"] == today:
        return
    question, answer, wrong = QUIZ[now.date().toordinal() % len(QUIZ)]
    options = [answer] + wrong
    random.shuffle(options)
    telegram("sendPoll", question=f"🏏 {question}", type="quiz",
             options=[{"text": o} for o in options],
             correct_option_ids=[options.index(answer)])
    state["quiz_day"] = today


def main():
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        if not os.environ.get(name):
            sys.exit(f"Missing setting: {name}")
    state = load_state()
    errors = []
    for job in (post_news, post_scores, post_quiz):
        try:
            job(state)
        except Exception as error:
            errors.append(f"{job.__name__}: {error}")
        save_state(state)
    if errors:
        sys.exit("\n".join(errors))
    print("Done")


if __name__ == "__main__":
    main()
