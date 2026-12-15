"""Build stations.js for the globe radio site.

Stations: the free Radio Browser API. Place names: GeoNames cities15000 (CC BY 4.0).
Country centres: Google's public countries list (the placeholder point the directory uses for "country only").
Run: python build_stations.py   (re-run any time to refresh the snapshot)
Writes stations.js (a plain script, so index.html also works when opened straight from disk).
Output: {"built", "places": [[lat, lng, city, approx]],
         "s": [[id, name, place_index, countrycode, country, state, tags, codec, kbps, url, homepage, favicon, votes]]}
Each place is one exact coordinate, so one dot on the globe = the stations that really sit there.
approx = 1 when the point is a country centre, or many stations share a point that is no city:
they only told the directory their country or region.
"""
import io
import json
import math
import re
import urllib.request
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timezone

API = "https://de1.api.radio-browser.info/json/stations/search"
QUERY = "?has_geo_info=true&hidebroken=true&limit=100000&order=clickcount&reverse=true"
CITIES = "https://download.geonames.org/export/dump/cities15000.zip"
CENTRES = "https://developers.google.com/public-data/docs/canonical/countries_csv"
AUDIO = {"MP3", "AAC", "AAC+", "OGG", "UNKNOWN"}  # skip video and HLS streams: plain <audio> can't play them everywhere
NOISE = {"radio", "fm", "am", "online", "internet", "internet radio", "webradio", "web radio", "live", "stereo",
         "hd", "music", "world", "worldwide", "station"}
CITY_KM = 20                          # name a dot after the nearest city this close
BIG_CITY_KM, BIG_CITY_POP = 8, 50000  # a shared point this close to a big city is that city
SHARED = 5                            # this many stations on one point far from any big city = a country/region centre


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "GlobeRadio/1.0"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()


def clean(text, limit):
    return re.sub(r"\s+", " ", (text or "")).strip()[:limit]


def load_centres(html):
    rows = re.findall(r"<tr>\s*<td>([A-Z]{2})</td>\s*<td>([-\d.]+)</td>\s*<td>([-\d.]+)</td>", html)
    return {cc: (float(lat), float(lng)) for cc, lat, lng in rows}


def km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(min(1, h)))


def load_cities(zip_bytes):
    grid = defaultdict(list)
    for line in zipfile.ZipFile(io.BytesIO(zip_bytes)).read("cities15000.txt").decode("utf-8").splitlines():
        f = line.split("\t")
        if f[7] == "PPLX":  # districts inside a city (e.g. Gulshan in Dhaka): name dots after the city itself
            continue
        lat, lng = float(f[4]), float(f[5])
        grid[(math.floor(lat), math.floor(lng))].append((lat, lng, f[1], int(f[14] or 0)))
    return grid


def near(grid, lat, lng):
    """Best city name within CITY_KM ('' if none), and whether a big city is within BIG_CITY_KM.
    Best = highest population / (km + 3)^3, so a metropolis beats its suburbs but not a separate nearby town."""
    best, best_score, big = "", 0, False
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            cell = (math.floor(lat) + dy, (math.floor(lng) + dx + 180) % 360 - 180)
            for c_lat, c_lng, name, pop in grid.get(cell, ()):
                d = km((lat, lng), (c_lat, c_lng))
                score = pop / (d + 3) ** 3
                if d <= CITY_KM and score > best_score:
                    best, best_score = name, score
                if d <= BIG_CITY_KM and pop >= BIG_CITY_POP:
                    big = True
    return best, big


def tidy_tags(s):
    drop = NOISE | {(s["country"] or "").lower(), (s["countrycode"] or "").lower(), (s["state"] or "").lower()}
    out = []
    for t in (s["tags"] or "").lower().split(","):
        t = t.strip()
        if t and t not in drop and not t.startswith("rest-") and t not in out and len(",".join(out + [t])) <= 70:
            out.append(t)
    return ",".join(out[:5])


