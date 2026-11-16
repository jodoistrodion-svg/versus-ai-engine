import json
import os
import sys
import threading
import time
import urllib.request
import urllib.error
import customtkinter as ctk

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")

DEFAULT_SERVER_URL = "http://127.0.0.1:8000"

class VersusClient(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("VERSUS // SWISS MINIMALIST DESKTOP")
        self.geometry("1120x740")
        self.minsize(900, 600)
        self.configure(fg_color="#09090b")

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # Left Column: Sidebar & Telemetry
        self.sidebar = ctk.CTkFrame(self, width=280, corner_radius=0, fg_color="#121214", border_width=1, border_color="#27272a")
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)

        self.title_lbl = ctk.CTkLabel(self.sidebar, text="VERSUS", font=ctk.CTkFont(family="Inter", size=24, weight="bold"), text_color="#ffffff")
        self.title_lbl.pack(anchor="w", padx=24, pady=(28, 2))

        self.sub_lbl = ctk.CTkLabel(self.sidebar, text="SWISS FEDERATION CLIENT", font=ctk.CTkFont(family="Consolas", size=10), text_color="#71717a")
        self.sub_lbl.pack(anchor="w", padx=24, pady=(0, 24))

        # Metrics Card
        self.metric_box = ctk.CTkFrame(self.sidebar, fg_color="#18181b", corner_radius=2, border_width=1, border_color="#27272a")
        self.metric_box.pack(fill="x", padx=20, pady=(0, 20))

        self.m_count = ctk.CTkLabel(self.metric_box, text="202", font=ctk.CTkFont(family="Consolas", size=28, weight="bold"), text_color="#ffffff")
        self.m_count.pack(anchor="w", padx=16, pady=(12, 0))
        self.m_desc = ctk.CTkLabel(self.metric_box, text="FEDERATED NODES ONLINE", font=ctk.CTkFont(family="Consolas", size=9), text_color="#71717a")
        self.m_desc.pack(anchor="w", padx=16, pady=(0, 12))

        # Tier Filter
        self.t_lbl = ctk.CTkLabel(self.sidebar, text="DISPATCH TIER", font=ctk.CTkFont(family="Consolas", size=10), text_color="#a1a1aa")
        self.t_lbl.pack(anchor="w", padx=24, pady=(0, 6))

        self.tier_var = ctk.StringVar(value="auto")
        self.tier_menu = ctk.CTkOptionMenu(
            self.sidebar,
            values=["auto", "supreme", "lead_coder", "reasoning", "fast_exec", "zero_key"],
            variable=self.tier_var,
            fg_color="#18181b",
            button_color="#27272a",
            text_color="#f4f4f5",
            corner_radius=2,
            height=34
        )
        self.tier_menu.pack(fill="x", padx=20, pady=(0, 20))

        # Server Endpoint Target
        self.url_lbl = ctk.CTkLabel(self.sidebar, text="TARGET BACKEND", font=ctk.CTkFont(family="Consolas", size=10), text_color="#a1a1aa")
        self.url_lbl.pack(anchor="w", padx=24, pady=(0, 6))

        self.url_entry = ctk.CTkEntry(
            self.sidebar,
            fg_color="#18181b",
            border_width=1,
            border_color="#27272a",
            text_color="#f4f4f5",
            font=ctk.CTkFont(family="Consolas", size=11),
            corner_radius=2,
            height=32
        )
        self.url_entry.insert(0, DEFAULT_SERVER_URL)
        self.url_entry.pack(fill="x", padx=20, pady=(0, 10))

        # Unified SQL Sync Button
        self.btn_sync = ctk.CTkButton(
            self.sidebar,
            text="SYNC MESH SQL 🗘",
            command=self.sync_history,
            fg_color="#27272a",
            text_color="#f4f4f5",
            hover_color="#3f3f46",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            corner_radius=2,
            height=32
        )
        self.btn_sync.pack(fill="x", padx=20, pady=(0, 20))

        # Circuit Breaker Indicator
        self.circuit_lbl = ctk.CTkLabel(
            self.sidebar,
            text="● CIRCUIT MESH: NORMAL",
            font=ctk.CTkFont(family="Consolas", size=10),
            text_color="#22c55e"
        )
        self.circuit_lbl.pack(anchor="w", padx=24, pady=(0, 24), side="bottom")

        # Right Column: Main Workspace
        self.main_pane = ctk.CTkFrame(self, fg_color="#09090b", corner_radius=0)
        self.main_pane.grid(row=0, column=1, sticky="nsew", padx=28, pady=24)
        self.main_pane.grid_columnconfigure(0, weight=1)
        self.main_pane.grid_rowconfigure(1, weight=1)

        # Top Bar
        self.top_bar = ctk.CTkFrame(self.main_pane, fg_color="transparent")
        self.top_bar.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        self.top_bar.grid_columnconfigure(0, weight=1)

        self.pane_title = ctk.CTkLabel(
            self.top_bar,
            text="FEDERATED INFERENCE CONSOLE",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color="#71717a"
        )
        self.pane_title.grid(row=0, column=0, sticky="w")

        self.latency_pill = ctk.CTkLabel(
            self.top_bar,
            text="IDLE",
            font=ctk.CTkFont(family="Consolas", size=10),
            text_color="#a1a1aa"
        )
        self.latency_pill.grid(row=0, column=1, sticky="e")

        # Terminal Output Area
        self.terminal = ctk.CTkTextbox(
            self.main_pane,
            fg_color="#121214",
            text_color="#d4d4d8",
            border_width=1,
            border_color="#27272a",
            corner_radius=2,
            font=ctk.CTkFont(family="Consolas", size=12)
        )
        self.terminal.grid(row=1, column=0, sticky="nsew", pady=(0, 16))
        self.terminal.insert("1.0", "// Versus Desktop Client connected.\n// Send prompt for multi-agent semantic execution.\n")

        # Input Bar
        self.input_box = ctk.CTkFrame(self.main_pane, fg_color="transparent")
        self.input_box.grid(row=2, column=0, sticky="ew")
        self.input_box.grid_columnconfigure(0, weight=1)

        self.input_field = ctk.CTkEntry(
            self.input_box,
            placeholder_text="Enter instruction or code query...",
            fg_color="#121214",
            border_width=1,
            border_color="#27272a",
            text_color="#ffffff",
            font=ctk.CTkFont(family="Consolas", size=12),
            corner_radius=2,
            height=42
        )
        self.input_field.grid(row=0, column=0, sticky="ew", padx=(0, 12))
        self.input_field.bind("<Return>", lambda e: self.dispatch())

        self.btn_send = ctk.CTkButton(
            self.input_box,
            text="EXECUTE",
            command=self.dispatch,
            fg_color="#ffffff",
            text_color="#000000",
            hover_color="#e4e4e7",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            corner_radius=2,
            width=110,
            height=42
        )
        self.btn_send.grid(row=0, column=1)

    def sync_history(self):
        backend = self.url_entry.get().strip().rstrip("/")
        def worker():
            try:
                req = urllib.request.Request(f"{backend}/api/sync/history?limit=30")
                with urllib.request.urlopen(req, timeout=10) as response:
                    data = json.loads(response.read().decode("utf-8"))
                    history = data.get("history", [])
                    self.terminal.insert("end", f"\n// === SYNCED {len(history)} MESSAGES FROM UNIFIED SQL MESH ===\n")
                    for m in history:
                        src = m.get("source", "unknown").upper()
                        role = m.get("role", "user")
                        p = m.get("provider") or ""
                        lat = m.get("latency_ms", 0)
                        content = m.get("content", "").strip()
                        if role == "user":
                            self.terminal.insert("end", f"[{src} USER]: {content}\n")
                        else:
                            self.terminal.insert("end", f"[{src} AI ({p} · {lat}ms)]: {content}\n")
                    self.terminal.insert("end", "// ==================================================\n\n")
                    self.terminal.see("end")
            except Exception as e:
                self.terminal.insert("end", f"\n[SYNC ERROR]: {str(e)}\n")
        threading.Thread(target=worker, daemon=True).start()

    def dispatch(self):
        prompt = self.input_field.get().strip()
        if not prompt:
            return
        self.input_field.delete(0, "end")
        self.terminal.insert("end", f"\n>> USER: {prompt}\n>> ROUTING THROUGH MESH...\n")
        self.terminal.see("end")
        self.latency_pill.configure(text="DISPATCHING...")

        backend = self.url_entry.get().strip().rstrip("/")
        tier = self.tier_var.get()
        model = "auto" if tier == "auto" else tier

        def req_worker():
            start_ts = time.perf_counter()
            try:
                payload = json.dumps({
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}]
                }).encode("utf-8")
                req = urllib.request.Request(
                    f"{backend}/v1/chat/completions",
                    data=payload,
                    headers={"Content-Type": "application/json"}
                )
                with urllib.request.urlopen(req, timeout=40) as response:
                    data = json.loads(response.read().decode("utf-8"))
                    elapsed = round(time.perf_counter() - start_ts, 2)
                    meta = data.get("_versus_meta", {})
                    p_name = meta.get("provider", "unknown")
                    t_name = meta.get("tier", "auto")
                    content = data["choices"][0]["message"]["content"]
                    
                    self.latency_pill.configure(text=f"{p_name} | {elapsed}s")
                    self.terminal.insert("end", f"\n[NODE: {p_name} | TIER: {t_name} | {elapsed}s]\n{content}\n")
            except Exception as e:
                self.latency_pill.configure(text="ERROR")
                self.terminal.insert("end", f"\n[ERROR]: {str(e)}\n")
            finally:
                self.terminal.see("end")

        threading.Thread(target=req_worker, daemon=True).start()

if __name__ == "__main__":
    app = VersusClient()
    app.mainloop()
