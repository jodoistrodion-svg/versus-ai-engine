"""
Utility to copy cookies and session storage from an existing Google Chrome profile
into the bot's persistent chrome_profile directory.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

CHROME_USER_DATA = Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data"
TARGET_DIR = Path(__file__).resolve().parent.parent / "chrome_profile"


def list_profiles() -> list[tuple[str, str, str]]:
    local_state_path = CHROME_USER_DATA / "Local State"
    profiles = []
    if not local_state_path.exists():
        return profiles

    import json
    try:
        with open(local_state_path, "r", encoding="utf-8") as f:
            state = json.load(f)
        info = state.get("profile", {}).get("info_cache", {})
        for pid, pdata in info.items():
            name = pdata.get("name", "")
            email = pdata.get("user_name", "")
            profiles.append((pid, name, email))
    except Exception as e:
        print(f"Error reading Local State: {e}")
    return profiles


def copy_profile(profile_name: str) -> None:
    src_profile = CHROME_USER_DATA / profile_name
    if not src_profile.exists():
        print(f"Profile directory not found: {src_profile}")
        return

    TARGET_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Copy Local State (crucial for encryption keys)
    src_local_state = CHROME_USER_DATA / "Local State"
    if src_local_state.exists():
        shutil.copy2(src_local_state, TARGET_DIR / "Local State")
        print("Copied Local State.")

    # 2. Copy Default or target profile directory contents
    target_prof_dir = TARGET_DIR / "Default"
    target_prof_dir.mkdir(parents=True, exist_ok=True)

    items_to_copy = [
        "Network",
        "Local Storage",
        "Session Storage",
        "IndexedDB",
        "Cookies",
        "Preferences",
    ]

    for item in items_to_copy:
        src_item = src_profile / item
        dst_item = target_prof_dir / item
        if src_item.exists():
            try:
                if src_item.is_dir():
                    shutil.copytree(src_item, dst_item, dirs_exist_ok=True)
                else:
                    shutil.copy2(src_item, dst_item)
                print(f"  + Copied {item}")
            except Exception as e:
                print(f"  ! Warning copying {item}: {e}")

    print(f"\nDone! Profile '{profile_name}' imported into {TARGET_DIR}.")
    print("Now run 'python scripts/login_chrome.py' to verify sessions.")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        prof = sys.argv[1]
    else:
        print("Available Chrome profiles:")
        profs = list_profiles()
        for idx, (pid, name, email) in enumerate(profs):
            print(f"  [{idx + 1}] {pid} - {name} ({email})")
        print("\nDefaulting to 'Profile 8' (Chat / codexx.chat@gmail.com)")
        prof = "Profile 8"

    copy_profile(prof)
