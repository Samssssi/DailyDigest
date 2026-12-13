#!/usr/bin/env python3
"""Card digest, no AI. Reads RSS/Atom feeds + the weather (Open-Meteo) and writes HTML pages.

Usage:
    python3 digest.py --edition morning --out site
    python3 digest.py --edition midday  --out site
    python3 digest.py --config feeds.json --edition morning --out site

Debug messages (stderr), level set with the DIGEST_DEBUG variable:
    VERBOSE | INFO | WARN (default) | ERROR | OFF
Python standard library only (3.9+).
"""
import argparse, datetime as dt, email.utils, html, json, os, re, sys, urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------- depanare
LEVELS = {"VERBOSE": 0, "INFO": 1, "WARN": 2, "ERROR": 3, "OFF": 4}
_LEVEL = LEVELS.get(os.environ.get("DIGEST_DEBUG", "WARN").upper(), 2)


def log(level, msg):
    if LEVELS[level] >= _LEVEL and _LEVEL < LEVELS["OFF"]:
        print("[%s] %s" % (level, msg), file=sys.stderr)


# ---------------------------------------------------------------- preluare
UA = "Mozilla/5.0 (compatible; PersonalDigest/1.0)"


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def strip_tags(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def shorten(s, n=220):
    if len(s) <= n:
        return s
    cut = s[:n].rsplit(" ", 1)[0]
    return cut.rstrip(".,;:") + "…"


def safe_url(u):
    u = (u or "").strip()
    return u if re.match(r"^https?://", u, re.I) else ""


def parse_date(s):
    if not s:
        return None
    s = s.strip()
    try:
        d = email.utils.parsedate_to_datetime(s)
    except Exception:
        d = None
    if d is None:
        try:
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d


def local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_feed(raw):
    """Return a list of dicts: title, link, desc, date. Supports RSS 2.0 and Atom."""
    raw = raw.lstrip(b"\xef\xbb\xbf \t\r\n")  # some servers send whitespace before <?xml ...?>
    root = ET.fromstring(raw)
    items = []
    for el in root.iter():
        t = local(el.tag)
        if t not in ("item", "entry"):
            continue
        rec = {"title": "", "link": "", "desc": "", "date": None}
        for ch in el:
            c = local(ch.tag)
            txt = (ch.text or "").strip()
            if c == "title":
                rec["title"] = strip_tags(txt)
            elif c == "link":
                rec["link"] = safe_url(ch.get("href") or txt) or rec["link"]
            elif c in ("description", "summary") and not rec["desc"]:
                rec["desc"] = strip_tags(txt)
            elif c == "content" and not rec["desc"]:
                rec["desc"] = strip_tags(txt)
            elif c in ("pubDate", "published", "updated", "date") and rec["date"] is None:
                rec["date"] = parse_date(txt)
        if rec["title"] and rec["link"]:
            items.append(rec)
    return items


def collect(feeds, max_age, now):
    """Fetch every feed of a category. Returns (items per feed, failed feeds)."""
    per_feed, failed = [], []
    for f in feeds:
        try:
            raw = fetch(f["url"])
            items = parse_feed(raw)
            fresh = []
            for it in items:
                it["source"] = f["name"]
                if it["date"] is None or (now - it["date"]).total_seconds() <= max_age * 3600:
                    fresh.append(it)
            fresh.sort(key=lambda x: x["date"] or dt.datetime.min.replace(tzinfo=dt.timezone.utc), reverse=True)
            log("INFO", "%s: %d items, %d recent" % (f["name"], len(items), len(fresh)))
            per_feed.append(fresh)
        except Exception as e:  # one broken feed does not stop the rest
            log("WARN", "%s unavailable (%s: %s)" % (f["name"], type(e).__name__, e))
            failed.append(f["name"])
    return per_feed, failed


def interleave(per_feed, n, keywords=None, exclude=None, prefer=None):
    """Pick n items alternating between sources, so no single outlet dominates."""
    out, seen = [], set()
    queues = [list(q) for q in per_feed]
    if prefer:  # stable sort: preferred items first, original (newest-first) order otherwise
        queues = [sorted(q, key=lambda it: not any(p in (it["title"] + " " + it["desc"]).lower() for p in prefer)) for q in queues]
    while len(out) < n and any(queues):
        for q in queues:
            while q:
                it = q.pop(0)
                text = (it["title"] + " " + it["desc"]).lower()
                if keywords and not any(k in text for k in keywords):
                    continue
                if exclude and any(x in it["title"].lower() for x in exclude):
                    continue
                if it["link"] in seen:
                    continue
                seen.add(it["link"])
                out.append(it)
                break
            if len(out) >= n:
                break
    return out


# ---------------------------------------------------------------- vremea
WMO = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog",
       51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
       61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
       71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
       80: "light showers", 81: "showers", 82: "heavy showers", 85: "snow showers", 86: "heavy snow showers",
       95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail"}


def weather_card(cfg, tz):
    w = cfg["weather"]
    url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
           "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m"
           "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum"
           "&timezone=%s&forecast_days=1&wind_speed_unit=kmh") % (w["lat"], w["lon"], tz.key)
    try:
        d = json.loads(fetch(url))
        cur, day = d["current"], d["daily"]
        txt = WMO.get(int(cur["weather_code"]), "variable")
        lines = [
            "Now: %.0f°C (feels like %.0f°C), %s." % (cur["temperature_2m"], cur["apparent_temperature"], txt),
            "Today: %.0f° / %.0f°C, precipitation chance %s%%, wind %.0f km/h." % (
                day["temperature_2m_max"][0], day["temperature_2m_min"][0],
                day["precipitation_probability_max"][0], cur["wind_speed_10m"]),
        ]
        return {"kind": "weather", "label": "Weather", "lang": "EN", "title": "Weather in %s" % w["name"],
                "lines": lines, "source": "Open-Meteo", "url": "https://open-meteo.com/"}
    except Exception as e:
        log("WARN", "weather unavailable (%s: %s)" % (type(e).__name__, e))
        return None