def build(raw, grid, centres):
    keep, seen = [], set()
    for s in raw:
        url = s["url_resolved"] or s["url"]
        lat, lng = s["geo_lat"], s["geo_long"]
        if (s["hls"] or s["ssl_error"] or s["codec"] not in AUDIO or not url or url in seen
                or lat is None or lng is None or not (-90 <= lat <= 90 and -180 <= lng <= 180)
                or (abs(lat) < 0.01 and abs(lng) < 0.01)):
            continue
        name = clean(re.sub(r"^[^\w(\[]+", "", s["name"] or ""), 80)  # drop leading "-- #" style junk
        if not name:
            continue
        seen.add(url)
        keep.append((s, name, url, (round(lat, 3), round(lng, 3))))
    shared = Counter(key for *_, key in keep)
    places, index, rows = [], {}, []
    for s, name, url, key in keep:
        if key not in index:
            city, big = near(grid, *key)
            coarse = key == (round(key[0], 1), round(key[1], 1))  # e.g. 40.2,-3.7: a region centre, not a street
            centre = centres.get((s["countrycode"] or "").upper())
            at_centre = centre is not None and km(key, centre) < 3
            approx = at_centre or (shared[key] >= SHARED and (coarse or not big))
            index[key] = len(places)
            places.append([key[0], key[1], "" if approx else city, int(approx)])
        rows.append([
            s["stationuuid"], name, index[key], (s["countrycode"] or "").upper(), clean(s["country"], 40),
            clean(s["state"], 40), tidy_tags(s), s["codec"], s["bitrate"] or 0,
            url, clean(s["homepage"], 120), clean(s["favicon"], 160), s["votes"] or 0,
        ])
    return places, rows


def self_check():
    grid = defaultdict(list)
    grid[(12, 77)].append((12.97, 77.59, "Bengaluru", 8_000_000))
    grid[(12, 77)].append((12.99, 77.61, "Suburb", 60_000))
    assert near(grid, 12.98, 77.6) == ("Bengaluru", True)
    assert near(grid, 14.0, 77.6) == ("", False)
    good = {"stationuuid": "a", "name": "-- # Test  FM ", "url_resolved": "https://x/a", "url": "", "geo_lat": 12.98,
            "geo_long": 77.6, "hls": 0, "ssl_error": 0, "codec": "MP3", "countrycode": "in", "country": "India",
            "state": "", "tags": "Pop, Rock,,india,rest-asia,radio,jazz", "bitrate": 128, "homepage": "", "favicon": "", "votes": 3}
    far = [dict(good, stationuuid=f"c{i}", url_resolved=f"https://c/{i}", geo_lat=22.0, geo_long=79.0) for i in range(SHARED)]
    centre = dict(good, stationuuid="nl", url_resolved="https://nl", countrycode="NL", geo_lat=52.1326, geo_long=5.2913)
    places, rows = build([good, dict(good, stationuuid="dup"), dict(good, url_resolved="https://y", hls=1),
                          dict(good, url_resolved="https://z", geo_lat=0, geo_long=0), *far, centre],
                         grid, {"NL": (52.132633, 5.291266)})
    assert len(rows) == 2 + SHARED, rows
    assert rows[0][1] == "Test FM" and rows[0][3] == "IN" and rows[0][6] == "pop,rock,jazz", rows[0]
    assert places == [[12.98, 77.6, "Bengaluru", 0], [22.0, 79.0, "", 1], [52.133, 5.291, "", 1]], places
    assert load_centres("<tr>\n<td>NL</td>\n<td>52.132633</td>\n<td>5.291266</td>\n<td>Netherlands</td>") == {"NL": (52.132633, 5.291266)}


if __name__ == "__main__":
    self_check()
    grid = load_cities(fetch(CITIES))
    centres = load_centres(fetch(CENTRES).decode("utf-8"))
    assert len(centres) > 200, "country centre list changed format"
    raw = json.loads(fetch(API + QUERY))
    places, rows = build(raw, grid, centres)
    data = {"built": datetime.now(timezone.utc).date().isoformat(), "places": places, "s": rows}
    with open("stations.js", "w", encoding="utf-8") as f:
        f.write("window.STATIONS=" + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";\n")
    approx = sum(1 for r in rows if places[r[2]][3])
    print(f"{len(raw)} fetched, {len(rows)} kept, {len(places)} dots, {approx} stations with only a country/region location")
