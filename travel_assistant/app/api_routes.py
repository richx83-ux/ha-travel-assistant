"""API routes for Travel Assistant (places, categories, cruise, commands, etc.)."""
from __future__ import annotations

import asyncio
import math
import urllib.request
import json
import re
import uuid
from datetime import date
from pathlib import Path
from typing import Optional

from fastapi import Request, Form, File, UploadFile, HTTPException
from fastapi.responses import HTMLResponse, Response, FileResponse, JSONResponse

# Injected by register_routes
app = None
templates = None
get_db = None
save_upload = None
get_base = None
redirect = None
geocode_postcode = None
geocode_postcodes_bulk = None
geocode_place_name = None
grok_key = None
load_ui_settings = None
save_ui_settings = None
list_assets = None
seed_category_icons = None
_http_get_json = None
_http_post_json = None
get_locations = None
UPLOAD_DIR = None
ALLOWED_IMAGE_EXT = None


def _place_match_key(name: str) -> str:
    """Normalise a place name for fuzzy matching (drop EH/NT noise, punctuation)."""
    s = (name or "").lower()
    for noise in (
        "english heritage",
        "national trust",
        "historic england",
        "(eh)",
        "- eh",
        " eh",
    ):
        s = s.replace(noise, " ")
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return " ".join(s.split())


def _place_match_score(query: str, candidate: str) -> int:
    q = _place_match_key(query)
    c = _place_match_key(candidate)
    if not q or not c:
        return 0
    if q == c:
        return 100
    if q in c or c in q:
        return 80
    q_tokens = set(q.split())
    c_tokens = set(c.split())
    if len(q_tokens) >= 2 and q_tokens.issubset(c_tokens):
        return 70
    if len(c_tokens) >= 2 and c_tokens.issubset(q_tokens):
        return 65
    overlap = len(q_tokens & c_tokens)
    if overlap >= 2 and overlap / max(len(q_tokens), 1) >= 0.6:
        return 50
    return 0


def _place_card_fields(row) -> dict:
    """Fields the React PlaceCard expects."""
    d = dict(row) if not isinstance(row, dict) else row
    return {
        "id": d["id"],
        "name": d.get("name") or "",
        "city": d.get("city") or "",
        "county": d.get("county") or "",
        "region": d.get("region") or "",
        "postcode": d.get("postcode") or "",
        "latitude": d.get("latitude"),
        "longitude": d.get("longitude"),
        "image_url": d.get("image_url") or "",
        "visit_photo_url": d.get("visit_photo_url") or "",
        "theme_id": d.get("theme_id"),
        "theme_name": d.get("theme_name") or "",
        "primary_color": d.get("primary_color") or "#0d9488",
        "icon_url": d.get("icon_url") or "",
        "default_image_url": d.get("default_image_url") or "",
        "category_type_name": d.get("category_type_name") or "",
        "visited": d.get("visited") or 0,
        "hidden": d.get("hidden") or 0,
    }


async def _load_places_for_match(db) -> list[dict]:
    rows = await (await db.execute(
        """SELECT l.id, l.name, l.city, l.county, l.region, l.postcode, l.latitude, l.longitude,
                  l.image_url, l.visit_photo_url, l.theme_id, l.visited, COALESCE(l.hidden, 0) as hidden,
                  t.name as theme_name, t.primary_color, t.icon_url, t.default_image_url,
                  ct.name as category_type_name, COALESCE(ct.trip_role, '') as trip_role
           FROM locations l
           JOIN themes t ON t.id = l.theme_id
           LEFT JOIN category_types ct ON ct.id = t.category_type_id"""
    )).fetchall()
    return [dict(r) for r in rows]


def _haversine_miles(lat1, lon1, lat2, lon2) -> float:
    r = 3958.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _is_english_heritage_theme(name: str) -> bool:
    return "english heritage" in (name or "").lower()


def _trip_day_count(start_date: str, end_date: str) -> int:
    try:
        s = date.fromisoformat(str(start_date or "")[:10])
        e = date.fromisoformat(str(end_date or "")[:10])
    except Exception:
        return 1
    return max(1, (e - s).days + 1)


def _visit_days_for_trip(start_date: str, end_date: str) -> list[int]:
    """All calendar days of the trip (day 1 included — travel from home can visit en route)."""
    n = _trip_day_count(start_date, end_date)
    return list(range(1, n + 1))


async def _hotel_coords(hotel: dict, catalogue: list[dict]):
    """Lat/lon for the hotel from match, catalogue, or geocoding."""
    for src in (hotel.get("matched_place") or {}, hotel):
        try:
            lat = src.get("latitude")
            lon = src.get("longitude")
            if lat is not None and lon is not None and lat != "" and lon != "":
                return float(lat), float(lon)
        except (TypeError, ValueError):
            pass
    lid = hotel.get("location_id")
    if lid:
        row = next((c for c in catalogue if c.get("id") == lid), None)
        if row is not None:
            try:
                if row.get("latitude") is not None and row.get("longitude") is not None:
                    return float(row["latitude"]), float(row["longitude"])
            except (TypeError, ValueError):
                pass
    pc = (hotel.get("postcode") or "").strip()
    if pc and geocode_postcode:
        geo = await geocode_postcode(pc) or {}
        if geo.get("latitude") is not None and geo.get("longitude") is not None:
            return float(geo["latitude"]), float(geo["longitude"])
    q = ", ".join(x for x in [hotel.get("name"), hotel.get("city")] if x)
    if q and geocode_place_name:
        geo = await geocode_place_name(q) or {}
        if geo.get("latitude") is not None and geo.get("longitude") is not None:
            return float(geo["latitude"]), float(geo["longitude"])
    return None, None


async def _add_nearby_english_heritage(
    places: list[dict],
    trip: dict,
    catalogue: list[dict],
    request_text: str,
    radius_miles: float = 50.0,
) -> tuple[list[dict], dict | None]:
    """
    When the user asks for English Heritage nearby, drop Grok's invented EH
    suggestions and return map sites for the user to pick from (not auto-added).
    Visited places are hidden from the map.
    """
    if not re.search(r"english\s*heritage|heritage\s+sites?", request_text or "", re.I):
        return places, None
    hotels = [p for p in places if p.get("is_accommodation")]
    if not hotels:
        return places, None
    hlat, hlon = await _hotel_coords(hotels[0], catalogue)
    if hlat is None or hlon is None:
        return places, None

    # Stash coords on the hotel so the preview map can centre on it
    hotels[0]["latitude"] = hlat
    hotels[0]["longitude"] = hlon
    if isinstance(hotels[0].get("matched_place"), dict):
        hotels[0]["matched_place"] = {
            **hotels[0]["matched_place"],
            "latitude": hlat,
            "longitude": hlon,
            "is_accommodation": True,
        }

    # Keep hotel + non-EH places only — EH sites are chosen from the map
    kept = []
    for p in places:
        if p.get("is_accommodation"):
            kept.append(p)
            continue
        theme = ((p.get("matched_place") or {}).get("theme_name") or p.get("category") or "").lower()
        if _is_english_heritage_theme(theme):
            continue
        kept.append(p)

    nearby = []
    for row in catalogue:
        if not _is_english_heritage_theme(row.get("theme_name") or ""):
            continue
        # Hide places already visited
        if row.get("visited"):
            continue
        try:
            lat = float(row["latitude"]) if row.get("latitude") is not None else None
            lon = float(row["longitude"]) if row.get("longitude") is not None else None
        except (TypeError, ValueError):
            lat = lon = None
        if lat is None or lon is None:
            continue
        miles = _haversine_miles(hlat, hlon, lat, lon)
        if miles <= radius_miles:
            nearby.append((miles, row))
    nearby.sort(key=lambda x: x[0])

    visit_days = _visit_days_for_trip(trip.get("start_date") or "", trip.get("end_date") or "")
    sites_for_map = []
    for miles, row in nearby:
        card = _place_card_fields(row)
        card["miles_from_hotel"] = round(miles, 1)
        card["is_accommodation"] = False
        sites_for_map.append(card)

    map_info = {
        "hotel": {
            "name": hotels[0].get("name") or "Hotel",
            "latitude": hlat,
            "longitude": hlon,
            "is_accommodation": True,
            "matched_place": hotels[0].get("matched_place"),
        },
        "radii_miles": [25, 50],
        "visit_days": visit_days,
        "sites": sites_for_map,
    }
    return kept, map_info


def _trip_night_days(start_date: str, end_date: str) -> list[int]:
    """Night stop day numbers for a trip: 1..n-1 (final day has no overnight)."""
    try:
        s = date.fromisoformat(str(start_date or "")[:10])
        e = date.fromisoformat(str(end_date or "")[:10])
    except Exception:
        return [1]
    n_days = (e - s).days + 1
    if n_days < 2:
        return []
    return list(range(1, n_days))


def _hotel_key(place: dict) -> str:
    if place.get("location_id"):
        return "id:" + str(place["location_id"])
    return "name:" + _place_match_key(place.get("name") or "")


def _assign_hotel_nights(places: list[dict], start_date: str, end_date: str) -> list[dict]:
    """
    One distinct hotel for the trip → keep a single place row and assign it to every night.
    Several hotels → keep one row per hotel with the nights Grok/the user already set.
    """
    night_days = _trip_night_days(start_date, end_date)
    hotels = [p for p in places if p.get("is_accommodation")]
    others = [p for p in places if not p.get("is_accommodation")]
    if not hotels:
        return places

    grouped: dict[str, list[dict]] = {}
    order: list[str] = []
    for h in hotels:
        key = _hotel_key(h)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(h)

    hotels_out = []
    if len(order) == 1 and night_days:
        base = dict(grouped[order[0]][0])
        base["day_number"] = night_days[0]
        base["day_numbers"] = list(night_days)
        hotels_out.append(base)
    else:
        for key in order:
            items = grouped[key]
            base = dict(items[0])
            days = sorted({
                int(x.get("day_number") or 1)
                for x in items
                if int(x.get("day_number") or 1) >= 1
            })
            if not days:
                days = [1]
            # If this is the only hotel and we somehow missed night expansion above
            if len(order) == 1 and night_days:
                days = list(night_days)
            base["day_number"] = days[0]
            base["day_numbers"] = days
            hotels_out.append(base)

    return others + hotels_out


