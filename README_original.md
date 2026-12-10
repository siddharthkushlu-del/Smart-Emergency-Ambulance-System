# Smart Emergency Ambulance Alert System

## Complete Working Version (with Live Road Routing + Per-Signal Simulation)

This BCA mini project simulates an emergency ambulance alert system using:

- Python 3
- Tkinter GUI
- UDP socket communication
- SQLite database
- JSON export/backup
- Live OpenStreetMap view (`tkintermapview`) with GPS + hospital routing
- Optional Windows alarm sound

## How it works

Every alert now goes to **two** places at once: the Traffic Signal Center
(always, to turn the signal green) and the **one hospital the driver
picked** (so other hospitals aren't disturbed).

```text
                     Ambulance Control Panel
                (Ambulance ID, driver, GPS lat/lon,
                 destination, level, hospital choice)
                              |
              +---------------+----------------+
              |                                |
       UDP JSON :5005                 UDP JSON : hospital's port
              v                                v
   Traffic Signal Control Center      Selected Hospital Dashboard
        +--> GREEN signal               +--> Ambulance + hospital
        +--> Emergency details              plotted on a live map
        +--> Alarm                      +--> Straight-line route
        +--> SQLite database                between them
        +--> history.json backup        +--> Distance + live details
```

Each hospital in `utils.HOSPITALS` has its own UDP port, so a
`hospital_dashboard.py` instance only receives alerts routed to it.

## New in this version

- **Role login screen** — `gui.py` now opens on a Driver / Traffic
  Operator / Hospital Staff picker with a PIN per role (demo PINs:
  `1111` / `2222` / `3333`, shown on-screen). After signing in you only
  see the button for your role. This is a demo-grade pattern for
  discussing access control — the check lives in `gui.py`, so it's not
  real security (someone could still run e.g. `python sender.py`
  directly).
- **Live position broadcasting** — while the ambulance animation is
  running, `sender.py` fires a lightweight `"position"` UDP ping to the
  chosen hospital roughly once a second (`utils.POSITION_INTERVAL_S`).
  `hospital_dashboard.py` uses these to keep the ambulance's marker
  moving live on the map, not just once at send-time.
- **Multiple ambulances at once** — `hospital_dashboard.py` now tracks
  ambulances in a dict keyed by `ambulance_id`, each with its own marker
  color (`utils.ambulance_color`) and its own entry in the new "Active
  Ambulances" list, so a second ambulance no longer overwrites the
  first's marker or details. `receiver.py` similarly lists every
  ambulance seen in the session with its own color.
- **Hospital bed availability** — each hospital dashboard has an
  Available/Full toggle (`utils.set_hospital_status`). The Ambulance
  Control Panel's hospital dropdown reads this (shared via
  `hospital_status.json`) and marks full hospitals with a 🚫 `(FULL)`
  label, and blocks sending an alert to one until it's refreshed as
  Available (a readonly `ttk.Combobox` can't truly grey out one row, so
  the label + send-time block is the closest equivalent).

## Live road routing & traffic-signal simulation (Ambulance Control Panel)

`sender.py` now plans a **real driving route** (not a straight line) and
finds the **actual traffic-signal junctions** along it, using free public
map services:

- **Nominatim** turns a typed address (e.g. "Alkapuri, Vadodara") into
  coordinates — or click anywhere on the map to drop a start pin instead.
- **OSRM** returns the fastest driving route to the selected hospital.
- **Overpass API** finds the real OpenStreetMap traffic-signal nodes
  within ~60 m of that route.

Click **Plan Route & Find Signals** to preview it, or just click
**Start Journey** to send the alert and watch it happen: the route is
drawn on the map, a signal marker is placed at every junction, and as
the animated ambulance marker moves along the road each signal turns
🟢 **GREEN** as it's approached (within ~300 m) and back to 🔴/⚪ once
the ambulance has crossed it (~60 m past). The same is mirrored as a
live text list ("Traffic Signals Ahead") next to the map, so the
sequence is clear even without watching the map closely. This part of
the simulation is local to the driver's own panel — the Traffic Signal
Control Center still separately turns green for the single junction it
represents, and hospitals still get notified as before.

Needs internet access (all three services above are public APIs). If
any of them is unreachable, the alert still sends normally — you'll see
a warning and the app falls back to no live route/signal simulation.

## Project files

```text
SmartEmergencyAmbulanceAlertSystem/
├── sender.py             # Ambulance Control Panel (GPS entry + map picker)
├── receiver.py           # Traffic Signal Control Center
├── hospital_dashboard.py # Hospital Dashboard (live map + routing)
├── gui.py                # Launcher for all three
├── utils.py               # Shared config, hospitals registry, DB, UDP helper
├── history.json
├── traffic_control.db       # created automatically on first run
├── requirements.txt
├── README.md
└── assets/
    ├── ambulance.png
    ├── traffic.png
    └── alarm.wav
```

