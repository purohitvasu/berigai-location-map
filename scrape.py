#!/usr/bin/env python3
"""Web sweep for managed-farmland / plotted projects around a site, run on GitHub Actions
(open internet). Output is raw evidence for human review, never published directly.

Steps
1. Geocode the villages/towns of the study area (OpenStreetMap Nominatim, 1 req/s).
2. Route site -> each village (OSRM) for drive km / free-flow minutes.
3. Search the web (DuckDuckGo HTML, Bing fallback) for farmland / plot queries per village.
4. Fetch known aggregator and developer pages plus new search hits; keep the text around
   place keywords, price-like strings and any coordinates found in the page.
Usage: python scrape.py --lat 12.832839 --lon 78.030790 --out out/scraped.json
"""
import argparse, html, json, re, time, urllib.parse, urllib.request
from html.parser import HTMLParser

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
BOT_UA = "berigai-location-map/1.0 (github.com/purohitvasu/berigai-location-map)"

VILLAGES = ["Berigai", "Athimugam", "Mudisadanapalli", "Selvankoddi", "Shoolagiri", "Bagalur", "Kamasamudra",
            "Budikote", "Santhanapalli", "Settipalli", "Marudandapalli", "Uddanapalli", "Kamandoddi",
            "Ramandoddi", "Rayakottai", "Masthi", "Veppanapalli", "Mugulapalli", "Bethamangala", "Thally",
            "Hosur", "Kuppam", "Bangarpet", "Malur", "Sulagiri", "Berikai", "Nallur Hosur", "Tekal"]
STATE = {"Kamasamudra": "Karnataka", "Budikote": "Karnataka", "Masthi": "Karnataka", "Bethamangala": "Karnataka",
         "Bangarpet": "Karnataka", "Malur": "Karnataka", "Tekal": "Karnataka", "Kuppam": "Andhra Pradesh"}
QUERY_PLACES = ["Berigai", "Athimugam", "Shoolagiri", "Sulagiri", "Bagalur", "Kamasamudra", "Budikote",
                "Uddanapalli", "Santhanapalli", "Mugulapalli", "Masthi", "Veppanapalli", "Berigai Road Hosur",
                "Hosur Krishnagiri highway", "Shoolagiri Rayakottai road", "Berigai KGF road"]
QUERY_TERMS = ["managed farmland", "farm plots", "farmland for sale", "DTCP approved plots", "agricultural land project"]
KNOWN_PAGES = [
    "https://avacasa.life/buy/tamil-nadu/managed-farmland",
    "https://avacasa.life/buy/karnataka/managed-farmland",
    "https://sanctityferme.com/farmlands-for-sale-near-bangalore",
    "https://sanctityferme.com/",
    "https://bloomsecovillage.com/",
    "https://themistyvalley.in/h2o-farms/",
    "https://www.farminguru.in/",
    "https://ecolandfarms.in/",
    "https://pvs-promoters.com/projects",
    "https://bagalur.jainfarms.com/",
    "https://www.nbrgroup.in/farm-plots-near-bangalore",
    "https://www.farmlandbazaar.com/",
    "https://www.realestateindia.com/hosur-property/farm-land-for-sale.htm",
    "https://www.realestateindia.com/hosur-property/residential-land-for-sale.htm",
    "https://1acre.in/rera-approved-layouts/tamil-nadu",
]
KEYWORDS = re.compile(r"(berig|berik|athimug|shoolag|sulagi|bagalur|baglur|kamasam|budikot|uddanap|santhanap|"
                      r"mugulap|masthi|masti|veppanap|mudisadan|selvankod|rayakott|krishnagiri|hosur|kgf road)", re.I)
PRICE = re.compile(r"(₹|rs\.?|inr)\s?[\d,.]+\s?(l|lakh|lakhs|lac|cr|crore|k)?\b(\s?(per|/)\s?(sq\.?\s?ft|sqft|acre|guntha|gunta|cent))?|"
                   r"[\d,.]+\s?(lakh|lakhs|lac|cr|crore)\b|[\d,.]+\s?/\s?sq\.?\s?ft", re.I)
COORD = re.compile(r"(?:@|q=|ll=|query=|destination=)(-?1[0-4]\.\d{3,}),\s?(7[5-9]\.\d{3,})|"
                   r"\"lat(?:itude)?\"\s?:\s?\"?(1[0-4]\.\d{3,})\"?\s?,\s?\"(?:lng|lon|longitude)\"\s?:\s?\"?(7[5-9]\.\d{3,})")


