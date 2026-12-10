"""Ambulance Control Panel - UDP sender, with live road routing, a
traffic-signal simulation, a nearby-hospital scan and automatic diversion.

Flow:
  1. Driver fills in the form and either types a location (geocoded when
     you press Enter / leave the box) or clicks the map to drop a pin.
  2. EVERY time the location changes, the panel scans all known
     hospitals around it (nearest first, with free-bed counts) and shows
     them in the "Nearby Hospitals" tab and as markers on the map.
     With "Auto-pick" ticked, the nearest hospital WITH FREE BEDS is
     selected for you.
  3. The scan repeats every utils.RESCAN_INTERVAL_S seconds. If the
     selected hospital runs out of beds (e.g. SVIMS goes to 0), the panel
     switches to the next nearest hospital that has beds. If the
     ambulance is already moving, the route is re-planned from its
     CURRENT position, the old hospital is told the ambulance was
     diverted, and the new hospital + traffic center get a fresh alert.
  4. "Start Journey" sends the alert and animates the ambulance along the
     real road route; signals turn green as it approaches them.

Live routing needs internet (OSRM / Overpass / Nominatim). Without it the
alert still sends; only the road route / signal simulation is skipped.
"""

import json
import socket
import threading
import tkinter as tk
from tkinter import messagebox, ttk

import routing
import utils

try:
    import tkintermapview
    HAS_MAP = True
except ImportError:
    HAS_MAP = False

BG_MAIN = "#0d3b66"
BG_PANEL = "#ffffff"
FG_HEAD = "#ffffff"
ACCENT = "#1e88e5"
DANGER = "#c62828"
TEXT = "#0d3b66"

# Default starting point for the demo: Alkapuri, Vadodara.
DEFAULT_LAT, DEFAULT_LON = 22.3106, 73.1695
DEFAULT_LOCATION_TEXT = "Alkapuri, Vadodara"

SIGNAL_COLORS = {"pending": "#c62828", "yellow": "#ffb703", "green": "#20a84f", "passed": "#9e9e9e"}
SIGNAL_ROW_BG = {"pending": "white", "yellow": "#fff3cd", "green": "#c8f7c5", "passed": "#eeeeee"}
SIGNAL_ICON = {"pending": "🔴", "yellow": "🟡", "green": "🟢", "passed": "⚪"}
SIGNAL_LABEL = {"pending": "RED", "yellow": "YELLOW — ambulance approaching", "green": "GREEN — ambulance entering", "passed": "passed, back to RED"}

YELLOW_M = 800   # signal changes to yellow before the ambulance reaches it
GREEN_M = 180      # signal changes to green just before entering the junction
PASS_M = 50        # distance past a signal before it's considered crossed
TICK_MS = 200


