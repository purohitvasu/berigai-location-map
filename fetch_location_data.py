#!/usr/bin/env python3
"""
Fetch location-intelligence data for a lat/long and write normalized JSON
(the same schema the interactive map renders).

Sources (all free, no key):  OpenStreetMap via Overpass (roads + amenities),
Nominatim (address), OSRM (routes, drive times).
Optional live traffic:       TomTom Routing API  ->  set TOMTOM_API_KEY or --tomtom-key.

Usage:
  python fetch_location_data.py --lat 12.9716 --lon 77.5946 --radius 5 --out data.json

Needs outbound internet. If it fails with connection errors (e.g. a sandbox
without network), use the web-research fallback described in SKILL.md.
"""
import argparse, datetime as dt, json, math, os, sys, time, urllib.parse, urllib.request
from pathlib import Path

UA = "re-location-intel/1.0 (real-estate location report)"
OVERPASS = ["https://overpass-api.de/api/interpreter",
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter"]
OSRM = "https://router.project-osrm.org"
CATS = ["schools", "colleges", "hospitals", "clinics", "malls", "entertainment",
        "parks", "daily", "transit", "safety"]
HERE = Path(__file__).resolve().parent


def http(url, data=None, timeout=180):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def hav(a, b, c, d):
    r = math.pi / 180
    x = math.sin((c - a) * r / 2) ** 2 + math.cos(a * r) * math.cos(c * r) * math.sin((d - b) * r / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(x))


def dist_to_polyline(lat0, lon0, pts):
    kx, ky = 111.320 * math.cos(math.radians(lat0)), 110.574
    if len(pts) == 1:
        return hav(lat0, lon0, *pts[0]), pts[0]
    best, bp = float("inf"), None
    for (a_lat, a_lon), (b_lat, b_lon) in zip(pts, pts[1:]):
        ax, ay = (a_lon - lon0) * kx, (a_lat - lat0) * ky
        bx, by = (b_lon - lon0) * kx, (b_lat - lat0) * ky
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        t = max(0.0, min(1.0, -(ax * dx + ay * dy) / L)) if L else 0.0
        px, py = ax + t * dx, ay + t * dy
        d = math.hypot(px, py)
        if d < best:
            best, bp = d, [lat0 + py / ky, lon0 + px / kx]
    return best, bp


def classify(t):
    a, s, l = t.get("amenity"), t.get("shop"), t.get("leisure")
    if a == "school": return "schools"
    if a in ("college", "university"): return "colleges"
    if a == "hospital": return "hospitals"
    if a in ("clinic", "doctors", "pharmacy"): return "clinics"
    if s in ("mall", "department_store"): return "malls"
    if a in ("cinema", "theatre", "arts_centre") or t.get("tourism") == "theme_park" or l == "water_park": return "entertainment"
    if l in ("park", "sports_centre", "stadium", "golf_course"): return "parks"
    if s == "supermarket" or a == "bank": return "daily"
    if t.get("railway") == "station" or a == "bus_station": return "transit"
    if a in ("police", "fire_station"): return "safety"
    return None


def is_metro(t):
    txt = " ".join(str(t.get(k, "")) for k in ("name", "network", "operator")).lower()
    return t.get("station") == "subway" or t.get("subway") == "yes" or "metro" in txt


def build_query(lat, lon, R):
    A = f"(around:{R},{lat},{lon})"
    road_r = min(R, 5000)
    return f"""[out:json][timeout:120];
(
 nwr["amenity"~"^(school|college|university|hospital|clinic|doctors|pharmacy|cinema|theatre|arts_centre|bank|bus_station|police|fire_station)$"]{A};
 nwr["shop"~"^(mall|department_store|supermarket)$"]{A};
 nwr["leisure"~"^(park|sports_centre|stadium|golf_course|water_park)$"]{A};
 nwr["tourism"="theme_park"]{A};
 nwr["railway"="station"](around:{max(R, 15000)},{lat},{lon});
);
out center tags;
(
 way["highway"~"^(motorway|trunk|primary|secondary)$"](around:{road_r},{lat},{lon});
 way["highway"~"^(motorway|trunk)$"](around:15000,{lat},{lon});
);
out geom tags;
node["place"~"^(city|town)$"](around:60000,{lat},{lon});
out tags;"""


def overpass(q):
    last = None
    for url in OVERPASS:
        try:
            return http(url, data=urllib.parse.urlencode({"data": q}).encode())
        except Exception as e:  # try mirror
            last = e
    raise last


def osrm_route(a, b):
    u = (f"{OSRM}/route/v1/driving/{a[1]},{a[0]};{b[1]},{b[0]}"
         "?alternatives=true&overview=full&geometries=geojson&steps=true")
    j = http(u)
    if j.get("code") != "Ok":
        raise RuntimeError("OSRM " + str(j.get("code")))
    out = []
    for rt in j["routes"]:
        by = {}
        for leg in rt["legs"]:
            for s in leg["steps"]:
                n = ((s.get("ref") or "") + " " + (s.get("name") or "")).strip()
                if n:
                    by[n] = by.get(n, 0) + s["distance"]
        via = " → ".join(k for k, _ in sorted(by.items(), key=lambda x: -x[1])[:3])
        out.append({"distance_km": rt["distance"] / 1000, "freeflow_min": rt["duration"] / 60, "via": via,
                    "geometry": [[c[1], c[0]] for c in rt["geometry"]["coordinates"]]})
    return out


def tomtom_route(a, b, key, depart):
    u = (f"https://api.tomtom.com/routing/1/calculateRoute/{a[0]},{a[1]}:{b[0]},{b[1]}/json?"
         + urllib.parse.urlencode({"key": key, "traffic": "true", "travelMode": "car", "routeType": "fastest",
                                   "maxAlternatives": 2, "computeTravelTimeFor": "all", "departAt": depart}))
    j = http(u)
    out = []
    for rt in j["routes"]:
        s = rt["summary"]
        out.append({"distance_km": s["lengthInMeters"] / 1000,
                    "traffic_min": s["travelTimeInSeconds"] / 60,
                    "freeflow_min": s.get("noTrafficTravelTimeInSeconds", s["travelTimeInSeconds"]) / 60,
                    "delay_min": s.get("trafficDelayInSeconds", 0) / 60,
                    "geometry": [[p["latitude"], p["longitude"]] for leg in rt["legs"] for p in leg["points"]]})
    return out


def next_weekday_peak():
    ist = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30)))
    d = ist.replace(hour=9, minute=0, second=0, microsecond=0)
    if d <= ist:
        d += dt.timedelta(days=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d.isoformat()


def peak_factor(lat, lon, centre):
    d = hav(lat, lon, centre["lat"], centre["lon"])
    return 2.0 if d < 15 else 1.6 if d < 30 else 1.3 if d < 60 else 1.15


def eff_pf(pf, km):
    """Taper the congestion multiplier for long (mostly highway) trips."""
    return pf if km <= 15 else 1 + (pf - 1) * math.sqrt(15 / km)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--radius", type=float, default=5, help="study radius in km")
    ap.add_argument("--out", default="location_data.json")
    ap.add_argument("--hubs", default=str(HERE.parent / "references" / "bangalore_hubs.json"))
    ap.add_argument("--tomtom-key", default=os.environ.get("TOMTOM_API_KEY"))
    a = ap.parse_args()
    lat, lon, R = a.lat, a.lon, int(a.radius * 1000)
    hubcfg = json.loads(Path(a.hubs).read_text())
    key = a.tomtom_key

    D = {"meta": {"lat": lat, "lon": lon, "radius_km": a.radius,
                  "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                  "source": "live (OpenStreetMap / OSRM" + (" / TomTom traffic" if key else "") + ") via Python",
                  "traffic_source": "tomtom" if key else "heuristic"},
         "roads": [], "hubs": [], "pois": {**{c: [] for c in CATS}, "landprojects": []}, "nearest": {}}

    print("Address lookup…", file=sys.stderr)
    try:
        j = http(f"https://nominatim.openstreetmap.org/reverse?lat={lat}&lon={lon}&format=json&zoom=16&addressdetails=1")
        D["meta"]["address"] = j.get("display_name")
    except Exception as e:
        D["meta"]["address"] = "(address lookup failed)"
        print("  warn:", e, file=sys.stderr)

    print("Overpass query (20–90 s)…", file=sys.stderr)
    op = overpass(build_query(lat, lon, R))
    roads, places, seen = {}, [], set()
    rank = ["motorway", "trunk", "primary", "secondary"]
    for e in op["elements"]:
        t = e.get("tags", {})
        if e["type"] == "way" and t.get("highway") and e.get("geometry"):
            k = t.get("ref") or t.get("name")
            if not k:
                continue
            g = roads.setdefault(k, {"name": t.get("name", ""), "ref": t.get("ref", ""), "class": t["highway"],
                                     "distance_km": float("inf"), "access": None, "geometry": []})
            if not g["name"] and t.get("name"):
                g["name"] = t["name"]
            if rank.index(t["highway"]) < rank.index(g["class"]):
                g["class"] = t["highway"]
            pts = [[p["lat"], p["lon"]] for p in e["geometry"]]
            g["geometry"].append(pts)
            d, bp = dist_to_polyline(lat, lon, pts)
            if d < g["distance_km"]:
                g["distance_km"], g["access"] = d, bp
            continue
        if e["type"] == "node" and t.get("place") and not t.get("amenity"):
            places.append({"name": t.get("name"), "type": t["place"], "lat": e["lat"], "lon": e["lon"],
                           "distance_km": hav(lat, lon, e["lat"], e["lon"])})
            continue
        cat = classify(t)
        if not cat:
            continue
        plat = e.get("lat", e.get("center", {}).get("lat"))
        plon = e.get("lon", e.get("center", {}).get("lon"))
        if plat is None:
            continue
        name = t.get("name") or t.get("name:en")
        uid = cat + "|" + (name.lower() if name else f"u{round(plat*1800)},{round(plon*1800)}")
        if uid in seen:
            continue
        seen.add(uid)
        D["pois"][cat].append({"name": name or "(unnamed)", "lat": plat, "lon": plon,
                               "distance_km": hav(lat, lon, plat, plon),
                               "kind": t.get("amenity") or t.get("shop") or t.get("leisure") or t.get("railway") or t.get("tourism"),
                               "metro": cat == "transit" and is_metro(t)})
    for c in CATS:
        D["pois"][c].sort(key=lambda p: p["distance_km"])
    D["roads"] = sorted(roads.values(), key=lambda r: r["distance_km"])
    places.sort(key=lambda p: p["distance_km"])

    named = lambda c: [p for p in D["pois"][c] if p["name"] != "(unnamed)"]
    D["nearest"]["metro"] = next((p for p in named("transit") if p["metro"]), None)
    D["nearest"]["rail"] = next((p for p in named("transit") if p["kind"] == "station" and not p["metro"]), None)
    D["nearest"]["highway"] = next((r for r in D["roads"] if r["class"] in ("motorway", "trunk")
                                    or r["ref"].upper().startswith(("NH", "SH"))), None)
    D["nearest"]["towns"] = places[:3]

    hubs = []

    def add(h):
        if not h or any(x["name"] == h["name"] for x in hubs):
            return
        h["distance_km"] = hav(lat, lon, h["lat"], h["lon"])
        if h["distance_km"] > 0.3:
            hubs.append(h)
    hw = D["nearest"]["highway"]
    if hw and hw["access"]:
        add({"name": "Nearest highway access – " + (hw["ref"] or hw["name"]), "lat": hw["access"][0], "lon": hw["access"][1], "type": "highway"})
    if D["nearest"]["metro"]:
        m = D["nearest"]["metro"]; add({"name": "Nearest metro – " + m["name"], "lat": m["lat"], "lon": m["lon"], "type": "metro"})
    if D["nearest"]["rail"]:
        m = D["nearest"]["rail"]; add({"name": "Nearest railway stn – " + m["name"], "lat": m["lat"], "lon": m["lon"], "type": "rail"})
    for p in places[:2]:
        add({"name": f"{p['name']} ({p['type']} centre)", "lat": p["lat"], "lon": p["lon"], "type": "town"})
    for h in hubcfg["hubs"]:
        if hav(lat, lon, h["lat"], h["lon"]) <= h.get("max_km", 200):
            add(dict(h))

    pf, peak_at = peak_factor(lat, lon, hubcfg["city_centre"]), next_weekday_peak()
    for i, h in enumerate(hubs, 1):
        print(f"Routing {i}/{len(hubs)}: {h['name']}", file=sys.stderr)
        try:
            routes = osrm_route((lat, lon), (h["lat"], h["lon"]))
            h["traffic"] = "heuristic"
            if key:
                try:
                    now = tomtom_route((lat, lon), (h["lat"], h["lon"]), key, "now")
                    pk = tomtom_route((lat, lon), (h["lat"], h["lon"]), key, peak_at)
                    for j, r in enumerate(now):
                        r["peak_min"] = pk[0]["traffic_min"] if pk else None
                        r["via"] = (routes[j] if j < len(routes) else routes[0])["via"]
                    routes, h["traffic"] = now, "live"
                except Exception as e:
                    print("  TomTom failed, using estimate:", e, file=sys.stderr)
            if h["traffic"] == "heuristic":
                for r in routes:
                    r["peak_min"] = r["freeflow_min"] * eff_pf(pf, r["distance_km"])
            h["routes"] = routes
            h["best"] = min(range(len(routes)), key=lambda j: routes[j].get("traffic_min") or routes[j]["freeflow_min"])
        except Exception as e:
            h["routes"], h["error"] = [], str(e)
        D["hubs"].append(h)
        time.sleep(0.3)
    D["meta"]["peak_factor"] = pf

    print("Drive times to nearest amenities…", file=sys.stderr)
    pick = [p for c in CATS for p in named(c)[:5]]
    if pick:
        coords = ";".join(f"{p['lon']},{p['lat']}" for p in [{"lat": lat, "lon": lon}] + pick)
        try:
            j = http(f"{OSRM}/table/v1/driving/{coords}?sources=0&annotations=duration,distance")
            for i, p in enumerate(pick, 1):
                dur, dis = j["durations"][0][i], j["distances"][0][i]
                p["drive_min"] = dur / 60 if dur is not None else None
                p["road_km"] = dis / 1000 if dis is not None else None
        except Exception as e:
            print("  warn: table failed:", e, file=sys.stderr)

    for r in D["roads"]:
        if r["distance_km"] == float("inf"):
            r["distance_km"] = None
    Path(a.out).write_text(json.dumps(D))
    print(f"Wrote {a.out}: {len(D['roads'])} roads, {len(D['hubs'])} hubs, "
          + ", ".join(f"{c}={len(D['pois'][c])}" for c in CATS), file=sys.stderr)


if __name__ == "__main__":
    main()