## Hospitals

Hospitals are defined in `utils.HOSPITALS` — each has an id, display
name, lat/lon and its own UDP port:

```python
HOSPITALS = [
    {"id": "SEVASRAM", "name": "Sevasram Hospital", "lat": 22.3072, "lon": 73.1812, "port": 5010},
    {"id": "SSGH",     "name": "SSG Hospital (Civil)", "lat": 22.3039, "lon": 73.1758, "port": 5011},
    ...
]
```

Add, remove or edit hospitals here — `sender.py`'s dropdown and
`hospital_dashboard.py`'s picker both read from this same list, and the
database is auto-migrated to store `hospital_id` / `hospital_name` /
`latitude` / `longitude` even for an existing `traffic_control.db`.

## Database

The application automatically creates:

`traffic_control.db`

with this table:

`emergency_alerts`

Columns:

- id
- ambulance_id
- driver_name
- location
- destination
- emergency_level
- timestamp

No MySQL installation is required.

## Run

Open the project folder in VS Code.

First, install the one new dependency for the live map:

```bash
pip install tkintermapview
```

### Option A - launcher

```bash
python gui.py
```

Click, in order:

1. Start Traffic Signal Center
2. Open Hospital Dashboard (pick a hospital from the dropdown — open one
   window per hospital you want to demo)
3. Open Ambulance Control Panel

### Option B - separate terminals

Terminal 1:

```bash
python receiver.py
```

Terminal 2 (one per hospital you want live):

```bash
python hospital_dashboard.py
```

Terminal 3:

```bash
python sender.py
```

Always start `receiver.py` and the relevant `hospital_dashboard.py`
**before** sending an alert from `sender.py`, or that side simply won't
be running to receive it (the sender will still tell you which side
didn't acknowledge).

## Test data

Use:

```text
Ambulance ID: AB12BC45
Driver Name: Dhanunjaya
Current Location: Tirupati
Destination: SVIMS Hospital
Emergency Level: High
GPS: click "Pick on Map" and click anywhere, or type lat/lon directly
Hospital: pick from the dropdown (must match a hospital dashboard you've opened)
```

Click **SEND EMERGENCY ALERT**.

The Traffic Signal Center should:

1. Display the ambulance details (including GPS + routed hospital).
2. Change the live signal from RED to GREEN.
3. Play the alarm.
4. Save the alert to SQLite.
5. Update `history.json`.
6. Return the signal to RED after 8 seconds.

The matching Hospital Dashboard should:

1. Show a red banner with the ambulance ID and emergency level.
2. Drop a marker for the ambulance and one for the hospital on the map,
   with a line between them and the straight-line distance shown.
3. Auto-pan/zoom so both markers are visible.

The sender sends to both the traffic center and the chosen hospital and
reports back which side(s) acknowledged, so it's clear if either one
isn't running.

## Troubleshooting

### Traffic signal does not change

Make sure:

- `receiver.py` is running first.
- Both programs use the same `utils.py`.
- The receiver says `Listening on UDP 127.0.0.1:5005`.
- Windows Firewall is not blocking Python.

### Image not visible

Make sure:

```text
assets/traffic.png
```

exists.

The application also draws a live signal using Tkinter, so the project still works if the image cannot be loaded.

### Map shows a blank panel / "install" notice

- Run `pip install tkintermapview`, then restart `sender.py` /
  `hospital_dashboard.py`.
- Map tiles need internet access; markers, distance and routing still
  work offline, only the background tiles won't load.

### Route / traffic signals don't show up

- Needs internet access — OSRM, Overpass and Nominatim are all public
  web services with no local fallback for the actual road data.
- Overpass can be briefly rate-limited if you replan routes repeatedly;
  wait a few seconds and try again.
- A very short trip, or a road with genuinely no OSM-mapped signals,
  can legitimately return zero signals — the app will say so rather
  than fail.

### Hospital dashboard never receives the alert

- Confirm the **same hospital** is selected in `sender.py`'s dropdown as
  the one the dashboard was opened for — each hospital only listens on
  its own port and ignores alerts routed elsewhere.
- Make sure that hospital's `hospital_dashboard.py` window is open
  *before* you click SEND.

### Database

You do not need to manually create the database.

Delete `traffic_control.db` only if you want a completely fresh database.

## Notes

UDP is used for demonstration. Production emergency systems would require authentication, encryption, reliability, GPS, failover, audit logging and integration with actual traffic controllers.