# ---------------------------------------------------------------- HTML
CSS = """:root{--bg:#EEF1F4;--card:#FFFFFF;--ink:#12171E;--mute:#5A6572;--line:#D8DEE5;--accent:#0B6E69;--accent-ink:#FFFFFF;--chip:#E3EFEE;--disp:'Bricolage Grotesque',system-ui,sans-serif;--body:'Source Sans 3',system-ui,sans-serif;--gap:12px;--pad:16px;--cardw:calc(100% - 2 * var(--pad) - 12px);--wrap:760px;color-scheme:light}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#0E1317;--card:#171E24;--ink:#E9EEF2;--mute:#9AA7B3;--line:#2A343D;--accent:#52CFC6;--accent-ink:#06211F;--chip:#1B2B2C;color-scheme:dark}}
:root[data-theme="dark"]{--bg:#0E1317;--card:#171E24;--ink:#E9EEF2;--mute:#9AA7B3;--line:#2A343D;--accent:#52CFC6;--accent-ink:#06211F;--chip:#1B2B2C;color-scheme:dark}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--body);font-size:17px;line-height:1.5;-webkit-text-size-adjust:100%}
body{padding-left:env(safe-area-inset-left);padding-right:env(safe-area-inset-right);padding-bottom:env(safe-area-inset-bottom)}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
.top,.bar,.nav{max-width:var(--wrap);margin-left:auto;margin-right:auto;padding-left:var(--pad);padding-right:var(--pad)}
.top{padding-top:20px;padding-bottom:8px}.top h1{font-family:var(--disp);font-weight:800;font-size:30px;line-height:1.1;margin:0 0 4px}.top p{margin:0;color:var(--mute);font-size:15px}
.bar{display:flex;justify-content:space-between;gap:12px;margin-top:8px}.sec{font-family:var(--disp);font-weight:600;font-size:15px;color:var(--accent)}.count{font-size:14px;color:var(--mute);font-variant-numeric:tabular-nums}
.track{display:flex;gap:var(--gap);overflow-x:auto;overflow-y:hidden;scroll-snap-type:x mandatory;overscroll-behavior-x:contain;-webkit-overflow-scrolling:touch;padding:12px var(--pad) 16px;scroll-padding:0 var(--pad);max-width:var(--wrap);margin:0 auto;scrollbar-width:none}
.track::-webkit-scrollbar{display:none}
.card{flex:0 0 var(--cardw);min-width:0;scroll-snap-align:start;scroll-snap-stop:always;background:var(--card);border:1px solid var(--line);border-radius:16px;padding:18px;display:flex;flex-direction:column;gap:12px;min-height:min(62vh,520px)}
.tags{display:flex;gap:8px;flex-wrap:wrap}.chip{font-size:13px;font-weight:600;padding:3px 10px;border-radius:999px;background:var(--chip);color:var(--accent)}.chip.lang{background:transparent;border:1px solid var(--line);color:var(--mute)}
.card h2{font-family:var(--disp);font-weight:800;font-size:22px;line-height:1.2;margin:0;overflow-wrap:anywhere}.card p{margin:0}.card ul{margin:0;padding-left:20px}
.src{margin-top:auto;padding-top:12px;border-top:1px solid var(--line);font-size:14px;color:var(--mute)}.src a{color:var(--ink)}
.more{display:inline-block;align-self:flex-start;padding:11px 16px;border-radius:10px;background:var(--accent);color:var(--accent-ink);font-weight:600;text-decoration:none}
a:focus-visible,button:focus-visible,.track:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
.end{justify-content:center}.end h2{font-size:30px}.note{font-size:14px;color:var(--mute)}
.hint{display:none;font-size:14px;color:var(--mute)}
.nav{display:flex;align-items:center;justify-content:center;gap:12px;padding-bottom:32px}
.nav button{font:inherit;font-weight:600;padding:10px 18px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer}.nav button:disabled{opacity:.4;cursor:default}
.dots{display:flex;gap:6px;flex-wrap:wrap;justify-content:center;max-width:50vw}.dots i{width:8px;height:8px;border-radius:50%;background:var(--line)}.dots i.on{background:var(--accent);width:20px;border-radius:4px}
@media (pointer:coarse){.nav button{display:none}.hint{display:block;margin-top:2px}.nav{padding-bottom:calc(24px + env(safe-area-inset-bottom))}}
@media (min-width:640px){:root{--pad:24px;--wrap:980px;--cardw:calc((100% - 2 * var(--pad) - var(--gap)) / 2)}.top h1{font-size:36px}.card h2{font-size:23px}}
@media (min-width:1024px){:root{--pad:32px;--wrap:1320px;--cardw:calc((100% - 2 * var(--pad) - 2 * var(--gap)) / 3)}.top h1{font-size:40px}.card{min-height:380px;padding:22px}}
@media (orientation:landscape) and (max-height:520px){.card{min-height:0}}
.home{display:inline-block;margin-bottom:8px;padding:6px 12px;border:1px solid var(--line);border-radius:999px;background:var(--card);color:var(--ink);font-size:14px;font-weight:600;text-decoration:none}
.nav a.homebtn{font-weight:600;padding:10px 18px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--ink);text-decoration:none}
.lead{margin:6px 0 0;color:var(--mute);font-size:17px;max-width:46ch}
.tiles{display:grid;grid-template-columns:1fr;gap:var(--gap);max-width:var(--wrap);margin:0 auto;padding:16px var(--pad) 40px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:20px;display:flex;flex-direction:column;gap:12px}
.tile.now{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent) inset}
.tile h2{font-family:var(--disp);font-weight:800;font-size:26px;line-height:1.15;margin:0}
.tile .meta{font-size:14px;color:var(--mute);font-variant-numeric:tabular-nums}
.tile ul{margin:0;padding-left:20px;display:flex;flex-direction:column;gap:6px}
.tile li{overflow-wrap:anywhere}
.tile .more{margin-top:auto}
.tile.off{opacity:.65}
.tile .tags{min-height:26px}
@media (min-width:700px){.tiles{grid-template-columns:1fr 1fr}.top h1{font-size:40px}}"""