def _name_looks_like_hotel(name: str) -> bool:
    """True when the place name itself says hotel / inn / B&B etc."""
    n = (name or "").lower()
    return any(token in n for token in (
        "hotel", " inn", "inn ", "motel", "b&b", "bed and breakfast", "guest house", "guesthouse",
    )) or n.endswith(" inn")


def _place_is_cruise(row: dict) -> bool:
    t = ((row.get("category_type_name") or "") + " " + (row.get("theme_name") or "")).lower()
    return "cruise" in t


def _place_is_hotel_theme(row: dict) -> bool:
    t = ((row.get("category_type_name") or "") + " " + (row.get("theme_name") or "")).lower()
    role = (row.get("trip_role") or "").lower()
    return (
        role == "overnight"
        or "hotel" in t
        or "accommodation" in t
        or "overnight" in t
    )


def _best_place_match(query: str, catalogue: list[dict], *, prefer_hotel: bool = False) -> dict | None:
    """Return the best matching place card, or None."""
    best = None
    best_score = 0
    q = (query or "").strip()
    if not q:
        return None
    want_hotel = prefer_hotel or _name_looks_like_hotel(q)
    for row in catalogue:
        # A name with "hotel" must not match a cruise ship
        if want_hotel and _place_is_cruise(row):
            continue
        score = _place_match_score(q, row.get("name") or "")
        if score < 50:
            continue
        theme = (row.get("theme_name") or "").lower()
        bonus = 0
        if "heritage" in theme or "english" in theme:
            bonus += 2
        if want_hotel and _place_is_hotel_theme(row):
            bonus += 15
        elif want_hotel and not _place_is_hotel_theme(row):
            # Soft penalty: only keep if the name match is very strong
            if score < 100:
                continue
            bonus -= 10
        total = score + bonus
        if total > best_score:
            best_score = total
            best = row
    return _place_card_fields(best) if best else None


def _extract_page_images(html: str, website: str) -> list[str]:
    """Pull candidate picture URLs from a page (og:image first), same as Add from link."""
    import urllib.parse

    images: list[str] = []
    text = html or ""
    for src in re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', text, re.I):
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/") and website:
            src = urllib.parse.urljoin(website, src)
        if (
            src.startswith("http")
            and src not in images
            and not any(x in src.lower() for x in ("logo", "icon", "sprite", "pixel", "1x1"))
        ):
            images.append(src)
        if len(images) >= 10:
            break
    og = re.search(
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)',
        text,
        re.I,
    )
    if og:
        src = og.group(1)
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/") and website:
            src = urllib.parse.urljoin(website, src)
        if src.startswith("http") and src not in images:
            images.insert(0, src)
    return images[:10]


def _fetch_page_html(url: str, timeout: float = 15.0) -> tuple[str, str]:
    """Fetch a page; return (html_text, final_url). Empty on failure."""
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; TravelAssistant/1.0)"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final = resp.geturl() or url
            text = resp.read().decode("utf-8", "ignore")
            return text, final
    except Exception:
        return "", url or ""


async def _wikipedia_place_info(name: str) -> dict:
    """Best-effort description + thumbnail from Wikipedia."""
    import urllib.parse

    info = {"description": "", "image_url": ""}
    if not name or not _http_get_json:
        return info
    try:
        q = urllib.parse.quote(name)
        data = await asyncio.to_thread(
            _http_get_json,
            f"https://en.wikipedia.org/api/rest_v1/page/summary/{q}",
        )
        if isinstance(data, dict) and data.get("title"):
            info["description"] = (data.get("extract") or "")[:400]
            thumb = (data.get("thumbnail") or {}).get("source") or (data.get("originalimage") or {}).get("source")
            if thumb:
                info["image_url"] = thumb
        if not info["description"]:
            found = await asyncio.to_thread(
                _http_get_json,
                f"https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch={q}&format=json&srlimit=1",
            )
            hits = ((found or {}).get("query") or {}).get("search") or []
            if hits:
                title = urllib.parse.quote(hits[0]["title"].replace(" ", "_"))
                page = await asyncio.to_thread(
                    _http_get_json,
                    f"https://en.wikipedia.org/api/rest_v1/page/summary/{title}",
                )
                if isinstance(page, dict):
                    info["description"] = (page.get("extract") or "")[:400]
                    thumb = (page.get("thumbnail") or {}).get("source")
                    if thumb:
                        info["image_url"] = thumb
    except Exception:
        pass
    return info


async def _grok_identify_place(name: str, city: str = "", postcode: str = "") -> dict:
    """Ask Grok for website + short notes + address bits for a named place (hotel etc.)."""
    key = grok_key() if callable(grok_key) else None
    if not key or not (name or "").strip():
        return {}
    hint = ", ".join(x for x in [name, city, postcode] if x)
    prompt = (
        "Identify this place for a travel app. Prefer the official website. "
        "Reply with JSON only, no markdown: "
        '{"name":"","postcode":"","city":"","address":"","website":"","notes":""}. '
        "notes should be 1-2 short sentences. Place: " + hint
    )
    try:
        payload = json.dumps({
            "model": "grok-4.7",
            "reasoning_effort": "low",
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": prompt}],
        }).encode()

        def _call():
            req = urllib.request.Request(
                "https://api.x.ai/v1/chat/completions",
                data=payload,
                headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=40) as resp:
                return json.loads(resp.read().decode())

        data = await asyncio.to_thread(_call)
        content_text = data["choices"][0]["message"]["content"]
        jm = re.search(r"\{.*\}", content_text, re.S)
        if not jm:
            return {}
        info = json.loads(jm.group(0))
        if not isinstance(info, dict):
            return {}
        return {
            "name": (info.get("name") or "").strip(),
            "postcode": (info.get("postcode") or "").strip(),
            "city": (info.get("city") or "").strip(),
            "address": (info.get("address") or "").strip(),
            "website": (info.get("website") or info.get("url") or "").strip(),
            "notes": (info.get("notes") or "").strip(),
        }
    except Exception:
        return {}


async def _lookup_place_like_from_link(
    name: str,
    *,
    city: str = "",
    postcode: str = "",
    url: str = "",
) -> dict:
    """
    Same enrichment as Add from link, but starting from a place name when needed:
    resolve a website (via Grok), scrape notes/pictures, Wikipedia as fallback.
    """
    out = {
        "url": (url or "").strip(),
        "notes": "",
        "postcode": (postcode or "").strip(),
        "city": (city or "").strip(),
        "address": "",
        "image_url": "",
        "images": [],
    }
    if not (name or "").strip() and not out["url"]:
        return out

    identified = {}
    if not out["url"] or not out["postcode"] or not out["city"]:
        identified = await _grok_identify_place(name, out["city"], out["postcode"])
        if identified.get("website") and not out["url"]:
            out["url"] = identified["website"]
        if identified.get("postcode") and not out["postcode"]:
            out["postcode"] = identified["postcode"]
        if identified.get("city") and not out["city"]:
            out["city"] = identified["city"]
        if identified.get("address"):
            out["address"] = identified["address"]
        if identified.get("notes"):
            out["notes"] = identified["notes"]

    html = ""
    if out["url"]:
        html, final = await asyncio.to_thread(_fetch_page_html, out["url"])
        if final:
            out["url"] = final
        if html:
            out["images"] = _extract_page_images(html, out["url"])
            if out["images"]:
                out["image_url"] = out["images"][0]
            if not out["notes"]:
                # Prefer og:description / meta description when Grok gave nothing
                m = re.search(
                    r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)',
                    html,
                    re.I,
                )
                if not m:
                    m = re.search(
                        r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)',
                        html,
                        re.I,
                    )
                if m:
                    out["notes"] = re.sub(r"\s+", " ", m.group(1)).strip()[:400]

    if not out["image_url"] or not out["notes"]:
        wiki = await _wikipedia_place_info(name)
        if wiki.get("description") and not out["notes"]:
            out["notes"] = wiki["description"]
        if wiki.get("image_url") and not out["image_url"]:
            out["image_url"] = wiki["image_url"]
            if wiki["image_url"] not in out["images"]:
                out["images"].insert(0, wiki["image_url"])

    return out


