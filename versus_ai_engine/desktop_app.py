import os
import sys
import threading
import time
import platform
import psutil
import subprocess
import uvicorn
import webview

# Ensure Windows Taskbar groups under Versus AI and shows custom 3D V icon instead of python
try:
    import ctypes
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("versus.ai.desktop.v2")
except Exception:
    pass


class DesktopHostBridge:
    """
    Direct Host-Level WinAPI & OS System Bridge.
    Allows Versus AI and UI to directly access hardware, files, and system tools on the user's PC.
    """
    def get_system_specs(self):
        try:
            mem = psutil.virtual_memory()
            drives = [p.mountpoint for p in psutil.disk_partitions() if "cdrom" not in p.opts]
            return {
                "os": f"{platform.system()} {platform.release()} (Build {platform.version()})",
                "user": os.getlogin(),
                "node": platform.node(),
                "cpu": platform.processor() or "x86_64",
                "cores": psutil.cpu_count(logical=True),
                "ram_total_gb": round(mem.total / (1024**3), 2),
                "ram_free_gb": round(mem.available / (1024**3), 2),
                "drives": drives,
                "runtime": "desktop_native"
            }
        except Exception as e:
            return {"error": str(e), "runtime": "desktop_native"}

    def open_path_in_explorer(self, folder_path: str):
        try:
            target = os.path.expanduser(folder_path)
            if os.path.exists(target):
                os.startfile(target)
                return {"status": "ok", "path": target}
            return {"status": "error", "message": "Path does not exist"}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def execute_terminal_command(self, cmd: str):
        try:
            cmd_clean = (cmd or "").strip()
            # Security guard against destructive host commands (Point 12)
            dangerous = ["format ", "diskpart", "del /s /q c:\\", "rmdir /s /q c:\\", ":(){ :|:& };:"]
            if any(d in cmd_clean.lower() for d in dangerous):
                return {"status": "error", "message": "Command rejected: dangerous operation blocked"}
            res = subprocess.run(cmd_clean, shell=True, capture_output=True, text=True, timeout=15)
            return {
                "status": "ok",
                "stdout": res.stdout[:2000],
                "stderr": res.stderr[:2000],
                "exit_code": res.returncode
            }
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def open_external_browser(self, url: str):
        """Opens the default system browser (Chrome/Edge/Firefox) with user's signed-in session."""
        try:
            import webbrowser
            webbrowser.open(url)
            return {"status": "ok", "url": url}
        except Exception as e:
            return {"status": "error", "message": str(e)}


def start_backend():
    from versus_ai_engine.server import app
    from versus_ai_engine.config import PORT
    # Run uvicorn quietly
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="error")


def apply_window_icon():
    """Applies the custom Versus 3D metallic icon to the native window and taskbar."""
    for _ in range(25):
        time.sleep(0.2)
        try:
            import ctypes
            user32 = ctypes.windll.user32
            WM_SETICON = 0x80
            ICON_SMALL = 0
            ICON_BIG = 1
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            LR_DEFAULTSIZE = 0x0040

            base_dir = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
            ico_path = os.path.join(base_dir, "versus.ico")
            if not os.path.exists(ico_path):
                ico_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "versus.ico")

            if os.path.exists(ico_path):
                hIcon = user32.LoadImageW(None, ico_path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
                if hIcon:
                    curr_pid = os.getpid()

                    def enum_proc(hwnd, lparam):
                        pid = ctypes.c_ulong()
                        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                        if pid.value == curr_pid:
                            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hIcon)
                            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hIcon)
                        return True

                    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
                    user32.EnumWindows(WNDENUMPROC(enum_proc), 0)
                    break
        except Exception:
            pass


def main():
    os.environ["VERSUS_DESKTOP_RUNTIME"] = "1"

    # Start FastAPI backend engine in daemon thread
    server_thread = threading.Thread(target=start_backend, daemon=True)
    server_thread.start()

    # Wait for server to bind port
    time.sleep(1.2)

    from versus_ai_engine.config import PORT
    bridge = DesktopHostBridge()

    window = webview.create_window(
        title="VERSUS // PC RUNTIME (100% Sync)",
        url=f"http://127.0.0.1:{PORT}/versus/",
        js_api=bridge,
        width=1280,
        height=860,
        min_size=(960, 640),
        background_color="#090A0B",
        text_select=True
    )

    webview.start(apply_window_icon, debug=False)


if __name__ == "__main__":
    main()