JS = """(function(){var T=document.getElementById('track'),C=[].slice.call(T.children),D=document.getElementById('dots'),P=document.getElementById('prev'),N=document.getElementById('next'),S=document.getElementById('sec'),K=document.getElementById('count'),i0=0;
C.forEach(function(){D.appendChild(document.createElement('i'))});
function cur(){if(T.scrollLeft+T.clientWidth>=T.scrollWidth-2)return C.length-1;var o=T.getBoundingClientRect().left+parseFloat(getComputedStyle(T).paddingLeft||0),b=0,bd=1e9;C.forEach(function(c,i){var d=Math.abs(c.getBoundingClientRect().left-o);if(d<bd){bd=d;b=i}});return b}
function r(){i0=cur();[].forEach.call(D.children,function(d,i){d.className=i===i0?'on':''});S.textContent=C[i0].getAttribute('data-sec');K.textContent=(i0+1)+' / '+C.length;P.disabled=i0===0;N.disabled=i0===C.length-1}
function go(i){i=Math.max(0,Math.min(C.length-1,i));try{C[i].scrollIntoView({behavior:'smooth',inline:'start',block:'nearest'})}catch(e){T.scrollLeft=C[i].offsetLeft-T.offsetLeft}}
P.addEventListener('click',function(){go(i0-1)});N.addEventListener('click',function(){go(i0+1)});T.addEventListener('scroll',function(){requestAnimationFrame(r)},{passive:true});
document.addEventListener('keydown',function(e){if(e.key==='ArrowRight')go(i0+1);if(e.key==='ArrowLeft')go(i0-1)});r()})();"""

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]


