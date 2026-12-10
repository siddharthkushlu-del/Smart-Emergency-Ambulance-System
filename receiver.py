"""Traffic Signal Control Center - UDP receiver with live signal GUI."""

import json
import os
import socket
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import utils

try:
    import winsound
    HAS_WINSOUND = True
except ImportError:
    HAS_WINSOUND = False

BG_MAIN = "#0d3b66"
BG_PANEL = "#ffffff"
GREEN = "#20a84f"
RED = "#d62828"
YELLOW = "#ffb703"
OFF = "#454545"
TEXT = "#0d3b66"


class TrafficReceiverApp:
    def __init__(self, root):
        self.root = root
        self.root.title("🚦 Traffic Signal Control Center")
        self.root.geometry("980x860")
        self.root.configure(bg=BG_MAIN)
        self.root.resizable(False, False)

        utils.init_database()
        self.traffic_image = None
        self.load_traffic_image()

        # Multiple ambulances can alert in the same session. Keyed by
        # ambulance_id so a second ambulance's alert doesn't overwrite the
        # first's row — each gets its own color via utils.ambulance_color.
        self.active_ambulances = {}  # ambulance_id -> listbox index
        self.signal_events = {}
        self.current_signal = None

        self._build_ui()
        self._start_listener()

        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def load_traffic_image(self):
        path = os.path.join(utils.ASSETS_DIR, "traffic.png")
        if not os.path.exists(path):
            print(f"[image] traffic.png not found: {path}")
            return
        try:
            self.traffic_image = tk.PhotoImage(file=path)
            max_w, max_h = 230, 260
            w, h = self.traffic_image.width(), self.traffic_image.height()
            scale = max(1, (w + max_w - 1) // max_w, (h + max_h - 1) // max_h)
            if scale > 1:
                self.traffic_image = self.traffic_image.subsample(scale, scale)
        except Exception as exc:
            print(f"[image] Could not load traffic.png: {exc}")
            self.traffic_image = None

    def _build_ui(self):
        header = tk.Frame(self.root, bg=BG_MAIN)
        header.pack(fill="x", pady=(15, 5))

        tk.Label(
            header, text="🚦  TRAFFIC SIGNAL CONTROL CENTER",
            bg=BG_MAIN, fg="white", font=("Segoe UI", 19, "bold")
        ).pack()

        tk.Label(
            header, text=f"Listening on UDP {utils.HOST}:{utils.PORT}",
            bg=BG_MAIN, fg="#cbd5e1", font=("Segoe UI", 10, "italic")
        ).pack()

        # Top area: useful live signal display + compact reference image.
        top = tk.Frame(self.root, bg=BG_MAIN)
        top.pack(fill="x", padx=24, pady=10)

        live_panel = tk.Frame(top, bg="#17202a", width=500, height=300)
        live_panel.pack(side="left", padx=(0, 12))
        live_panel.pack_propagate(False)

        tk.Label(
            live_panel, text="🚦 LIVE TRAFFIC SIGNAL",
            bg="#17202a", fg="white", font=("Segoe UI", 14, "bold")
        ).pack(pady=(10, 2))

        self.signal_canvas = tk.Canvas(
            live_panel, width=180, height=235,
            bg="#17202a", highlightthickness=0
        )
        self.signal_canvas.pack()

        self.red_light = self.signal_canvas.create_oval(
            35, 5, 115, 85, fill=RED, outline="white", width=2
        )
        self.yellow_light = self.signal_canvas.create_oval(
            35, 78, 115, 158, fill=OFF, outline="white", width=2
        )
        self.green_light = self.signal_canvas.create_oval(
            50, 151, 130, 231, fill=OFF, outline="white", width=2
        )

        # Right side of the top section: the information the operator actually needs.
        info_panel = tk.Frame(top, bg="white", width=600, height=300)
        info_panel.pack(side="left", fill="both", expand=True)
        info_panel.pack_propagate(False)
        tk.Label(info_panel, text="🚑 LIVE AMBULANCE", bg="white", fg=TEXT,
                 font=("Segoe UI", 13, "bold")).pack(anchor="w", padx=16, pady=(12, 5))
        self.live_info_vars = {}
        for title, key in [("Ambulance", "ambulance_id"), ("Driver", "driver_name"),
                           ("Destination", "hospital_name"), ("GPS", "gps"),
                           ("Emergency", "emergency_level"), ("Current Signal", "current_signal")]:
            row = tk.Frame(info_panel, bg="white")
            row.pack(fill="x", padx=16, pady=3)
            tk.Label(row, text=title + ":", width=16, anchor="w", bg="white", fg=TEXT,
                     font=("Segoe UI", 10, "bold")).pack(side="left")
            var = tk.StringVar(value="Waiting...")
            tk.Label(row, textvariable=var, anchor="w", bg="white", fg="#222",
                     font=("Segoe UI", 10)).pack(side="left", fill="x", expand=True)
            self.live_info_vars[key] = var

        self.signal_label = tk.Label(
            self.root, text="🔴 SIGNAL: RED  •  No emergency",
            bg=RED, fg="white", font=("Segoe UI", 15, "bold")
        )
        self.signal_label.pack(fill="x", padx=24, pady=(3, 10), ipady=9)

        panel = tk.LabelFrame(
            self.root, text="  Latest Alert  ", bg=BG_PANEL, fg=TEXT,
            font=("Segoe UI", 11, "bold"), bd=1, relief="solid"
        )
        panel.pack(fill="both", expand=True, padx=24, pady=5)

        self.detail_vars = {}
        for label_text, key in [
            ("Ambulance ID", "ambulance_id"),
            ("Driver Name", "driver_name"),
            ("Current Location", "location"),
            ("Destination", "destination"),
            ("Emergency Level", "emergency_level"),
            ("GPS Coordinates", "gps"),
            ("Routed Hospital", "hospital_name"),
            ("Time Received", "timestamp"),
        ]:
            row = tk.Frame(panel, bg=BG_PANEL)
            row.pack(fill="x", padx=16, pady=4)

            tk.Label(
                row, text=f"{label_text}:", width=18, anchor="w",
                bg=BG_PANEL, fg=TEXT, font=("Segoe UI", 11, "bold")
            ).pack(side="left")

            var = tk.StringVar(value="—")
            tk.Label(
                row, textvariable=var, anchor="w",
                bg=BG_PANEL, fg="#222", font=("Segoe UI", 11)
            ).pack(side="left", fill="x", expand=True)
            self.detail_vars[key] = var

        amb_panel = tk.LabelFrame(
            self.root, text="  🚑 Ambulances Seen This Session  ", bg=BG_PANEL, fg=TEXT,
            font=("Segoe UI", 10, "bold"), bd=1, relief="solid"
        )
        amb_panel.pack(fill="x", padx=24, pady=(0, 5))
        self.ambulance_listbox = tk.Listbox(
            amb_panel, font=("Segoe UI", 9), height=4, activestyle="none", selectmode="none"
        )
        self.ambulance_listbox.pack(fill="x", padx=8, pady=6)

        sig_panel = tk.LabelFrame(self.root, text="  🚦 Route Traffic Signals  ", bg=BG_PANEL, fg=TEXT,
                                  font=("Segoe UI", 10, "bold"), bd=1, relief="solid")
        sig_panel.pack(fill="both", expand=True, padx=24, pady=(0, 5))
        self.route_signal_listbox = tk.Listbox(sig_panel, font=("Segoe UI", 9), height=7, activestyle="none")
        self.route_signal_listbox.pack(fill="both", expand=True, padx=8, pady=6)

        btns = tk.Frame(self.root, bg=BG_MAIN)
        btns.pack(fill="x", padx=24, pady=10)

        tk.Button(
            btns, text="📜  Show Alert History",
            bg="#1e88e5", fg="white", font=("Segoe UI", 11, "bold"),
            bd=0, cursor="hand2", command=self.show_history
        ).pack(side="left", ipadx=10, ipady=6)

        tk.Button(
            btns, text="Reset Signal",
            bg="#455a64", fg="white", font=("Segoe UI", 11),
            bd=0, cursor="hand2", command=self.reset_signal
        ).pack(side="right", ipadx=10, ipady=6)

    def _start_listener(self):
        self._stop_event = threading.Event()
        thread = threading.Thread(target=self._listen_udp, daemon=True)
        thread.start()

    def _listen_udp(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock = sock
        try:
            sock.settimeout(1.0)
            sock.bind((utils.HOST, utils.PORT))
            print(f"[receiver] Listening on UDP {utils.HOST}:{utils.PORT}")
            self.root.after(0, lambda: self.signal_label.configure(
                text="🔴 SIGNAL: RED  •  No emergency"
            ))

            while not self._stop_event.is_set():
                try:
                    data, addr = sock.recvfrom(utils.BUFFER_SIZE)
                except socket.timeout:
                    continue
                except OSError:
                    break

                try:
                    alert = json.loads(data.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    print("[receiver] Invalid JSON received.")
                    continue

                print(f"[receiver] MESSAGE RECEIVED from {addr}: {alert}")

                if alert.get("type") == "signal_update":
                    self.root.after(0, self._on_signal_update, alert)
                    continue

                if alert.get("type") == utils.MSG_POSITION:
                    ok, msg = utils.validate_position(alert)
                    if ok:
                        self.root.after(0, self._on_position_update, alert)
                    else:
                        print(f"[receiver] Invalid position: {msg}")
                    continue

                # Validate before changing the signal or storing anything.
                ok, msg = utils.validate_alert(alert)
                if not ok:
                    print(f"[receiver] Invalid alert: {msg}")
                    self._send_ack(sock, addr, "rejected", msg)
                    continue

                # Save first, then acknowledge.
                saved = utils.append_alert(alert)
                print(f"[receiver] Alert saved to {utils.DATABASE_FILE}: {saved}")

                self._send_ack(sock, addr, "received", "Alert processed.")

                self.root.after(0, self._on_alert, alert)

        finally:
            try:
                sock.close()
            except OSError:
                pass

    @staticmethod
    def _send_ack(sock, addr, status, message):
        try:
            ack = json.dumps({"status": status, "message": message}).encode("utf-8")
            sock.sendto(ack, addr)
        except OSError:
            pass

    def _on_position_update(self, msg):
        """Update the control-room display even between full emergency alerts."""
        aid = msg.get("ambulance_id", "?")
        gps = f"{msg.get('latitude')}, {msg.get('longitude')}"
        if "ambulance_id" in self.detail_vars:
            self.detail_vars["ambulance_id"].set(aid)
            self.detail_vars["gps"].set(gps)
        if hasattr(self, "live_info_vars"):
            self.live_info_vars["ambulance_id"].set(aid)
            self.live_info_vars["gps"].set(gps)
        self._update_ambulance_row({"ambulance_id": aid, "driver_name": "Live GPS",
                                    "emergency_level": "EN ROUTE",
                                    "hospital_name": msg.get("hospital_id", "—"),
                                    "timestamp": utils.current_timestamp()})

    def _on_alert(self, alert):
        lat, lon = alert.get("latitude"), alert.get("longitude")
        display = dict(alert)
        display["gps"] = f"{lat}, {lon}" if lat and lon else "—"

        for key, var in self.detail_vars.items():
            var.set(display.get(key, "—"))
        if hasattr(self, "live_info_vars"):
            self.live_info_vars["ambulance_id"].set(display.get("ambulance_id", "—"))
            self.live_info_vars["driver_name"].set(display.get("driver_name", "—"))
            self.live_info_vars["hospital_name"].set(display.get("hospital_name", "—"))
            self.live_info_vars["gps"].set(display.get("gps", "—"))
            self.live_info_vars["emergency_level"].set(display.get("emergency_level", "—"))
            self.live_info_vars["current_signal"].set("Route loaded — waiting for ambulance")

        self.signal_canvas.itemconfig(self.red_light, fill=RED)
        self.signal_canvas.itemconfig(self.yellow_light, fill=OFF)
        self.signal_canvas.itemconfig(self.green_light, fill=OFF)
        self.signal_label.configure(bg=RED, text="🔴 SIGNAL: RED  •  Waiting for ambulance approach")
        self._load_signal_plan(alert)
        self._play_sound()
        self._update_ambulance_row(alert)

    def _update_ambulance_row(self, alert):
        """Add/update this ambulance's row in the session list, keyed by
        ambulance_id, so a second (or third) ambulance alerting doesn't
        clobber the first one's entry — each gets a stable color."""
        amb_id = alert.get("ambulance_id", "?")
        fill_color, _ = utils.ambulance_color(amb_id)
        text = (
            f"🚑 {amb_id} — {alert.get('driver_name', '?')} — "
            f"{alert.get('emergency_level', '?')} — {alert.get('hospital_name', '—')} "
            f"— {alert.get('timestamp', '')}"
        )
        if amb_id in self.active_ambulances:
            idx = self.active_ambulances[amb_id]
            self.ambulance_listbox.delete(idx)
            self.ambulance_listbox.insert(idx, text)
            self.ambulance_listbox.itemconfig(idx, {"fg": fill_color})
        else:
            idx = self.ambulance_listbox.size()
            self.ambulance_listbox.insert(tk.END, text)
            self.ambulance_listbox.itemconfig(idx, {"fg": fill_color})
            self.active_ambulances[amb_id] = idx

    def _load_signal_plan(self, alert):
        """Show all mapped route signals immediately, before state changes begin."""
        aid = alert.get("ambulance_id", "?")
        self.route_signal_listbox.delete(0, tk.END)
        for idx, sig in enumerate(alert.get("signals") or [], start=1):
            name = sig.get("name", "Traffic Signal")
            street = sig.get("street", "Street name unavailable")
            km = float(sig.get("progress_m", 0) or 0) / 1000
            self.route_signal_listbox.insert(tk.END, f"🚑 {aid}  Signal {idx}/{len(alert.get('signals') or [])}: 🔴 RED  |  {name}  |  {street}  |  {km:.2f} km")
            self.route_signal_listbox.itemconfig(tk.END, {"fg": RED})

    def _on_signal_update(self, event):
        """Display the exact signal/street and its RED/YELLOW/GREEN state."""
        idx = int(event.get("signal_index", 0) or 0)
        total = int(event.get("signal_total", 0) or 0)
        name = event.get("signal_name", "Traffic Signal")
        street = event.get("street_name", "Street name unavailable")
        state = event.get("state", "pending")
        aid = event.get("ambulance_id", "?")
        key = (aid, idx)
        self.signal_events[key] = event
        self.current_signal = event
        if hasattr(self, "live_info_vars"):
            self.live_info_vars["ambulance_id"].set(aid)
            self.live_info_vars["gps"].set(f"{event.get('latitude', '—')}, {event.get('longitude', '—')}")
            self.live_info_vars["current_signal"].set(f"{idx}/{total} — {name} — {street} — {state.upper()}")

        self.route_signal_listbox.delete(0, tk.END)
        for (event_aid, event_idx), ev in sorted(self.signal_events.items(), key=lambda kv: (kv[0][0], kv[0][1])):
            st = ev.get("state", "pending")
            icon = {"pending":"🔴", "yellow":"🟡", "green":"🟢", "passed":"⚪"}.get(st, "🔴")
            label = {"pending":"RED", "yellow":"YELLOW — approaching", "green":"GREEN — ambulance entering", "passed":"RED — passed"}.get(st, st.upper())
            self.route_signal_listbox.insert(tk.END,
                f"🚑 {event_aid}  Signal {event_idx}/{total}: {icon} {label}  |  {ev.get('signal_name','Traffic Signal')}  |  {ev.get('street_name','Street name unavailable')}")
            self.route_signal_listbox.itemconfig(tk.END, {"fg": {"yellow":YELLOW,"green":GREEN,"pending":RED,"passed":"#666"}.get(st,"#222")})

        if state == "yellow":
            self.signal_canvas.itemconfig(self.red_light, fill=OFF)
            self.signal_canvas.itemconfig(self.yellow_light, fill=YELLOW)
            self.signal_canvas.itemconfig(self.green_light, fill=OFF)
            self.signal_label.configure(bg=YELLOW, fg="#111", text=f"🟡 YELLOW • {name} • {street}")
        elif state == "green":
            self.signal_canvas.itemconfig(self.red_light, fill=OFF)
            self.signal_canvas.itemconfig(self.yellow_light, fill=OFF)
            self.signal_canvas.itemconfig(self.green_light, fill=GREEN)
            self.signal_label.configure(bg=GREEN, fg="white", text=f"🟢 GREEN • {name} • {street}")
        elif state == "passed":
            self.signal_canvas.itemconfig(self.red_light, fill=RED)
            self.signal_canvas.itemconfig(self.yellow_light, fill=OFF)
            self.signal_canvas.itemconfig(self.green_light, fill=OFF)
            self.signal_label.configure(bg=RED, fg="white", text=f"🔴 RED • Passed: {name} • {street}")

    def reset_signal(self):
        self.signal_canvas.itemconfig(self.red_light, fill=RED)
        self.signal_canvas.itemconfig(self.yellow_light, fill=OFF)
        self.signal_canvas.itemconfig(self.green_light, fill=OFF)

        self.signal_label.configure(
            bg=RED, text="🔴 SIGNAL: RED  •  No emergency"
        )

    def _play_sound(self):
        wav = os.path.join(utils.ASSETS_DIR, "alarm.wav")
        try:
            if HAS_WINSOUND and os.path.exists(wav):
                winsound.PlaySound(
                    wav, winsound.SND_ASYNC | winsound.SND_FILENAME
                )
            else:
                self.root.bell()
        except Exception:
            self.root.bell()

    def show_history(self):
        HistoryWindow(self.root)

    def _close(self):
        self._stop_event.set()
        try:
            self._sock.close()
        except Exception:
            pass
        self.root.destroy()


class HistoryWindow(tk.Toplevel):
    def __init__(self, master):
        super().__init__(master)
        self.title("📜 Alert History")
        self.geometry("920x500")
        self.configure(bg=BG_MAIN)

        tk.Label(
            self, text="Alert History",
            bg=BG_MAIN, fg="white", font=("Segoe UI", 16, "bold")
        ).pack(pady=10)

        columns = ("no", "id", "driver", "source", "destination", "hospital", "level", "date", "time")
        self.tree = ttk.Treeview(self, columns=columns, show="headings", height=14)

        for col, text, width in [
            ("no", "#", 40),
            ("id", "Ambulance ID", 100),
            ("driver", "Driver", 110),
            ("source", "Source", 110),
            ("destination", "Destination", 120),
            ("hospital", "Hospital", 150),
            ("level", "Level", 70),
            ("date", "Date", 95),
            ("time", "Time", 80),
        ]:
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor="w")

        self.tree.pack(fill="both", expand=True, padx=16, pady=6)

        btns = tk.Frame(self, bg=BG_MAIN)
        btns.pack(fill="x", padx=16, pady=10)

        tk.Button(
            btns, text="🔄 Refresh", bg="#1e88e5", fg="white",
            font=("Segoe UI", 10, "bold"), bd=0, command=self.refresh
        ).pack(side="left", ipadx=10, ipady=5)

        tk.Button(
            btns, text="⬇ Export JSON", bg="#2e7d32", fg="white",
            font=("Segoe UI", 10, "bold"), bd=0, command=self.export
        ).pack(side="left", padx=8, ipadx=10, ipady=5)

        tk.Button(
            btns, text="🗑 Clear", bg="#c62828", fg="white",
            font=("Segoe UI", 10, "bold"), bd=0, command=self.clear
        ).pack(side="right", ipadx=10, ipady=5)

        self.refresh()

    def refresh(self):
        for row in self.tree.get_children():
            self.tree.delete(row)

        for idx, alert in enumerate(utils.load_history(), start=1):
            date_str, time_str = utils.split_timestamp(alert.get("timestamp", ""))
            self.tree.insert(
                "", "end",
                values=(
                    idx,
                    alert.get("ambulance_id", ""),
                    alert.get("driver_name", ""),
                    alert.get("location", ""),
                    alert.get("destination", ""),
                    alert.get("hospital_name", ""),
                    alert.get("emergency_level", ""),
                    date_str,
                    time_str,
                )
            )

    def export(self):
        path = filedialog.asksaveasfilename(
            title="Export alert history",
            defaultextension=".json",
            filetypes=[("JSON", "*.json"), ("Text", "*.txt")]
        )
        if not path:
            return

        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(utils.load_history(), f, indent=4)
            messagebox.showinfo("Export", f"History exported to:\n{path}")
        except OSError as exc:
            messagebox.showerror("Export Error", str(exc))

    def clear(self):
        if messagebox.askyesno("Clear history", "Delete all stored alerts?"):
            utils.clear_history()
            self.refresh()


def main():
    root = tk.Tk()
    TrafficReceiverApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
