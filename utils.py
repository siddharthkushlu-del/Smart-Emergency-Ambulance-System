import os
import json
import math
import socket
import sqlite3
from datetime import datetime

# Network settings
HOST = "127.0.0.1"
PORT = 5005          # Traffic Signal Control Center
BUFFER_SIZE = 65507  # near the maximum safe IPv4 UDP payload; alerts contain route/signal data

# UDP message "type" field values. Alerts are the existing one-shot
# emergency messages; position pings are new, frequent, best-effort
# updates sent while the ambulance is en route so a hospital dashboard
# can show it moving live instead of only at send-time.
MSG_ALERT = "alert"
MSG_POSITION = "position"
POSITION_INTERVAL_S = 1.0

# Project directories
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(BASE_DIR, "assets")

# Database and history files
DATABASE_FILE = os.path.join(BASE_DIR, "traffic_control.db")
HISTORY_FILE = os.path.join(BASE_DIR, "history.json")

# ---------------------------------------------------------------------------
# Hospitals registry
#
# Each hospital has its own UDP port so an ambulance alert can be routed
# directly to the hospital the driver selected, in addition to the traffic
# signal center. Coordinates are (lat, lon) used to plot the hospital and
# draw a route line to the ambulance on the live map.
# ---------------------------------------------------------------------------
HOSPITALS = [
    {"id": "SEVASRAM", "name": "Parul Sevashram Hospital", "lat": 22.28836, "lon": 73.36547, "port": 5010},
    {"id": "SSGH", "name": "SSG Hospital (Civil)", "lat": 22.3039, "lon": 73.1758, "port": 5011},
    {"id": "BAPS", "name": "BAPS Pramukh Swami Hospital", "lat": 22.2937, "lon": 73.2021, "port": 5012},
    {"id": "SVIMS", "name": "SVIMS Hospital, Tirupati", "lat": 13.6499, "lon": 79.4192, "port": 5013},
    # NOTE: coordinates are approximate - verify on Google Maps / OSM and adjust.
    {"id": "RUIA", "name": "Ruia Government General Hospital, Tirupati", "lat": 13.6317, "lon": 79.4153, "port": 5014},
]


def get_hospital(hospital_id):
    """Look up a hospital's config dict by its id, or None if not found."""
    for hospital in HOSPITALS:
        if hospital["id"] == hospital_id:
            return hospital
    return None


def hospital_choices():
    """Return display strings like 'Sevasram Hospital' for dropdowns."""
    return [h["name"] for h in HOSPITALS]


def hospital_by_name(name):
    for hospital in HOSPITALS:
        if hospital["name"] == name:
            return hospital
    return None


# ---------------------------------------------------------------------------
# Hospital bed availability + nearby-hospital scan
#
# Each hospital reports a NUMBER of free beds from its own dashboard
# (0 == FULL). Counts are shared with every window through a small JSON
# file (everything runs on localhost for this demo). The reader also
# understands the old format ({"SVIMS": "Available" / "Full"}).
# ---------------------------------------------------------------------------
HOSPITAL_STATUS_FILE = os.path.join(BASE_DIR, "hospital_status.json")
NETWORK_HOSPITALS_FILE = os.path.join(BASE_DIR, "hospital_network.json")
HOSPITAL_NETWORK_PORT = 5090
HOSPITAL_SYNC_PORT = 5091  # hospital dashboard -> ambulance bed updates
MAX_VISIBLE_HOSPITALS = 8

DEFAULT_BEDS = 10          # used when a hospital has never reported a count
SCAN_RADIUS_KM = 10        # only hospitals within this radius are considered nearby
RESCAN_INTERVAL_S = 5     # how often the ambulance panel re-scans for beds
MSG_CANCEL = "cancel"      # sent to the OLD hospital when an ambulance is diverted


def _read_bed_counts():
    """Read bed counts for both registered and dynamically discovered hospitals."""
    beds = {h["id"]: DEFAULT_BEDS for h in HOSPITALS}
    if not os.path.exists(HOSPITAL_STATUS_FILE):
        return beds
    try:
        with open(HOSPITAL_STATUS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return beds
    if not isinstance(data, dict):
        return beds
    for hid, val in data.items():
        if isinstance(val, dict):
            count = val.get("beds")
            if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                beds[str(hid)] = count
            elif val.get("status") == "Full":
                beds[str(hid)] = 0
        elif val == "Full":
            beds[str(hid)] = 0
    return beds


def _write_bed_counts(beds):
    payload = {
        str(hid): {"status": "Full" if int(n) <= 0 else "Available", "beds": int(n)}
        for hid, n in beds.items()
    }
    tmp = HOSPITAL_STATUS_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=4)
        os.replace(tmp, HOSPITAL_STATUS_FILE)
    except OSError:
        with open(HOSPITAL_STATUS_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=4)