def esc(s):
    return html.escape(s or "", quote=True)


def card_html(c):
    sec = esc(c.get("label", ""))
    tags = '<span class="chip">%s</span><span class="chip lang">%s</span>' % (sec, esc(c.get("lang", "")))
    if c["kind"] == "news":
        body = '<h2>%s</h2>' % esc(c["title"])
        if c.get("desc"):
            body += '<p>%s</p>' % esc(c["desc"])
        src = 'Source: <a href="%s">%s</a>' % (esc(c["url"]), esc(c["source"]))
        more = '<a class="more" href="%s">Details</a>' % esc(c["url"])
    elif c["kind"] == "weather":
        body = '<h2>%s</h2><ul>%s</ul>' % (esc(c["title"]), "".join("<li>%s</li>" % esc(l) for l in c["lines"]))
        src = 'Source: <a href="%s">%s</a>' % (esc(c["url"]), esc(c["source"]))
        more = ""
    elif c["kind"] == "link":
        body = '<h2>%s</h2><p>%s</p>' % (esc(c["title"]), esc(c["desc"]))
        src = 'Source: <a href="%s">%s</a>' % (esc(c["url"]), esc(c["source"]))
        more = '<a class="more" href="%s">Open</a>' % esc(c["url"])
    else:
        return ""
    return '<article class="card" data-sec="%s"><div class="tags">%s</div>%s<div class="src">%s</div>%s</article>' % (
        sec, tags, body, src, more)


def page_html(title, date_txt, cards, notes):
    cards_html = "".join(card_html(c) for c in cards)
    end = '<article class="card end" data-sec="Done"><h2>That&#39;s all for today.</h2><p>Nothing more to see here. You can close the app.</p>%s<a class="more" href="index.html">Back home</a></article>' % (
        '<p class="note">%s</p>' % esc(notes) if notes else "")
    first = esc(cards[0]["label"]) if cards else "Done"
    return """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(t)s</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,600;12..96,800&family=Source+Sans+3:wght@400;600&display=swap" rel="stylesheet">
<style>%(css)s</style></head><body>
<header class="top"><a class="home" href="index.html">&larr; Home</a><h1>%(t)s</h1><p>%(d)s</p></header>
<div class="bar"><span class="sec" id="sec">%(f)s</span><span class="count" id="count"></span></div>
<div class="top hint" style="padding-top:0;padding-bottom:0">Swipe sideways for the next card</div>
<main class="track" id="track" tabindex="0" aria-label="Digest cards">%(cards)s%(end)s</main>
<nav class="nav" aria-label="Card navigation"><button id="prev" type="button">Back</button><div class="dots" id="dots" aria-hidden="true"></div><button id="next" type="button">Next</button><a class="homebtn" href="index.html">Home</a></nav>
<script>%(js)s</script></body></html>""" % {"t": esc(title), "css": CSS, "d": esc(date_txt), "f": first,
                                            "cards": cards_html, "end": end, "js": JS}


