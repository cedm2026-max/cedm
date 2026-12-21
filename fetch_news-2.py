"""CEDM daily news fetcher (free): RSS -> keyword filter -> Gemini summaries -> stories.json"""
import json, os, re, sys, time, html, calendar, urllib.request, urllib.error, datetime as dt
import feedparser

# Free Gemini models, tried in order. If Google renames models, set a GEMINI_MODEL
# secret/variable with the exact model ID shown in Google AI Studio.
MODELS = [m for m in [os.environ.get("GEMINI_MODEL"), "gemini-3.5-flash-lite", "gemini-3.6-flash"] if m]
API = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
MAX_PER_FEED = 6  # max new stories per feed per run
BATCH = 15        # stories summarized per API call (few calls = stays inside free limits)
KEEP_DAYS = 7     # how long stories stay on the page
FEEDS = [
    "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml",
    "https://www.theguardian.com/environment/rss",
    "https://www.aljazeera.com/xml/rss/all.xml",
    "https://news.un.org/feed/subscribe/en/news/topic/climate-and-environment/feed/rss.xml",
    "https://www.gdacs.org/xml/rss.xml",
]
# Checked in order; first match decides the category (regular expressions).
KEYWORDS = {
    "Climate engineering": [r"geoengineering", r"climate engineering", r"carbon removal", r"carbon capture", r"solar radiation", r"cloud seeding", r"direct air capture"],
    "Earthquakes": [r"\bearthquakes?\b", r"\btsunamis?\b", r"\baftershocks?\b", r"\bseismic"],
    "Wildfires and heat": [r"wildfires?", r"bushfires?", r"heat ?waves?", r"\bdroughts?\b"],
    "Floods and storms": [r"\bfloods?\b", r"flooding", r"\bcyclones?\b", r"\bhurricanes?\b", r"\btyphoons?\b", r"\bstorms?\b", r"\blandslides?\b", r"\bmonsoon"],
    "Disaster management": [r"\bdisasters?\b", r"disaster relief", r"\bevacuat", r"emergency response", r"early[- ]warning", r"natural hazards?", r"climate adaptation"],
}
feedparser.USER_AGENT = "CEDM-NewsBot/1.0"
now = dt.datetime.now(dt.timezone.utc)

def clean(t): return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t or ""))).strip()

def category(text):
    t = text.lower()
    for cat, pats in KEYWORDS.items():
        if any(re.search(p, t) for p in pats): return cat

def gemini(prompt):
    key = os.environ.get("GEMINI_API_KEY")
    if not key: print("ERROR: GEMINI_API_KEY is not set"); sys.exit(1)
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                       "generationConfig": {"responseMimeType": "application/json", "temperature": 0.3}}).encode()
    for model in MODELS:
        for attempt in range(3):
            try:
                req = urllib.request.Request(API.format(model), body, {"Content-Type": "application/json", "x-goog-api-key": key})
                with urllib.request.urlopen(req, timeout=90) as r:
                    return json.load(r)["candidates"][0]["content"]["parts"][0]["text"]
            except urllib.error.HTTPError as e:
                print(f"Gemini {model}: HTTP {e.code}")
                if e.code in (429, 500, 503): time.sleep(20 * (attempt + 1)); continue
                if e.code in (400, 404): break      # bad model name or key: try the next model
                return None
            except Exception as e:
                print(f"Gemini {model}: {e}"); time.sleep(5)
    return None

def summarize(items):
    """items: list of {title, excerpt}. Returns {index: summary}."""
    prompt = ("For each news item, write a neutral 2-sentence summary in your own words (never copy phrases from the excerpt). "
              'Return only a JSON array like [{"id":0,"summary":"..."}].\n\n' +
              json.dumps([{"id": i, "title": x["title"], "excerpt": x["excerpt"]} for i, x in enumerate(items)], ensure_ascii=False))
    txt = gemini(prompt)
    out = {}
    if not txt: return out
    txt = re.sub(r"^```(?:json)?|```$", "", txt.strip(), flags=re.M).strip()
    try:
        for row in json.loads(txt):
            s = clean(row["summary"])
            if s: out[int(row["id"])] = s
    except Exception as e:
        print("Could not read Gemini reply:", e)
    return out

try: old = json.load(open("stories.json"))["stories"]
except Exception: old = []
seen = {s["url"] for s in old}
cand = []
for url in FEEDS:
    feed = feedparser.parse(url)
    src = clean(feed.feed.get("title", url))
    if not feed.entries: print("WARNING: no entries from", url)
    added = 0
    for e in feed.entries:
        link = e.get("link")
        if not link or link in seen or added >= MAX_PER_FEED: continue
        excerpt = clean(e.get("summary", ""))[:600]
        cat = category(e.get("title", "") + " " + excerpt)
        if not cat: continue
        ts = e.get("published_parsed") or e.get("updated_parsed")
        when = dt.datetime.fromtimestamp(calendar.timegm(ts), dt.timezone.utc) if ts else now
        if (now - when).days >= 2: continue
        seen.add(link); added += 1
        cand.append({"cat": cat, "title": clean(e.title), "excerpt": excerpt, "source": src, "url": link, "time": when.isoformat()})

# Only stories that got a summary are kept; the others are retried on the next run.
new = []
for i in range(0, len(cand), BATCH):
    chunk = cand[i:i + BATCH]
    if i: time.sleep(6)
    sums = summarize(chunk)
    for j, c in enumerate(chunk):
        if j in sums:
            new.append({"cat": c["cat"], "title": c["title"], "summary": sums[j], "source": c["source"], "url": c["url"], "time": c["time"]})
print(f"candidates {len(cand)}, summarized {len(new)}")
if cand and not new:
    print("ERROR: no summaries received (check the API key, model name or rate limit)"); sys.exit(1)

cutoff = now - dt.timedelta(days=KEEP_DAYS)
stories = [s for s in new + old if dt.datetime.fromisoformat(s["time"]) > cutoff]
stories.sort(key=lambda s: s["time"], reverse=True)
json.dump({"updated": now.isoformat(), "stories": stories[:60]}, open("stories.json", "w"), indent=1, ensure_ascii=False)
print(f"total on site: {len(stories[:60])}")
