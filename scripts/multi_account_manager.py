"""
Multi-Account Profile Manager and Launcher for Chrome Web AI Models.
Maps your 11+ desktop Chrome shortcuts directly to isolated CDP ports or direct profiles.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

CHROME_EXE = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
USER_DATA_ROOT = Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data"
POOL_ROOT = Path(r"C:\Users\bereb\Downloads\testproject\ai_hub_bot\chrome_pool")

# Exact mapping from desktop shortcuts to Chrome internal directories & emails
PROFILES_MAP = {
    "01_50_50": {"dir": "Default", "name": "01 50 на 50", "email": "jodoist.rodion@gmail.com", "port": 9301},
    "02_rodion": {"dir": "Profile 1", "name": "02 Родион", "email": "jodoist.stalin@gmail.com", "port": 9302},
    "03_stickers": {"dir": "Profile 2", "name": "03 Стикеры", "email": "stalin.jodoist@gmail.com", "port": 9303},
    "04_yoshi": {"dir": "Profile 3", "name": "04 Yoshi", "email": "stalin.yoshii@gmail.com", "port": 9304},
    "05_stalin": {"dir": "Profile 4", "name": "05 Stalin", "email": "stalinn.stalinnn@gmail.com", "port": 9305},
    "06_riot": {"dir": "Profile 5", "name": "06 Riot", "email": "riottop532@gmail.com", "port": 9306},
    "07_rodion_k": {"dir": "Profile 6", "name": "07 rodion", "email": "stqlin.kuplinov@gmail.com", "port": 9307},
    "08_play": {"dir": "Profile 7", "name": "08 Play", "email": "playmarketstalin@gmail.com", "port": 9308},
    "09_chat": {"dir": "Profile 8", "name": "09 Chat (ChatGPT)", "email": "codexx.chat@gmail.com", "port": 9309},
    "10_yoshi_snop": {"dir": "Profile 9", "name": "10 Yoshi Snop", "email": "snopyoshi@gmail.com", "port": 9310},
    "11_antikioto": {"dir": "Profile 10", "name": "11 AntiKioto", "email": "antikiotokitogava@gmail.com", "port": 9311},
    "18_gemini": {"dir": "Profile 18", "name": "18 Gemini", "email": "vandermaylab@gmail.com", "port": 9318},
}


def open_profile_visible(profile_key: str, initial_url: str = "https://chatgpt.com") -> None:
    """Launch Chrome directly into the user's authentic desktop profile so they can inspect/login."""
    pinfo = PROFILES_MAP.get(profile_key)
    if not pinfo:
        print(f"Unknown profile: {profile_key}. Available: {list(PROFILES_MAP.keys())}")
        return

    prof_dir = pinfo["dir"]
    print(f"Opening Chrome profile '{pinfo['name']}' ({pinfo['email']}) -> {initial_url}...")
    args = [
        CHROME_EXE,
        f"--profile-directory={prof_dir}",
        "--new-window",
        initial_url,
    ]
    subprocess.Popen(args)


def open_all_for_login(target_site: str = "https://chatgpt.com") -> None:
    """Open the selected target site in your primary AI profiles (09 Chat, 02 Родион, 01 50 на 50, etc.)."""
    targets = ["09_chat", "01_50_50", "02_rodion", "04_yoshi", "18_gemini"]
    for t in targets:
        open_profile_visible(t, target_site)
        time.sleep(1.5)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        cmd = sys.argv[1].lower()
        if cmd == "open_all":
            site = sys.argv[2] if len(sys.argv) > 2 else "https://chatgpt.com"
            open_all_for_login(site)
        elif cmd in PROFILES_MAP:
            site = sys.argv[2] if len(sys.argv) > 2 else "https://chatgpt.com"
            open_profile_visible(cmd, site)
        else:
            print(f"Unknown command or profile. Key: {cmd}")
    else:
        print("=== Multi-Account Profile Pool ===")
        for k, v in PROFILES_MAP.items():
            print(f"  [{k}] {v['name']} -> {v['email']}")
        print("\nUsage examples:")
        print("  python scripts/multi_account_manager.py 09_chat https://chatgpt.com")
        print("  python scripts/multi_account_manager.py open_all https://chatgpt.com")
        print("  python scripts/multi_account_manager.py open_all https://claude.ai")
