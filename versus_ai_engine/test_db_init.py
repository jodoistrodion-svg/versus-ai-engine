import sys
from pathlib import Path
sys.path.insert(0, r"C:\Users\bereb\.gemini\antigravity\scratch")
from versus_ai_engine.db import get_connection

conn = get_connection()
tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
print("Tables in versus_unified.db:", tables)
