import os
import sys
import threading
import time
import asyncio
import customtkinter as ctk

# Ensure import paths
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from versus_ai_engine.delegator import delegator
from versus_ai_engine.providers_registry import ALL_PROVIDERS
from versus_ai_engine.circuit_breaker import circuit_breaker

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")

class VersusApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("VERSUS // FEDERATED INFERENCE DESKTOP")
        self.geometry("1100x720")
        self.configure(fg_color="#09090b")

        # Layout Grid
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # Sidebar (Navigation & Telemetry)
        self.sidebar = ctk.CTkFrame(self, width=280, corner_radius=0, fg_color="#121214", border_width=1, border_color="#27272a")
        self.sidebar.grid(row=0, column=0, sticky="nsew", padx=0, pady=0)
        self.sidebar.grid_propagate(False)

        # Brand Title
        self.brand_label = ctk.CTkLabel(
            self.sidebar, 
            text="VERSUS", 
            font=ctk.CTkFont(family="Inter", size=22, weight="bold"),
            text_color="#ffffff"
        )
        self.brand_label.pack(anchor="w", padx=24, pady=(24, 2))

        self.sub_label = ctk.CTkLabel(
            self.sidebar, 
            text="SWISS INFERENCE MESH", 
            font=ctk.CTkFont(family="Consolas", size=10),
            text_color="#71717a"
        )
        self.sub_label.pack(anchor="w", padx=24, pady=(0, 24))

        # Metrics Block
        self.metric_frame = ctk.CTkFrame(self.sidebar, fg_color="#18181b", corner_radius=2, border_width=1, border_color="#27272a")
        self.metric_frame.pack(fill="x", padx=20, pady=(0, 16))

        self.m1_val = ctk.CTkLabel(self.metric_frame, text=str(len(ALL_PROVIDERS)), font=ctk.CTkFont(family="Consolas", size=26, weight="bold"), text_color="#ffffff")
        self.m1_val.pack(anchor="w", padx=16, pady=(12, 0))
        self.m1_lbl = ctk.CTkLabel(self.metric_frame, text="CONNECTED NODES", font=ctk.CTkFont(family="Consolas", size=9), text_color="#71717a")
        self.m1_lbl.pack(anchor="w", padx=16, pady=(0, 12))

        # Tier Selector
        self.tier_lbl = ctk.CTkLabel(self.sidebar, text="OPERATIONAL TIER", font=ctk.CTkFont(family="Consolas", size=10), text_color="#a1a1aa")
        self.tier_lbl.pack(anchor="w", padx=24, pady=(12, 6))

        self.tier_var = ctk.StringVar(value="auto")
        self.tier_menu = ctk.CTkOptionMenu(
            self.sidebar,
            values=["auto", "supreme", "lead_coder", "reasoning", "fast_exec", "zero_key"],
            variable=self.tier_var,
            fg_color="#18181b",
            button_color="#27272a",
            text_color="#f4f4f5",
            corner_radius=2
        )
        self.tier_menu.pack(fill="x", padx=20, pady=(0, 16))

        # Status Badge
        self.status_lbl = ctk.CTkLabel(
            self.sidebar, 
            text="● CIRCUIT STATE: CLOSED (NORMAL)", 
            font=ctk.CTkFont(family="Consolas", size=10),
            text_color="#22c55e"
        )
        self.status_lbl.pack(anchor="w", padx=24, pady=(16, 0), side="bottom")

        # Main Workspace
        self.main_frame = ctk.CTkFrame(self, fg_color="#09090b", corner_radius=0)
        self.main_frame.grid(row=0, column=1, sticky="nsew", padx=28, pady=24)
        self.main_frame.grid_columnconfigure(0, weight=1)
        self.main_frame.grid_rowconfigure(1, weight=1)

        # Header Title
        self.work_title = ctk.CTkLabel(
            self.main_frame,
            text="FEDERATED PROMPT ROUTER",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color="#71717a"
        )
        self.work_title.grid(row=0, column=0, sticky="w", pady=(0, 10))

        # Output Terminal
        self.output_box = ctk.CTkTextbox(
            self.main_frame,
            fg_color="#121214",
            text_color="#d4d4d8",
            border_width=1,
            border_color="#27272a",
            corner_radius=2,
            font=ctk.CTkFont(family="Consolas", size=12)
        )
        self.output_box.grid(row=1, column=0, sticky="nsew", pady=(0, 16))
        self.output_box.insert("1.0", "// Versus Federation Terminal ready.\n// Select tier or leave auto for automatic semantic dispatch.\n")

        # Input Frame
        self.input_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        self.input_frame.grid(row=2, column=0, sticky="ew")
        self.input_frame.grid_columnconfigure(0, weight=1)

        self.input_entry = ctk.CTkEntry(
            self.input_frame,
            placeholder_text="Enter instruction, code prompt, or query...",
            fg_color="#121214",
            border_width=1,
            border_color="#27272a",
            corner_radius=2,
            font=ctk.CTkFont(family="Consolas", size=12),
            height=40
        )
        self.input_entry.grid(row=0, column=0, sticky="ew", padx=(0, 12))
        self.input_entry.bind("<Return>", lambda e: self.send_prompt())

        self.send_btn = ctk.CTkButton(
            self.input_frame,
            text="EXECUTE",
            command=self.send_prompt,
            fg_color="#ffffff",
            text_color="#000000",
            hover_color="#e4e4e7",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            corner_radius=2,
            width=110,
            height=40
        )
        self.send_btn.grid(row=0, column=1)

    def send_prompt(self):
        prompt = self.input_entry.get().strip()
        if not prompt:
            return
        self.input_entry.delete(0, "end")
        self.output_box.insert("end", f"\n>> USER: {prompt}\n>> DISPATCHING THROUGH FEDERATION...\n")
        self.output_box.see("end")

        tier = self.tier_var.get()
        preferred_slug = None if tier == "auto" else tier

        def run_async():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            start_ts = time.perf_counter()
            try:
                res = loop.run_until_complete(delegator.execute_prompt(prompt, preferred_slug=preferred_slug))
                elapsed = round(time.perf_counter() - start_ts, 2)
                p_name = res.get("provider", "unknown")
                p_model = res.get("model", "auto")
                text = res.get("text", "")
                header = f"\n[NODE: {p_name} | MODEL: {p_model} | TIME: {elapsed}s]\n"
                self.output_box.insert("end", header + text + "\n")
            except Exception as e:
                self.output_box.insert("end", f"\n[ERROR]: {str(e)}\n")
            finally:
                loop.close()
                self.output_box.see("end")

        threading.Thread(target=run_async, daemon=True).start()

if __name__ == "__main__":
    app = VersusApp()
    app.mainloop()
