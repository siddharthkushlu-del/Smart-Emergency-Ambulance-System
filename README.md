# Smart Emergency Ambulance Alert System — Updated GPS/Hospital Discovery Version

This version keeps the existing Python/Tkinter/UDP architecture but fixes two major demo issues:

1. **10 km hospital discovery:** when the driver types a location or clicks the map, the app queries OpenStreetMap/Overpass for hospitals inside a **10 km radius**. The result shows distance, OSM facility tags, and any OSM-listed bed capacity. Participating hospitals from the project's local registry are merged into the result and use their **live free-bed count** from `hospital_status.json`.
2. **Real road tracking in the hospital dashboard:** the hospital dashboard no longer draws a straight line from the ambulance to the hospital. It fetches an OSRM driving route once and displays the remaining road geometry while the ambulance GPS marker moves.

## Important bed-availability limitation

OpenStreetMap can discover hospitals and some facility/capacity tags, but it does **not** provide reliable real-time free-bed availability. In this project, a hospital has a live bed count only when its dashboard is connected to the local project and updates `hospital_status.json`. Discovered OSM-only hospitals are clearly marked **live beds unavailable** rather than inventing a bed count.

## Run

```bash
pip install -r requirements.txt
python gui.py
```

For a manual multi-window demo, start:

```bash
python receiver.py
python hospital_dashboard.py
python sender.py
```

Internet is required for Nominatim, OSRM, and Overpass. Without internet, the local hospital registry and UDP alerts can still work, but dynamic discovery/road routing cannot.

## Demo flow

1. Start the Traffic Signal Center.
2. Start the Hospital Dashboard and select the hospital whose UDP port you want to monitor.
3. Start the Ambulance Control Panel.
4. **Click anywhere on the map** or type a place such as `Banjara Hills, Hyderabad`, `Andheri, Mumbai`, `Whitefield, Bengaluru`, or a village/town name and press Enter.
5. Wait for the **10 km scan** to finish.
6. The Nearby Hospitals tab lists discovered hospitals. Green means the project's connected dashboard reports free beds; blue means the hospital was discovered but has no live bed connection in this demo.
7. Select a connected hospital with free beds and press **Plan Route & Find Signals**.
8. Press **START JOURNEY**.
9. The ambulance marker follows the OSRM road geometry. The hospital dashboard receives live GPS pings and draws the road route rather than a straight line.

## Adding hospitals with live bed feeds

Edit `utils.py` and add a hospital to `HOSPITALS` with a unique UDP port and accurate coordinates. Then run a hospital dashboard for that hospital. The hospital staff can update the **Free beds** field directly in the dashboard.

Example:

```python
{"id": "MY_HOSPITAL", "name": "My Hospital", "lat": 19.0760, "lon": 72.8777, "port": 5020},
```

The OSM scan may find many additional hospitals automatically, but those hospitals cannot receive this project's emergency UDP alert until they are registered with a dashboard/port.


## Updated hospital network + traffic signal control

The current version uses a single **Hospital Network Dashboard** on UDP port 5090.
It mirrors the same hospitals discovered by the Ambulance Control Panel within a 10 km
radius and lets hospital staff set the free-bed count for any discovered hospital.
The bed values are stored in `hospital_status.json`, so the ambulance panel reads the
updated values on its next scan. Newly discovered OSM hospitals start at 0 beds until
staff explicitly enters a value; this avoids inventing real-time capacity.

The traffic route uses OSRM road geometry. OpenStreetMap/Overpass is queried for
traffic signals along the route and for a nearby street name. During the simulation a
signal progresses **RED -> YELLOW -> GREEN -> RED** as the ambulance approaches,
enters and passes the junction. The Traffic Signal Control Center shows the signal
number, signal name, street name and current state.

For a demo:

1. Start `python receiver.py`.
2. Start `python hospital_dashboard.py`.
3. Start `python sender.py`.
4. Click a location on the map.
5. Wait for the 10 km hospital scan.
6. In the Hospital Network Dashboard select a discovered hospital and set its free beds.
7. In the Ambulance Control Panel select that hospital, plan the route, and start the journey.
8. The Traffic Signal Control Center will show the real mapped signals and their street names.

Internet access is required for OSM/Overpass/Nominatim/OSRM. OpenStreetMap coverage
determines how many hospitals, street names and traffic signals can be found.

## Updated demo behavior

- The ambulance map scans a 10 km radius after a typed or clicked location is confirmed.
- The system keeps a compact shortlist of up to 8 accident-capable hospitals instead of displaying every clinic/hospital returned by OpenStreetMap.
- The same shortlist is sent to the Hospital Network Dashboard, so both dashboards show the same hospitals for the selected ambulance location.
- Hospital staff can set free beds for any hospital in the shortlist. Bed changes are immediately synchronized to the ambulance panel; a full selected hospital can trigger automatic selection of the nearest available hospital.
- The hospital dashboard draws the ambulance on the OSRM road geometry and does not draw a straight-line ambulance-to-hospital path.
- Traffic signals are discovered dynamically along the selected OSRM route. The Traffic Signal Control Center receives each signal's sequence, name/street when mapped, and RED -> YELLOW -> GREEN -> RED state transitions.
- Only the first upcoming signal controls the live signal at a time, so multiple junctions do not turn green simultaneously.
- If OpenStreetMap has no mapped signal on a sufficiently long route, four clearly labelled `Demo Traffic Signal` points are added along the actual route for a reliable classroom demonstration. They are not presented as real OSM signals.
- Hospital bed synchronization uses UDP port 5091 in addition to the hospital catalog port 5090.