# ---------------------------------------------------------------- program
def build(cfg, name, out_dir, now=None):
    tz = ZoneInfo(cfg.get("timezone", "Europe/Bucharest"))
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.astimezone(tz).date()
    ed = cfg["editions"][name]
    max_age = cfg.get("max_age_hours", 48)
    cards, failed_all = [], []

    if ed.get("show_weather"):
        wc = weather_card(cfg, tz)
        if wc:
            cards.append(wc)

    for cat in ed["categories"]:
        feeds, label = cat.get("feeds", []), cat["label"]
        if cat.get("rotate"):
            groups = cat["groups"]
            g = groups[today.toordinal() % len(groups)]
            feeds, label = g["feeds"], g["label"]
            log("INFO", "rotation: %s" % label)
        per_feed, failed = collect(feeds, cat.get("max_age_hours", max_age), now)
        failed_all += failed
        picked = interleave(per_feed, cat.get("max", 2), cat.get("keywords"), cat.get("exclude"), cat.get("prefer"))
        if not picked:
            log("INFO", "category %s: nothing new" % label)
            continue
        for it in picked:
            cards.append({"kind": "news", "label": label, "lang": cat.get("lang", ""), "title": it["title"],
                          "desc": shorten(it["desc"]), "source": it["source"], "url": it["link"]})

    if ed.get("show_events_link") and cfg.get("events_url_template"):
        url = cfg["events_url_template"].format(date=today.isoformat())
        cards.append({"kind": "link", "label": "Iași", "lang": "RO", "title": "Events in Iași today",
                      "desc": "Concerts, theatre, exhibitions and workshops from the city calendar (in Romanian).",
                      "source": "Zile și Nopți", "url": url})

    date_txt = "%s, %d %s %d" % (DAYS[today.weekday()], today.day, MONTHS[today.month - 1], today.year)
    notes = ("Sources unavailable today: " + ", ".join(sorted(set(failed_all)))) if failed_all else ""
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "%s.html" % name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(page_html(ed["title"], date_txt, cards, notes))
    heads = [c["title"] for c in cards if c["kind"] == "news"][:3]
    meta = {"title": ed["title"], "count": len(cards), "failed": len(set(failed_all)), "headlines": heads,
            "updated": now.astimezone(tz).strftime("%H:%M"), "date": today.isoformat()}
    with open(os.path.join(out_dir, "%s.json" % name), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False)
    log("INFO", "wrote %s (%d cards, %d failed sources)" % (path, len(cards), len(set(failed_all))))
    return path, len(cards), sorted(set(failed_all))


def write_index(cfg, out_dir, now=None):
    tz = ZoneInfo(cfg.get("timezone", "Europe/Bucharest"))
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(tz)
    names = list(cfg["editions"])
    suggested = names[0] if (now.hour < 11 or len(names) < 2) else names[1]
    tiles = ""
    for k, v in cfg["editions"].items():
        try:
            with open(os.path.join(out_dir, "%s.json" % k), encoding="utf-8") as fh:
                m = json.load(fh)
        except Exception:
            m = None
        cls = "tile now" if k == suggested else "tile"
        chip = '<span class="chip">Up next</span>' if k == suggested else ""
        if m and os.path.exists(os.path.join(out_dir, "%s.html" % k)):
            heads = "".join("<li>%s</li>" % esc(h) for h in m.get("headlines", []))
            when = "today" if m.get("date") == now.date().isoformat() else m.get("date", "")
            body = ('<div class="meta">%d cards &middot; updated %s %s</div><ul>%s</ul>'
                    '<a class="more" href="%s.html">Open</a>') % (m["count"], esc(when), esc(m["updated"]), heads, esc(k))
        else:
            cls += " off"
            body = '<div class="meta">Not generated yet.</div>'
        tiles += '<section class="%s"><div class="tags">%s</div><h2>%s</h2>%s</section>' % (cls, chip, esc(v["title"]), body)
    date_txt = "%s, %d %s %d" % (DAYS[now.weekday()], now.day, MONTHS[now.month - 1], now.year)
    page = ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><title>Daily digest</title>'
            '<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
            '<link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,600;12..96,800&family=Source+Sans+3:wght@400;600&display=swap" rel="stylesheet">'
            '<style>' + CSS + '</style></head><body>'
            '<header class="top"><h1>Daily digest</h1><p>' + esc(date_txt) + '</p>'
            '<p class="lead">Two short rounds a day. No feed, no infinite scroll. Swipe through the cards, then you are done.</p></header>'
            '<main class="tiles">' + tiles + '</main></body></html>')
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(page)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "feeds.json"))
    ap.add_argument("--edition", choices=["morning", "midday", "all"], default="all")
    ap.add_argument("--out", default="site")
    a = ap.parse_args()
    with open(a.config, encoding="utf-8") as fh:
        cfg = json.load(fh)
    names = list(cfg["editions"]) if a.edition == "all" else [a.edition]
    for n in names:
        build(cfg, n, a.out)
    write_index(cfg, a.out)


if __name__ == "__main__":
    main()
