#!/usr/bin/env python3
"""Personal flight deal tracker.

Scans the cheapest round-trip fares from your home airports (Travelpayouts /
Aviasales data), compares each route to its normal price, and pushes the real
drops to your phone through ntfy. Standard library only, so nothing to install.

  python3 tracker.py               normal run (fetch, detect, notify, save)
  python3 tracker.py --dry-run     fetch and print deals, no notifications
  python3 tracker.py --test-notify send one test push and exit
"""
import datetime as dt
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DOCS = ROOT / "docs"
API = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
CITIES_URL = "https://api.travelpayouts.com/data/en/cities.json"
AIRPORTS_URL = "https://api.travelpayouts.com/data/en/airports.json"
COUNTRIES_URL = "https://api.travelpayouts.com/data/en/countries.json"
AIRLINES_URL = "https://api.travelpayouts.com/data/en/airlines.json"
TOKEN = os.environ.get("TRAVELPAYOUTS_TOKEN", "")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
HISTORY_DAYS = 90
REALERT_DROP = 0.05  # re-alert the same flight only if it drops another 5%
STEAL_PCT = 50       # deals this far under normal get the "Steal" badge
RECENT_MAX = 40      # alerted deals kept so a push still opens after the feed moves on


def page_url():
    """The GitHub Pages address of this repo, so a push can open the app."""
    if os.environ.get("PAGE_URL"):
        return os.environ["PAGE_URL"].rstrip("/") + "/"
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" not in repo:
        return ""
    owner, name = repo.split("/", 1)
    return f"https://{owner.lower()}.github.io/{name}/"


# ---------- small helpers ----------

def load(path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, sort_keys=True))


