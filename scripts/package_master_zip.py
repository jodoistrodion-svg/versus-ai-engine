import os
import zipfile
import sys
from pathlib import Path

base_dir = r"C:\Users\bereb\Downloads\testproject\ai_hub_bot"
desktop_targets = [
    r"C:\Users\bereb\Desktop\Versus_AI_Source.zip",
    r"C:\Users\bereb\OneDrive\Desktop\Versus_AI_Source.zip"
]

exclude_dirs = {
    "node_modules", ".git", ".pytest_cache", "__pycache__", 
    "dist_electron", "dist", "build", "chrome_profile", "chrome_cdp_profiles",
    "browser_sessions", "data", "logs"
}

exclude_exts = {
    ".pyc", ".pyo", ".pyd",
    ".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm",
    ".log", ".session", ".session-journal", ".lock", ".vault", ".dpapi.json"
}

# Explicitly allowed example/template files even if they have .env in their name
allowed_env_files = {".env.example", ".env.clean.example"}

print("Packaging clean Versus AI master source zip...")
files_to_pack = []
for root, dirs, files in os.walk(base_dir):
    dirs[:] = [d for d in dirs if d not in exclude_dirs]
    for file in files:
        # Exclude secrets and active credentials
        if (file.startswith(".env") or file.endswith(".env")) and file not in allowed_env_files:
            continue
        if any(file.endswith(ext) for ext in exclude_exts):
            continue
        # Exclude active secrets vault files or sensitive configs
        if "vault" in file.lower() and file.endswith(".json"):
            continue

        full_path = os.path.join(root, file)
        rel_path = os.path.relpath(full_path, base_dir)
        files_to_pack.append((full_path, rel_path))

for target in desktop_targets:
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            for full_path, rel_path in files_to_pack:
                zf.write(full_path, rel_path)
        print(f"Packaged {len(files_to_pack)} clean files into {target} ({os.path.getsize(target):,} bytes)")
    except Exception as e:
        print(f"Notice: skipped target {target} ({e})")

print("Master packaging complete with zero secrets or runtime databases.")