class AmbulanceSenderApp:
    def __init__(self, root):
        self.root = root
        self.root.title("🚑 Ambulance Control Panel")
        self.root.geometry("1240x860")
        self.root.configure(bg=BG_MAIN)

        self.map_widget = None
        self.start_coords = (DEFAULT_LAT, DEFAULT_LON)   # (lat, lon) of the start pin
        self.current_pos = None       # live ambulance position while moving
        self.route = None             # dict from routing.get_route
        self.signals = []             # dicts: lat, lon, progress_m, state, marker
        self.cum = []                 # cumulative distances along route
        self.start_marker = None
        self.hospital_marker = None
        self.ambulance_marker = None
        self.route_path = None
        self.journey_running = False
        self._journey_after_id = None
        self._route_stamp = None      # (start_coords, hospital_id) route was planned for

        self._last_location_text = DEFAULT_LOCATION_TEXT  # text start_coords corresponds to
        self._geocoding_text = None
        self.nearby_rows = []
        self.nearby_markers = []
        self._nearby_signature = None
        self._marker_hospital_id = None
        self._scan_time = ""
        self._diverting = False
        self._journey_alert = None
        self._journey_hospital = None
        self._journey_ambulance_id = "?"
        self._rescan_after_id = None
        self._scan_generation = 0
        self._scan_in_progress = False
        self._scan_callbacks = []
        self._bed_sync_sock = None
        self._bed_sync_stop = threading.Event()

        self._build_ui()
        self._start_bed_sync_listener()
        self.scan_nearby("location")
        self._rescan_after_id = self.root.after(
            int(utils.RESCAN_INTERVAL_S * 1000), self._periodic_rescan
        )
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    # ------------------------------------------------------------------ UI

    def _build_ui(self):
        header = tk.Frame(self.root, bg=BG_MAIN)
        header.pack(fill="x", pady=(10, 6))

        tk.Label(
            header, text="🚑  AMBULANCE CONTROL PANEL",
            bg=BG_MAIN, fg=FG_HEAD, font=("Segoe UI", 18, "bold")
        ).pack()
        tk.Label(
            header,
            text=f"Emergency Alert • Traffic UDP {utils.HOST}:{utils.PORT} • Live road routing • "
                 f"Hospital scan every {utils.RESCAN_INTERVAL_S:g}s",
            bg=BG_MAIN, fg="#cbd5e1", font=("Segoe UI", 10, "italic")
        ).pack()

        body = tk.Frame(self.root, bg=BG_MAIN)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 10))

        # ---------------- Left: form + tabs ----------------
        left = tk.Frame(body, bg=BG_MAIN, width=400)
        left.pack(side="left", fill="y", padx=(0, 10))
        left.pack_propagate(False)

        panel = tk.Frame(left, bg=BG_PANEL)
        panel.pack(fill="x")

        self.entries = {}
        fields = [
            ("Ambulance ID", "ambulance_id"),
            ("Driver Name", "driver_name"),
            ("Current Location (type + Enter, or click the map)", "location"),
            ("Destination", "destination"),
        ]
        for label_text, key in fields:
            row = tk.Frame(panel, bg=BG_PANEL)
            row.pack(fill="x", padx=16, pady=3)
            tk.Label(row, text=label_text, bg=BG_PANEL, fg=TEXT,
                     font=("Segoe UI", 10, "bold"), anchor="w").pack(fill="x")
            entry = tk.Entry(row, font=("Segoe UI", 10), bd=1, relief="solid")
            entry.pack(fill="x", ipady=4, pady=(3, 0))
            self.entries[key] = entry

        self.entries["location"].insert(0, DEFAULT_LOCATION_TEXT)
        self.entries["destination"].insert(0, "Hospital (see dropdown below)")
        # Scan for hospitals as soon as a typed location is confirmed.
        self.entries["location"].bind("<Return>", lambda e: self._ensure_location(lambda: None, quiet=True))
        self.entries["location"].bind("<FocusOut>", lambda e: self._ensure_location(lambda: None, quiet=True))

        hosp_row = tk.Frame(panel, bg=BG_PANEL)
        hosp_row.pack(fill="x", padx=16, pady=3)
        hosp_label_row = tk.Frame(hosp_row, bg=BG_PANEL)
        hosp_label_row.pack(fill="x")
        tk.Label(hosp_label_row, text="Hospital", bg=BG_PANEL, fg=TEXT,
                 font=("Segoe UI", 10, "bold"), anchor="w").pack(side="left")
        tk.Button(
            hosp_label_row, text="🔄 Scan now", bg=BG_PANEL, fg="#1e88e5",
            font=("Segoe UI", 8, "underline"), bd=0, cursor="hand2",
            command=lambda: self.scan_nearby("periodic")
        ).pack(side="right")

        self._hospital_labels = {}  # display label -> hospital dict
        self.hospital_var = tk.StringVar()
        self.hospital_combo = ttk.Combobox(
            hosp_row, textvariable=self.hospital_var,
            state="readonly", font=("Segoe UI", 10)
        )
        self.hospital_combo.pack(fill="x", ipady=3, pady=(3, 0))
        self.hospital_combo.bind("<<ComboboxSelected>>", self._on_hospital_selected)
        self._refresh_hospital_choices(initial=True)

        self.auto_pick_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            hosp_row, text="Auto-pick nearest hospital with free beds",
            variable=self.auto_pick_var, command=self._on_auto_pick_toggled,
            bg=BG_PANEL, fg=TEXT, activebackground=BG_PANEL, selectcolor="white",
            font=("Segoe UI", 9), anchor="w"
        ).pack(fill="x", pady=(4, 0))

        level_row = tk.Frame(panel, bg=BG_PANEL)
        level_row.pack(fill="x", padx=16, pady=(3, 8))
        tk.Label(level_row, text="Emergency Level", bg=BG_PANEL, fg=TEXT,
                 font=("Segoe UI", 10, "bold"), anchor="w").pack(fill="x")
        self.level_var = tk.StringVar(value="High")
        ttk.Combobox(
            level_row, textvariable=self.level_var, values=["Low", "Medium", "High"],
            state="readonly", font=("Segoe UI", 10)
        ).pack(fill="x", ipady=3, pady=(3, 0))

        btns = tk.Frame(left, bg=BG_MAIN)
        btns.pack(fill="x", pady=6)

        self.plan_btn = tk.Button(
            btns, text="🧭 Plan Route & Find Signals", bg="#455a64", fg="white",
            font=("Segoe UI", 10, "bold"), bd=0, cursor="hand2", command=self.plan_route
        )
        self.plan_btn.pack(fill="x", ipady=6, pady=(0, 5))

        self.start_btn = tk.Button(
            btns, text="🚨  START JOURNEY (SEND ALERT)", bg=DANGER, fg="white",
            font=("Segoe UI", 11, "bold"), bd=0, cursor="hand2", command=self.start_journey
        )
        self.start_btn.pack(fill="x", ipady=9, pady=(0, 5))

        tk.Button(
            btns, text="Clear", bg="#e0e0e0", fg=TEXT, font=("Segoe UI", 10),
            bd=0, cursor="hand2", command=self.clear_form
        ).pack(fill="x", ipady=4)

        # Tabs: nearby hospitals / traffic signals
        self.notebook = ttk.Notebook(left)
        self.notebook.pack(fill="both", expand=True, pady=(6, 0))

        hosp_tab = tk.Frame(self.notebook, bg=BG_MAIN)
        sig_tab = tk.Frame(self.notebook, bg=BG_MAIN)
        self.notebook.add(hosp_tab, text="🏥 Nearby Hospitals")
        self.notebook.add(sig_tab, text="🚦 Signals Ahead")

        self.nearby_listbox = self._make_listbox(hosp_tab)
        self.signal_listbox = self._make_listbox(sig_tab)
        self.signal_listbox.insert(tk.END, "Plan a route to see traffic signals here.")

        # ---------------- Right: live map ----------------
        map_panel = tk.Frame(body, bg="white")
        map_panel.pack(side="left", fill="both", expand=True)

        if HAS_MAP:
            self.map_widget = tkintermapview.TkinterMapView(map_panel, corner_radius=0)
            # OSM blocks this app (HTTP 403) and CARTO needs an API key, so use
            # the Google road-map tiles that tkintermapview documents. Demo use only.
            # Fallback if these ever fail: Esri (note the z/y/x order):
            #   "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}"
            self.map_widget.set_tile_server(
                "https://mt0.google.com/vt/lyrs=m&hl=en&x={x}&y={y}&z={z}&s=Ga",
                max_zoom=19,
            )
            self.map_widget.pack(fill="both", expand=True)
            self.map_widget.set_position(DEFAULT_LAT, DEFAULT_LON)
            self.map_widget.set_zoom(12)
            self.map_widget.add_left_click_map_command(self._map_clicked)
        else:
            self.map_widget = None
            tk.Label(
                map_panel,
                text="Live map & routing need the tkintermapview package.\n\n"
                     "Install it with:\npip install tkintermapview",
                bg="white", fg=DANGER, font=("Segoe UI", 13, "bold"), justify="center"
            ).pack(expand=True)

        self.status_var = tk.StringVar(value="Ready. Type a location (Enter) or click the map to scan nearby hospitals.")
        tk.Label(
            self.root, textvariable=self.status_var, bg=BG_MAIN, fg="#cbd5e1",
            font=("Segoe UI", 9), wraplength=1200, justify="left"
        ).pack(side="bottom", pady=6, padx=16, anchor="w")

    @staticmethod
    def _make_listbox(parent):
        scrollbar = tk.Scrollbar(parent)
        scrollbar.pack(side="right", fill="y")
        listbox = tk.Listbox(
            parent, font=("Segoe UI", 9), yscrollcommand=scrollbar.set,
            activestyle="none", selectmode="none"
        )
        listbox.pack(fill="both", expand=True)
        scrollbar.config(command=listbox.yview)
        return listbox

    # ------------------------------------------------ hospital bed sync

    def _start_bed_sync_listener(self):
        threading.Thread(target=self._listen_bed_updates, daemon=True).start()

    def _listen_bed_updates(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._bed_sync_sock = sock
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.settimeout(1.0)
            sock.bind((utils.HOST, utils.HOSPITAL_SYNC_PORT))
            while not self._bed_sync_stop.is_set():
                try:
                    data, _ = sock.recvfrom(utils.BUFFER_SIZE)
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    msg = json.loads(data.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if msg.get("type") != "bed_update":
                    continue
                hid = str(msg.get("hospital_id", ""))
                try:
                    beds = max(0, int(msg.get("beds", 0)))
                except (TypeError, ValueError):
                    continue
                utils.set_hospital_beds(hid, beds)
                self.root.after(0, self._apply_bed_update, hid, beds)
        finally:
            try: sock.close()
            except OSError: pass

    def _apply_bed_update(self, hospital_id, beds):
        for row in self.nearby_rows:
            if str(row.get("id")) == hospital_id:
                row["beds"] = beds
        current = self._current_hospital()
        current_is_full = bool(current and str(current.get("id")) == hospital_id and beds <= 0)
        if current and str(current.get("id")) == hospital_id:
            current["beds"] = beds

        replacement = None
        if current_is_full:
            available = [
                r for r in self.nearby_rows
                if r.get("connected") and r.get("beds", 0) > 0 and str(r.get("id")) != hospital_id
            ]
            available.sort(key=lambda r: float(r.get("distance_km", 99999) or 99999))
            replacement = available[0] if available else None

        self._refresh_hospital_choices(select_id=replacement["id"] if replacement else None)
        self._render_nearby()
        self._sync_nearby_markers()
        if replacement:
            self.status_var.set(
                f"🔀 {hospital_id} is FULL. Automatically selected {replacement['name']} "
                f"({replacement.get('beds', 0)} free beds)."
            )
        else:
            self.status_var.set(f"🏥 Bed update received: {hospital_id} now has {beds} free bed(s).")

    # ------------------------------------------------- location handling

    def _set_start(self, lat, lon, marker=True):
        """Make (lat, lon) the ambulance's start and drop any stale route."""
        self.start_coords = (lat, lon)
        self.current_pos = (lat, lon)
        self._clear_route_drawing()
        if self.map_widget:
            if self.start_marker:
                self.start_marker.delete()
                self.start_marker = None
            if marker:
                self.start_marker = self.map_widget.set_marker(
                    lat, lon, text="🚑 Start",
                    marker_color_circle="#1e88e5", marker_color_outside="#0d3b66"
                )

    def _clear_route_drawing(self):
        self.route = None
        self._route_stamp = None
        self.cum = []
        for s in self.signals:
            if s.get("marker"):
                s["marker"].delete()
        self.signals = []
        if self.map_widget:
            if self.route_path:
                self.route_path.delete()
                self.route_path = None
            if self.ambulance_marker:
                self.ambulance_marker.delete()
                self.ambulance_marker = None
        self._rebuild_signal_list()

    def _map_clicked(self, coords):
        if self.journey_running or self._diverting:
            return
        lat, lon = coords
        self._set_start(lat, lon)

        pin_text = f"Map pin {lat:.5f}, {lon:.5f}"
        self.entries["location"].delete(0, tk.END)
        self.entries["location"].insert(0, pin_text)
        self._last_location_text = pin_text
        self.status_var.set(f"📍 Start point set to {lat:.5f}, {lon:.5f}. Scanning nearby hospitals...")

        # Nice-to-have: replace "Map pin ..." with a real place name.
        def worker():
            name = routing.reverse_geocode(lat, lon)
            if name:
                self.root.after(0, self._apply_place_name, pin_text, name)
        threading.Thread(target=worker, daemon=True).start()

        self.scan_nearby("location")

    def _apply_place_name(self, pin_text, name):
        if self.entries["location"].get().strip() != pin_text:
            return   # user typed something else meanwhile
        self.entries["location"].delete(0, tk.END)
        self.entries["location"].insert(0, name)
        self._last_location_text = name

    def _ensure_location(self, callback, on_fail=None, quiet=False):
        """Make sure start_coords matches the text in the location box
        (geocoding it if the text changed), rescan hospitals, then call
        callback(). quiet=True is used for Enter/focus-out: no dialogs."""
        if self.journey_running or self._diverting:
            if not quiet:
                callback()
            return

        text = self.entries["location"].get().strip()
        if not text:
            if not quiet:
                messagebox.showwarning("Missing location", "Please enter a current location or click the map.")
                if on_fail:
                    on_fail()
            return

        if text == self._last_location_text and self.start_coords:
            callback()
            return
        if quiet and text == self._geocoding_text:
            return   # already looking this one up (Enter + focus-out)

        self._geocoding_text = text
        self.status_var.set(f"🔎 Looking up “{text}”...")

        def worker():
            found = routing.geocode(text)
            self.root.after(0, done, found)

        def done(found):
            self._geocoding_text = None
            if self.entries["location"].get().strip() != text:
                return   # text changed again; a newer lookup will handle it
            if not found:
                msg = ("Could not find that location. Add more detail (e.g. 'Tirupati, Andhra Pradesh') "
                       "or click the map. (Needs internet for address lookup.)")
                self.status_var.set(f"⚠ {msg}")
                if not quiet:
                    messagebox.showwarning("Location not found", msg)
                if on_fail:
                    on_fail()
                return
            self._last_location_text = text
            self._set_start(found[0], found[1])
            self.status_var.set(f"📍 Located: {found[2]}")
            self.scan_nearby("location")
            callback()

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------- hospital scanning

    def _scan_origin(self):
        if self.journey_running and self.current_pos:
            return self.current_pos
        return self.start_coords

    def _periodic_rescan(self):
        try:
            self.scan_nearby("periodic")
        finally:
            self._rescan_after_id = self.root.after(
                int(utils.RESCAN_INTERVAL_S * 1000), self._periodic_rescan
            )

    def scan_nearby(self, reason="periodic", on_done=None):
        """Discover hospitals within the configured radius.

        OpenStreetMap supplies the physical hospital list/facility tags.
        Participating hospitals from utils.HOSPITALS are merged into that
        list and their dashboard-reported free-bed count is used for live
        selection. Unknown OSM hospitals are shown as "live bed feed not
        connected" rather than inventing an availability value.
        """
        if self._diverting:
            return
        if self._scan_in_progress:
            if on_done:
                self._scan_callbacks.append(on_done)
            return
        origin = self._scan_origin()
        if not origin:
            return

        self._scan_generation += 1
        generation = self._scan_generation
        self._scan_in_progress = True
        if on_done:
            self._scan_callbacks.append(on_done)
        self.status_var.set(
            f"🔎 Scanning {utils.SCAN_RADIUS_KM:g} km for accident-capable hospitals and live bed feeds..."
        )

        def worker():
            beds = utils.get_hospital_beds()
            merged = []
            # Registered hospitals are part of the same network dashboard.
            for h in utils.HOSPITALS:
                d = utils.haversine_km(origin[0], origin[1], h["lat"], h["lon"])
                if d <= utils.SCAN_RADIUS_KM:
                    row = dict(h)
                    row.update({
                        "distance_km": d,
                        "beds": beds.get(h["id"], 0),
                        "connected": True,
                        "facilities": ["Live bed dashboard", "Emergency routing"],
                        "source": "Project hospital registry",
                    })
                    merged.append(row)

            # Discover EVERY OSM hospital in the 10 km radius and put it into
            # the same hospital network. Unknown hospitals start at 0 beds
            # until hospital staff explicitly sets their count.
            osm_rows = routing.get_nearby_hospitals(origin[0], origin[1], utils.SCAN_RADIUS_KM)
            for osm in osm_rows:
                osm["distance_km"] = utils.haversine_km(origin[0], origin[1], osm["lat"], osm["lon"])
                duplicate = next((r for r in merged if utils.haversine_km(r["lat"], r["lon"], osm["lat"], osm["lon"]) < 0.20), None)
                if duplicate:
                    duplicate["facilities"] = sorted(set((duplicate.get("facilities") or []) + (osm.get("facilities") or [])))
                    continue
                osm["beds"] = beds.get(osm["id"], 0)
                osm["connected"] = True
                osm["port"] = utils.HOSPITAL_NETWORK_PORT
                osm["source"] = "OpenStreetMap + Hospital Network Dashboard"
                merged.append(osm)

            merged.sort(key=lambda r: r["distance_km"])
            # Show only a compact shortlist of accident-capable hospitals.
            # Both dashboards consume this exact same catalog.
            merged = utils.select_accident_hospitals(merged, utils.MAX_VISIBLE_HOSPITALS)
            merged.sort(key=lambda r: float(r.get("distance_km", 99999) or 99999))
            utils.save_hospital_network(merged)
            utils.send_udp_fire_and_forget({
                "type": "hospital_catalog",
                "hospitals": merged,
                "origin": {"lat": origin[0], "lon": origin[1]},
            }, utils.HOST, utils.HOSPITAL_NETWORK_PORT)
            self.root.after(0, self._scan_ready, generation, origin, merged, reason)

        threading.Thread(target=worker, daemon=True).start()

    def _scan_ready(self, generation, origin, rows, reason):
        if generation != self._scan_generation:
            return
        self._scan_in_progress = False
        self.nearby_rows = rows
        self._scan_time = utils.current_timestamp()[11:]

        # Only connected hospitals can receive this project's UDP alert.
        connected = sorted(
            [r for r in rows if r.get("connected") and r.get("beds", 0) > 0],
            key=lambda r: float(r.get("distance_km", 99999) or 99999)
        )
        by_id = {r["id"]: r for r in rows}
        current = self._current_hospital()
        cur_row = by_id.get(current["id"]) if current else None
        best = connected[0] if connected else None

        target = None
        if best is not None:
            if cur_row is None:
                target = best
            elif reason == "location" and self.auto_pick_var.get() and best["id"] != cur_row["id"]:
                target = best
            elif cur_row.get("beds", 0) <= 0:
                target = best

        old_hospital = current
        switched = bool(target and (cur_row is None or target["id"] != cur_row["id"]))
        self._refresh_hospital_choices(select_id=target["id"] if switched else None)
        self._render_nearby()
        self._sync_nearby_markers()

        if switched:
            self.status_var.set(
                f"🏥 Nearest connected hospital with free beds: {target['name']} "
                f"({target['distance_km']:.1f} km, {target['beds']} beds)."
            )
            if old_hospital and self.journey_running:
                self._divert_journey(old_hospital, self._current_hospital())
            elif reason == "location" and self.map_widget:
                hosp = self._current_hospital()
                if hosp:
                    self._fit_bounds([origin, (hosp["lat"], hosp["lon"])])
        elif not connected:
            self.status_var.set(
                f"⚠ No selected accident hospital within {utils.SCAN_RADIUS_KM:g} km currently reports free beds. "
                "OSM hospitals are shown below; their live bed feed is not connected to this demo."
            )
        else:
            self.status_var.set(
                f"✅ Showing {len(rows)} accident-capable hospital(s) within {utils.SCAN_RADIUS_KM:g} km; "
                f"{len(connected)} connected hospital(s) report free beds."
            )

        callbacks = self._scan_callbacks[:]
        self._scan_callbacks.clear()
        for callback in callbacks:
            try:
                callback()
            except Exception as exc:
                print(f"[scan callback] {exc}")

    def _render_nearby(self):
        lb = self.nearby_listbox
        lb.delete(0, tk.END)
        if not self.nearby_rows:
            lb.insert(tk.END, "No hospitals found in the scan radius.")
            return
        origin = self._scan_origin()
        lb.insert(
            tk.END,
            f"Scanned {self._scan_time} • {utils.SCAN_RADIUS_KM:g} km around {origin[0]:.4f}, {origin[1]:.4f}"
        )
        lb.itemconfig(0, {"fg": "#607d8b"})
        current = self._current_hospital()
        for i, r in enumerate(self.nearby_rows, start=1):
            connected = bool(r.get("connected"))
            beds = r.get("beds")
            if connected:
                availability = f"{beds} beds free" if beds and beds > 0 else "FULL (0 beds)"
                icon = "🟢" if beds and beds > 0 else "🔴"
            else:
                listed = r.get("listed_beds")
                availability = (
                    f"beds: {listed} listed on OSM, live availability not connected"
                    if listed is not None else
                    "beds: live availability not connected"
                )
                icon = "🔵"
            facilities = "; ".join(r.get("facilities") or []) or "Facility details not listed"
            tag = " ◀ DESTINATION" if current and current["id"] == r["id"] else ""
            lb.insert(
                tk.END,
                f"{i}. {icon} {r['name']} — {r['distance_km']:.1f} km — {availability}{tag}\n   {facilities}"
            )
            idx = lb.size() - 1
            if tag:
                lb.itemconfig(idx, {"bg": "#e3f2fd"})
            elif connected and (beds is None or beds <= 0):
                lb.itemconfig(idx, {"fg": "#c62828"})

    def _sync_nearby_markers(self):
        """Show discovered hospitals within 10 km on the map."""
        if not self.map_widget:
            return
        current = self._current_hospital()
        cur_id = current["id"] if current else None
        shown = [r for r in self.nearby_rows if r["id"] != cur_id][:20]
        signature = tuple((r["id"], r.get("beds"), r.get("connected")) for r in shown)
        if signature == self._nearby_signature:
            return
        self._nearby_signature = signature
        for m in self.nearby_markers:
            m.delete()
        self.nearby_markers = []
        for r in shown:
            if r.get("connected"):
                beds = r.get("beds", 0)
                fill = "#20a84f" if beds > 0 else "#c62828"
                text = f"🏥 {r['name']} ({beds} beds)" if beds > 0 else f"🏥 {r['name']} (FULL)"
            else:
                fill = "#1565c0"
                listed = r.get("listed_beds")
                suffix = f" (OSM lists {listed} beds; live unavailable)" if listed is not None else " (live beds unavailable)"
                text = f"🏥 {r['name']}{suffix}"
            self.nearby_markers.append(self.map_widget.set_marker(
                r["lat"], r["lon"], text=text,
                marker_color_circle=fill, marker_color_outside="#222222"
            ))

    def _refresh_hospital_choices(self, initial=False, select_id=None):
        """Build the destination list from the latest 10 km discovery scan."""
        previous = None if initial else self._current_hospital()
        target_id = select_id or (previous["id"] if previous else None)

        rows = list(self.nearby_rows)
        if not rows:
            origin = self._scan_origin()
            for r in utils.rank_hospitals(origin[0], origin[1]):
                if r["distance_km"] <= utils.SCAN_RADIUS_KM:
                    r["connected"] = True
                    r["facilities"] = ["Live bed dashboard"]
                    r["source"] = "Project hospital registry"
                    rows.append(r)

        labels, mapping = [], {}
        for row in rows:
            if row.get("connected"):
                beds = row.get("beds", 0)
                label = (f"🚫 {row['name']} • {row['distance_km']:.1f} km (FULL)"
                         if beds <= 0 else
                         f"{row['name']} • {row['distance_km']:.1f} km ({beds} beds)")
            else:
                label = f"🗺 {row['name']} • {row['distance_km']:.1f} km (live beds unavailable)"
            labels.append(label)
            mapping[label] = row

        self._hospital_labels = mapping
        self.hospital_combo["values"] = labels

        chosen = labels[0] if labels else ""
        if target_id:
            for label, hosp in mapping.items():
                if hosp["id"] == target_id:
                    chosen = label
                    break
        self.hospital_var.set(chosen)
        self._update_hospital_marker()

    def _current_hospital(self):
        return self._hospital_labels.get(self.hospital_var.get())

    def _on_hospital_selected(self, event=None):
        self._update_hospital_marker()
        self._render_nearby()
        self._sync_nearby_markers()
        hospital = self._current_hospital()
        if hospital and hospital.get("connected") and hospital.get("beds", 0) <= 0:
            self.status_var.set(
                f"🚫 {hospital['name']} has no free beds — the next scan will switch to the nearest connected hospital that does."
            )
        elif hospital and not hospital.get("connected"):
            self.status_var.set(
                f"🗺 {hospital['name']} was discovered from OpenStreetMap, but its live bed feed is not connected to this demo."
            )

    def _on_auto_pick_toggled(self):
        if self.auto_pick_var.get():
            self.scan_nearby("location")

    def _update_hospital_marker(self):
        hospital = self._current_hospital()
        if not hospital:
            return
        self.entries["destination"].delete(0, tk.END)
        self.entries["destination"].insert(0, hospital["name"])
        if self.map_widget and self._marker_hospital_id != hospital["id"]:
            if self.hospital_marker:
                self.hospital_marker.delete()
            self.hospital_marker = self.map_widget.set_marker(
                hospital["lat"], hospital["lon"], text=f"🏥 {hospital['name']}",
                marker_color_circle="#6a1b9a", marker_color_outside="#3a0a5c"
            )
            self._marker_hospital_id = hospital["id"]

    def _fit_bounds(self, points):
        if not self.map_widget or not points:
            return
        lats = [p[0] for p in points]
        lons = [p[1] for p in points]
        mid_lat = (min(lats) + max(lats)) / 2
        mid_lon = (min(lons) + max(lons)) / 2
        span_km = utils.haversine_km(min(lats), min(lons), max(lats), max(lons))
        if span_km < 2:
            zoom = 14
        elif span_km < 6:
            zoom = 12
        elif span_km < 15:
            zoom = 11
        elif span_km < 40:
            zoom = 9
        elif span_km < 200:
            zoom = 7
        else:
            zoom = 5
        self.map_widget.set_position(mid_lat, mid_lon)
        self.map_widget.set_zoom(zoom)

    # --------------------------------------------------------- route plan

    def plan_route(self, on_done=None):
        """Button handler: make sure the location is resolved, then route."""
        self._ensure_location(
            lambda: self._plan_for_current(on_done),
            on_fail=(lambda: on_done(False)) if on_done else None
        )

    def _plan_for_current(self, on_done=None):
        hospital = self._current_hospital()
        if not hospital:
            messagebox.showwarning("Missing hospital", "Please select a hospital.")
            if on_done:
                on_done(False)
            return
        origin = self.start_coords
        stamp = (origin, hospital["id"])
        if self.route and self._route_stamp == stamp:
            if on_done:
                on_done(True)
            return
        self._fetch_route(origin, hospital, stamp, on_done)

    def _fetch_route(self, origin, hospital, stamp, on_done):
        self.plan_btn.configure(state="disabled", text="🧭 Planning route...")
        self.status_var.set(f"🧭 Planning road route to {hospital['name']} (needs internet)...")

        def worker():
            route = routing.get_route(origin[0], origin[1], hospital["lat"], hospital["lon"])
            if not route:
                self.root.after(0, self._route_ready, False,
                                "Could not fetch a road route (check your internet connection).",
                                on_done, stamp)
                return
            signals = routing.get_traffic_signals_along_route(route["points"])
            self.root.after(0, self._route_ready, True, (route, signals), on_done, stamp)

        threading.Thread(target=worker, daemon=True).start()

    def _route_ready(self, success, payload, on_done, stamp):
        self.plan_btn.configure(state="normal", text="🧭 Plan Route & Find Signals")

        if not success:
            self.status_var.set(f"⚠ {payload}")
            if on_done:
                on_done(False)
            return

        route, signals = payload
        self._clear_route_drawing()          # removes stale markers/path first
        self.route = route
        self._route_stamp = stamp
        self.signals = [dict(s, state="pending", marker=None) for s in signals]
        self.cum = utils.cumulative_distances_m(route["points"])

        self._draw_route_on_map()
        self._rebuild_signal_list()
        self._draw_signal_markers()

        km = route["distance_m"] / 1000
        mins = route["duration_s"] / 60
        self.status_var.set(
            f"✅ Route found: {km:.1f} km, ~{mins:.0f} min by road • {len(self.signals)} "
            f"traffic signal(s) along the way."
        )
        if on_done:
            on_done(True)

    def _draw_route_on_map(self):
        if not self.map_widget or not self.route:
            return
        points = self.route["points"]
        if self.start_coords and not self.start_marker:
            self.start_marker = self.map_widget.set_marker(
                self.start_coords[0], self.start_coords[1], text="🚑 Start",
                marker_color_circle="#1e88e5", marker_color_outside="#0d3b66"
            )
        if self.route_path:
            self.route_path.delete()
        self.route_path = self.map_widget.set_path(points)
        self._fit_bounds(points)

    def _rebuild_signal_list(self):
        self.signal_listbox.delete(0, tk.END)
        if not self.signals:
            self.signal_listbox.insert(tk.END, "No traffic signals found on this route.")
            return
        for i, s in enumerate(self.signals):
            name = s.get("name", "Traffic Signal")
            street = s.get("street", "Street name unavailable")
            self.signal_listbox.insert(
                tk.END, f"{i + 1}. {name} • {street} • {s['progress_m'] / 1000:.2f} km   {SIGNAL_ICON['pending']} RED"
            )

    def _draw_signal_markers(self):
        if not self.map_widget:
            return
        for s in self.signals:
            if s["marker"]:
                s["marker"].delete()
            s["marker"] = self.map_widget.set_marker(
                s["lat"], s["lon"], text="🚦",
                marker_color_circle=SIGNAL_COLORS["pending"], marker_color_outside="#222222"
            )

    # ----------------------------------------------------------- dispatch

    def start_journey(self):
        if self.journey_running:
            messagebox.showinfo("Journey in progress", "The ambulance is already en route on the map.")
            return

        self.start_btn.configure(state="disabled", text="🔎 Locating & scanning hospitals...")

        def fail():
            self.start_btn.configure(state="normal", text="🚨  START JOURNEY (SEND ALERT)")

        def proceed():
            partial = {key: entry.get().strip() for key, entry in self.entries.items()}
            partial["emergency_level"] = self.level_var.get()
            partial["timestamp"] = utils.current_timestamp()

            ok, msg = utils.validate_alert(partial)
            if not ok:
                messagebox.showwarning("Missing information", msg)
                fail()
                return

            # Fresh asynchronous scan right before dispatch. The callback
            # runs only after the 10 km OSM scan + local bed merge finishes.
            previous = self._current_hospital()

            def after_scan():
                hospital = self._current_hospital()
                diverted_note = ""
                if previous and hospital and previous["id"] != hospital["id"]:
                    diverted_note = f"{previous['name']} had no free beds → routed to {hospital['name']}."
                    partial["destination"] = hospital["name"]

                if not hospital or not hospital.get("connected"):
                    messagebox.showwarning(
                        "Hospital not connected",
                        "This hospital was discovered from OpenStreetMap, but it does not have a live\n\n"
                        "bed/dashboard connection in this project yet. Select a connected hospital\n\n"
                        "with a reported bed count for the emergency alert."
                    )
                    fail()
                    return

                if hospital.get("beds", 0) <= 0:
                    messagebox.showwarning(
                        "No beds available",
                        "The selected hospital currently reports 0 free beds.\n\n"
                        "Select another connected hospital or update the hospital dashboard."
                    )
                    fail()
                    return

                self.start_btn.configure(text="🧭 Planning route...")

                def after_route(route_ok):
                    self.start_btn.configure(state="normal", text="🚨  START JOURNEY (SEND ALERT)")
                    self._dispatch_alert(partial, hospital, route_ok, diverted_note)

                self._plan_for_current(after_route)

            self.scan_nearby("dispatch", on_done=after_scan)

        self._ensure_location(proceed, on_fail=fail)

    def _dispatch_alert(self, partial, hospital, route_ok, diverted_note=""):
        self._journey_hospital = hospital
        self._journey_ambulance_id = partial.get("ambulance_id", "?")

        lat, lon = self.start_coords
        alert = dict(partial)
        alert["type"] = utils.MSG_ALERT
        alert["latitude"] = f"{lat:.5f}"
        alert["longitude"] = f"{lon:.5f}"
        alert["hospital_id"] = hospital["id"]
        alert["hospital_name"] = hospital["name"]
        alert["hospital_latitude"] = hospital.get("lat")
        alert["hospital_longitude"] = hospital.get("lon")
        alert["route_points"] = [{"lat": p[0], "lon": p[1]} for p in (self.route["points"] if self.route else [])]
        alert["signals"] = [dict((k, s.get(k)) for k in ("lat", "lon", "progress_m", "name", "street", "ref", "simulated")) for s in self.signals]
        self._journey_alert = dict(alert)

        # Traffic Control only needs the ambulance details + route signal plan.
        # Sending the full OSRM geometry can exceed the old UDP receive buffer and
        # makes the control room appear blank. Keep the traffic packet compact.
        traffic_alert = dict(alert)
        traffic_alert.pop("route_points", None)
        traffic_reply, traffic_err = utils.send_udp_json(traffic_alert, utils.HOST, utils.PORT)
        hospital_port = utils.HOSPITAL_NETWORK_PORT
        hosp_reply, hosp_err = utils.send_udp_json(alert, utils.HOST, hospital_port)

        lines = []
        if diverted_note:
            lines.append(f"🔀 {diverted_note}")
        if traffic_reply and traffic_reply.get("status") == "received":
            lines.append("✅ Traffic Signal Center received the alert (main signal turning GREEN).")
        else:
            lines.append(f"⚠ Traffic Signal Center did not confirm ({traffic_err or 'no ack'}). Is receiver.py running?")

        if hosp_reply and hosp_reply.get("status") == "received":
            lines.append(f"✅ {hospital['name']} dashboard received the alert.")
        else:
            lines.append(f"⚠ {hospital['name']} dashboard did not confirm ({hosp_err or 'no ack'}). Is its dashboard running?")

        if route_ok and self.route:
            lines.append(
                f"🧭 Live route on the map: {self.route['distance_m']/1000:.1f} km, "
                f"{len(self.signals)} traffic signal(s) — watch them turn green as the ambulance nears them."
            )
        else:
            lines.append("⚠ Road route / traffic-signal simulation unavailable (routing service unreachable).")

        self.status_var.set("  ".join(lines))
        messagebox.showinfo("Emergency Alert Dispatched", "\n\n".join(lines))

        if route_ok and self.route:
            self._start_animation()

    # ---------------------------------------------------------- diversion

    def _divert_journey(self, old, new):
        """The hospital we were heading to just ran out of beds. Re-plan
        from the ambulance's CURRENT position to `new`, tell the old
        hospital to drop the ambulance, and alert the new one."""
        if self._diverting or not new:
            return
        self._diverting = True
        if self._journey_after_id:
            self.root.after_cancel(self._journey_after_id)
            self._journey_after_id = None

        pos = self.current_pos or self.start_coords
        self.status_var.set(
            f"🔀 {old['name']} is FULL — diverting to {new['name']} "
            f"({new['distance_km']:.1f} km, {new['beds']} beds). Re-planning route..."
        )

        # Tell the old hospital this ambulance is no longer coming.
        utils.send_udp_fire_and_forget(
            {
                "type": utils.MSG_CANCEL,
                "ambulance_id": self._journey_ambulance_id,
                "hospital_id": old["id"],
                "reason": "No free beds",
                "diverted_to": new["name"],
            },
            utils.HOST, utils.HOSPITAL_NETWORK_PORT
        )
        self._journey_hospital = new

        def done(route_ok):
            self._diverting = False
            self._send_diversion_alert(old, new, pos)
            if route_ok and self.route:
                self._start_animation()
            else:
                self.journey_running = False
                self.hospital_combo.configure(state="readonly")
                self.start_btn.configure(state="normal")
                self.status_var.set(
                    f"⚠ Diverted to {new['name']}, but a new road route could not be fetched "
                    f"(check internet). The new hospital was still alerted."
                )

        self._fetch_route(pos, new, (pos, new["id"]), done)

    def _send_diversion_alert(self, old, new, pos):
        base = dict(self._journey_alert or {})
        if not base:
            return
        base.update({
            "type": utils.MSG_ALERT,
            "timestamp": utils.current_timestamp(),
            "latitude": f"{pos[0]:.5f}",
            "longitude": f"{pos[1]:.5f}",
            "hospital_id": new["id"],
            "hospital_name": new["name"],
            "destination": new["name"],
            "diverted_from": old["name"],
        })
        self._journey_alert = dict(base)
        traffic_reply, _ = utils.send_udp_json(base, utils.HOST, utils.PORT)
        hosp_reply, _ = utils.send_udp_json(base, utils.HOST, utils.HOSPITAL_NETWORK_PORT)
        ok_h = bool(hosp_reply and hosp_reply.get("status") == "received")
        ok_t = bool(traffic_reply and traffic_reply.get("status") == "received")
        self.status_var.set(
            f"🔀 Diverted from {old['name']} (no beds) to {new['name']} • "
            f"new hospital {'✅ notified' if ok_h else '⚠ did not confirm'} • "
            f"traffic center {'✅ updated' if ok_t else '⚠ did not confirm'}."
        )

    # ---------------------------------------------------------- animation

    def _start_animation(self):
        if not self.route:
            return
        self.journey_running = True
        self.start_btn.configure(state="disabled")
        self.hospital_combo.configure(state="disabled")

        points = self.route["points"]
        total_m = self.cum[-1] if self.cum else 0
        duration_s = self.route["duration_s"] or 60
        # Compress the real ETA into a short demo animation.
        sim_seconds = max(15, min(60, duration_s / 30))
        self._sim_total_ticks = max(1, int(sim_seconds * 1000 / TICK_MS))
        self._sim_tick = 0
        self._sim_point_idx = 0
        self.current_pos = (points[0][0], points[0][1])

        for s in self.signals:
            s["state"] = "pending"
        self._rebuild_signal_list()
        self._draw_signal_markers()

        if self.map_widget:
            if self.ambulance_marker:
                self.ambulance_marker.delete()
            self.ambulance_marker = self.map_widget.set_marker(
                points[0][0], points[0][1], text="🚑",
                marker_color_circle="#c62828", marker_color_outside="#7f0000"
            )

        self._animation_tick(points, total_m)

    def _animation_tick(self, points, total_m):
        self._sim_tick += 1
        frac = min(1.0, self._sim_tick / self._sim_total_ticks)
        progress_m = frac * total_m

        idx = self._sim_point_idx
        while idx < len(self.cum) - 2 and self.cum[idx + 1] < progress_m:
            idx += 1
        self._sim_point_idx = idx

        if len(points) < 2:
            lat, lon = points[0]
        else:
            seg_start_m, seg_end_m = self.cum[idx], self.cum[idx + 1]
            seg_frac = 0.0 if seg_end_m == seg_start_m else (progress_m - seg_start_m) / (seg_end_m - seg_start_m)
            seg_frac = max(0.0, min(1.0, seg_frac))
            lat = points[idx][0] + (points[idx + 1][0] - points[idx][0]) * seg_frac
            lon = points[idx][1] + (points[idx + 1][1] - points[idx][1]) * seg_frac
        self.current_pos = (lat, lon)

        if self.map_widget and self.ambulance_marker:
            self.ambulance_marker.set_position(lat, lon)

        self._maybe_broadcast_position(lat, lon)

        # Only the first not-yet-passed junction controls the live signal.
        # This prevents several closely spaced signals from becoming green at
        # the same time and makes the sequence easy to see in the control room.
        active_i = None
        for i, sig in enumerate(self.signals):
            if progress_m <= sig["progress_m"] + PASS_M:
                active_i = i
                break

        for i, s in enumerate(self.signals):
            old_state = s["state"]
            distance_to_signal = s["progress_m"] - progress_m
            if active_i is None or i < active_i:
                s["state"] = "passed"
            elif i > active_i:
                s["state"] = "pending"
            elif distance_to_signal > YELLOW_M:
                s["state"] = "pending"
            elif distance_to_signal > GREEN_M:
                s["state"] = "yellow"
            elif distance_to_signal >= -PASS_M:
                s["state"] = "green"
            else:
                s["state"] = "passed"
            if s["state"] != old_state:
                self._update_signal_visual(i, s)
                self._broadcast_signal_update(i, s)

        if frac >= 1.0:
            hospital = self._journey_hospital
            self._finish_journey(hospital_name=hospital["name"] if hospital else self.hospital_var.get())
            return

        self._journey_after_id = self.root.after(TICK_MS, self._animation_tick, points, total_m)

    def _maybe_broadcast_position(self, lat, lon):
        """Fire a live-position UDP ping to the hospital roughly every
        POSITION_INTERVAL_S (fire-and-forget so it never stalls the GUI)."""
        hospital = self._journey_hospital
        if not hospital:
            return
        ticks_per_ping = max(1, int(utils.POSITION_INTERVAL_S * 1000 / TICK_MS))
        if self._sim_tick % ticks_per_ping != 0:
            return
        utils.send_udp_fire_and_forget(
            {
                "type": utils.MSG_POSITION,
                "ambulance_id": self._journey_ambulance_id,
                "latitude": lat,
                "longitude": lon,
                "hospital_id": hospital["id"],
            },
            utils.HOST, utils.HOSPITAL_NETWORK_PORT
        )

    def _update_signal_visual(self, i, s):
        name = s.get("name", "Traffic Signal")
        street = s.get("street", "Street name unavailable")
        text = f"{i + 1}. {name} • {street} • {s['progress_m'] / 1000:.2f} km   {SIGNAL_ICON[s['state']]} {SIGNAL_LABEL[s['state']]}"
        self.signal_listbox.delete(i)
        self.signal_listbox.insert(i, text)
        self.signal_listbox.itemconfig(i, {"bg": SIGNAL_ROW_BG[s["state"]]})

        if self.map_widget and s.get("marker"):
            s["marker"].delete()
            s["marker"] = self.map_widget.set_marker(
                s["lat"], s["lon"], text="🚦",
                marker_color_circle=SIGNAL_COLORS[s["state"]], marker_color_outside="#222222"
            )

    def _broadcast_signal_update(self, i, s):
        """Tell the traffic control center exactly which real signal changed."""
        utils.send_udp_fire_and_forget({
            "type": "signal_update",
            "ambulance_id": self._journey_ambulance_id,
            "signal_index": i + 1,
            "signal_total": len(self.signals),
            "signal_name": s.get("name", "Traffic Signal"),
            "street_name": s.get("street", "Street name unavailable"),
            "latitude": s.get("lat"), "longitude": s.get("lon"),
            "progress_m": s.get("progress_m", 0),
            "state": s.get("state", "pending"),
        }, utils.HOST, utils.PORT)

    def _finish_journey(self, hospital_name):
        self.journey_running = False
        self.start_btn.configure(state="normal")
        self.hospital_combo.configure(state="readonly")
        for i, s in enumerate(self.signals):
            if s["state"] == "green":
                s["state"] = "passed"
                self._update_signal_visual(i, s)
        self.status_var.set(f"✅ Ambulance arrived at {hospital_name}. All signals back to normal.")
        self.root.bell()

    # -------------------------------------------------------------- misc

    def clear_form(self):
        if self._journey_after_id:
            self.root.after_cancel(self._journey_after_id)
            self._journey_after_id = None
        self.journey_running = False
        self._diverting = False
        self.start_btn.configure(state="normal", text="🚨  START JOURNEY (SEND ALERT)")
        self.hospital_combo.configure(state="readonly")

        for entry in self.entries.values():
            entry.delete(0, tk.END)
        self.entries["location"].insert(0, DEFAULT_LOCATION_TEXT)
        self.level_var.set("High")

        self._last_location_text = DEFAULT_LOCATION_TEXT
        self._set_start(DEFAULT_LAT, DEFAULT_LON, marker=False)
        if self.map_widget:
            self.map_widget.set_position(DEFAULT_LAT, DEFAULT_LON)
            self.map_widget.set_zoom(12)

        self.scan_nearby("location")
        self._update_hospital_marker()
        self.status_var.set("Form cleared.")

    def _close(self):
        if self._rescan_after_id:
            self.root.after_cancel(self._rescan_after_id)
        if self._journey_after_id:
            self.root.after_cancel(self._journey_after_id)
        self._bed_sync_stop.set()
        try:
            if self._bed_sync_sock:
                self._bed_sync_sock.close()
        except OSError:
            pass
        self.root.destroy()


def main():
    root = tk.Tk()
    AmbulanceSenderApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()