def get_json(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "personal-deal-tracker"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def api(params):
    """One Travelpayouts call. Returns a list of offers ([] on any error)."""
    q = {**params, "currency": "usd", "market": "us", "token": TOKEN}
    url = API + "?" + urllib.parse.urlencode(q)
    for attempt in range(3):
        try:
            body = get_json(url)
        except urllib.error.HTTPError as e:
            if e.code == 429:  # rate limited: back off and retry
                time.sleep(5 * 2 ** attempt)
                continue
            print(f"  API HTTP {e.code} for {params}", file=sys.stderr)
            return []
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            print(f"  API failed for {params}: {e}", file=sys.stderr)
            time.sleep(2)
            continue
        if not body.get("success"):
            print(f"  API error for {params}: {body.get('error')}", file=sys.stderr)
            return []
        data = body.get("data") or []
        return list(data.values()) if isinstance(data, dict) else data
    return []


def month_list(n, today):
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def nights(dep, ret):
    try:
        return (dt.date.fromisoformat(ret) - dt.date.fromisoformat(dep)).days
    except ValueError:
        return None


# ---------- place names ----------

def place_info():
    """IATA code -> {name, country, lat, lon, tz}, cached in data/places_v3.json."""
    path = DATA / "places_v3.json"
    places = load(path, {})
    if places:
        return places
    try:
        countries = {c.get("code"): c.get("name") for c in get_json(COUNTRIES_URL, 60)}
        for c in get_json(CITIES_URL, 60):
            if not (c.get("code") and c.get("name")):
                continue
            coords = c.get("coordinates") or {}
            places[c["code"]] = {
                "name": c["name"],
                "country": countries.get(c.get("country_code"), ""),
                "lat": coords.get("lat"),
                "lon": coords.get("lon"),
                "tz": c.get("time_zone") or "",
            }
        for a in get_json(AIRPORTS_URL, 60):
            city = places.get(a.get("city_code"))
            if a.get("code") and city:
                places.setdefault(a["code"], {**city, "airport": a.get("name") or ""})
        save(path, places)
        for old in ("places.json", "places_v2.json"):  # older caches
            (DATA / old).unlink(missing_ok=True)
    except Exception as e:  # names are cosmetic; never fail the run over them
        print(f"  could not load place names: {e}", file=sys.stderr)
    return places


def airline_names():
    """IATA airline code -> name, cached in data/airlines.json."""
    path = DATA / "airlines.json"
    names = load(path, {})
    if names:
        return names
    try:
        for a in get_json(AIRLINES_URL, 60):
            name = a.get("name") or (a.get("name_translations") or {}).get("en")
            if a.get("code") and name:
                names[a["code"]] = name
        save(path, names)
    except Exception as e:
        print(f"  could not load airline names: {e}", file=sys.stderr)
    return names


# ---------- offers ----------

def normalize(o, origin_q):
    price = o.get("price") or o.get("value")
    dest = o.get("destination") or o.get("destination_airport")
    if not price or not dest:
        return None
    dep_at = o.get("departure_at") or o.get("depart_date") or ""
    ret_at = o.get("return_at") or o.get("return_date") or ""
    dep, ret = dep_at[:10], ret_at[:10]
    out_stops = o.get("transfers") or o.get("number_of_changes") or 0
    back_stops = o.get("return_transfers") or 0
    origin = o.get("origin") or origin_q
    return {
        "origin": origin,
        "origin_airport": o.get("origin_airport") or origin,
        "dest": dest,
        "dest_airport": o.get("destination_airport") or dest,
        "price": int(round(float(price))),
        "dep": dep,
        "ret": ret,
        "dep_at": dep_at if "T" in dep_at else "",
        "ret_at": ret_at if "T" in ret_at else "",
        "dur_to": o.get("duration_to") or (o.get("duration") if not ret else None),
        "dur_back": o.get("duration_back"),
        "nights": nights(dep, ret) if ret else None,
        "stops": max(out_stops, back_stops),
        "out_stops": out_stops,
        "back_stops": back_stops,
        "airline": o.get("airline") or "",
        "flight_number": str(o.get("flight_number") or ""),
        "link": o.get("link") or "",
    }


def route_key(f):
    return f"{f['origin']}-{f['dest']}-{'rt' if f['ret'] else 'ow'}"


def flight_key(f):
    return f"{route_key(f)}|{f['dep']}|{f['ret']}"


def google_flights(f):
    q = f"Flights from {f['origin_airport']} to {f['dest_airport']} on {f['dep']}"
    q += f" through {f['ret']}" if f["ret"] else " one way"
    if f.get("stops") == 0:
        q += " nonstop"
    if f.get("airline_name"):
        q += f" on {f['airline_name']}"
    return "https://www.google.com/travel/flights?q=" + urllib.parse.quote(q)


def aviasales(f):
    return "https://www.aviasales.com" + f["link"] if f["link"].startswith("/") else ""


def passes_filters(f, cfg):
    if f["price"] > cfg["max_price"] or f["stops"] > cfg["max_stops"]:
        return False
    if not f["ret"]:
        return False  # round trips only
    n = f["nights"]
    if n is None or n < cfg["min_nights"] or n > cfg["max_nights"]:
        return False
    if cfg["only_destinations"] and f["dest"] not in cfg["only_destinations"]:
        return False
    if f["dest"] in cfg["exclude_destinations"]:
        return False
    return True


def scan(cfg, today):
    offers = []
    for origin in cfg["origins"]:
        for month in month_list(cfg["months_ahead"], today):
            rows = api({
                "origin": origin, "departure_at": month, "one_way": "false",
                "sorting": "price", "limit": 1000,
            })
            for o in rows:
                f = normalize(o, origin)
                if f and f["dep"] >= today.isoformat():
                    offers.append(f)
            time.sleep(0.3)
    return offers


# ---------- deal detection ----------

def update_history(history, offers, today):
    cutoff = (today - dt.timedelta(days=HISTORY_DAYS)).isoformat()
    for f in offers:
        history.setdefault(route_key(f), []).append([today.isoformat(), f["price"]])
    for k in list(history):
        rows = [r for r in history[k] if r[0] >= cutoff][-300:]
        if rows:
            history[k] = rows
        else:
            del history[k]


def price_scale(prices, typical):
    """Numbers for the green-to-red price bar: good below `good`, high above `high`."""
    s = sorted(prices)
    q = lambda p: s[min(len(s) - 1, int(p * len(s)))]
    good = round(min(q(0.25), typical * 0.85) / 5) * 5
    high = round(max(q(0.9), typical * 1.3) / 5) * 5
    return {"good": int(good), "high": int(high)}


def find_deals(offers, history, cfg):
    """A deal = at least drop_pct under the route's median price."""
    best = {}
    for f in offers:
        if not passes_filters(f, cfg):
            continue
        prices = [p for _, p in history.get(route_key(f), [])]
        if len(prices) < cfg["min_samples"]:
            continue
        typical = statistics.median(prices)
        off = 1 - f["price"] / typical
        if off < cfg["drop_pct"]:
            continue
        d = {**f, "typical": int(typical), "pct_off": round(off * 100), **price_scale(prices, typical)}
        k = flight_key(f)
        if k not in best or d["price"] < best[k]["price"]:
            best[k] = d
    # keep the single best date pair per route so one sale doesn't spam you
    by_route = {}
    for d in best.values():
        rk = route_key(d)
        if rk not in by_route or d["pct_off"] > by_route[rk]["pct_off"]:
            by_route[rk] = d
    return sorted(by_route.values(), key=lambda d: -d["pct_off"])


def check_watchlist(cfg, watch_state, today):
    results = []
    for w in cfg.get("watchlist", []):
        start, end = w["window_start"], w["window_end"]
        if end < today.isoformat():
            continue
        found = []
        for origin in w.get("origins") or cfg["origins"]:
            rows = api({
                "origin": origin, "destination": w["destination"],
                "departure_at": start[:7], "return_at": end[:7],
                "one_way": "false", "sorting": "price", "limit": 1000,
            })
            for o in rows:
                f = normalize(o, origin)
                if (f and f["ret"] and f["dep"] >= start and f["ret"] <= end
                        and (f["nights"] or 0) >= w.get("min_nights", 1)):
                    found.append(f)
            time.sleep(0.3)
        if not found:
            results.append({"name": w["name"], "best": None})
            continue
        top = min(found, key=lambda f: f["price"])
        state = watch_state.get(w["name"], {})
        low = state.get("lowest")
        target = w.get("target_price")
        alert = False
        if target is not None:
            alert = top["price"] <= target and top["price"] < state.get("last_alert", 10**9)
        elif low is None or top["price"] <= low * (1 - REALERT_DROP):
            alert = low is not None  # first sighting just sets the baseline
        if low is None or top["price"] < low:
            state["lowest"] = top["price"]
        if alert:
            state["last_alert"] = top["price"]
        watch_state[w["name"]] = state
        results.append({"name": w["name"], "best": top, "lowest": state["lowest"],
                        "target": target, "alert": alert})
    return results


# ---------- notifications ----------

def notify(title, message, click, tag="airplane"):
    """Send a push through ntfy. Options go in the URL so titles can hold any character."""
    if not NTFY_TOPIC:
        print(f"[no NTFY_TOPIC] {title}: {message}")
        return
    qs = urllib.parse.urlencode({"title": title, "click": click, "tags": tag, "priority": "high"})
    req = urllib.request.Request(
        f"https://ntfy.sh/{urllib.parse.quote(NTFY_TOPIC)}?{qs}",
        data=message.encode("utf-8"), method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=20).read()
    except Exception as e:
        print(f"  push failed: {e}", file=sys.stderr)


def city(places, code):
    return (places.get(code) or {}).get("name", code)


def deal_id(f):
    return f"{f['origin']}-{f['dest']}-{f['dep']}-{f['ret'] or 'ow'}"


def fmt_time(t):
    return t.strftime("%I:%M %p").lstrip("0")


def fmt_dur(minutes):
    h, m = divmod(int(minutes), 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def leg(start_iso, minutes, arrive_tz, frm, to, stops):
    """One direction of the trip with local depart/arrive times."""
    out = {"from": frm, "to": to, "stops": stops}
    try:
        start = dt.datetime.fromisoformat(start_iso)
    except (TypeError, ValueError):
        return out
    out["date"] = start.strftime("%a, %b ") + str(start.day)
    out["depart"] = fmt_time(start)
    if minutes:
        out["duration"] = fmt_dur(minutes)
        arrive = start + dt.timedelta(minutes=int(minutes))
        try:
            if arrive_tz:
                arrive = arrive.astimezone(ZoneInfo(arrive_tz))
        except Exception:
            pass
        out["arrive"] = fmt_time(arrive)
        out["next_day"] = (arrive.date() - start.date()).days
    return out


def enrich(f, places, airlines=None, dests=None):
    """Add the display fields the app and the push need."""
    p = places.get(f["dest"]) or places.get(f["dest_airport"]) or {}
    home = places.get(f["origin"]) or places.get(f["origin_airport"]) or {}
    info = (dests or {}).get(f["dest"]) or (dests or {}).get(f["dest_airport"]) or {}
    f["id"] = deal_id(f)
    f["dest_name"] = info.get("name") or (p.get("name") or f["dest"]) + (
        f", {p['country']}" if p.get("country") and p.get("country") != "United States" else "")
    f["city"] = p.get("name") or f["dest"]
    f["country"] = p.get("country", "")
    f["blurb"] = info.get("blurb", "")
    f["tag"] = info.get("tag", "airplane")
    f["lat"], f["lon"] = p.get("lat"), p.get("lon")
    f["origin_name"] = city(places, f["origin"])
    f["airline_name"] = (airlines or {}).get(f["airline"], f["airline"])
    f["out"] = leg(f.get("dep_at"), f.get("dur_to"), p.get("tz"),
                   f["origin_airport"], f["dest_airport"], f.get("out_stops", f["stops"]))
    if f["ret"]:
        f["back"] = leg(f.get("ret_at"), f.get("dur_back"), home.get("tz"),
                        f["dest_airport"], f["origin_airport"], f.get("back_stops", f["stops"]))
    f["google"] = google_flights(f)
    f["aviasales"] = aviasales(f)
    if "pct_off" in f:
        f["steal"] = f["pct_off"] >= STEAL_PCT
    return f


def short_dates(dep, ret):
    a, b = dt.date.fromisoformat(dep), dt.date.fromisoformat(ret)
    end = str(b.day) if a.month == b.month else b.strftime("%b ") + str(b.day)
    return a.strftime("%b ") + f"{a.day}\u2013{end}"


def deal_title(d):
    return f"${d['price']} to {d['dest_name']}"


def deal_text(d):
    stops = "nonstop" if d["stops"] == 0 else f"{d['stops']}-stop"
    text = f"{short_dates(d['dep'], d['ret'])} {stops} from {d['origin_airport']}"
    if d.get("typical"):
        text += f", usually ${d['typical']}"
    text += "."
    if d.get("blurb"):
        text += " " + d["blurb"]
    return text


# ---------- main ----------

def main():
    args = set(sys.argv[1:])
    if "--test-notify" in args:
        notify("Deal tracker is connected", "Pushes from your flight tracker will show up here.",
               page_url() or "https://www.google.com/travel/flights")
        return
    if not TOKEN:
        sys.exit("Set the TRAVELPAYOUTS_TOKEN environment variable first.")
    dry = "--dry-run" in args

    cfg = load(ROOT / "config.json", None)
    today = dt.date.today()
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
    places = place_info()
    airlines = airline_names()
    dests = load(ROOT / "destinations.json", {})
    app = page_url()
    history = load(DATA / "history.json", {})
    alerted = load(DATA / "alerted.json", {})
    watch_state = load(DATA / "watch.json", {})
    recent = load(DATA / "recent.json", [])

    offers = scan(cfg, today)
    print(f"{len(offers)} fares fetched")
    update_history(history, offers, today)
    deals = find_deals(offers, history, cfg)
    watch = check_watchlist(cfg, watch_state, today)

    # forget alerts for trips that already departed
    alerted = {k: v for k, v in alerted.items() if k.split("|")[1] >= today.isoformat()}
    recent = [r for r in recent if r["dep"] >= today.isoformat()]

    def open_url(f):
        return f"{app}#deal/{f['id']}" if app else f["google"]

    for d in deals:
        enrich(d, places, airlines, dests)
        d["found_at"] = now
        k = flight_key(d)
        prev = alerted.get(k)
        print(f"DEAL  {deal_title(d)}  {deal_text(d)}")
        if dry or (prev is not None and d["price"] > prev * (1 - REALERT_DROP)):
            continue
        notify(deal_title(d), deal_text(d), open_url(d), d["tag"])
        alerted[k] = d["price"]
        recent = [r for r in recent if r["id"] != d["id"]]
        recent.insert(0, {**d, "alerted_at": now})

    for w in watch:
        b = w.get("best")
        if not b:
            print(f"WATCH {w['name']}: no fares in window yet")
            continue
        enrich(b, places, airlines, dests)
        b["lowest"] = w["lowest"]
        print(f"WATCH {w['name']}: ${b['price']} from {b['origin']} "
              f"{b['dep']} to {b['ret']} (lowest seen ${w['lowest']})")
        if w.get("alert") and not dry:
            notify(f"Price drop: {deal_title(b)}",
                   deal_text(b) + " Lowest price seen for your trip so far.", open_url(b), "chart_with_downwards_trend")

    if dry:
        return
    save(DATA / "history.json", history)
    save(DATA / "alerted.json", alerted)
    save(DATA / "watch.json", watch_state)
    save(DATA / "recent.json", recent[:RECENT_MAX])
    save(DOCS / "deals.json", {
        "updated": now,
        "origins": cfg["origins"],
        "deals": deals,
        "watch": watch,
        "recent": recent[:RECENT_MAX],
    })


if __name__ == "__main__":
    main()
