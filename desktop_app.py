import os
import sys
import threading
import time
import uvicorn
import webview

def start_server():
    from versus_ai_engine.server import app
    from versus_ai_engine.config import PORT
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")

def main():
    # Start FastAPI server in a background daemon thread
    server_thread = threading.Thread(target=start_server, daemon=True)
    server_thread.start()

    # Wait 1s for server to bind port
    time.sleep(1.2)

    # Launch native desktop window with Swiss Minimalist web view
    from versus_ai_engine.config import PORT
    window = webview.create_window(
        title="VERSUS — Universal AI Federation",
        url=f"http://127.0.0.1:{PORT}",
        width=1280,
        height=860,
        min_size=(960, 640),
        background_color="#09090b"
    )
    webview.start()

if __name__ == "__main__":
    main()