def get(url, ua=UA, timeout=25, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": ua, "Accept-Language": "en-IN,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


class Text(HTMLParser):
    def __init__(self):
        super().__init__(); self.out = []; self.skip = 0; self.title = ""; self._t = False; self.links = []
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"): self.skip += 1
        if tag == "title": self._t = True
        if tag == "a":
            href = dict(attrs).get("href")
            if href: self.links.append(href)
        if tag in ("p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr", "section", "article"): self.out.append("\n")
    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg"): self.skip = max(0, self.skip - 1)
        if tag == "title": self._t = False
    def handle_data(self, d):
        if self._t: self.title += d
        if not self.skip: self.out.append(d)


def page_text(raw):
    t = Text(); t.feed(raw)
    txt = re.sub(r"[ \t\r\f\v]+", " ", "".join(t.out)); txt = re.sub(r"\n\s*\n+", "\n", txt)
    return t.title.strip(), txt, t.links


def snippets(txt, n=12, width=260):
    out, last = [], -10**9
    for m in KEYWORDS.finditer(txt):
        if m.start() - last < width: continue
        s = txt[max(0, m.start() - width): m.end() + width].replace("\n", " | ").strip()
        out.append(s); last = m.start()
        if len(out) >= n: break
    return out


def geocode(name):
    st = STATE.get(name, "Tamil Nadu")
    q = urllib.parse.urlencode({"q": f"{name}, {st}, India", "format": "json", "limit": 1})
    try:
        j = json.loads(get("https://nominatim.openstreetmap.org/search?" + q, ua=BOT_UA))
        if j: return {"lat": float(j[0]["lat"]), "lon": float(j[0]["lon"]), "display": j[0]["display_name"]}
    except Exception as e:
        return {"error": str(e)}
    return None


def osrm(lat, lon, la, lo):
    u = f"https://router.project-osrm.org/route/v1/driving/{lon},{lat};{lo},{la}?overview=false"
    try:
        r = json.loads(get(u, ua=BOT_UA))["routes"][0]
        return {"km": round(r["distance"] / 1000, 2), "min": round(r["duration"] / 60, 1)}
    except Exception as e:
        return {"error": str(e)}


def search(q):
    hits = []
    try:
        raw = get("https://html.duckduckgo.com/html/", data=urllib.parse.urlencode({"q": q}).encode())
        for m in re.finditer(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>', raw, re.S):
            u = html.unescape(m.group(1))
            if "uddg=" in u: u = urllib.parse.unquote(u.split("uddg=")[1].split("&")[0])
            hits.append({"url": u, "title": re.sub("<.*?>", "", html.unescape(m.group(2))),
                         "snippet": re.sub("<.*?>", "", html.unescape(m.group(3))), "engine": "ddg"})
    except Exception as e:
        hits.append({"error": f"ddg: {e}"})
    if not [h for h in hits if "url" in h]:
        try:
            raw = get("https://www.bing.com/search?" + urllib.parse.urlencode({"q": q, "setlang": "en-IN"}))
            for m in re.finditer(r'<li class="b_algo".*?<h2><a href="([^"]+)"[^>]*>(.*?)</a>.*?(?:<p[^>]*>(.*?)</p>)?', raw, re.S):
                hits.append({"url": html.unescape(m.group(1)), "title": re.sub("<.*?>", "", html.unescape(m.group(2))),
                             "snippet": re.sub("<.*?>", "", html.unescape(m.group(3) or "")), "engine": "bing"})
        except Exception as e:
            hits.append({"error": f"bing: {e}"})
    return hits


SKIP = re.compile(r"(youtube\.com|facebook\.com|instagram\.com|twitter\.com|x\.com|linkedin\.com|wikipedia\.org|"
                  r"google\.|maps\.app|justdial|quora|reddit|pinterest)", re.I)


def fetch_page(url):
    try:
        raw = get(url)
    except Exception as e:
        return {"url": url, "error": str(e)[:200]}
    title, txt, links = page_text(raw)
    coords = []
    for m in COORD.finditer(raw):
        la, lo = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        coords.append([float(la), float(lo)])
    prices = sorted({re.sub(r"\s+", " ", m.group(0)).strip() for m in PRICE.finditer(txt)})[:25]
    return {"url": url, "title": title[:200], "snippets": snippets(txt), "prices": prices,
            "coords": coords[:10], "n_chars": len(txt)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lat", type=float, required=True); ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--out", default="out/scraped.json"); ap.add_argument("--max-pages", type=int, default=80)
    a = ap.parse_args()
    res = {"site": [a.lat, a.lon], "generated": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
           "villages": {}, "searches": {}, "pages": []}
    for v in VILLAGES:
        g = geocode(v); time.sleep(1.2)
        if g and "lat" in g: g["route"] = osrm(a.lat, a.lon, g["lat"], g["lon"]); time.sleep(0.3)
        res["villages"][v] = g
        print("geo", v, g and g.get("lat"), flush=True)
    urls = []
    for pl in QUERY_PLACES:
        for t in QUERY_TERMS:
            q = f"{pl} {t}"
            hits = search(q); res["searches"][q] = hits; time.sleep(2.5)
            for h in hits:
                u = h.get("url")
                if u and u.startswith("http") and not SKIP.search(u) and u not in urls: urls.append(u)
            print("search", q, len([h for h in hits if 'url' in h]), flush=True)
    todo = KNOWN_PAGES + [u for u in urls if u not in KNOWN_PAGES]
    for u in todo[: len(KNOWN_PAGES) + a.max_pages]:
        p = fetch_page(u); res["pages"].append(p); time.sleep(1.0)
        print("page", u, len(p.get("snippets", [])), flush=True)
    import os; os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    json.dump(res, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("done", len(res["pages"]), "pages")


if __name__ == "__main__":
    main()
