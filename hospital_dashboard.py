"""Hospital Network Dashboard.
 
One dashboard can see every hospital discovered by the ambulance's 10 km OSM
scan. Hospital staff can edit free-bed counts for any discovered hospital.
All ambulance alerts and live GPS pings arrive on the common hospital-network
UDP port, so a single dashboard can monitor the whole network.
"""
import json
import socket
import threading
import tkinter as tk
from tkinter import messagebox, ttk
 
import utils
import routing
 
try:
    import tkintermapview
    HAS_MAP = True
except ImportError:
    HAS_MAP = False
 
BG_MAIN = "#0d3b66"
BG_PANEL = "#ffffff"
GREEN = "#20a84f"
RED = "#d62828"
TEXT = "#0d3b66"
YELLOW = "#ffb703"
 
 
class HospitalDashboardApp:
    def __init__(self, root):
        self.root = root
        self.root.title("🏥 Hospital Network — Emergency Dashboard")
        self.root.geometry("1320x840")
        self.root.configure(bg=BG_MAIN)
        self._stop_event = threading.Event()
        self._sock = None
        # The hospital list is intentionally empty until the ambulance
        # dashboard selects a location and sends its shared shortlist.
        self.hospitals = {h["id"]: h for h in utils.load_hospital_network()}
        self.selected_hospital_id = None
        self.ambulances = {}
        self.selected_ambulance_id = None
        self._amb_listbox_ids = []
        self._hospital_list_ids = []
        self._hospital_markers = {}
        self._build_ui()
        self._refresh_hospital_list()
        self._start_listener()
        self._refresh_timer()
        self.root.protocol("WM_DELETE_WINDOW", self._close)
 
    def _build_ui(self):
        header = tk.Frame(self.root, bg=BG_MAIN)
        header.pack(fill="x", pady=(10, 4))
        tk.Label(header, text="🏥  HOSPITAL NETWORK & EMERGENCY DASHBOARD",
                 bg=BG_MAIN, fg="white", font=("Segoe UI", 18, "bold")).pack()
        tk.Label(header, text=f"Shared accident-hospital shortlist • Live bed control • UDP {utils.HOST}:{utils.HOSPITAL_NETWORK_PORT}",
                 bg=BG_MAIN, fg="#cbd5e1", font=("Segoe UI", 10, "italic")).pack()
 
        body = tk.Frame(self.root, bg=BG_MAIN)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 10))
 
        left = tk.Frame(body, bg=BG_MAIN, width=410)
        left.pack(side="left", fill="y", padx=(0, 10))
        left.pack_propagate(False)
 
        hp = tk.LabelFrame(left, text="  🏥 All Hospitals Visible to Ambulance  ", bg=BG_PANEL, fg=TEXT,
                           font=("Segoe UI", 10, "bold"))
        hp.pack(fill="both", expand=True, pady=(0, 8))
        self.hospital_listbox = tk.Listbox(hp, font=("Segoe UI", 9), activestyle="none")
        self.hospital_listbox.pack(fill="both", expand=True, padx=8, pady=6)
        self.hospital_listbox.bind("<<ListboxSelect>>", self._on_hospital_selected)
 
        controls = tk.Frame(left, bg=BG_PANEL)
        controls.pack(fill="x", pady=(0, 8))
        tk.Label(controls, text="Selected hospital bed control", bg=BG_PANEL, fg=TEXT,
                 font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=10, pady=(8, 3))
        self.selected_hospital_var = tk.StringVar(value="No hospital selected")
        tk.Label(controls, textvariable=self.selected_hospital_var, bg=BG_PANEL, fg="#222",
                 wraplength=380, justify="left", font=("Segoe UI", 9)).pack(anchor="w", padx=10)
        row = tk.Frame(controls, bg=BG_PANEL)
        row.pack(fill="x", padx=10, pady=7)
        tk.Label(row, text="Free beds:", bg=BG_PANEL, fg=TEXT, font=("Segoe UI", 10, "bold")).pack(side="left")
        self.beds_var = tk.StringVar(value="0")
        tk.Spinbox(row, from_=0, to=9999, width=7, textvariable=self.beds_var, font=("Segoe UI", 10)).pack(side="left", padx=8)
        tk.Button(row, text="Update Beds", bg="#1e88e5", fg="white", bd=0,
                  font=("Segoe UI", 9, "bold"), command=self._save_selected_beds).pack(side="left", padx=3)
        tk.Button(row, text="FULL", bg=RED, fg="white", bd=0,
                  font=("Segoe UI", 9, "bold"), command=lambda: self._set_selected_beds(0)).pack(side="left", padx=3)
        tk.Button(row, text="+10", bg=GREEN, fg="white", bd=0,
                  font=("Segoe UI", 9, "bold"), command=lambda: self._set_selected_beds(10)).pack(side="left", padx=3)
        self.hospital_info_var = tk.StringVar(value="Select a hospital to see facility details.")
        tk.Label(controls, textvariable=self.hospital_info_var, bg=BG_PANEL, fg="#444",
                 wraplength=380, justify="left", font=("Segoe UI", 8)).pack(anchor="w", padx=10, pady=(0, 8))
 
        ap = tk.LabelFrame(left, text="  🚑 Active Ambulances  ", bg=BG_PANEL, fg=TEXT,
                           font=("Segoe UI", 10, "bold"))
        ap.pack(fill="both", expand=True)
        self.ambulance_listbox = tk.Listbox(ap, font=("Segoe UI", 9), activestyle="none")
        self.ambulance_listbox.pack(fill="x", padx=8, pady=6)
        self.ambulance_listbox.bind("<<ListboxSelect>>", self._on_select_ambulance)
        self.detail_var = tk.StringVar(value="Waiting for ambulance alerts...")
        tk.Label(ap, textvariable=self.detail_var, bg=BG_PANEL, fg="#222", wraplength=380,
                 justify="left", font=("Segoe UI", 8)).pack(fill="x", padx=10, pady=(0, 8))
 
        right = tk.Frame(body, bg="white")
        right.pack(side="left", fill="both", expand=True)
        if HAS_MAP:
            self.map_widget = tkintermapview.TkinterMapView(right, corner_radius=0)
            # OSM blocks this app (HTTP 403) and CARTO needs an API key, so use
            # the Google road-map tiles that tkintermapview documents. Demo use only.
            # Fallback if these ever fail: Esri (note the z/y/x order):
            #   "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}"
            self.map_widget.set_tile_server(
                "https://mt0.google.com/vt/lyrs=m&hl=en&x={x}&y={y}&z={z}&s=Ga",
                max_zoom=19,
            )
            self.map_widget.pack(fill="both", expand=True)
            self.map_widget.set_position(20.5937, 78.9629)
            self.map_widget.set_zoom(5)
        else:
            self.map_widget = None
            tk.Label(right, text="Install tkintermapview for the live map.\npip install tkintermapview",
                     bg="white", fg=RED, font=("Segoe UI", 13, "bold")).pack(expand=True)
 
        self.status_label = tk.Label(self.root, text="🟢 Hospital network ready — waiting for ambulance data.",
                                     bg="#455a64", fg="white", font=("Segoe UI", 11, "bold"))
        self.status_label.pack(fill="x", padx=16, pady=(0, 8), ipady=7)
 
    def _refresh_timer(self):
        self._refresh_hospital_list()
        if not self._stop_event.is_set():
            self.root.after(3000, self._refresh_timer)
 
    def _refresh_hospital_list(self):
        network = utils.load_hospital_network()
        if network:
            self.hospitals = {h["id"]: h for h in network}
        beds = utils.get_hospital_beds()
        selected = self.selected_hospital_id
        self.hospital_listbox.delete(0, tk.END)
        self._hospital_list_ids = []
        rows = sorted(self.hospitals.values(), key=lambda h: (float(h.get("distance_km", 99999) or 99999), h.get("name", "")))
        rows = utils.select_accident_hospitals(rows, utils.MAX_VISIBLE_HOSPITALS)
        if not rows:
            self.hospital_listbox.insert(tk.END, "Waiting for ambulance location scan…")
            self.hospital_listbox.itemconfig(0, {"fg": "#607d8b"})
        for h in rows:
            hid = h["id"]
            b = beds.get(hid, h.get("beds") or 0)
            status = "🟢 AVAILABLE" if b > 0 else "🔴 FULL / 0 BEDS"
            dist = h.get("distance_km")
            dtext = f" • {float(dist):.1f} km" if dist is not None else ""
            self.hospital_listbox.insert(tk.END, f"{status}  {h['name']}{dtext}  [{b} beds]")
            idx = self.hospital_listbox.size() - 1
            self.hospital_listbox.itemconfig(idx, {"fg": GREEN if b > 0 else RED})
            self._hospital_list_ids.append(hid)
            if hid == selected:
                self.hospital_listbox.selection_set(idx)
        self._refresh_selected_hospital()
        self._draw_hospital_markers(rows, beds)
 
    def _draw_hospital_markers(self, rows, beds):
        if not self.map_widget:
            return
        visible = set()
        for h in rows:
            try:
                hid = h["id"]; lat=float(h["lat"]); lon=float(h["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            visible.add(hid)
            b = beds.get(hid, h.get("beds") or 0)
            color = GREEN if b > 0 else RED
            text = f"🏥 {h['name']} • {b} beds"
            if hid in self._hospital_markers:
                self._hospital_markers[hid].delete()
            self._hospital_markers[hid] = self.map_widget.set_marker(lat, lon, text=text,
                marker_color_circle=color, marker_color_outside="#222222")
        for hid in list(self._hospital_markers):
            if hid not in visible:
                self._hospital_markers[hid].delete(); del self._hospital_markers[hid]
 
    def _on_hospital_selected(self, event=None):
        sel = self.hospital_listbox.curselection()
        if not sel: return
        self.selected_hospital_id = self._hospital_list_ids[sel[0]]
        self._refresh_selected_hospital()
 
    def _refresh_selected_hospital(self):
        if not self.selected_hospital_id:
            return
        h = self.hospitals.get(self.selected_hospital_id)
        if not h: return
        b = utils.get_hospital_beds().get(h["id"], h.get("beds") or 0)
        self.selected_hospital_var.set(h["name"])
        self.beds_var.set(str(b))
        facilities = ", ".join(h.get("facilities") or []) or "Facility details not mapped in OpenStreetMap."
        self.hospital_info_var.set(f"ID: {h['id']}\nFacilities: {facilities}\nSource: {h.get('source','OpenStreetMap')}\nBeds are controlled locally by this dashboard.")
        if self.map_widget:
            try:
                self.map_widget.set_position(float(h["lat"]), float(h["lon"])); self.map_widget.set_zoom(14)
            except (KeyError, TypeError, ValueError): pass
 
    def _save_selected_beds(self):
        if not self.selected_hospital_id:
            messagebox.showwarning("Select hospital", "Select a hospital from the list first.")
            return
        try: count = max(0, int(self.beds_var.get()))
        except ValueError:
            messagebox.showwarning("Invalid beds", "Enter a whole number."); return
        utils.set_hospital_beds(self.selected_hospital_id, count)
        # Immediately tell the ambulance panel so it does not have to wait
        # for the periodic scan.
        utils.send_udp_fire_and_forget({
            "type": "bed_update",
            "hospital_id": self.selected_hospital_id,
            "beds": count,
        }, utils.HOST, utils.HOSPITAL_SYNC_PORT)
        self._refresh_hospital_list()
        self.status_label.configure(bg=GREEN if count > 0 else RED,
            text=f"🏥 {self.hospitals[self.selected_hospital_id]['name']}: {count} free beds • synced to ambulance")
 
    def _set_selected_beds(self, count):
        self.beds_var.set(str(count)); self._save_selected_beds()
 
    def _start_listener(self):
        threading.Thread(target=self._listen_udp, daemon=True).start()
 
    def _listen_udp(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock = sock
        try:
            sock.settimeout(1.0)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((utils.HOST, utils.HOSPITAL_NETWORK_PORT))
            print(f"[hospital-network] Listening on {utils.HOST}:{utils.HOSPITAL_NETWORK_PORT}")
            while not self._stop_event.is_set():
                try: data, addr = sock.recvfrom(utils.BUFFER_SIZE)
                except socket.timeout: continue
                except OSError: break
                try: msg=json.loads(data.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError): continue
                typ=msg.get("type")
                if typ == "hospital_catalog":
                    self.root.after(0, self._on_catalog, msg.get("hospitals", [])); continue
                if typ == utils.MSG_POSITION:
                    ok,_=utils.validate_position(msg)
                    if ok: self.root.after(0, self._on_position, msg)
                    continue
                if typ == utils.MSG_CANCEL:
                    continue
                ok,err=utils.validate_alert(msg)
                if not ok:
                    continue
                try:
                    sock.sendto(json.dumps({"status":"received","message":"Hospital network dashboard received alert."}).encode("utf-8"), addr)
                except OSError:
                    pass
                self.root.after(0, self._on_alert, msg)
        finally:
            try: sock.close()
            except OSError: pass
 
    def _on_catalog(self, hospitals):
        hospitals = utils.select_accident_hospitals(hospitals, utils.MAX_VISIBLE_HOSPITALS)
        utils.save_hospital_network(hospitals)
        self.hospitals = {h["id"]: h for h in hospitals}
        if self.selected_hospital_id not in self.hospitals:
            self.selected_hospital_id = None
        self._refresh_hospital_list()
        self.status_label.configure(
            bg="#455a64",
            text=f"🏥 Shared ambulance scan updated: {len(hospitals)} accident-capable hospital(s) visible."
        )
 
    def _get_or_create_ambulance(self, amb_id):
        if amb_id not in self.ambulances:
            fill,_=utils.ambulance_color(amb_id)
            self.ambulances[amb_id]={"marker":None,"path":None,"route_points":[],"info":{},"color":fill,"route_loading":False}
            self._rebuild_ambulance_list()
        return self.ambulances[amb_id]
 
    def _rebuild_ambulance_list(self):
        self.ambulance_listbox.delete(0,tk.END); self._amb_listbox_ids=[]
        for aid,d in self.ambulances.items():
            self.ambulance_listbox.insert(tk.END,f"🚑 {aid} — {d['info'].get('hospital_name','—')} — {d['info'].get('emergency_level','?')}")
            self.ambulance_listbox.itemconfig(tk.END,{"fg":d["color"]})
            self._amb_listbox_ids.append(aid)
 
    def _on_select_ambulance(self,event=None):
        sel=self.ambulance_listbox.curselection()
        if sel:
            self.selected_ambulance_id=self._amb_listbox_ids[sel[0]]
            self._refresh_ambulance_detail()
 
    def _refresh_ambulance_detail(self):
        d=self.ambulances.get(self.selected_ambulance_id)
        if not d:return
        i=d["info"]
        self.detail_var.set(f"Ambulance: {i.get('ambulance_id','—')}\nDriver: {i.get('driver_name','—')}\nDestination: {i.get('hospital_name','—')}\nEmergency: {i.get('emergency_level','—')}\nGPS: {i.get('latitude','—')}, {i.get('longitude','—')}\nRoad distance: {i.get('distance','loading...')}")
 
    def _on_alert(self, alert):
        aid=alert.get("ambulance_id","?")
        d=self._get_or_create_ambulance(aid)
        hid=alert.get("hospital_id")
        if hid and hid not in self.hospitals:
            self.hospitals[hid]={"id":hid,"name":alert.get("hospital_name",hid),"lat":alert.get("hospital_latitude",0),"lon":alert.get("hospital_longitude",0),"beds":utils.get_hospital_beds().get(hid,0),"connected":True,"facilities":[]}
        d["info"]=dict(alert)
        d["route_points"]=self._normalise_points(alert.get("route_points",[]))
        self.selected_ambulance_id=aid
        self._plot_ambulance(aid,alert.get("latitude"),alert.get("longitude"))
        self._rebuild_ambulance_list(); self._refresh_ambulance_detail()
        self.status_label.configure(bg=RED,text=f"🚨 INCOMING AMBULANCE {aid} → {alert.get('hospital_name','Hospital')}")
        self.root.bell()
 
    def _on_position(self,msg):
        aid=msg.get("ambulance_id","?"); d=self._get_or_create_ambulance(aid)
        d["info"].update(msg)
        self._plot_ambulance(aid,msg.get("latitude"),msg.get("longitude"))
        if aid==self.selected_ambulance_id:self._refresh_ambulance_detail()
 
    @staticmethod
    def _normalise_points(raw):
        out=[]
        for p in raw:
            try:
                if isinstance(p,dict):out.append((float(p["lat"]),float(p["lon"])))
                else:out.append((float(p[0]),float(p[1])))
            except (TypeError,ValueError,KeyError,IndexError):pass
        return out if len(out)>=2 else []
 
    def _plot_ambulance(self,aid,lat,lon):
        try:lat=float(lat);lon=float(lon)
        except (TypeError,ValueError):return
        d=self.ambulances[aid]
        if d["marker"]:d["marker"].set_position(lat,lon)
        else:d["marker"]=self.map_widget.set_marker(lat,lon,text=f"🚑 {aid}",marker_color_circle=d["color"],marker_color_outside="#222") if self.map_widget else None
        if not self.map_widget:return
        pts=d.get("route_points",[])
        if len(pts)>=2:
            best=min(range(len(pts)),key=lambda i:utils.haversine_km(lat,lon,pts[i][0],pts[i][1]))
            # Draw only the actual OSRM road geometry. Do not connect the
            # live GPS marker to the route with a straight-line segment.
            remaining=pts[best:]
            if d["path"]:d["path"].delete()
            d["path"]=self.map_widget.set_path(remaining) if len(remaining)>=2 else None
            try:
                h=self.hospitals.get(d["info"].get("hospital_id"))
                if h:self.map_widget.set_position((lat+float(h["lat"]))/2,(lon+float(h["lon"]))/2);self.map_widget.set_zoom(11)
            except (TypeError,ValueError,KeyError):pass
        else:
            hid=d["info"].get("hospital_id");h=self.hospitals.get(hid)
            if h and not d.get("route_loading"):
                d["route_loading"] = True
                if d["path"]:d["path"].delete();d["path"]=None
                threading.Thread(target=self._fetch_route,args=(aid,(lat,lon),h),daemon=True).start()
 
    def _fetch_route(self,aid,start,h):
        route=routing.get_route(start[0],start[1],float(h["lat"]),float(h["lon"]))
        if route:self.root.after(0,self._set_route,aid,route)
        else:self.root.after(0, self._route_failed, aid)
 
    def _route_failed(self, aid):
        if aid in self.ambulances:
            self.ambulances[aid]["route_loading"] = False
 
    def _set_route(self,aid,route):
        if aid not in self.ambulances:return
        self.ambulances[aid]["route_loading"] = False
        self.ambulances[aid]["route_points"]=route["points"]
        self.ambulances[aid]["info"]["distance"]=f"{route['distance_m']/1000:.1f} km by road"
        i=self.ambulances[aid]["info"]
        self._plot_ambulance(aid,i.get("latitude"),i.get("longitude"))
        self._refresh_ambulance_detail()
 
    def _close(self):
        self._stop_event.set()
        try:
            if self._sock:self._sock.close()
        except OSError:pass
        self.root.destroy()
 
 
def main():
    root=tk.Tk(); HospitalDashboardApp(root); root.mainloop()
 
if __name__=="__main__":main()
 


















