"""Launcher for the Smart Emergency Ambulance Alert System.

Now opens on a simple role login screen (Driver / Traffic Operator /
Hospital Staff, each with its own PIN) before showing that role's
control panel. This is a demo-grade access control pattern — the PIN
check happens in this window only, so it's a good discussion point for
a viva rather than real security (someone could still run e.g.
`python sender.py` directly).
"""

import os
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox, ttk

import utils

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BG = "#0d3b66"


def launch(script):
    path = os.path.join(BASE_DIR, script)
    if not os.path.exists(path):
        messagebox.showerror("Missing file", f"{script} was not found.")
        return
    try:
        subprocess.Popen([sys.executable, path], cwd=BASE_DIR)
    except OSError as exc:
        messagebox.showerror("Launch Error", str(exc))


class LoginScreen(tk.Frame):
    """Role + PIN screen shown before the launcher's own buttons."""

    def __init__(self, master, on_success):
        super().__init__(master, bg=BG)
        self.on_success = on_success
        self._build()

    def _build(self):
        tk.Label(self, text="🔐", bg=BG, fg="white", font=("Segoe UI", 40)).pack(pady=(28, 4))
        tk.Label(
            self, text="Sign in", bg=BG, fg="white", font=("Segoe UI", 17, "bold")
        ).pack()
        tk.Label(
            self, text="Select your role and enter the access PIN.",
            bg=BG, fg="#cbd5e1", font=("Segoe UI", 9)
        ).pack(pady=(4, 18))

        tk.Label(self, text="Role", bg=BG, fg="white", font=("Segoe UI", 10, "bold")).pack()
        self.role_var = tk.StringVar(value=utils.ROLES[0])
        role_combo = ttk.Combobox(
            self, textvariable=self.role_var, values=utils.ROLES,
            state="readonly", font=("Segoe UI", 11), justify="center"
        )
        role_combo.pack(padx=70, fill="x", ipady=4, pady=(4, 14))

        tk.Label(self, text="PIN", bg=BG, fg="white", font=("Segoe UI", 10, "bold")).pack()
        self.pin_entry = tk.Entry(
            self, show="•", font=("Segoe UI", 13), justify="center", bd=1, relief="solid"
        )
        self.pin_entry.pack(padx=110, fill="x", ipady=6, pady=(4, 4))
        self.pin_entry.bind("<Return>", lambda e: self._submit())
        self.pin_entry.focus_set()

        self.error_var = tk.StringVar(value="")
        tk.Label(
            self, textvariable=self.error_var, bg=BG, fg="#ff8a80", font=("Segoe UI", 9)
        ).pack(pady=(6, 0))

        tk.Button(
            self, text="Enter", bg="#2e7d32", fg="white", font=("Segoe UI", 11, "bold"),
            bd=0, cursor="hand2", command=self._submit
        ).pack(pady=18, ipadx=24, ipady=8)

        tk.Label(
            self,
            text="Demo PINs — Driver: 1111  •  Traffic Operator: 2222  •  Hospital Staff: 3333",
            bg=BG, fg="#607d8b", font=("Segoe UI", 8, "italic")
        ).pack(side="bottom", pady=12)

    def _submit(self):
        role = self.role_var.get()
        pin = self.pin_entry.get()
        if utils.check_role_pin(role, pin):
            self.on_success(role)
        else:
            self.error_var.set("Incorrect PIN for that role. Try again.")
            self.pin_entry.delete(0, tk.END)
            self.pin_entry.focus_set()


class RoleHome(tk.Frame):
    """Post-login screen: only the button(s) for the signed-in role."""

    def __init__(self, master, role, on_logout):
        super().__init__(master, bg=BG)
        self.role = role
        self.on_logout = on_logout
        self._build()

    def _build(self):
        tk.Label(self, text="🚑🚦", bg=BG, fg="white", font=("Segoe UI", 42)).pack(pady=(24, 4))
        tk.Label(
            self, text="Smart Emergency Ambulance\nAlert System",
            bg=BG, fg="white", font=("Segoe UI", 17, "bold"), justify="center"
        ).pack()
        tk.Label(
            self, text=f"Signed in as: {self.role}",
            bg=BG, fg="#8bc34a", font=("Segoe UI", 10, "bold")
        ).pack(pady=(6, 20))

        # Only show the control panel(s) this role is allowed to open.
        # Traffic Operator and Hospital Staff should also be able to open
        # the hospital-side windows they need to monitor; Driver only
        # gets the ambulance panel. Adjust freely for your demo.
        allowed_scripts = self._scripts_for_role()
        for script, label, color in allowed_scripts:
            tk.Button(
                self, text=label, bg=color, fg="white", font=("Segoe UI", 11, "bold"),
                bd=0, cursor="hand2", command=lambda s=script: launch(s)
            ).pack(fill="x", padx=55, ipady=11, pady=6)

        tk.Label(
            self,
            text="Start the Traffic Signal Center and any hospital\ndashboards before sending an alert.",
            bg=BG, fg="#cbd5e1", font=("Segoe UI", 9), justify="center"
        ).pack(side="bottom", pady=(0, 4))

        tk.Button(
            self, text="↩ Switch User", bg="#455a64", fg="white",
            font=("Segoe UI", 9), bd=0, cursor="hand2", command=self.on_logout
        ).pack(side="bottom", pady=10)

    def _scripts_for_role(self):
        if self.role == "Driver":
            return [("sender.py", "🚑  Open Ambulance Control Panel", "#1e88e5")]
        if self.role == "Traffic Operator":
            return [("receiver.py", "🚦  Start Traffic Signal Center", "#2e7d32")]
        if self.role == "Hospital Staff":
            return [("hospital_dashboard.py", "🏥  Open Hospital Dashboard", "#6a1b9a")]
        return []


class LauncherApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Smart Emergency Ambulance Alert System")
        self.root.geometry("520x480")
        self.root.configure(bg=BG)
        self.root.resizable(False, False)
        self._show_login()

    def _clear(self):
        for child in self.root.winfo_children():
            child.destroy()

    def _show_login(self):
        self._clear()
        LoginScreen(self.root, on_success=self._show_home).pack(fill="both", expand=True)

    def _show_home(self, role):
        self._clear()
        RoleHome(self.root, role, on_logout=self._show_login).pack(fill="both", expand=True)


def main():
    root = tk.Tk()
    LauncherApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
