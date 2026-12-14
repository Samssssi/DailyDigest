#!/usr/bin/env python3
"""Card digest, no AI. Reads RSS/Atom feeds + the weather (Open-Meteo) and writes HTML pages.

Usage:
    python3 digest.py --edition auto --out site      # morning batch before 11:00, midday batch after
    python3 digest.py --edition all  --out site      # both batches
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
        rec = {"title": "", "link": "", "desc": "", "body": "", "date": None}
        for ch in el:
            c = local(ch.tag)
            txt = (ch.text or "").strip()
            if c == "title":
                rec["title"] = strip_tags(txt)
            elif c == "link":
                rec["link"] = safe_url(ch.get("href") or txt) or rec["link"]
            elif c in ("description", "summary") and not rec["desc"]:
                rec["desc"] = strip_tags(txt)
            elif c in ("encoded", "content") and len(txt) > len(rec["body"]):
                rec["body"] = strip_tags(txt)
            elif c in ("pubDate", "published", "updated", "date") and rec["date"] is None:
                rec["date"] = parse_date(txt)
        if len(rec["desc"]) > len(rec["body"]):
            rec["body"] = rec["desc"]
        if rec["title"] and rec["link"]:
            items.append(rec)
    return items


from html.parser import HTMLParser
from urllib.parse import quote, urljoin


class _Sections(HTMLParser):
    """Split a static page into sections at every element that carries an id/name anchor."""
    BLOCK = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.secs, self.cur, self.skip = [], {"anchor": "", "text": []}, 0

    def _flush(self):
        text = re.sub(r"[ \t\r\f\v]+", " ", "".join(self.cur["text"]))
        text = re.sub(r"\s*\n\s*", "\n", text).strip()
        if text:
            self.secs.append({"anchor": self.cur["anchor"], "text": text})

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "nav", "noscript"):
            self.skip += 1
            return
        a = dict(attrs)
        anchor = a.get("id") or (a.get("name") if tag == "a" else "")
        if anchor:
            self._flush()
            self.cur = {"anchor": anchor, "text": []}
        if tag in self.BLOCK:
            self.cur["text"].append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav", "noscript"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.cur["text"].append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.cur["text"].append(data)


def decode_page(raw):
    for enc in ("utf-8", "windows-1250"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def parse_page(raw, base_url):
    """Return feed-like items from a static page: one per anchored section (title, link#anchor, body)."""
    p = _Sections()
    p.feed(decode_page(raw))
    p._flush()
    items = []
    for sec in p.secs:
        if not sec["anchor"]:
            continue
        lines = [l.strip() for l in sec["text"].split("\n") if l.strip()]
        if not lines:
            continue
        title = shorten(lines[0], 110)
        body = " ".join(lines)
        items.append({"title": title, "link": safe_url(urljoin(base_url, "#" + quote(sec["anchor"]))),
                      "desc": shorten(" ".join(lines[1:]) or title, 220), "body": body, "date": None})
    log("VERBOSE", "page %s: %d anchored sections" % (base_url, len(items)))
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
.chip.new{background:var(--accent);color:var(--accent-ink)}.when{font-size:13px;color:var(--mute);align-self:center;font-variant-numeric:tabular-nums}
.home{display:inline-block;margin-bottom:8px;padding:6px 12px;border:1px solid var(--line);border-radius:999px;background:var(--card);color:var(--ink);font-size:14px;font-weight:600;text-decoration:none}
.nav a.homebtn{font-weight:600;padding:10px 18px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--ink);text-decoration:none}
.topnav{display:flex;gap:8px;margin-bottom:8px}.topnav .home{margin:0}.home[aria-current]{background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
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
@media (min-width:700px){.tiles{grid-template-columns:1fr 1fr}.top h1{font-size:40px}}
:root{--bg:#F6F3EE;--line:#E4DED4;--mute:#68717A;--tone:#0B6E69;--tint:#FFFFFF;--edge:#E4DED4}
[data-topic=world]{--tint:#DDE6F4;--edge:#C6D5EA;--tone:#34508C}
[data-topic=romania]{--tint:#F6E0DD;--edge:#EAC8C3;--tone:#9A3F3A}
[data-topic=tech]{--tint:#E5DFF4;--edge:#D3CAEB;--tone:#5B47A0}
[data-topic=science]{--tint:#D9EEE4;--edge:#BEDECE;--tone:#2D7456}
[data-topic=music]{--tint:#F8DEEA;--edge:#ECC4D7;--tone:#A03F6F}
[data-topic=creative]{--tint:#FBE8D3;--edge:#F1D3B0;--tone:#97591A}
[data-topic=local]{--tint:#E4EBCF;--edge:#CFD9AF;--tone:#5C6C1C}
[data-topic=wellbeing]{--tint:#D8EEEF;--edge:#BADCDE;--tone:#1F6F73}
[data-topic=games]{--tint:#F0E7D4;--edge:#E1D3B6;--tone:#76592A}
[data-topic=end]{--tint:#FFFFFF;--edge:#E4DED4;--tone:#0B6E69}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#101316;--line:#2A323A;--mute:#9AA5AF;--tone:#52CFC6;--tint:#171E24;--edge:#2A343D}
:root:not([data-theme="light"]) [data-topic=world]{--tint:#1A2433;--edge:#2B3B54;--tone:#A9C4EE}
:root:not([data-theme="light"]) [data-topic=romania]{--tint:#2C1F1E;--edge:#4A3230;--tone:#EBAAA5}
:root:not([data-theme="light"]) [data-topic=tech]{--tint:#231F33;--edge:#383052;--tone:#C0B1EE}
:root:not([data-theme="light"]) [data-topic=science]{--tint:#182A22;--edge:#27443A;--tone:#9DDBBD}
:root:not([data-theme="light"]) [data-topic=music]{--tint:#2E1B26;--edge:#4B2D3D;--tone:#EFA9C9}
:root:not([data-theme="light"]) [data-topic=creative]{--tint:#2D2318;--edge:#4A3A26;--tone:#EFC48F}
:root:not([data-theme="light"]) [data-topic=local]{--tint:#232716;--edge:#3A4126;--tone:#C9D88F}
:root:not([data-theme="light"]) [data-topic=wellbeing]{--tint:#162A2B;--edge:#264647;--tone:#8FD3D6}
:root:not([data-theme="light"]) [data-topic=games]{--tint:#2A2519;--edge:#463E2A;--tone:#DCC590}
:root:not([data-theme="light"]) [data-topic=end]{--tint:#171E24;--edge:#2A343D;--tone:#52CFC6}}
.card{background:var(--tint);border-color:var(--edge);box-shadow:0 1px 2px rgba(60,45,20,.05),0 10px 28px -16px rgba(60,45,20,.18)}
.card .chip{background:rgba(255,255,255,.62);color:var(--tone)}
.card .chip.lang{background:transparent;border:1px solid var(--edge);color:var(--mute)}
.card .chip.new{background:var(--tone);color:#fff}
.card .more{background:var(--tone);color:#fff}
.card .src{border-top-color:var(--edge)}
.card h2{letter-spacing:-.01em}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]) .card .chip{background:rgba(255,255,255,.07)}:root:not([data-theme="light"]) .card .chip.new,:root:not([data-theme="light"]) .card .more{background:var(--tone);color:#0B1114}}

.hint{display:block;font-size:14px;color:var(--mute)}
.deck{position:relative;max-width:min(480px,calc(100% - 2 * var(--pad)));margin:10px auto 34px;height:clamp(400px,calc(100dvh - 360px),620px);touch-action:pan-y}
.deck .card{position:absolute;inset:0;flex:none;width:auto;min-height:0;padding:20px;overflow:hidden auto;overscroll-behavior:contain;
transition:transform .34s cubic-bezier(.2,.8,.2,1),opacity .28s ease;will-change:transform;touch-action:pan-y;-webkit-user-select:none;user-select:none;cursor:grab;scroll-snap-align:none}
.deck .card:active{cursor:grabbing}.deck .card a,.deck .card button{-webkit-user-drag:none}
.deck .card h2{font-size:24px}
.restart{font:inherit;font-weight:600;align-self:flex-start;padding:11px 16px;border-radius:10px;border:1px solid var(--edge);background:transparent;color:var(--tone);cursor:pointer}
.nav button{display:inline-block}
@media (pointer:coarse){.nav button{display:inline-block;padding:10px 16px}}
@media (min-width:640px){.deck{max-width:480px}}
@media (orientation:landscape) and (max-height:520px){.deck{height:calc(100dvh - 120px);min-height:300px}}
.dots.prog{display:block;flex:0 0 auto;width:min(180px,34vw);height:4px;background:var(--line);border-radius:2px;overflow:hidden;max-width:none}.dots.prog b{display:block;height:100%;background:var(--on,var(--accent));border-radius:2px;transition:width .2s}
.sec{color:var(--tone)}.dots i.on{background:var(--on,var(--accent))}
.legend{display:flex;gap:8px;overflow-x:auto;scrollbar-width:none;max-width:var(--wrap);margin:8px auto 0;padding:4px var(--pad)}
.legend::-webkit-scrollbar{display:none}.legend:empty{display:none}
.pill{flex:none;font:inherit;font-size:14px;font-weight:600;padding:6px 13px;border-radius:999px;border:1px solid var(--edge);background:var(--tint);color:var(--tone);cursor:pointer;white-space:nowrap}
.pill i{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--tone);margin-right:7px}
.pill[aria-pressed=true]{background:var(--tone);color:#fff;border-color:var(--tone)}.pill[aria-pressed=true] i{background:#fff}
.pill:not([data-topic]){--tone:var(--ink);--tint:var(--card)}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]) .pill[aria-pressed=true]{color:#0B1114}:root:not([data-theme="light"]) .pill[aria-pressed=true] i{background:#0B1114}}
"""

JS = """(function(){
var T=document.getElementById('track'),D=document.getElementById('dots'),P=document.getElementById('prev'),N=document.getElementById('next'),
S=document.getElementById('sec'),K=document.getElementById('count'),L=document.getElementById('legend'),
C=[],i0=0,topic='',moved=false,DAYS=['Sun','Mon','Tue','Wed','Thu','Fri','Sat'];
function two(n){return(n<10?'0':'')+n}
function stamps(){[].forEach.call(document.querySelectorAll('time[data-ts]'),function(t){var d=new Date(t.getAttribute('data-ts'));if(isNaN(d))return;
var n=new Date(),a=new Date(n.getFullYear(),n.getMonth(),n.getDate()),b=new Date(d.getFullYear(),d.getMonth(),d.getDate()),g=Math.round((a-b)/864e5);
t.textContent=(g===0?'Today':g===1?'Yesterday':DAYS[d.getDay()])+' '+two(d.getHours())+':'+two(d.getMinutes())})}
function tone(el){return getComputedStyle(el).getPropertyValue('--tone')||''}
/* place every card in the pile: 0 = top, 1-2 peek out below, negative = already swiped away */
function layout(){C.forEach(function(c,i){var k=i-i0,d=c._d||-1,st=c.style;st.transition='';
if(k<0){st.transform='translateX('+(d*135)+'%) rotate('+(d*16)+'deg)';st.opacity='0';st.zIndex='0'}
else if(k<=2){st.transform='translateY('+(k*13)+'px) scale('+(1-k*0.05)+')';st.opacity='1';st.zIndex=String(20-k)}
else{st.transform='translateY(30px) scale(.9)';st.opacity='0';st.zIndex='0'}
st.pointerEvents=k===0?'auto':'none';c.inert=k!==0;c.setAttribute('aria-hidden',k===0?'false':'true')});r()}
function r(){if(!C.length){K.textContent='';return}
var c=C[Math.min(i0,C.length-1)],t=tone(c);S.textContent=c.getAttribute('data-sec');S.style.color=t||'';D.style.setProperty('--on',t||'');
K.textContent=(i0+1)+' / '+C.length;P.disabled=i0===0;N.disabled=i0>=C.length-1;
if(D.firstChild)D.firstChild.style.width=((i0+1)/C.length*100)+'%'}
function next(d){if(i0>=C.length-1)return false;C[i0]._d=d||(i0%2?1:-1);i0++;layout();return true}
function back(){if(i0>0){i0--;layout()}}
function build(){C=[].filter.call(T.children,function(c){return!c.hidden});i0=0;D.innerHTML='<b></b>';D.className='dots prog';layout()}
function apply(){[].forEach.call(T.children,function(c){var t=c.getAttribute('data-topic');c.hidden=!!topic&&t!==topic&&t!=='end'});
[].forEach.call(L.querySelectorAll('.pill'),function(p){p.setAttribute('aria-pressed',String(p.getAttribute('data-t')===topic))});build()}
P.addEventListener('click',back);N.addEventListener('click',function(){next(-1)});
L.addEventListener('click',function(e){var p=e.target.closest&&e.target.closest('.pill');if(!p)return;topic=p.getAttribute('data-t')||'';apply()});
T.addEventListener('click',function(e){if(moved){e.preventDefault();e.stopPropagation();moved=false;return}
if(e.target.closest&&e.target.closest('.restart')){i0=0;C.forEach(function(c){c._d=0});layout()}},true);
document.addEventListener('keydown',function(e){if(e.key==='ArrowRight')next(1);else if(e.key==='ArrowLeft')back()});
/* drag the top card; let go past a threshold (or flick) and it flies off */
var g=null;
T.addEventListener('pointerdown',function(e){var c=C[i0];if(!c||!c.contains(e.target)||(e.pointerType==='mouse'&&e.button!==0))return;
g={c:c,x:e.clientX,y:e.clientY,dx:0,t:Date.now(),px:e.clientX,pt:Date.now(),v:0,on:false,id:e.pointerId}});
T.addEventListener('pointermove',function(e){if(!g||e.pointerId!==g.id)return;var dx=e.clientX-g.x,dy=e.clientY-g.y;
if(!g.on){if(Math.abs(dx)<8)return;if(Math.abs(dy)>Math.abs(dx)){g=null;return}g.on=true;moved=true;try{g.c.setPointerCapture(e.pointerId)}catch(x){}g.c.style.transition='none'}
var n=Date.now();g.v=(e.clientX-g.px)/Math.max(1,n-g.pt);g.px=e.clientX;g.pt=n;g.dx=dx;
g.c.style.transform='translateX('+dx+'px) translateY('+(dy*0.12)+'px) rotate('+(dx/22)+'deg)'});
function end(e){if(!g||e.pointerId!==g.id)return;var x=g;g=null;if(!x.on)return;
var w=x.c.getBoundingClientRect().width,fast=Math.abs(x.v)>0.45;
if((Math.abs(x.dx)>Math.min(110,w*0.28)||(fast&&Math.abs(x.dx)>30))&&i0<C.length-1){next(x.dx<0?-1:1)}else{layout()}
setTimeout(function(){moved=false},0)}
T.addEventListener('pointerup',end);T.addEventListener('pointercancel',end);
/* The host may serve an old copy of this page for a few minutes, so fetch a fresh one and swap the cards in. */
var last=Date.now();
function fresh(){if(!/^https?:/.test(location.protocol))return;last=Date.now();
fetch(location.pathname+'?v='+Date.now(),{cache:'no-store'}).then(function(r){return r.ok?r.text():''}).then(function(h){if(!h)return;
var d=new DOMParser().parseFromString(h,'text/html'),nt=d.getElementById('track');if(!nt)return;
var sig=function(el){return[].map.call(el.children,function(c){return c.getAttribute('data-sec')+'|'+(c.querySelector('h2')||{}).textContent}).join('~')};
if(sig(nt)===sig(T))return;
T.innerHTML=nt.innerHTML;L.innerHTML=d.getElementById('legend').innerHTML;document.getElementById('stamp').innerHTML=d.getElementById('stamp').innerHTML;
if(topic&&!L.querySelector('[data-t="'+topic+'"]'))topic='';stamps();apply()}).catch(function(){})}
document.addEventListener('visibilitychange',function(){if(!document.hidden&&Date.now()-last>3e5)fresh()});
stamps();build();fresh()})();"""

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]


def esc(s):
    return html.escape(s or "", quote=True)


def when_label(iso, tz, now):
    """'Today 12:31', 'Yesterday 07:30' or 'Sun 07:30' for the moment a card was added."""
    try:
        d = dt.datetime.fromisoformat(iso).astimezone(tz)
    except Exception:
        return ""
    days = (now.astimezone(tz).date() - d.date()).days
    day = "Today" if days == 0 else "Yesterday" if days == 1 else DAYS[d.weekday()][:3]
    return "%s %s" % (day, d.strftime("%H:%M"))


TOPICS = [("world", "World"), ("romania", "Romania"), ("tech", "Tech"), ("science", "Science"), ("music", "Music"),
          ("creative", "Creative"), ("local", "Iași"), ("wellbeing", "Wellbeing"), ("games", "Games")]
# cards stored before topics existed are coloured by their label
LABEL_TOPIC = {"Weather": "local", "Iași": "local", "World": "world", "Romania": "romania", "Tech & AI": "tech",
               "Big Tech (company news)": "tech", "Computing": "tech", "Space": "science", "Physics": "science",
               "Biology": "science", "Science ideas & opinion": "science", "Music": "music", "Creative": "creative",
               "Sport & fitness": "wellbeing", "Nutrition": "wellbeing", "Psychology": "wellbeing", "Feminism": "wellbeing",
               "Games": "games"}


def topic_of(c):
    return c.get("topic") or LABEL_TOPIC.get(c.get("label", ""), "")


def card_html(c, tz, now, batch):
    sec = esc(c.get("label", ""))
    tags = ('<span class="chip">%s</span><span class="chip lang">%s</span>' % (sec, esc(c.get("lang", "")))
            + ('<span class="chip new">New</span>' if c.get("batch") == batch else "")
            + '<time class="when" data-ts="%s">%s</time>' % (esc(c.get("added", "")), esc(when_label(c.get("added", ""), tz, now))))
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
    return '<article class="card" data-sec="%s" data-topic="%s">%s%s<div class="src">%s</div>%s</article>' % (
        sec, esc(topic_of(c)), '<div class="tags">%s</div>' % tags, body, src, more)


def topnav(active=""):
    """Home / Calendar pills, shown at the top of every page."""
    def a(href, text, key):
        cur = ' aria-current="page"' if key == active else ""
        return '<a class="home" href="%s"%s>%s</a>' % (href, cur, text)
    return '<nav class="topnav" aria-label="Site">%s%s</nav>' % (a("index.html", "Home", "home"), a("calendar.html", "Calendar", "cal"))


def page_html(title, date_txt, cards, notes, tz, now, batch, updated_txt):
    cards_html = "".join(card_html(c, tz, now, batch) for c in cards)
    if cards:
        end = ('<article class="card end" data-sec="Done" data-topic="end"><h2>That&#39;s everything so far.</h2>'
               '<p>New items are added on top at the next update.</p>%s<a class="more" href="calendar.html">Open calendar</a><button class="restart" type="button">Back to the first card</button></article>') % (
            '<p class="note">%s</p>' % esc(notes) if notes else "")
    else:
        end = ('<article class="card end" data-sec="Waiting" data-topic="end"><h2>Nothing here yet.</h2>'
               '<p>The first update is on its way. This page refreshes itself when you open it.</p>%s'
               '<a class="more" href="calendar.html">Open calendar</a></article>') % ('<p class="note">%s</p>' % esc(notes) if notes else "")
    present = {topic_of(c) for c in cards}
    pills = ""
    if len([t for t, _ in TOPICS if t in present]) > 1:
        pills = '<button class="pill" type="button" data-t="" aria-pressed="true">All</button>' + "".join(
            '<button class="pill" type="button" data-t="%s" data-topic="%s" aria-pressed="false"><i></i>%s</button>' % (t, t, n)
            for t, n in TOPICS if t in present)
    first = esc(cards[0]["label"]) if cards else "Waiting"
    return """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(t)s</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,600;12..96,800&family=Source+Sans+3:wght@400;600&display=swap" rel="stylesheet">
<style>%(css)s</style></head><body>
<header class="top" id="head">%(nav)s<h1>%(t)s</h1><p id="stamp">%(d)s &middot; %(u)s</p></header>
<div class="legend" id="legend" role="group" aria-label="Filter by topic">%(pills)s</div>
<div class="bar"><span class="sec" id="sec">%(f)s</span><span class="count" id="count"></span></div>
<div class="top hint" style="padding-top:0;padding-bottom:0">Swipe a card away for the next one. Back brings it back.</div>
<main class="deck" id="track" aria-label="Digest cards">%(cards)s%(end)s</main>
<nav class="nav" aria-label="Card navigation"><button id="prev" type="button">Back</button><div class="dots" id="dots" aria-hidden="true"></div><button id="next" type="button">Next</button></nav>
<script>%(js)s</script></body></html>""" % {"t": esc(title), "css": CSS, "d": esc(date_txt), "f": first, "pills": pills,
                                            "cards": cards_html, "end": end, "js": JS, "nav": topnav("home"), "u": esc(updated_txt)}


# ---------------------------------------------------------------- calendar
RO_MONTHS = {"ianuarie": 1, "februarie": 2, "martie": 3, "aprilie": 4, "mai": 5, "iunie": 6, "iulie": 7,
             "august": 8, "septembrie": 9, "octombrie": 10, "noiembrie": 11, "decembrie": 12}
_M = "(?:" + "|".join(RO_MONTHS) + ")"
_SEP = r"(?:[-–—]|până la|pana la)"
_DATE_RE = re.compile(
    r"(?P<d1>\d{1,2})\s+(?P<m1>%(M)s)(?:\s+(?P<y1>\d{4}))?\s*%(S)s\s*(?P<d2>\d{1,2})\s+(?P<m2>%(M)s)(?:\s+(?P<y2>\d{4}))?"  # 3 dec 2026 - 10 ian 2027
    r"|(?P<a>\d{1,2})\s*(?P<sep>%(S)s|și|si)\s*(?P<b>\d{1,2})\s+(?P<m3>%(M)s)(?:\s+(?P<y3>\d{4}))?"                  # 10 - 23 dec 2026, 10 si 12 dec
    r"|(?P<d4>\d{1,2})\s+(?P<m4>%(M)s)(?:\s+(?P<y4>\d{4}))?" % {"M": _M, "S": _SEP})                                      # 14 dec 2026
_TIME_RE = re.compile(r"\bora\s+(\d{1,2})(?:[.:](\d{2}))?")


def _mk(day, month, year, ref):
    """Build a date; with no year, pick the one nearest after the reference date (post date)."""
    try:
        if year:
            return dt.date(int(year), month, int(day))
        d = dt.date(ref.year, month, int(day))
        return d if d >= ref - dt.timedelta(days=30) else dt.date(ref.year + 1, month, int(day))
    except ValueError:
        return None


def extract_dates(text, ref):
    """Find Romanian dates in free text. Returns sorted unique [(start, end, 'HH:MM' or '')]."""
    text, found = (text or "").lower(), set()
    for m in _DATE_RE.finditer(text):
        g = m.groupdict()
        spans = []
        if g["d1"]:
            y2 = g["y2"] or g["y1"]
            a = _mk(g["d1"], RO_MONTHS[g["m1"]], g["y1"] or y2, ref)
            b = _mk(g["d2"], RO_MONTHS[g["m2"]], y2, ref)
            if a and b and a <= b:
                spans.append((a, b))
        elif g["a"]:
            mo = RO_MONTHS[g["m3"]]
            a, b = _mk(g["a"], mo, g["y3"], ref), _mk(g["b"], mo, g["y3"], ref)
            if a and b:
                if g["sep"] in ("și", "si"):
                    spans += [(a, a), (b, b)]
                elif a <= b:
                    spans.append((a, b))
        else:
            d = _mk(g["d4"], RO_MONTHS[g["m4"]], g["y4"], ref)
            if d:
                spans.append((d, d))
        tm = _TIME_RE.search(text[m.end():m.end() + 60])
        hhmm = "%02d:%s" % (int(tm.group(1)), tm.group(2) or "00") if tm and int(tm.group(1)) < 24 else ""
        for a, b in spans:
            found.add((a, b, hhmm if a == b else ""))
    return sorted(found)


def collect_events(cal, now, today):
    """Fetch the calendar feeds and turn posts into dated events."""
    events, undated, failed = [], [], []
    photo_kw = [k.lower() for k in cal.get("photo_keywords", ["foto", "photo"])]
    horizon = today + dt.timedelta(days=cal.get("horizon_days", 120))
    for f in cal["feeds"]:
        try:
            raw = fetch(f["url"])
            items = parse_page(raw, f["url"]) if f.get("type") == "html" else parse_feed(raw)
            if not items:
                raise ValueError("no items found")
        except Exception as e:
            log("WARN", "%s unavailable (%s: %s)" % (f["name"], type(e).__name__, e))
            failed.append(f["name"])
            continue
        n = 0
        for it in items:
            ref = (it["date"] or now).astimezone(dt.timezone.utc).date()
            allo = extract_dates(it["title"] + ". " + it["body"], ref)
            occ = [o for o in allo if o[1] >= today and o[0] <= horizon]
            if allo and not occ:  # every date found is in the past (or beyond the horizon)
                log("VERBOSE", "skipped, nothing upcoming: %s" % it["title"])
                continue
            ev = {"title": it["title"], "url": it["link"], "source": f["name"], "desc": shorten(it["desc"], 160),
                  "photo": any(k in (it["title"] + " " + it["desc"]).lower() for k in photo_kw), "occ": occ}
            if occ:
                events.append(ev); n += 1
            else:
                log("VERBOSE", "no usable date: %s" % it["title"])
                undated.append(ev)
        log("INFO", "%s: %d items, %d with upcoming dates" % (f["name"], len(items), n))
    return events, undated, failed


def _fmt_day(d):
    return "%s %d %s" % (DAYS[d.weekday()][:3], d.day, MONTHS[d.month - 1][:3])


def _ev_html(ev, label):
    chips = ('<span class="chip">Photo</span>' if ev["photo"] else "") + '<span class="chip lang">%s</span>' % esc(ev["source"])
    return ('<article class="ev" data-photo="%d"><div class="when">%s</div><h3><a href="%s">%s</a></h3>'
            '<div class="tags">%s</div>%s</article>') % (
        1 if ev["photo"] else 0, esc(label), esc(ev["url"]), esc(ev["title"]), chips,
        "<p>%s</p>" % esc(ev["desc"]) if ev["desc"] else "")


def calendar_html(cal, events, undated, failed, today):
    # day -> events; ranges that already started go to "Ongoing"
    by_day, ongoing = {}, []
    for ev in events:
        for a, b, hhmm in ev["occ"]:
            if a < today <= b and a != b:
                ongoing.append((b, ev, a))
            elif a >= today:
                by_day.setdefault(a, []).append((ev, b, hhmm))
    ongoing.sort(key=lambda x: x[0])
    sections = ""
    if ongoing:
        sections += '<section class="day" id="ongoing"><h2>Ongoing</h2><div class="evs">%s</div></section>' % "".join(
            _ev_html(ev, "until %s (from %s)" % (_fmt_day(b), _fmt_day(a))) for b, ev, a in ongoing)
    for d in sorted(by_day):
        items = sorted(by_day[d], key=lambda x: x[2] or "99")
        evs = "".join(_ev_html(ev, ("%s%s" % (hhmm + " " if hhmm else "", "" if b == d else "until " + _fmt_day(b))).strip() or "all day")
                      for ev, b, hhmm in items)
        title = "Today" if d == today else _fmt_day(d)
        sections += '<section class="day" id="d-%s"><h2>%s <small>%s</small></h2><div class="evs">%s</div></section>' % (
            d.isoformat(), esc(title), "" if d == today else esc(str(d.year)), evs)
    if not sections:
        sections = '<p class="empty">No upcoming events with a readable date.</p>'
    if undated:
        lis = "".join('<li><a href="%s">%s</a> <span>%s</span></li>' % (esc(e["url"]), esc(e["title"]), esc(e["source"]))
                      for e in undated[:8])
        sections += '<section class="day"><h2>Date not found</h2><p class="note">Recent posts where no date could be read. Open to check.</p><ul class="und">%s</ul></section>' % lis

    # month grids: the current month plus the next months that hold events (max 3)
    months = {(today.year, today.month)}
    for d in by_day:
        months.add((d.year, d.month))
    months = sorted(months)[:3]
    grids = ""
    for (y, m) in months:
        first = dt.date(y, m, 1)
        nxt = dt.date(y + (m == 12), m % 12 + 1, 1)
        cells = '<i></i>' * first.weekday()
        for k in range((nxt - first).days):
            d = first + dt.timedelta(days=k)
            cls = "t" if d == today else ""
            if d in by_day:
                cells += '<a class="has %s" href="#d-%s" aria-label="%d events on %s">%d<b></b></a>' % (cls, d.isoformat(), len(by_day[d]), esc(_fmt_day(d)), d.day)
            else:
                cells += '<span class="%s">%d</span>' % (cls, d.day)
        grids += '<div class="month"><h3>%s %d</h3><div class="grid"><em>M</em><em>T</em><em>W</em><em>T</em><em>F</em><em>S</em><em>S</em>%s</div></div>' % (MONTHS[m - 1], y, cells)

    note = ("Sources unavailable today: " + ", ".join(sorted(set(failed)))) if failed else ""
    return """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(t)s</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,600;12..96,800&family=Source+Sans+3:wght@400;600&display=swap" rel="stylesheet">
<style>%(css)s%(ccss)s</style></head><body>
<header class="top">%(nav)s<h1>%(t)s</h1><p>%(d)s &middot; dates are read from each event post, so check the link before you go</p></header>
<div class="cal">
<div class="months">%(grids)s</div>
<div class="filters" role="group" aria-label="Filter"><button type="button" class="on" data-f="all">All</button><button type="button" data-f="photo">Photo only</button></div>
%(sections)s
<p class="note">%(note)s</p>
</div>
<script>(function(){var B=[].slice.call(document.querySelectorAll('.filters button')),E=[].slice.call(document.querySelectorAll('.ev')),D=[].slice.call(document.querySelectorAll('.day'));
B.forEach(function(b){b.addEventListener('click',function(){var p=b.getAttribute('data-f')==='photo';B.forEach(function(x){x.className=x===b?'on':''});
E.forEach(function(e){e.hidden=p&&e.getAttribute('data-photo')!=='1'});D.forEach(function(s){var n=s.querySelectorAll('.ev');if(n.length)s.hidden=![].some.call(n,function(e){return !e.hidden})})})})})();</script>
</body></html>""" % {"t": esc(cal.get("title", "Iași events")), "css": CSS, "ccss": CAL_CSS,
                      "d": esc("%s, %d %s %d" % (DAYS[today.weekday()], today.day, MONTHS[today.month - 1], today.year)),
                      "grids": grids, "sections": sections, "note": esc(note), "nav": topnav("cal")}


CAL_CSS = """
.cal{max-width:var(--wrap,980px);margin:0 auto;padding:8px var(--pad) 48px}
.months{display:grid;grid-template-columns:1fr;gap:var(--gap)}
.month{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px}
.month h3{font-family:var(--disp);font-weight:800;font-size:18px;margin:0 0 8px}
.grid{display:grid;grid-template-columns:repeat(7,1fr);gap:4px;text-align:center}
.grid em{font-style:normal;font-size:12px;color:var(--mute)}
.grid span,.grid a{position:relative;display:flex;align-items:center;justify-content:center;min-height:38px;border-radius:10px;font-size:15px;color:var(--mute);text-decoration:none;font-variant-numeric:tabular-nums}
.grid a.has{color:var(--ink);font-weight:600;background:var(--chip)}
.grid a.has b{position:absolute;bottom:5px;width:5px;height:5px;border-radius:50%;background:var(--accent)}
.grid .t{outline:2px solid var(--accent);outline-offset:-2px}
.filters{display:flex;gap:8px;margin:18px 0 4px}
.filters button{font:inherit;font-weight:600;padding:9px 16px;border-radius:999px;border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer}
.filters button.on{background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
.day{margin-top:22px;scroll-margin-top:12px}.day[hidden],.ev[hidden]{display:none}
.day h2{font-family:var(--disp);font-weight:800;font-size:22px;margin:0 0 10px}.day h2 small{font-size:14px;color:var(--mute);font-weight:600}
.evs{display:grid;grid-template-columns:1fr;gap:var(--gap)}
.ev{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;display:flex;flex-direction:column;gap:8px}
.ev .when{font-size:14px;font-weight:600;color:var(--accent);font-variant-numeric:tabular-nums}
.ev h3{font-family:var(--disp);font-weight:800;font-size:18px;line-height:1.25;margin:0;overflow-wrap:anywhere}.ev h3 a{color:var(--ink);text-decoration:none}.ev h3 a:hover{text-decoration:underline}
.ev p{margin:0;font-size:15px;color:var(--mute)}
.und{padding-left:20px;margin:0}.und li{margin:4px 0;overflow-wrap:anywhere}.und span{color:var(--mute);font-size:14px}.und a{color:var(--ink)}
.empty{color:var(--mute)}
@media (min-width:700px){.months{grid-template-columns:repeat(2,1fr)}.evs{grid-template-columns:1fr 1fr}}
@media (min-width:1024px){.months{grid-template-columns:repeat(3,1fr)}.evs{grid-template-columns:repeat(3,1fr)}}
"""


def build_calendar(cfg, out_dir, now=None):
    cal = cfg.get("calendar")
    if not cal:
        return None
    tz = ZoneInfo(cfg.get("timezone", "Europe/Bucharest"))
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.astimezone(tz).date()
    events, undated, failed = collect_events(cal, now, today)
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "calendar.html"), "w", encoding="utf-8") as fh:
        fh.write(calendar_html(cal, events, undated, failed, today))
    upcoming = sorted((o[0] if o[0] >= today else today, e["title"]) for e in events for o in e["occ"])
    meta = {"count": len(events), "failed": len(set(failed)), "next": [t for _, t in upcoming][:3],
            "updated": now.astimezone(tz).strftime("%H:%M"), "date": today.isoformat()}
    with open(os.path.join(out_dir, "calendar.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False)
    log("INFO", "wrote calendar.html (%d events, %d undated, %d failed sources)" % (len(events), len(undated), len(set(failed))))
    return meta


# ---------------------------------------------------------------- program
def make_cards(cfg, name, now, tz, seen=frozenset(), since=None):
    """Collect the cards of one batch (edition). Returns (cards, failed source names)."""
    today = now.astimezone(tz).date()
    ed = cfg["editions"][name]
    max_age = cfg.get("max_age_hours", 48)
    cards, failed_all = [], []

    if ed.get("show_weather"):
        wc = weather_card(cfg, tz)
        if wc:
            wc["id"], wc["topic"] = "weather", "local"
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
        # only what is new: not in the stack yet, and published after this batch last ran
        per_feed = [[it for it in q if it["link"] not in seen and (since is None or it["date"] is None or it["date"] > since)]
                    for q in per_feed]
        picked = interleave(per_feed, cat.get("max", 2), cat.get("keywords"), cat.get("exclude"), cat.get("prefer"))
        if not picked:
            log("INFO", "category %s: nothing new" % label)
            continue
        for it in picked:
            cards.append({"id": it["link"], "kind": "news", "topic": cat.get("topic", ""), "label": label, "lang": cat.get("lang", ""),
                          "title": it["title"], "desc": shorten(it["desc"]), "source": it["source"], "url": it["link"]})

    if ed.get("show_events_link") and cfg.get("events_url_template"):
        url = cfg["events_url_template"].format(date=today.isoformat())
        cards.append({"id": "events-link", "kind": "link", "topic": "local", "label": "Iași", "lang": "RO", "title": "Events in Iași today",
                      "desc": "Concerts, theatre, exhibitions and workshops from the city calendar (in Romanian).",
                      "source": "Zile și Nopți", "url": url})
    return cards, sorted(set(failed_all))


def load_stream(path):
    try:
        with open(path, encoding="utf-8") as fh:
            st = json.load(fh)
        if isinstance(st.get("cards"), list):
            return st
    except Exception as e:
        log("INFO", "no usable stream state (%s), starting fresh" % type(e).__name__)
    return {"cards": [], "batch": "", "updated": "", "failed": [], "last": {}}


def merge_stream(st, new_cards, now, batch, touch=True, keep_hours=72, max_cards=80):
    """Put new cards on top. A card with the same id replaces the older one. Old cards expire."""
    stamp = now.isoformat()
    uniq, got = [], set()
    for c in new_cards:  # the same link can come from two categories
        if c["id"] not in got:
            got.add(c["id"]); uniq.append(c)
    new_cards = uniq
    for c in new_cards:
        c["added"], c["batch"] = stamp, batch
    ids = got
    old = [c for c in st["cards"] if c.get("id") not in ids]
    merged = new_cards + old

    def age_h(c):
        try:
            return (now - dt.datetime.fromisoformat(c["added"])).total_seconds() / 3600
        except Exception:
            return 1e9
    # weather and the events shortcut go stale quickly; news lasts keep_hours
    merged = [c for c in merged if age_h(c) <= (20 if c["kind"] in ("weather", "link") else keep_hours)]
    st["cards"] = merged[:max_cards]
    if touch and new_cards:
        st["batch"], st["updated"] = batch, stamp
    return st


def render_stream(cfg, st, out_dir, now):
    tz = ZoneInfo(cfg.get("timezone", "Europe/Bucharest"))
    today = now.astimezone(tz).date()
    date_txt = "%s, %d %s %d" % (DAYS[today.weekday()], today.day, MONTHS[today.month - 1], today.year)
    upd = when_label(st["updated"], tz, now) if st.get("updated") else "no update yet"
    notes = ("Sources unavailable at the last update: " + ", ".join(st["failed"])) if st.get("failed") else ""
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(page_html(cfg.get("title", "Daily digest"), date_txt, st["cards"], notes, tz, now, st.get("batch", ""),
                           "last update " + upd))


def pick_edition(cfg, now):
    """Before 11:00 local time the morning batch runs, later the midday batch."""
    tz = ZoneInfo(cfg.get("timezone", "Europe/Bucharest"))
    names = list(cfg["editions"])
    return names[0] if (now.astimezone(tz).hour < 11 or len(names) < 2) else names[1]


def build_stream(cfg, names, out_dir, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    tz = ZoneInfo(cfg.get("timezone", "Europe/Bucharest"))
    path = os.path.join(out_dir, "stream.json")
    st = load_stream(path)
    batch, failed, changed = now.isoformat(), [], False
    for n in names:
        seen = {c.get("id") for c in st["cards"]}
        try:
            since = dt.datetime.fromisoformat(st.get("last", {}).get(n, ""))
        except ValueError:
            since = None
        cards, f = make_cards(cfg, n, now, tz, seen, since)
        failed += f
        if not f:  # a batch with broken sources keeps its old cutoff, so nothing is skipped next time
            st.setdefault("last", {})[n] = now.isoformat()
        has_news = any(c["kind"] == "news" for c in cards)
        if not has_news:
            # nothing new: refresh weather / events shortcut only when the old one is missing or stale
            def stale(c):
                old = [x for x in st["cards"] if x.get("id") == c["id"]]
                try:
                    return not old or (now - dt.datetime.fromisoformat(old[0]["added"])).total_seconds() > 8 * 3600
                except Exception:
                    return True
            cards = [c for c in cards if stale(c)]
        if cards:
            st = merge_stream(st, cards, now, batch if has_news else (st.get("batch") or batch), has_news,
                              cfg.get("keep_hours", 72), cfg.get("max_cards", 80))
            changed = True
        log("INFO", "batch %s: %d new cards (%s), stack now %d" % (n, len(cards), "news" if has_news else "no news", len(st["cards"])))
    if failed:
        st["failed"] = sorted(set(failed))
    elif changed:
        st["failed"] = []
    os.makedirs(out_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(st, fh, ensure_ascii=False, indent=1)
    render_stream(cfg, st, out_dir, now)
    return st


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "feeds.json"))
    ap.add_argument("--edition", default="auto", help="auto (by time of day), all, or an edition name from feeds.json")
    ap.add_argument("--out", default="site")
    a = ap.parse_args()
    with open(a.config, encoding="utf-8") as fh:
        cfg = json.load(fh)
    now = dt.datetime.now(dt.timezone.utc)
    if a.edition == "auto":
        names = [pick_edition(cfg, now)]
    elif a.edition == "all":
        names = list(cfg["editions"])
    elif a.edition in cfg["editions"]:
        names = [a.edition]
    else:
        ap.error("unknown edition %r (use auto, all, %s)" % (a.edition, ", ".join(cfg["editions"])))
    log("INFO", "batches this run: %s" % ", ".join(names))
    build_stream(cfg, names, a.out, now)
    build_calendar(cfg, a.out, now)


if __name__ == "__main__":
    main()