def get_hospital_beds():
    return _read_bed_counts()


def set_hospital_beds(hospital_id, count):
    """Persist a free-bed count for any registered or OSM-discovered hospital."""
    beds = _read_bed_counts()
    beds[str(hospital_id)] = max(0, int(count))
    _write_bed_counts(beds)


def get_hospital_statuses():
    return {hid: ("Full" if n <= 0 else "Available") for hid, n in _read_bed_counts().items()}


def set_hospital_status(hospital_id, status):
    if status not in ("Available", "Full"):
        return
    beds = _read_bed_counts()
    if status == "Full":
        beds[str(hospital_id)] = 0
    elif beds.get(str(hospital_id), 0) <= 0:
        beds[str(hospital_id)] = DEFAULT_BEDS
    _write_bed_counts(beds)


def save_hospital_network(rows):
    """Persist the latest OSM hospital discovery so the hospital dashboard can see the same list."""
    clean = []
    for r in rows or []:
        try:
            clean.append({
                "id": str(r["id"]), "name": str(r["name"]),
                "lat": float(r["lat"]), "lon": float(r["lon"]),
                "port": r.get("port"), "connected": bool(r.get("connected")),
                "beds": r.get("beds"), "listed_beds": r.get("listed_beds"),
                "facilities": list(r.get("facilities") or []),
                "source": r.get("source", "OpenStreetMap"),
                "distance_km": r.get("distance_km"),
            })
        except (KeyError, TypeError, ValueError):
            continue
    payload = {"updated": current_timestamp(), "hospitals": clean}
    try:
        with open(NETWORK_HOSPITALS_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
    except OSError:
        pass
    return clean


def load_hospital_network():
    try:
        with open(NETWORK_HOSPITALS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("hospitals", []) if isinstance(data, dict) else []
    except (OSError, json.JSONDecodeError):
        return []




def select_accident_hospitals(rows, max_count=MAX_VISIBLE_HOSPITALS):
    """Return a small, useful accident-capable hospital shortlist.

    The shortlist is still location-specific: it is selected only from the
    hospitals discovered in the current radius. Hospitals with emergency,
    trauma, ICU, or substantial listed capacity are prioritised; distance is
    used as the final tie-breaker. If OSM has poor facility tagging, the
    nearest hospitals are retained as a fallback.
    """
    rows = list(rows or [])
    if not rows:
        return []

    def score(r):
        text = " ".join([str(r.get("name", "")), *[str(x) for x in (r.get("facilities") or [])]]).casefold()
        score = 0
        if "emergency" in text: score += 7
        if "trauma" in text: score += 6
        if "icu" in text or "intensive" in text: score += 4
        if "critical" in text: score += 3
        if "government" in text or "civil" in text or "general hospital" in text: score += 2
        listed = r.get("listed_beds")
        try:
            if listed is not None:
                score += min(5, max(0, int(listed)) // 50)
        except (TypeError, ValueError):
            pass
        return score

    ranked = sorted(rows, key=lambda r: (-score(r), float(r.get("distance_km", 99999) or 99999), str(r.get("name", ""))))
    return ranked[:max_count]


def rank_hospitals(lat, lon, beds=None):
    """Scan every known hospital around (lat, lon).

    Returns a list of dicts (all hospital keys + 'distance_km' + 'beds'),
    nearest first. Distance is straight-line (great-circle) - fast and
    good enough for ranking; the road route is fetched separately.
    """
    beds = beds if beds is not None else get_hospital_beds()
    rows = []
    for h in HOSPITALS:
        row = dict(h)
        row["distance_km"] = haversine_km(lat, lon, h["lat"], h["lon"])
        row["beds"] = beds.get(h["id"], 0)
        rows.append(row)
    rows.sort(key=lambda r: r["distance_km"])
    return rows


def nearest_with_beds(lat, lon, exclude_ids=()):
    """Nearest hospital that currently has at least one free bed, or None."""
    for row in rank_hospitals(lat, lon):
        if row["beds"] > 0 and row["id"] not in exclude_ids:
            return row
    return None


def hospital_label(hospital, beds=None, distance_km=None):
    """Dropdown label showing distance and free beds (FULL is flagged 🚫)."""
    if beds is None:
        beds = get_hospital_beds().get(hospital["id"], 0)
    dist = f" • {distance_km:.1f} km" if distance_km is not None else ""
    if beds <= 0:
        return f"🚫 {hospital['name']}{dist}  (FULL)"
    return f"{hospital['name']}{dist}  ({beds} beds)"


def hospital_choices_with_labels(origin=None):
    """Return (labels, label -> hospital dict). With an origin=(lat, lon)
    hospitals are ordered nearest-first and show their distance."""
    beds = get_hospital_beds()
    if origin:
        rows = rank_hospitals(origin[0], origin[1], beds)
    else:
        rows = []
        for h in HOSPITALS:
            row = dict(h)
            row["beds"] = beds.get(h["id"], 0)
            row["distance_km"] = None
            rows.append(row)
    labels, mapping = [], {}
    for row in rows:
        label = hospital_label(row, row["beds"], row["distance_km"])
        labels.append(label)
        mapping[label] = row
    return labels, mapping


# ---------------------------------------------------------------------------
# Roles / access control
#
# Demo-grade only: a fixed PIN per role, checked client-side. It is enough
# to show the *pattern* of access control (and gives something concrete to
# discuss in a viva) but is not real authentication — anyone can still run
# e.g. `python sender.py` directly, bypassing the PIN screen in gui.py.
# ---------------------------------------------------------------------------
ROLES = ["Driver", "Traffic Operator", "Hospital Staff"]

ROLE_PINS = {
    "Driver": "1111",
    "Traffic Operator": "2222",
    "Hospital Staff": "3333",
}

ROLE_SCRIPTS = {
    "Driver": ("sender.py", "🚑  Open Ambulance Control Panel"),
    "Traffic Operator": ("receiver.py", "🚦  Start Traffic Signal Center"),
    "Hospital Staff": ("hospital_dashboard.py", "🏥  Open Hospital Dashboard"),
}


def check_role_pin(role, pin):
    return ROLE_PINS.get(role) == str(pin).strip()


# ---------------------------------------------------------------------------
# Multiple ambulances tracked at once
#
# Dashboards that plot ambulances on a map (or list them) key their
# markers/rows by ambulance_id and use this to give each ambulance its
# own stable color, instead of one shared marker variable that the next
# ambulance's alert would silently overwrite.
# ---------------------------------------------------------------------------
AMBULANCE_COLORS = [
    ("#c62828", "#7f0000"),  # red
    ("#1565c0", "#0d3b66"),  # blue
    ("#2e7d32", "#0b3d0b"),  # green
    ("#ef6c00", "#8a3b00"),  # orange
    ("#6a1b9a", "#3a0a5c"),  # purple
    ("#00838f", "#004d54"),  # teal
    ("#ad1457", "#5c0a2e"),  # pink
    ("#4e342e", "#241008"),  # brown
]


def ambulance_color(ambulance_id):
    """Deterministic (fill, outline) color pair for an ambulance_id, so
    the same ambulance always gets the same color and different
    ambulances tracked at once are visually distinct."""
    key = str(ambulance_id) if ambulance_id else "?"
    idx = sum(ord(c) for c in key) % len(AMBULANCE_COLORS)
    return AMBULANCE_COLORS[idx]


def validate_position(msg):
    """Validate a live position ping (much lighter than a full alert)."""
    for field in ("ambulance_id", "latitude", "longitude"):
        if field not in msg or msg[field] in (None, ""):
            return False, f"Missing field: {field}"
    try:
        float(msg["latitude"])
        float(msg["longitude"])
    except (TypeError, ValueError):
        return False, "Invalid coordinates"
    return True, "Valid position"


def send_udp_fire_and_forget(payload, host, port):
    """Send a JSON payload over UDP without waiting for a reply. Used
    for frequent, best-effort messages (live position pings) where
    blocking the GUI thread on an ack every tick would be wasteful."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(json.dumps(payload).encode("utf-8"), (host, port))
    except OSError:
        pass


def haversine_km(lat1, lon1, lat2, lon2):
    """Great-circle distance in km between two lat/lon points."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def init_database():
    """Create the SQLite database and emergency_alerts table (and
    upgrade an older database that predates the GPS/hospital columns)."""
    conn = sqlite3.connect(DATABASE_FILE)

    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS emergency_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ambulance_id TEXT NOT NULL,
            driver_name TEXT NOT NULL,
            location TEXT NOT NULL,
            destination TEXT NOT NULL,
            emergency_level TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            latitude REAL,
            longitude REAL,
            hospital_id TEXT,
            hospital_name TEXT
        )
    """)

    # Migrate an existing database created by an earlier version of this
    # project, which won't have the new columns yet.
    cursor.execute("PRAGMA table_info(emergency_alerts)")
    existing_cols = {row[1] for row in cursor.fetchall()}
    for col, col_type in [
        ("latitude", "REAL"),
        ("longitude", "REAL"),
        ("hospital_id", "TEXT"),
        ("hospital_name", "TEXT"),
    ]:
        if col not in existing_cols:
            cursor.execute(f"ALTER TABLE emergency_alerts ADD COLUMN {col} {col_type}")

    conn.commit()
    conn.close()


def current_timestamp():
    """Return the current date and time as a readable string."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def validate_alert(alert):
    """Validate an emergency alert before sending/saving it."""

    required_fields = [
        "ambulance_id",
        "driver_name",
        "location",
        "destination",
        "emergency_level",
        "timestamp"
    ]

    for field in required_fields:
        if field not in alert:
            return False, f"Missing field: {field}"

        if not str(alert[field]).strip():
            return False, f"Empty field: {field}"

    # GPS coordinates and hospital selection are optional at the protocol
    # level (older senders may not include them) but are validated when
    # present so a bad value never reaches the database or the map.
    for coord_field in ("latitude", "longitude"):
        if coord_field in alert and alert[coord_field] not in (None, ""):
            try:
                float(alert[coord_field])
            except (TypeError, ValueError):
                return False, f"Invalid {coord_field}: {alert[coord_field]!r}"

    return True, "Valid alert"


def append_alert(alert):
    """Save an emergency alert to SQLite and history.json."""

    conn = sqlite3.connect(DATABASE_FILE)
    cursor = conn.cursor()

    cursor.execute("""
        INSERT INTO emergency_alerts
        (ambulance_id, driver_name, location, destination,
         emergency_level, timestamp, latitude, longitude,
         hospital_id, hospital_name)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        alert["ambulance_id"],
        alert["driver_name"],
        alert["location"],
        alert["destination"],
        alert["emergency_level"],
        alert["timestamp"],
        alert.get("latitude"),
        alert.get("longitude"),
        alert.get("hospital_id"),
        alert.get("hospital_name"),
    ))

    conn.commit()
    conn.close()

    # Update JSON history
    history = load_history()
    history.append(alert)

    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=4)

    return True


def load_history():
    """Load emergency alert history from history.json."""

    if not os.path.exists(HISTORY_FILE):
        return []

    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

            if isinstance(data, list):
                return data

    except (json.JSONDecodeError, OSError):
        pass

    return []


def split_timestamp(timestamp):
    """Split timestamp into date and time."""

    if not timestamp:
        return "", ""

    try:
        dt = datetime.strptime(timestamp, "%Y-%m-%d %H:%M:%S")
        return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M:%S")
    except ValueError:
        parts = timestamp.split(" ", 1)

        if len(parts) == 2:
            return parts[0], parts[1]

        return timestamp, ""


def cumulative_distances_m(points):
    """Given a list of (lat, lon) points along a route, return a list of
    the same length: cumulative distance in meters from points[0] to
    points[i], for each i. Used to place things (traffic signals, the
    ambulance marker) at a given distance along the route."""
    dist = [0.0]
    for i in range(1, len(points)):
        d_km = haversine_km(points[i - 1][0], points[i - 1][1], points[i][0], points[i][1])
        dist.append(dist[-1] + d_km * 1000)
    return dist


def send_udp_json(payload, host, port, timeout=2.0):
    """Send a JSON-serializable dict to (host, port) over UDP and wait
    briefly for a JSON reply. Returns (reply_dict_or_None, error_or_None)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.sendto(json.dumps(payload).encode("utf-8"), (host, port))
            try:
                data, _ = sock.recvfrom(BUFFER_SIZE)
                return json.loads(data.decode("utf-8")), None
            except socket.timeout:
                return None, "timeout"
    except OSError as exc:
        return None, str(exc)


def clear_history():
    """Clear saved JSON history."""

    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump([], f, indent=4)