def register_routes(_app, _templates, deps: dict):
    global app, templates, get_db, save_upload, get_base, redirect
    global geocode_postcode, geocode_postcodes_bulk, geocode_place_name
    global grok_key, load_ui_settings, save_ui_settings, list_assets, seed_category_icons
    global _http_get_json, _http_post_json, get_locations, UPLOAD_DIR, ALLOWED_IMAGE_EXT
    app = _app
    templates = _templates
    get_db = deps["get_db"]
    save_upload = deps.get("save_upload")
    get_base = deps.get("get_base")
    redirect = deps.get("redirect")
    geocode_postcode = deps.get("geocode_postcode")
    geocode_postcodes_bulk = deps.get("geocode_postcodes_bulk")
    geocode_place_name = deps.get("geocode_place_name")
    grok_key = deps.get("grok_key")
    load_ui_settings = deps.get("load_ui_settings")
    save_ui_settings = deps.get("save_ui_settings")
    list_assets = deps.get("list_assets")
    seed_category_icons = deps.get("seed_category_icons")
    _http_get_json = deps.get("_http_get_json")
    _http_post_json = deps.get("_http_post_json")
    get_locations = deps.get("get_locations")
    UPLOAD_DIR = deps.get("UPLOAD_DIR")
    ALLOWED_IMAGE_EXT = deps.get("ALLOWED_IMAGE_EXT") or set()

    @app.post("/api/trips/{trip_id}/totals")
    async def api_trip_totals(trip_id: int, request: Request):
        body = await request.json()
        async with get_db() as db:
            await db.execute(
                "UPDATE trips SET summary_miles = ?, summary_travel_hrs = ?, summary_visit_hrs = ? WHERE id = ?",
                (body.get("miles"), body.get("travel_hrs"), body.get("visit_hrs"), trip_id),
            )
            await db.commit()
        return {"ok": True}


    async def _compute_trip_totals(db, trip_id: int) -> dict:
        """Same totals the summary shows: full route including start and finish."""
        from datetime import date as _date, timedelta
        trip = await (await db.execute("SELECT * FROM trips WHERE id = ?", (trip_id,))).fetchone()
        if not trip:
            return {}
        trip = dict(trip)
        stops = [dict(r) for r in await (await db.execute(
            """SELECT s.day_number, s.is_hotel, s.location_id, l.latitude, l.longitude, l.visit_duration_mins
               FROM trip_stops s LEFT JOIN locations l ON l.id = s.location_id
               WHERE s.trip_id = ? ORDER BY s.day_number, s.sort_order, s.id""",
            (trip_id,),
        )).fetchall()]
        async def loc(pid):
            if not pid:
                return None
            row = await (await db.execute("SELECT latitude, longitude, visit_duration_mins FROM locations WHERE id = ?", (pid,))).fetchone()
            return dict(row) if row else None
        start_loc = await loc(trip.get("start_place_id"))
        finish_loc = await loc(trip.get("finish_place_id"))
        n = 1
        if trip.get("start_date") and trip.get("end_date"):
            try:
                n = max(1, (_date.fromisoformat(str(trip["end_date"])[:10]) - _date.fromisoformat(str(trip["start_date"])[:10])).days + 1)
            except Exception:
                n = 1
        cruise_days = {}
        if trip.get("cruise_id"):
            for r in await (await db.execute("SELECT date, lat, lon FROM cruise_days WHERE cruise_id = ?", (trip["cruise_id"],))).fetchall():
                cruise_days[r["date"]] = r
        miles = travel_min = visit_min = 0
        from trips_routes import osrm_leg_times
        for d in range(1, n + 1):
            day_stops = [s for s in stops if (s["day_number"] or 1) == d]
            activities = [s for s in day_stops if not s["is_hotel"]]
            dest = next((s for s in day_stops if s["is_hotel"]), None)
            prev = next((s for s in reversed([s for s in stops if (s["day_number"] or 1) == d - 1]) if s["is_hotel"]), None)
            seq = []
            if d == 1:
                seq.append(start_loc)
            elif trip.get("trip_type") == "cruise" and trip.get("start_date"):
                on = (_date.fromisoformat(str(trip["start_date"])[:10]) + timedelta(days=d - 1)).isoformat()
                cd = cruise_days.get(on)
                if cd and cd["lat"] is not None:
                    seq.append({"latitude": cd["lat"], "longitude": cd["lon"], "visit_duration_mins": 0})
                else:
                    seq.append(prev)
            else:
                seq.append(prev)
            seq.extend(activities)
            seq.append(dest)
            if d == n:
                seq.append(finish_loc)
            seq = [p for p in seq if p and p.get("latitude") is not None]
            if len(seq) >= 2:
                coords = [(p["latitude"], p["longitude"]) for p in seq]
                legs = await osrm_leg_times(coords)
                for leg in legs:
                    miles += (leg.get("distance_m") or 0) / 1609.344
                    travel_min += (leg.get("duration_secs") or 0) / 60
            for i, p in enumerate(seq):
                if i == 0:
                    continue
                visit_min += p.get("visit_duration_mins") or (0 if p.get("is_hotel") else 45)
        return {"miles": round(miles, 1), "travel_hrs": round(travel_min / 60, 1), "visit_hrs": round(visit_min / 60, 1)}

    @app.get("/api/trips")
    async def api_trips(request: Request):
        """JSON list of trips for the React UI."""
        async with get_db() as db:
            cursor = await db.execute("SELECT * FROM trips ORDER BY start_date DESC, name")
            trips = [dict(r) for r in await cursor.fetchall()]
            for t in trips:
                c = await db.execute("SELECT COUNT(*) as c FROM trip_stops WHERE trip_id = ?", (t["id"],))
                t["stop_count"] = (await c.fetchone())["c"] or 0
                active_day = t.get("active_day") or 1
                # Count done: explicitly completed/skipped, or on a day already finished
                done = await db.execute(
                    """SELECT COUNT(*) as c FROM trip_stops WHERE trip_id = ?
                       AND (completed_at IS NOT NULL OR skipped = 1 OR day_number < ?)""",
                    (t["id"], active_day),
                )
                t["done_count"] = (await done.fetchone())["c"] or 0
                days = await db.execute("SELECT COUNT(DISTINCT day_number) as c FROM trip_stops WHERE trip_id = ?", (t["id"],))
                t["total_days"] = (await days.fetchone())["c"] or 1
                t["active_day"] = active_day
                total = t["stop_count"] or 1
                t["progress"] = round(100 * t["done_count"] / total)
                skipped = await db.execute("SELECT COUNT(*) as c FROM trip_stops WHERE trip_id = ? AND skipped = 1", (t["id"],))
                t["skipped_count"] = (await skipped.fetchone())["c"] or 0
                # Count places on this trip that are actually visited
                completed = await db.execute(
                    """SELECT COUNT(*) as c FROM trip_stops s
                       JOIN locations l ON l.id = s.location_id
                       WHERE s.trip_id = ? AND l.visited = 1""",
                    (t["id"],),
                )
                t["completed_count"] = (await completed.fetchone())["c"] or 0
                totals = await db.execute(
                    "SELECT COALESCE(SUM(travel_from_prev_secs),0) as secs, COALESCE(SUM(distance_from_prev_m),0) as metres FROM trip_stops WHERE trip_id = ?",
                    (t["id"],),
                )
                row = await totals.fetchone()
                t["total_drive_secs"] = row["secs"] or 0
                t["total_miles"] = t.get("summary_miles") if t.get("summary_miles") else round((row["metres"] or 0) / 1609.344, 1)
                if t.get("summary_travel_hrs") is not None:
                    t["total_drive_secs"] = t["summary_travel_hrs"] * 3600
                visit = await db.execute(
                    """SELECT COALESCE(SUM(l.visit_duration_mins),0) as mins
                       FROM trip_stops s LEFT JOIN locations l ON l.id = s.location_id
                       WHERE s.trip_id = ? AND COALESCE(s.is_hotel,0) = 0""",
                    (t["id"],),
                )
                t["total_visit_mins"] = (t["summary_visit_hrs"] * 60) if t.get("summary_visit_hrs") else ((await visit.fetchone())["mins"] or 0)
                if t.get("start_date") and t.get("end_date"):
                    from datetime import date as _date
                    try:
                        a = _date.fromisoformat(str(t["start_date"])[:10])
                        b = _date.fromisoformat(str(t["end_date"])[:10])
                        t["n_days"] = max(1, (b - a).days + 1)
                    except Exception:
                        t["n_days"] = t["total_days"]
                else:
                    t["n_days"] = t["total_days"]
            await db.commit()
        return {"trips": trips}




    from fastapi.responses import Response
    import asyncio


    @app.post("/api/upload")
    async def api_upload(request: Request, file: UploadFile = File(...)):
        """Save an image and return its URL. Used by the shared uploader."""
        url = await save_upload(file)
        return {"ok": True, "url": url}


    @app.get("/api/library")
    async def api_library(request: Request):
        """Images with a count of where each is used."""
        async with get_db() as db:
            usage = {}
            def add(url, where):
                if not url:
                    return
                usage.setdefault(url, []).append(where)
            for row in await (await db.execute("SELECT id, name, image_url, visit_photo_url FROM locations")).fetchall():
                add(row["image_url"], f"place:{row['name']}")
                add(row["visit_photo_url"], f"visit:{row['name']}")
            for row in await (await db.execute("SELECT id, name, icon_url, default_image_url FROM themes")).fetchall():
                add(row["icon_url"], f"icon:{row['name']}")
                add(row["default_image_url"], f"default:{row['name']}")
            for row in await (await db.execute("SELECT id, name, image_url FROM trips")).fetchall():
                add(row["image_url"], f"trip:{row['name']}")
        files = list_assets()
        known = {f["url"] for f in files}
        items = []
        for f in files:
            used = usage.get(f["url"], [])
            # An image is an icon when it is only ever used as a category icon, or
            # it is an unused seeded/vector icon. Anything else is a picture.
            used_other = [u for u in used if not u.startswith("icon:")]
            lower = f["name"].lower()
            is_icon_file = lower.startswith("icon-") or lower.endswith(".svg")
            kind = "icon" if (not used_other and (used or is_icon_file)) else "picture"
            items.append({"name": f["name"], "url": f["url"], "count": len(used), "used_by": used, "built_in": False, "kind": kind})
        return JSONResponse({"images": items}, headers={"Cache-Control": "no-store"})

    @app.post("/api/library/delete")
    async def api_library_delete(request: Request):
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Could not read the delete request")
        url = (body.get("url") or "") if isinstance(body, dict) else ""
        name = url.rsplit("/", 1)[-1]
        if not name or "/" in name or name.startswith("."):
            raise HTTPException(status_code=400, detail=f"Invalid image name: {url or '(empty)'}")
        if UPLOAD_DIR is None:
            raise HTTPException(status_code=500, detail="Upload folder is not configured")
        path = UPLOAD_DIR / name
        if ALLOWED_IMAGE_EXT and path.suffix.lower() not in ALLOWED_IMAGE_EXT:
            raise HTTPException(status_code=400, detail=f"Unsupported image type: {path.suffix}")
        if not path.exists():
            # Already gone (e.g. deleted in another tab): nothing left to do
            return {"ok": True, "removed": False}
        if not path.is_file():
            raise HTTPException(status_code=400, detail=f"{name} is not a file")
        try:
            path.unlink()
        except OSError as e:
            raise HTTPException(status_code=500, detail=f"Could not delete {name}: {e.strerror or e}")
        return {"ok": True, "removed": True}

    @app.post("/api/library/replace")
    async def api_library_replace(request: Request):
        body = await request.json()
        old = body.get("old") or ""
        new = body.get("new") or ""
        if not old or not new:
            raise HTTPException(status_code=400, detail="Need old and new")
        async with get_db() as db:
            for table, cols in (("locations", ("image_url", "visit_photo_url")), ("themes", ("icon_url", "default_image_url")), ("trips", ("image_url",))):
                for col in cols:
                    await db.execute(f"UPDATE {table} SET {col} = ? WHERE {col} = ?", (new, old))
            await db.commit()
        return {"ok": True}

    @app.get("/api/uploads")
    async def api_uploads(request: Request):
        built_in = [
            {"name": "House", "url": "/static/react/house-icon.png"},
        ]
        return {"uploads": built_in + list_assets()}

    @app.get("/api/categories")
    async def api_categories(request: Request):
        async with get_db() as db:
            cursor = await db.execute(
                """SELECT t.*, ct.name as category_type_name, COALESCE(ct.hide_visit_status, 0) as hide_visit_status, COALESCE(ct.hide_visit_status, 0) as hide_visit_status
                   FROM themes t
                   LEFT JOIN category_types ct ON ct.id = t.category_type_id
                   WHERE lower(t.name) != 'home'
                   ORDER BY t.name"""
            )
            cats = [dict(r) for r in await cursor.fetchall()]
            for c in cats:
                counts = await db.execute(
                    "SELECT COUNT(*) as total, SUM(CASE WHEN visited = 1 THEN 1 ELSE 0 END) as visited FROM locations WHERE theme_id = ?",
                    (c["id"],),
                )
                row = await counts.fetchone()
                c["total"] = row["total"] or 0
                c["visited"] = row["visited"] or 0
                c["percentage"] = round(100 * c["visited"] / c["total"]) if c["total"] else 0
            return {"categories": cats}

    @app.get("/api/categories/{category_id}")
    async def api_category_detail(request: Request, category_id: int):
        async with get_db() as db:
            cursor = await db.execute(
                """SELECT t.*, ct.name as category_type_name, COALESCE(ct.hide_visit_status, 0) as hide_visit_status
                   FROM themes t
                   LEFT JOIN category_types ct ON ct.id = t.category_type_id
                   WHERE t.id = ?""",
                (category_id,),
            )
            row = await cursor.fetchone()
            if not row:
                raise HTTPException(status_code=404)
            c = dict(row)
            counts = await db.execute(
                "SELECT COUNT(*) as total, SUM(CASE WHEN visited = 1 THEN 1 ELSE 0 END) as visited FROM locations WHERE theme_id = ?",
                (category_id,),
            )
            r = await counts.fetchone()
            c["total"] = r["total"] or 0
            c["visited"] = r["visited"] or 0
            c["percentage"] = round(100 * c["visited"] / c["total"]) if c["total"] else 0
            return c


    @app.post("/api/command")
    async def api_command(request: Request):
        """Turn a natural language request into a plan the user can preview and edit."""
        import json as _json
        import re as _re
        body = await request.json()
        text = (body.get("text") or "").strip()
        if not text:
            raise HTTPException(status_code=400, detail="Type a request")
        key = grok_key()
        if not key:
            raise HTTPException(status_code=400, detail="Add your xAI API key in Settings → xAI API key or the add-on configuration")
        async with get_db() as db:
            cats = [dict(r) for r in await (await db.execute("SELECT id, name FROM themes ORDER BY name")).fetchall()]
            hotel_themes = [
                dict(r) for r in await (await db.execute(
                    """SELECT t.id, t.name FROM themes t
                       LEFT JOIN category_types ct ON ct.id = t.category_type_id
                       WHERE lower(ct.trip_role) = 'overnight'
                          OR lower(t.name) IN ('hotels', 'hotel', 'accommodation')
                       ORDER BY t.name"""
                )).fetchall()
            ]
        cat_names = [c["name"] for c in cats]
        activities_name = next((n for n in cat_names if n.lower() == "activities"), "Activities")
        hotel_name = (hotel_themes[0]["name"] if hotel_themes else "Hotels")
        prompt = (
            "You plan trips for a travel app. Today is " + date.today().isoformat() + ". "
            "Reply with JSON only, no markdown: "
            '{"trip":{"name":"","start_date":"YYYY-MM-DD","end_date":"YYYY-MM-DD","notes":""},'
            '"places":[{"name":"","postcode":"","city":"","category":"","is_accommodation":false,"day_number":1,"notes":""}]}. '
            "Rules: "
            "1) Dates must be real ISO dates. Infer year from today when the user omits it. "
            "2) day_number is 1-based from the trip start_date. "
            "3) Hotels and other overnight stays: is_accommodation true, category \"" + hotel_name + "\". "
            "List each distinct hotel once (do not repeat the same hotel for each night); "
            "the app will assign a single hotel to every night of the stay. "
            "4) Places to visit / activities: is_accommodation false, category \"" + activities_name + "\" "
            "unless the user clearly names another of the available categories. "
            "5) Use UK postcodes when you know them; otherwise leave postcode blank and fill city. "
            "6) Include every hotel the user mentioned. "
            "7) If the user asks for English Heritage (or heritage sites) nearby, do NOT invent or list "
            "those sites — the app shows them on a map for the user to pick from. "
            "Categories available: " + (", ".join(cat_names) if cat_names else activities_name + ", " + hotel_name) + ". "
            "Request: " + text
        )
        try:
            payload = _json.dumps({
                "model": "grok-4.7",
                "reasoning_effort": "low",
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": "Reply with one JSON object only. No markdown. Keep places to what the user asked for."},
                    {"role": "user", "content": prompt},
                ],
            }).encode()

            def _call():
                req = urllib.request.Request(
                    "https://api.x.ai/v1/chat/completions",
                    data=payload,
                    headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                )
                # Trip plans can take a while; match the packing-plan timeout
                with urllib.request.urlopen(req, timeout=120) as resp:
                    return _json.loads(resp.read().decode())

            data = await asyncio.to_thread(_call)
            content_text = data["choices"][0]["message"]["content"]
            jm = _re.search(r"\{.*\}", content_text, _re.S)
            plan = _json.loads(jm.group(0)) if jm else {}
        except urllib.error.HTTPError as e:
            err = e.read().decode("utf-8", "ignore")[:300]
            raise HTTPException(status_code=400, detail="Grok call failed: " + str(e) + " " + err)
        except TimeoutError as e:
            raise HTTPException(status_code=504, detail="Grok took too long to reply. Try again, or shorten the description.")
        except Exception as e:
            msg = str(e)
            if "timed out" in msg.lower() or "timeout" in msg.lower():
                raise HTTPException(status_code=504, detail="Grok took too long to reply. Try again, or shorten the description.")
            raise HTTPException(status_code=400, detail="Grok call failed: " + msg)

        # Normalise defaults so the preview UI has stable fields
        trip = plan.get("trip") if isinstance(plan.get("trip"), dict) else {}
        places_in = plan.get("places") if isinstance(plan.get("places"), list) else []
        norm_places = []
        for p in places_in:
            if not isinstance(p, dict):
                continue
            name = (p.get("name") or "").strip()
            if not name:
                continue
            is_hotel = bool(p.get("is_accommodation")) or _name_looks_like_hotel(name)
            category = (p.get("category") or "").strip()
            if is_hotel:
                # Name contains hotel / inn etc. — never leave these as cruise ship or Activities
                category = hotel_name
            elif not category:
                category = activities_name
            elif category.lower() == hotel_name.lower():
                # Non-hotel places should not land in Hotels by accident
                category = activities_name
            try:
                day_number = int(p.get("day_number") or 1)
            except (TypeError, ValueError):
                day_number = 1
            if day_number < 1:
                day_number = 1
            norm_places.append({
                "name": name,
                "postcode": (p.get("postcode") or "").strip(),
                "city": (p.get("city") or "").strip(),
                "category": category,
                "is_accommodation": is_hotel,
                "day_number": day_number,
                "notes": (p.get("notes") or "").strip(),
            })
        # Match each suggested place against the user's library (e.g. English Heritage)
        async with get_db() as db:
            catalogue = await _load_places_for_match(db)
        for p in norm_places:
            matched = _best_place_match(p["name"], catalogue, prefer_hotel=bool(p.get("is_accommodation")))
            if matched:
                p["location_id"] = matched["id"]
                p["matched_place"] = matched
                # Prefer the saved category when we already know the place,
                # but keep hotel names in the hotel category even if Grok/match drifted
                if p.get("is_accommodation"):
                    p["category"] = hotel_name
                elif matched.get("theme_name"):
                    p["category"] = matched["theme_name"]
                if not p.get("city") and matched.get("city"):
                    p["city"] = matched["city"]
                if not p.get("postcode") and matched.get("postcode"):
                    p["postcode"] = matched["postcode"]
            else:
                p["location_id"] = None
                p["matched_place"] = None
                if p.get("is_accommodation"):
                    p["category"] = hotel_name

        trip_out = {
            "name": (trip.get("name") or "").strip() or "New trip",
            "start_date": (trip.get("start_date") or "").strip()[:10],
            "end_date": (trip.get("end_date") or "").strip()[:10],
            "notes": (trip.get("notes") or "").strip(),
        }
        # One hotel for a multi-night stay → one place, assigned to every night
        norm_places = _assign_hotel_nights(norm_places, trip_out["start_date"], trip_out["end_date"])
        # English Heritage nearby → every EH place within 50 miles of the hotel
        norm_places, nearby_map = await _add_nearby_english_heritage(norm_places, trip_out, catalogue, text, 50.0)

        plan = {
            "trip": trip_out,
            "places": norm_places,
        }
        # Ensure Activities exists in the category list returned to the UI
        if not any((c.get("name") or "").lower() == activities_name.lower() for c in cats):
            cats = list(cats) + [{"id": None, "name": activities_name}]
        if not any((c.get("name") or "").lower() == hotel_name.lower() for c in cats):
            cats = list(cats) + [{"id": None, "name": hotel_name}]
        return {"ok": True, "plan": plan, "categories": cats, "nearby_map": nearby_map}

    @app.post("/api/command/match-places")
    async def api_command_match_places(request: Request):
        """Fuzzy-match one or more place names against the library (for the Grok preview)."""
        body = await request.json()
        names = body.get("names")
        if names is None and body.get("name"):
            names = [body.get("name")]
        if not isinstance(names, list):
            raise HTTPException(status_code=400, detail="Expected {\"names\": [...]} or {\"name\": \"...\"}")
        async with get_db() as db:
            catalogue = await _load_places_for_match(db)
        matches = []
        for name in names:
            matched = _best_place_match(str(name or ""), catalogue)
            matches.append({"name": name, "matched_place": matched, "location_id": matched["id"] if matched else None})
        return {"ok": True, "matches": matches}

    @app.post("/api/command/lookup-place")
    async def api_command_lookup_place(request: Request):
        """Look up website / notes / picture candidates for a new place (same as Add from link)."""
        body = await request.json()
        name = (body.get("name") or "").strip()
        if not name and not (body.get("url") or "").strip():
            raise HTTPException(status_code=400, detail="Name or URL required")
        looked = await _lookup_place_like_from_link(
            name,
            city=(body.get("city") or "").strip(),
            postcode=(body.get("postcode") or "").strip(),
            url=(body.get("url") or "").strip(),
        )
        return {"ok": True, **looked}

    def _order_nearest_from(start: dict, places: list[dict]) -> list[dict]:
        """Nearest-neighbour path starting from start (fallback when Grok ordering fails)."""
        try:
            clat = float(start.get("latitude"))
            clon = float(start.get("longitude"))
        except (TypeError, ValueError):
            return list(places)
        remaining = list(places)
        ordered = []
        while remaining:
            best_i = 0
            best_d = 1e18
            for i, p in enumerate(remaining):
                try:
                    lat = float(p.get("latitude"))
                    lon = float(p.get("longitude"))
                except (TypeError, ValueError):
                    continue
                d = _haversine_miles(clat, clon, lat, lon)
                if d < best_d:
                    best_d = d
                    best_i = i
            nxt = remaining.pop(best_i)
            ordered.append(nxt)
            try:
                clat = float(nxt.get("latitude"))
                clon = float(nxt.get("longitude"))
            except (TypeError, ValueError):
                pass
        return ordered

    async def _load_home_place() -> dict | None:
        async with get_db() as db:
            row = await (await db.execute(
                """SELECT l.id, l.name, l.latitude, l.longitude, l.city, l.postcode,
                          t.name as theme_name, t.icon_url, t.primary_color
                   FROM locations l
                   JOIN themes t ON t.id = l.theme_id
                   LEFT JOIN category_types ct ON ct.id = t.category_type_id
                   WHERE lower(t.name) IN ('home', 'homes')
                      OR lower(COALESCE(ct.name, '')) IN ('home location', 'home')
                   ORDER BY CASE WHEN lower(t.name) = 'home' THEN 0 ELSE 1 END, l.id
                   LIMIT 1"""
            )).fetchone()
        if not row:
            return None
        d = dict(row)
        return {
            "id": d["id"],
            "location_id": d["id"],
            "name": d.get("name") or "Home",
            "latitude": d.get("latitude"),
            "longitude": d.get("longitude"),
            "city": d.get("city") or "",
            "postcode": d.get("postcode") or "",
            "theme_name": d.get("theme_name") or "Home",
            "icon_url": d.get("icon_url") or "",
            "primary_color": d.get("primary_color") or "#0f766e",
            "is_home": True,
        }

    def _anchor_coords(place: dict | None) -> dict | None:
        if not place:
            return None
        try:
            lat = float(place.get("latitude"))
            lon = float(place.get("longitude"))
        except (TypeError, ValueError):
            return None
        if not (math.isfinite(lat) and math.isfinite(lon)):
            return None
        return {**place, "latitude": lat, "longitude": lon}

    @app.post("/api/command/order-days")
    async def api_command_order_days(request: Request):
        """Order each day's places for driving: day 1 from start (home), last day to finish (home)."""
        import json as _json
        import re as _re
        body = await request.json()
        hotel = _anchor_coords(body.get("hotel") or {}) or (body.get("hotel") or {})
        days_in = body.get("days") or []
        if not isinstance(days_in, list) or not days_in:
            raise HTTPException(status_code=400, detail="Expected {\"hotel\": {...}, \"days\": [...]}")

        home = await _load_home_place()
        start = _anchor_coords(body.get("start") or {}) or _anchor_coords(home) or hotel
        finish = _anchor_coords(body.get("finish") or {}) or _anchor_coords(home) or hotel

        try:
            total_days = int(body.get("total_days") or 0)
        except (TypeError, ValueError):
            total_days = 0
        if total_days < 1:
            # Fall back to trip dates, then max day with places
            try:
                s = date.fromisoformat(str(body.get("start_date") or "")[:10])
                e = date.fromisoformat(str(body.get("end_date") or "")[:10])
                total_days = max(1, (e - s).days + 1)
            except Exception:
                total_days = max(int(d.get("day") or 1) for d in days_in)

        def place_key(p, idx):
            if p.get("location_id") not in (None, ""):
                return str(p["location_id"])
            return "tmp-" + str(idx)

        prepared = []
        for day_block in days_in:
            day = int(day_block.get("day") or 1)
            places = day_block.get("places") or []
            tagged = []
            for i, p in enumerate(places):
                if not isinstance(p, dict):
                    continue
                tagged.append({**p, "_key": place_key(p, i)})
            prepared.append({"day": day, "places": tagged})

        def day_anchors(day: int):
            """Start/end for a calendar day. Last day ends at finish (home), not the hotel."""
            route_start = start if day == 1 else hotel
            if day >= total_days:
                route_end = finish
                returns_hotel = False
            else:
                route_end = hotel
                returns_hotel = True
            return route_start, route_end, returns_hotel

        key = grok_key()
        ordered_days = []
        used_grok = False
        if key:
            day_lines = []
            for block in prepared:
                route_start, route_end, returns_hotel = day_anchors(block["day"])
                items = [{
                    "id": p["_key"],
                    "name": p.get("name") or "",
                    "lat": p.get("latitude"),
                    "lon": p.get("longitude"),
                } for p in block["places"]]
                day_lines.append({
                    "day": block["day"],
                    "start": {
                        "name": (route_start or {}).get("name") or "Start",
                        "lat": (route_start or {}).get("latitude"),
                        "lon": (route_start or {}).get("longitude"),
                    },
                    "end": {
                        "name": (route_end or {}).get("name") or "End",
                        "lat": (route_end or {}).get("latitude"),
                        "lon": (route_end or {}).get("longitude"),
                    },
                    "returns_to_hotel": returns_hotel,
                    "places": items,
                })
            prompt = (
                "You are routing a UK road trip. "
                "Hotel (overnight, not the last-day destination): "
                + _json.dumps({
                    "name": hotel.get("name") or "Hotel",
                    "lat": hotel.get("latitude"),
                    "lon": hotel.get("longitude"),
                })
                + ". Trip has " + str(total_days) + " day(s). "
                "Day 1 starts from the given start (usually home), may visit places on the way, "
                "and ends at the hotel for the overnight. "
                "Middle days start and end at the hotel. "
                "The LAST day starts from the hotel (or start if it is day 1) and MUST end at the given end "
                "(usually home) — do NOT send the traveller back to the hotel on the last day. "
                "For each day, order places into a logical driving sequence from start toward end. "
                "Do not move places between days. Reply with JSON only: "
                '{"days":[{"day":2,"order":["id1","id2"]}]} '
                "Use the exact ids given. Days: "
                + _json.dumps(day_lines)
            )
            try:
                payload = _json.dumps({
                    "model": "grok-4.7",
                    "reasoning_effort": "low",
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": "Reply with one JSON object only. No markdown."},
                        {"role": "user", "content": prompt},
                    ],
                }).encode()

                def _call():
                    req = urllib.request.Request(
                        "https://api.x.ai/v1/chat/completions",
                        data=payload,
                        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                    )
                    with urllib.request.urlopen(req, timeout=90) as resp:
                        return _json.loads(resp.read().decode())

                data = await asyncio.to_thread(_call)
                content_text = data["choices"][0]["message"]["content"]
                jm = _re.search(r"\{.*\}", content_text, _re.S)
                parsed = _json.loads(jm.group(0)) if jm else {}
                by_day = {
                    int(d.get("day")): [str(x) for x in (d.get("order") or [])]
                    for d in (parsed.get("days") or [])
                    if isinstance(d, dict) and d.get("day") is not None
                }
                for block in prepared:
                    day = block["day"]
                    by_key = {p["_key"]: p for p in block["places"]}
                    order = by_day.get(day) or []
                    out = []
                    seen = set()
                    for k in order:
                        if k in by_key and k not in seen:
                            out.append(by_key[k])
                            seen.add(k)
                    for p in block["places"]:
                        if p["_key"] not in seen:
                            out.append(p)
                    ordered_days.append({
                        "day": day,
                        "places": [{k: v for k, v in p.items() if k != "_key"} for p in out],
                    })
                used_grok = True
            except Exception:
                used_grok = False
                ordered_days = []

        if not ordered_days:
            for block in prepared:
                route_start, _route_end, _ret = day_anchors(block["day"])
                ordered = _order_nearest_from(route_start or hotel, block["places"])
                ordered_days.append({
                    "day": block["day"],
                    "places": [{k: v for k, v in p.items() if k != "_key"} for p in ordered],
                })

        return {
            "ok": True,
            "days": ordered_days,
            "source": "grok" if used_grok else "nearest",
            "total_days": total_days,
            "start": start,
            "finish": finish,
            "hotel": hotel,
        }




    @app.get("/api/grok/status")
    async def api_grok_status():
        """Report whether an API key is configured, without revealing it."""
        key = grok_key()
        source = "none"
        ui = str(load_ui_settings().get("xai_api_key") or "").strip()
        opt = addon_option("xai_api_key")
        if ui and not ui.startswith("••••"):
            source = "settings"
        elif opt:
            source = "addon"
        return {
            "configured": bool(key),
            "source": source,
            "length": len(key) if key else 0,
            "prefix": (key[:4] + "…") if key and len(key) >= 4 else "",
        }


    @app.get("/api/trips/{trip_id}/plan")
    async def api_trip_plan_get(trip_id: int):
        async with get_db() as db:
            row = await (await db.execute("SELECT plan_json FROM trips WHERE id = ?", (trip_id,))).fetchone()
        if not row or not row["plan_json"]:
            return {"ok": True, "saved": False}
        try:
            data = json.loads(row["plan_json"])
        except Exception:
            data = {}
        return {"ok": True, "saved": True, "result": data.get("result") or {}, "raw": data.get("raw") or "", "prompt": data.get("prompt") or ""}


    @app.post("/api/trips/{trip_id}/plan/reset")
    async def api_trip_plan_reset(trip_id: int):
        async with get_db() as db:
            await db.execute("UPDATE trips SET plan_json = '' WHERE id = ?", (trip_id,))
            await db.commit()
        return {"ok": True}

    @app.post("/api/trips/{trip_id}/plan")
    async def api_trip_plan(trip_id: int, request: Request):
        """Build a packing/weather prompt from the trip and ask Grok for structured JSON."""
        import json as _json
        import re as _re
        from datetime import date as _date
        body = await request.json()
        custom_prompt = (body.get("prompt") or "").strip()
        key = grok_key()
        if not key:
            raise HTTPException(status_code=400, detail="Add your xAI API key in Settings → Appearance or the add-on configuration")
        async with get_db() as db:
            trip = await (await db.execute("SELECT * FROM trips WHERE id = ?", (trip_id,))).fetchone()
            if not trip:
                raise HTTPException(status_code=404, detail="Trip not found")
            trip = dict(trip)
            store = [dict(r) for r in await (await db.execute(
                """SELECT i.id, i.name, i.category, c.name as clothing_type
                   FROM kit_items i
                   LEFT JOIN clothing_categories c ON c.id = i.clothing_category_id
                   WHERE i.bag_id IS NULL
                   ORDER BY i.category, i.name"""
            )).fetchall()]
            stops = [dict(r) for r in await (await db.execute(
                """SELECT s.day_number, s.is_hotel, l.name as location_name, l.city, l.country
                   FROM trip_stops s LEFT JOIN locations l ON l.id = s.location_id
                   WHERE s.trip_id = ? ORDER BY s.day_number, s.sort_order""",
                (trip_id,),
            )).fetchall()]
        # Derive destination from hotel stops or trip name
        dest_parts = []
        for s in stops:
            if s.get("is_hotel") and s.get("city"):
                dest_parts.append(s["city"])
            elif s.get("location_name"):
                dest_parts.append(s["location_name"])
        destination = ", ".join(dict.fromkeys([d for d in dest_parts if d])) or trip.get("name") or "the destination"
        start = trip.get("start_date") or ""
        end = trip.get("end_date") or ""
        notes = trip.get("notes") or ""
        by_day = {}
        for s in stops:
            d = s.get("day_number") or 1
            label = s.get("city") or s.get("location_name") or ""
            if not label:
                continue
            by_day.setdefault(d, [])
            if label not in by_day[d]:
                by_day[d].append(label)
        itinerary = "\n".join(
            f"Day {d}: {', '.join(by_day[d])}" for d in sorted(by_day)
        ) or "(no places on the trip)"
        store_lines = "\n".join(
            f'- id {s["id"]}: {s["name"]}' + (f' ({s["clothing_type"]})' if s.get("clothing_type") else '')
            for s in store
        ) or "(no loose items)"
        prompt = (
            f"Trip: {trip.get('name') or 'Trip'}, {start} to {end}. Places by day:\n{itinerary}\n"
            + (f"Notes: {notes}. " if notes else "")
            + "Loose store items (not in a bag):\n" + store_lines + "\n"
            + "For EACH item above, decide pack true or false for this trip and weather. "
            + "Everyday clothes and toiletries that fit the weather should be pack true. Electrolyte tablets must always be pack true. "
            + "Skip sunscreen, shorts, swimwear if under 12C. Skip hiking gear unless notes mention hiking. "
            + "Reply with JSON only: "
            + '{"weather":{"average_temp_c":0,"summary":"","forecast":[{"date":"YYYY-MM-DD","location":"city or port","high_c":0,"low_c":0,"conditions":""}]},'
            + '"store":[{"id":1,"name":"exact name","pack":true,"reason":"short"}],'
            + '"extra":[{"name":"","reason":""}]}. '
            + "Each forecast day must include the location from the places listed for that day, not the trip name. store must contain one entry per loose item, using the exact id and name. "
            + "extra must list 8 to 12 useful things NOT already in the store that are worth taking for this destination, dates, and weather. "
            + "Include practical extras such as an adaptor, rain layer, medications, copies of documents, a portable charger, and anything specific to the destination. Give a short reason for each."
        )
        try:
            payload = _json.dumps({
                "model": "grok-4.7",
                "reasoning_effort": "low",
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": "Reply with one JSON object only. No markdown. store must list every loose item with its exact id, name, and pack true or false."},
                    {"role": "user", "content": prompt},
                ],
            }).encode()
            def _call():
                req = urllib.request.Request(
                    "https://api.x.ai/v1/chat/completions",
                    data=payload,
                    headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=120) as resp:
                    return _json.loads(resp.read().decode())
            data = await asyncio.to_thread(_call)
            content_text = data["choices"][0]["message"]["content"]
            result = {}
            try:
                jm = _re.search(r"\{.*\}", content_text, _re.S)
                if jm:
                    result = _json.loads(jm.group(0))
            except Exception:
                result = {}
            # Normalise store entries so the UI can tick them
            store_in = result.get("store") or result.get("items") or []
            norm = []
            for s in store_in:
                if not isinstance(s, dict):
                    continue
                pack = s.get("pack")
                if pack is None:
                    pack = s.get("recommend") or s.get("should_pack")
                pack_bool = pack in (True, 1, "true", "True", "yes", "Yes")
                norm.append({
                    "id": s.get("id"),
                    "name": s.get("name") or "",
                    "pack": pack_bool,
                    "reason": s.get("reason") or "",
                })
            result["store"] = norm
        except urllib.error.HTTPError as e:
            err = e.read().decode("utf-8", "ignore")[:300]
            raise HTTPException(status_code=400, detail="Grok call failed: " + str(e) + " " + err)
        except Exception as e:
            raise HTTPException(status_code=400, detail="Grok call failed: " + str(e))
        # Save against the trip so we don't need to call again
        async with get_db() as db:
            await db.execute(
                "UPDATE trips SET plan_json = ? WHERE id = ?",
                (_json.dumps({"result": result, "raw": content_text, "prompt": prompt}), trip_id),
            )
            await db.commit()
        return {"ok": True, "prompt": prompt, "result": result, "raw": content_text, "destination": destination, "start_date": start, "end_date": end}


    async def _ensure_theme(db, name: str, *, overnight: bool = False) -> int:
        """Return theme id for name, creating the theme (and type if overnight) when missing."""
        row = await (await db.execute(
            "SELECT id FROM themes WHERE lower(name) = lower(?) LIMIT 1", (name,)
        )).fetchone()
        if row:
            return row["id"]
        type_id = None
        if overnight:
            ct = await (await db.execute(
                """SELECT id FROM category_types
                   WHERE lower(trip_role) = 'overnight'
                      OR lower(name) IN ('accommodation', 'hotel', 'hotels')
                   ORDER BY id LIMIT 1"""
            )).fetchone()
            if not ct:
                cur = await db.execute(
                    """INSERT INTO category_types
                       (name, achievement_eligible, exclude_from_places, exclude_from_maps,
                        exclude_from_counts, hide_visit_status, trip_role, sort_order)
                       VALUES ('Accommodation', 0, 1, 1, 1, 1, 'overnight', 50)"""
                )
                type_id = cur.lastrowid
            else:
                type_id = ct["id"]
        cur = await db.execute(
            """INSERT INTO themes (name, description, primary_color, secondary_color, category_type_id)
               VALUES (?, ?, ?, ?, ?)""",
            (
                name,
                "Created for Grok New Trip" if overnight else "Places to visit",
                "#0d9488",
                "#134e4a",
                type_id,
            ),
        )
        return cur.lastrowid

    @app.post("/api/command/apply")
    async def api_command_apply(request: Request):
        """Create the trip and missing places from a confirmed (possibly edited) plan."""
        body = await request.json()
        plan = body.get("plan") or {}
        trip = plan.get("trip") or {}
        places = plan.get("places") or []
        if not isinstance(places, list):
            places = []
        # Ensure a single hotel covering multiple nights becomes one place + stops per night
        for p in places:
            if isinstance(p, dict) and (p.get("is_accommodation") or _name_looks_like_hotel(p.get("name") or "")):
                p["is_accommodation"] = True
        places = _assign_hotel_nights(places, trip.get("start_date") or "", trip.get("end_date") or "")

        async with get_db() as db:
            # Build category lookup; ensure Hotels + Activities exist for defaults
            hotel_row = await (await db.execute(
                """SELECT t.id, t.name FROM themes t
                   LEFT JOIN category_types ct ON ct.id = t.category_type_id
                   WHERE lower(ct.trip_role) = 'overnight'
                      OR lower(t.name) IN ('hotels', 'hotel', 'accommodation')
                   ORDER BY t.id LIMIT 1"""
            )).fetchone()
            if hotel_row:
                hotel_theme_id = hotel_row["id"]
                hotel_name = hotel_row["name"]
            else:
                hotel_name = "Hotels"
                hotel_theme_id = await _ensure_theme(db, hotel_name, overnight=True)

            activities_row = await (await db.execute(
                "SELECT id, name FROM themes WHERE lower(name) = 'activities' LIMIT 1"
            )).fetchone()
            if activities_row:
                activities_theme_id = activities_row["id"]
                activities_name = activities_row["name"]
            else:
                activities_name = "Activities"
                activities_theme_id = await _ensure_theme(db, activities_name, overnight=False)

            cats = {
                (r["name"] or "").lower(): r["id"]
                for r in await (await db.execute("SELECT id, name FROM themes")).fetchall()
            }
            cats[hotel_name.lower()] = hotel_theme_id
            cats[activities_name.lower()] = activities_theme_id

            created_places = []
            matched_places = []
            stops = []
            for i, p in enumerate(places):
                if not isinstance(p, dict):
                    continue
                name = (p.get("name") or "").strip()
                if not name:
                    continue
                is_hotel = bool(p.get("is_accommodation")) or _name_looks_like_hotel(name)
                try:
                    day_number = int(p.get("day_number") or 1)
                except (TypeError, ValueError):
                    day_number = 1
                if day_number < 1:
                    day_number = 1
                category = (p.get("category") or "").strip()
                if is_hotel:
                    theme_id = hotel_theme_id
                else:
                    theme_id = cats.get(category.lower()) or activities_theme_id

                pc = (p.get("postcode") or "").strip()
                city = (p.get("city") or "").strip()
                notes = (p.get("notes") or "").strip()

                # Prefer the match chosen in the preview (avoids duplicates like Kirby Hall)
                place_id = None
                try:
                    hinted = int(p.get("location_id")) if p.get("location_id") not in (None, "", 0, "0") else None
                except (TypeError, ValueError):
                    hinted = None
                if hinted:
                    existing = await (await db.execute(
                        "SELECT id, latitude, longitude, postcode, city FROM locations WHERE id = ?",
                        (hinted,),
                    )).fetchone()
                    if existing:
                        place_id = existing["id"]
                        matched_places.append(name)

                if place_id is None:
                    existing = await (await db.execute(
                        "SELECT id, latitude, longitude, postcode, city FROM locations WHERE lower(name) = lower(?) LIMIT 1",
                        (name,),
                    )).fetchone()
                    if existing:
                        place_id = existing["id"]
                        matched_places.append(name)

                if place_id is not None:
                    existing = await (await db.execute(
                        "SELECT id, latitude, longitude, postcode, city FROM locations WHERE id = ?",
                        (place_id,),
                    )).fetchone()
                    # Fill missing coords / address when we have better info
                    geo = {}
                    if existing and not existing["latitude"]:
                        if pc and geocode_postcode:
                            geo = await geocode_postcode(pc) or {}
                        if not geo.get("latitude") and geocode_place_name:
                            q = ", ".join(x for x in [name, city] if x)
                            geo = await geocode_place_name(q) or {}
                    if existing and (geo.get("latitude") or (pc and not existing["postcode"]) or (city and not existing["city"])):
                        await db.execute(
                            """UPDATE locations SET
                                 latitude = COALESCE(latitude, ?),
                                 longitude = COALESCE(longitude, ?),
                                 postcode = CASE WHEN COALESCE(postcode, '') = '' THEN ? ELSE postcode END,
                                 city = CASE WHEN COALESCE(city, '') = '' THEN ? ELSE city END
                               WHERE id = ?""",
                            (geo.get("latitude"), geo.get("longitude"), pc, city or geo.get("city") or "", place_id),
                        )
                else:
                    # Prefer fields chosen in the Grok preview (incl. picked picture).
                    # Only re-lookup hotels when the UI did not already enrich them.
                    website = (p.get("url") or "").strip()
                    image_url = (p.get("image_url") or "").strip()
                    already_looked = bool(p.get("lookup_done")) or bool(image_url)
                    if is_hotel and not already_looked and (not website or not notes or not pc):
                        looked = await _lookup_place_like_from_link(
                            name, city=city, postcode=pc, url=website
                        )
                        if looked.get("url") and not website:
                            website = looked["url"]
                        if looked.get("postcode") and not pc:
                            pc = looked["postcode"]
                        if looked.get("city") and not city:
                            city = looked["city"]
                        if looked.get("notes"):
                            notes = (notes + "\n" + looked["notes"]).strip() if notes else looked["notes"]
                            notes = notes[:500]
                        # Do not auto-pick a picture — the preview UI asks the user

                    geo = {}
                    if pc and geocode_postcode:
                        geo = await geocode_postcode(pc) or {}
                    if not geo.get("latitude") and geocode_place_name:
                        q = ", ".join(x for x in [name, city] if x)
                        geo = await geocode_place_name(q) or {}
                    cur = await db.execute(
                        """INSERT INTO locations
                           (theme_id, name, postcode, city, latitude, longitude, notes, url, image_url)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            theme_id,
                            name,
                            pc,
                            city or geo.get("city") or "",
                            geo.get("latitude"),
                            geo.get("longitude"),
                            notes,
                            website,
                            image_url,
                        ),
                    )
                    place_id = cur.lastrowid
                    created_places.append(name)

                raw_days = p.get("day_numbers")
                if isinstance(raw_days, list) and raw_days:
                    stop_days = []
                    for d in raw_days:
                        try:
                            dn = int(d)
                        except (TypeError, ValueError):
                            continue
                        if dn >= 1 and dn not in stop_days:
                            stop_days.append(dn)
                else:
                    stop_days = [day_number]
                if not stop_days:
                    stop_days = [1]
                for dn in stop_days:
                    stops.append({
                        "location_id": place_id,
                        "day_number": dn,
                        "sort_order": i,
                        "is_hotel": 1 if is_hotel else 0,
                        "notes": notes,
                    })

            def _opt_int(v):
                try:
                    if v in (None, "", 0, "0"):
                        return None
                    return int(v)
                except (TypeError, ValueError):
                    return None

            start_place_id = _opt_int(trip.get("start_place_id"))
            finish_place_id = _opt_int(trip.get("finish_place_id"))
            # Ensure columns exist (older DBs may lack them)
            cols = {r[1] for r in await (await db.execute("PRAGMA table_info(trips)")).fetchall()}
            if "start_place_id" not in cols:
                await db.execute("ALTER TABLE trips ADD COLUMN start_place_id INTEGER")
            if "finish_place_id" not in cols:
                await db.execute("ALTER TABLE trips ADD COLUMN finish_place_id INTEGER")

            cur = await db.execute(
                """INSERT INTO trips (name, start_date, end_date, notes, start_place_id, finish_place_id)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    (trip.get("name") or "").strip() or "New trip",
                    (trip.get("start_date") or "").strip()[:10],
                    (trip.get("end_date") or "").strip()[:10],
                    (trip.get("notes") or "").strip(),
                    start_place_id,
                    finish_place_id,
                ),
            )
            trip_id = cur.lastrowid
            for s in stops:
                await db.execute(
                    """INSERT INTO trip_stops (trip_id, location_id, day_number, sort_order, is_hotel, notes)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (trip_id, s["location_id"], s["day_number"], s["sort_order"], s["is_hotel"], s["notes"]),
                )
            await db.commit()

        try:
            from trips_routes import _recalc_trip_times
            await _recalc_trip_times(trip_id)
        except Exception:
            pass

        return {
            "ok": True,
            "trip_id": trip_id,
            "created_places": created_places,
            "matched_places": matched_places,
        }

    @app.post("/api/categories")
    async def api_category_create(request: Request):
        body = await request.json()
        name = (body.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="Name required")
        async with get_db() as db:
            cursor = await db.execute(
                """INSERT INTO themes (name, description, primary_color, secondary_color, category_type_id)
                   VALUES (?, ?, ?, ?, ?)""",
                (name, body.get("description") or "", body.get("primary_color") or "#0d9488",
                 body.get("secondary_color") or "#134e4a", body.get("category_type_id") or None),
            )
            await db.commit()
            return {"ok": True, "id": cursor.lastrowid}

    @app.post("/api/categories/{category_id}")
    async def api_category_update(request: Request, category_id: int):
        body = await request.json()
        fields = ["name", "description", "primary_color", "secondary_color", "icon_url", "default_image_url", "category_type_id", "is_active"]
        sets, vals = [], []
        for f in fields:
            if f in body:
                sets.append(f + " = ?")
                vals.append(body[f])
        if not sets:
            return {"ok": True}
        vals.append(category_id)
        async with get_db() as db:
            await db.execute(f"UPDATE themes SET {', '.join(sets)}, updated_at = CURRENT_TIMESTAMP WHERE id = ?", vals)
            await db.commit()
        return {"ok": True}




    async def _scrape_place_from_url(url: str, *, require_name: bool = True) -> dict:
        """Shared Add/Update-from-link scrape: name, address bits, notes, website, images."""
        from urllib.parse import urlparse, parse_qs, unquote

        url = (url or "").strip()
        if not url:
            raise HTTPException(status_code=400, detail="URL required")

        name = ""
        postcode = ""
        city = ""
        address = ""
        notes = ""
        website = url

        def looks_like_coords(s):
            return bool(re.match(r"^-?\d+(\.\d+)?[,\s]+-?\d+(\.\d+)?$", (s or "").strip()))

        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        if qs.get("q") and not looks_like_coords(unquote(qs["q"][0])):
            name = unquote(qs["q"][0]).replace("+", " ")

        text = ""
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; TravelAssistant/1.0)"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                final = resp.geturl()
                website = final
                fqs = parse_qs(urlparse(final).query)
                if not name and fqs.get("q") and not looks_like_coords(unquote(fqs["q"][0])):
                    name = unquote(fqs["q"][0]).replace("+", " ")
                text = resp.read().decode("utf-8", "ignore")
            if not name:
                m = re.search(r'[?&]q=([^&"\']+)', text)
                if m and not looks_like_coords(unquote(m.group(1))):
                    name = unquote(m.group(1)).replace("+", " ")
            if not name:
                m = re.search(r"<title>([^<]+)</title>", text, re.I)
                if m:
                    name = re.sub(r"\s*[-|].*$", "", m.group(1)).strip()
            pm = re.search(r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b", text)
            if pm:
                postcode = pm.group(1)
            if not notes:
                m = re.search(
                    r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)',
                    text,
                    re.I,
                )
                if not m:
                    m = re.search(
                        r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)',
                        text,
                        re.I,
                    )
                if m:
                    notes = re.sub(r"\s+", " ", m.group(1)).strip()[:400]
        except Exception:
            pass

        grok_error = ""
        need_grok = (
            not name
            or name.lower() in ("google search", "share.google")
            or looks_like_coords(name)
            or not (postcode or city or notes)
        )
        if need_grok:
            key = grok_key() if callable(grok_key) else None
            if not key:
                grok_error = "No API key found in the add-on configuration"
            else:
                try:
                    prompt = (
                        "A user shared this link to add or update a place. Identify the place. "
                        "Reply with JSON only, no markdown: "
                        '{"name":"","postcode":"","city":"","address":"","website":"","notes":""}. '
                        "notes should be 1-2 short sentences. "
                        "Link: " + url + " Page text: " + (text[:3000] or "(none)")
                    )
                    payload = json.dumps({
                        "model": "grok-4.7",
                        "reasoning_effort": "low",
                        "response_format": {"type": "json_object"},
                        "messages": [{"role": "user", "content": prompt}],
                    }).encode()

                    def _call():
                        req = urllib.request.Request(
                            "https://api.x.ai/v1/chat/completions",
                            data=payload,
                            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                        )
                        with urllib.request.urlopen(req, timeout=40) as resp:
                            return json.loads(resp.read().decode())

                    data = await asyncio.to_thread(_call)
                    content_text = data["choices"][0]["message"]["content"]
                    jm = re.search(r"\{.*\}", content_text, re.S)
                    if jm:
                        info = json.loads(jm.group(0))
                        name = (info.get("name") or "").strip() or name
                        postcode = (info.get("postcode") or "").strip() or postcode
                        city = (info.get("city") or "").strip() or city
                        address = (info.get("address") or "").strip() or address
                        notes = (info.get("notes") or "").strip() or notes
                        website = (info.get("website") or "").strip() or website
                    else:
                        grok_error = "Grok reply had no place JSON"
                except Exception as e:
                    grok_error = "Grok call failed: " + str(e)

        if require_name and (not name or name.lower() in ("google search", "share.google")):
            detail = "Could not read a name from that link"
            if grok_error:
                detail += ". " + grok_error
            raise HTTPException(status_code=400, detail=detail)

        images = _extract_page_images(text, website)
        return {
            "name": name,
            "postcode": postcode,
            "city": city,
            "address": address,
            "notes": notes,
            "website": website,
            "url": website,
            "images": images,
            "grok_error": grok_error,
        }

    @app.post("/api/categories/{category_id}/from-link")
    async def api_category_from_link(request: Request, category_id: int):
        """Create a place from a shared link. Best effort extraction."""
        body = await request.json()
        scraped = await _scrape_place_from_url((body.get("url") or "").strip(), require_name=True)
        postcode = scraped.get("postcode") or ""
        city = scraped.get("city") or ""
        notes = scraped.get("notes") or ""
        website = scraped.get("website") or scraped.get("url") or ""
        name = scraped.get("name") or ""
        geo = await geocode_postcode(postcode) if postcode and geocode_postcode else {}
        async with get_db() as db:
            cursor = await db.execute(
                """INSERT INTO locations (theme_id, name, postcode, city, latitude, longitude, url, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (category_id, name, postcode, city, geo.get("latitude"), geo.get("longitude"), website, notes),
            )
            await db.commit()
            return {
                "ok": True,
                "id": cursor.lastrowid,
                "name": name,
                "postcode": postcode,
                "images": scraped.get("images") or [],
            }

    @app.post("/api/places/{place_id}/from-url")
    async def api_place_from_url(request: Request, place_id: int):
        """Refresh an existing place from a URL (same scrape as Add from link); ask UI to pick a picture."""
        body = await request.json()
        async with get_db() as db:
            row = await (await db.execute(
                "SELECT id, name, postcode, city, address, notes, url, latitude, longitude FROM locations WHERE id = ?",
                (place_id,),
            )).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Place not found")
            existing = dict(row)

        url = (body.get("url") or existing.get("url") or "").strip()
        if not url:
            raise HTTPException(status_code=400, detail="Paste a website or Google link first")

        scraped = await _scrape_place_from_url(url, require_name=False)
        postcode = (scraped.get("postcode") or "").strip() or (existing.get("postcode") or "")
        city = (scraped.get("city") or "").strip() or (existing.get("city") or "")
        address = (scraped.get("address") or "").strip() or (existing.get("address") or "")
        notes = (scraped.get("notes") or "").strip() or (existing.get("notes") or "")
        website = (scraped.get("website") or scraped.get("url") or url).strip()
        # Keep the saved place name unless it was blank
        name = (existing.get("name") or "").strip() or (scraped.get("name") or "").strip()

        geo = {}
        if postcode and geocode_postcode and not existing.get("latitude"):
            geo = await geocode_postcode(postcode) or {}

        async with get_db() as db:
            await db.execute(
                """UPDATE locations SET
                     name = ?,
                     postcode = ?,
                     city = ?,
                     address = CASE WHEN COALESCE(?, '') != '' THEN ? ELSE address END,
                     notes = ?,
                     url = ?,
                     latitude = COALESCE(latitude, ?),
                     longitude = COALESCE(longitude, ?),
                     updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (
                    name,
                    postcode,
                    city,
                    address, address,
                    notes,
                    website,
                    geo.get("latitude"),
                    geo.get("longitude"),
                    place_id,
                ),
            )
            await db.commit()

        return {
            "ok": True,
            "id": place_id,
            "name": name,
            "postcode": postcode,
            "city": city,
            "address": address,
            "notes": notes,
            "url": website,
            "images": scraped.get("images") or [],
        }

    @app.post("/api/categories/{category_id}/places")
    async def api_category_add_place(request: Request, category_id: int):
        body = await request.json()
        name = (body.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="Name required")
        pc = (body.get("postcode") or "").strip()
        geo = await geocode_postcode(pc) if pc else {}
        lat = geo.get("latitude")
        lng = geo.get("longitude")
        city = (body.get("city") or "").strip()
        county = (body.get("county") or "").strip() or (geo.get("county") or "")
        region = geo.get("region") or ""
        country = (body.get("country") or "").strip() or (geo.get("country") or "")
        address = ", ".join([p for p in [city, county, pc] if p])
        async with get_db() as db:
            cursor = await db.execute(
                """INSERT INTO locations
                   (theme_id, name, latitude, longitude, postcode, city, county, region, country, address,
                    visit_duration_mins, notes, url)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (category_id, name, lat, lng, pc, city, county, region, country, address,
                 int(body.get("visit_duration_mins") or 60), body.get("notes") or "", body.get("url") or ""),
            )
            await db.commit()
            return {"ok": True, "id": cursor.lastrowid}

    @app.post("/api/categories/{category_id}/delete-places")
    async def api_category_delete_places(request: Request, category_id: int):
        async with get_db() as db:
            await db.execute("DELETE FROM locations WHERE theme_id = ?", (category_id,))
            await db.commit()
        return {"ok": True}

    @app.post("/api/categories/{category_id}/delete")
    async def api_category_delete(request: Request, category_id: int):
        async with get_db() as db:
            await db.execute("DELETE FROM locations WHERE theme_id = ?", (category_id,))
            await db.execute("DELETE FROM themes WHERE id = ?", (category_id,))
            await db.commit()
        return {"ok": True}

    @app.post("/api/categories/{category_id}/refresh")
    async def api_category_refresh(request: Request, category_id: int):
        locations = await get_locations(category_id)
        need = [loc for loc in locations if loc.get("postcode") and (
            not loc.get("region") or not loc.get("country") or not loc.get("county") or loc.get("latitude") is None
        )]
        geo = await geocode_postcodes_bulk([loc["postcode"] for loc in need])
        async with get_db() as db:
            for loc in need:
                pc = (loc.get("postcode") or "").strip()
                info = geo.get(pc.upper().replace(" ", "")) or geo.get(pc.upper()) or {}
                await db.execute(
                    """UPDATE locations SET latitude = COALESCE(?, latitude), longitude = COALESCE(?, longitude),
                       region = ?, country = ?, county = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
                    (info.get("latitude"), info.get("longitude"), info.get("region") or loc.get("region") or "",
                     info.get("country") or loc.get("country") or "", info.get("county") or loc.get("county") or "", loc["id"]),
                )
            await db.commit()
        return {"ok": True, "updated": len(need)}



