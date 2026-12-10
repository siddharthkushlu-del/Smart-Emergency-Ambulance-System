"""Live road routing + real traffic-signal lookup for the ambulance's route.

Uses free public services (all need an internet connection):
  - Nominatim (OpenStreetMap) to turn a typed place name like "Alkapuri,
    Vadodara" into coordinates.
  - OSRM (https://router.project-osrm.org) for a real driving route
    (roads, not a straight line) between two points.
  - Overpass API (https://overpass-api.de) to find actual traffic-signal
    junctions (OpenStreetMap nodes tagged highway=traffic_signals) that
    lie along that route, in the order the ambulance will reach them.

Every function returns None / an empty list on failure instead of
raising, so a flaky connection degrades the feature gracefully rather
than crashing the GUI.
"""

import json
import math
import urllib.parse
import urllib.request

import utils

OSRM_URL = "https://router.project-osrm.org/route/v1/driving/{}"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
USER_AGENT = "SmartEmergencyAmbulanceAlertSystem/1.0 (student project; contact: n/a)"


def _get_json(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def geocode(place_text):
    """Look up a place name -> (lat, lon, display_name), or None if it
    can't be found / there's no connection."""
    if not place_text or not place_text.strip():
        return None
    query = urllib.parse.urlencode({
        "q": place_text,
        "format": "json",
        "limit": 1,
        "countrycodes": "in",
    })
    try:
        results = _get_json(f"{NOMINATIM_URL}?{query}")
    except Exception:
        return None
    if not results:
        return None
    r = results[0]
    try:
        return float(r["lat"]), float(r["lon"]), r.get("display_name", place_text)
    except (KeyError, ValueError):
        return None


def reverse_geocode(lat, lon):
    """Coordinates -> short readable place name, or None on failure."""
    query = urllib.parse.urlencode({"lat": lat, "lon": lon, "format": "json", "zoom": 16})
    try:
        result = _get_json(f"{NOMINATIM_REVERSE_URL}?{query}")
    except Exception:
        return None
    name = (result or {}).get("display_name")
    if not name:
        return None
    return ", ".join(p.strip() for p in name.split(",")[:3])


def get_route(start_lat, start_lon, end_lat, end_lon):
    """Return {'points': [(lat, lon), ...], 'distance_m': .., 'duration_s': ..}
    for the fastest driving route between the two points, or None on
    failure (no internet, OSRM unreachable, no route found)."""
    coords = f"{start_lon},{start_lat};{end_lon},{end_lat}"
    query = urllib.parse.urlencode({"overview": "full", "geometries": "geojson"})
    url = OSRM_URL.format(coords) + f"?{query}"

    try:
        data = _get_json(url, timeout=10)
    except Exception:
        return None

    if data.get("code") != "Ok" or not data.get("routes"):
        return None

    route = data["routes"][0]
    coords_lonlat = route["geometry"]["coordinates"]
    points = [(lat, lon) for lon, lat in coords_lonlat]
    return {
        "points": points,
        "distance_m": route["distance"],
        "duration_s": route["duration"],
    }


def get_nearby_hospitals(lat, lon, radius_km=10):
    """Discover hospitals around a point from OpenStreetMap/Overpass.

    Returns lightweight dictionaries containing OSM location/name and
    any facility tags that OSM exposes. Bed availability is NOT inferred
    from OSM; the sender merges live bed counts from participating local
    hospital dashboards separately.
    """
    try:
        radius_m = max(500, min(float(radius_km) * 1000, 50000))
    except (TypeError, ValueError):
        radius_m = 10000

    q = (
        "[out:json][timeout:25];"
        "("
        f"node(around:{radius_m:.0f},{float(lat)},{float(lon)})[amenity=hospital];"
        f"way(around:{radius_m:.0f},{float(lat)},{float(lon)})[amenity=hospital];"
        f"relation(around:{radius_m:.0f},{float(lat)},{float(lon)})[amenity=hospital];"
        f"node(around:{radius_m:.0f},{float(lat)},{float(lon)})[healthcare=hospital];"
        f"way(around:{radius_m:.0f},{float(lat)},{float(lon)})[healthcare=hospital];"
        f"relation(around:{radius_m:.0f},{float(lat)},{float(lon)})[healthcare=hospital];"
        ");out center tags;"
    )
    try:
        req = urllib.request.Request(
            OVERPASS_URL,
            data=urllib.parse.urlencode({"data": q}).encode("utf-8"),
            headers={"User-Agent": USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return []

    hospitals = []
    seen = set()
    for el in data.get("elements", []):
        tags = el.get("tags") or {}
        name = (tags.get("name") or tags.get("official_name") or "Unnamed hospital").strip()
        if el.get("type") == "node":
            hlat, hlon = el.get("lat"), el.get("lon")
        else:
            center = el.get("center") or {}
            hlat, hlon = center.get("lat"), center.get("lon")
        if hlat is None or hlon is None:
            continue
        key = (name.casefold(), round(float(hlat), 5), round(float(hlon), 5))
        if key in seen:
            continue
        seen.add(key)

        facilities = []
        for tag, label in [
            ("emergency", "Emergency"),
            ("trauma", "Trauma"),
            ("intensive_care", "ICU"),
            ("healthcare:speciality", "Speciality"),
            ("healthcare", "Healthcare"),
            ("operator", "Operator"),
        ]:
            value = tags.get(tag)
            if value and value not in ("no", "false"):
                facilities.append(f"{label}: {value}")

        beds = None
        raw_beds = tags.get("beds")
        if raw_beds:
            try:
                beds = int(str(raw_beds).replace(",", "").strip())
            except ValueError:
                beds = None

        hospitals.append({
            "id": f"OSM_{el.get('type','x')}_{el.get('id','x')}",
            "name": name,
            "lat": float(hlat),
            "lon": float(hlon),
            "port": None,
            "connected": False,
            "beds": None,
            "listed_beds": beds,
            "facilities": facilities,
            "source": "OpenStreetMap",
        })

    hospitals.sort(key=lambda h: utils.haversine_km(lat, lon, h["lat"], h["lon"]))
    return hospitals


def get_traffic_signals_along_route(points, corridor_m=150, max_signals=12):
    """Find and order traffic signals that are actually near the OSRM road route.

    The route is supplied by OSRM, then OpenStreetMap is queried for mapped
    traffic-signal nodes inside a corridor around that route.  Each signal is
    projected onto the *full* route geometry so its progress value is accurate.
    A small number of nearby named roads is also queried to give the control
    center a useful street name.
    """
    if not points or len(points) < 2:
        return []

    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    lat_pad = corridor_m / 111000.0
    mid_lat = sum(lats) / len(lats)
    lon_pad = corridor_m / max(1.0, 111000.0 * math.cos(math.radians(mid_lat)))
    south, north = min(lats) - lat_pad, max(lats) + lat_pad
    west, east = min(lons) - lon_pad, max(lons) + lon_pad

    # Only fetch signal nodes first.  The old query also downloaded every
    # named highway in the entire bounding box, which could become very large
    # and make the signal updates appear to fail.
    ql = (
        "[out:json][timeout:35];"
        f"node[highway=traffic_signals]({south:.6f},{west:.6f},{north:.6f},{east:.6f});"
        "out body;"
    )
    try:
        req = urllib.request.Request(
            OVERPASS_URL,
            data=urllib.parse.urlencode({"data": ql}).encode("utf-8"),
            headers={"User-Agent": USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=40) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return []

    cum = utils.cumulative_distances_m(points)
    signals = []

    # Full-route nearest point.  For a typical route this is fast enough and
    # avoids the inaccurate progress caused by mapping a sampled point back to
    # the route index.
    for el in data.get("elements", []):
        tags = el.get("tags") or {}
        lat, lon = el.get("lat"), el.get("lon")
        if lat is None or lon is None:
            continue
        lat, lon = float(lat), float(lon)
        best_i, best_d = 0, float("inf")
        for i, (plat, plon) in enumerate(points):
            d = utils.haversine_km(lat, lon, plat, plon) * 1000.0
            if d < best_d:
                best_d, best_i = d, i
        if best_d > corridor_m:
            continue

        name = tags.get("name") or tags.get("description") or "Traffic Signal"
        street = tags.get("street") or tags.get("ref") or ""
        signals.append({
            "lat": lat,
            "lon": lon,
            "progress_m": cum[best_i],
            "name": name,
            "street": street,
            "ref": tags.get("ref") or "",
            "distance_to_route_m": round(best_d, 1),
        })

    signals.sort(key=lambda s: s["progress_m"])

    # OSM often maps multiple signal heads for one junction. Collapse them.
    merged = []
    for sig in signals:
        if merged and sig["progress_m"] - merged[-1]["progress_m"] < 35:
            if not merged[-1].get("street") and sig.get("street"):
                merged[-1]["street"] = sig["street"]
            continue
        merged.append(sig)

    # Keep the UI readable on very long city routes.
    if len(merged) > max_signals:
        # Preserve the earliest signals because those are the ones the driver
        # will interact with first; also retain the final one near destination.
        keep = merged[: max_signals - 1]
        if merged[-1] not in keep:
            keep.append(merged[-1])
        merged = keep

    # Fill missing street names using reverse geocoding for only the visible
    # signals.  This is deliberately capped to avoid hammering Nominatim.
    for sig in merged:
        if not sig.get("street"):
            place = reverse_geocode(sig["lat"], sig["lon"])
            if place:
                parts = [p.strip() for p in place.split(",") if p.strip()]
                sig["street"] = parts[0] if parts else "Street name unavailable"
        if not sig.get("street"):
            sig["street"] = "Street name unavailable"

    # Demo fallback: if OpenStreetMap has no mapped signals on a route, place
    # four clearly labelled simulated junctions along the actual OSRM road.
    # This keeps the college demonstration functional without pretending that
    # an unmapped point is a real physical traffic signal.
    if not merged and cum[-1] > 800:
        total = cum[-1]
        for n, fraction in enumerate((0.22, 0.42, 0.62, 0.80), start=1):
            target = total * fraction
            idx = min(range(len(cum)), key=lambda i: abs(cum[i] - target))
            lat, lon = points[idx]
            merged.append({
                "lat": lat, "lon": lon, "progress_m": cum[idx],
                "name": f"Demo Traffic Signal {n}",
                "street": "Simulated junction on route",
                "ref": "DEMO", "distance_to_route_m": 0,
                "simulated": True,
            })

    return merged

