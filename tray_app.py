"""Sayım — Windows Sistem Tepsisi (System Tray) Başlatıcısı.

Siyah konsol penceresi açık kalmadan (`pythonw tray_app.py` veya `baslat_tepsi.bat` ile)
arka planda Waitress sunucusunu ve otomatik yedekleme zamanlayıcısını çalıştırır.
Herhangi bir ek pip paketi gerektirmez (saf Win32 Shell_NotifyIconW API kullanır).
"""

import os
import sys
import threading
import webbrowser

import app as sayim_app
import config
import db

APP_TITLE = f"Sayım Sunucusu (Port: {config.PORT})"
RUN_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = "SayimStokSunucusu"

ID_OPEN_WEB = 1001
ID_COPY_LAN = 1002
ID_BACKUP_NOW = 1003
ID_AUTOSTART = 1004
ID_EXIT = 1005


def get_local_url() -> str:
    return f"http://127.0.0.1:{config.PORT}"


def get_primary_lan_url() -> str:
    ips = sayim_app.get_lan_ips()
    return f"http://{ips[0]}:{config.PORT}" if ips else get_local_url()


def copy_to_clipboard(text: str) -> bool:
    if sys.platform != "win32":
        return False
    import subprocess
    try:
        subprocess.run(["clip"], input=text.encode("utf-16le"), check=True)
        return True
    except Exception:
        return False


def is_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_REG_NAME)
            return bool(val)
    except OSError:
        return False


def set_autostart(enable: bool) -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enable:
                py_exe = sys.executable
                pyw = os.path.join(os.path.dirname(py_exe), "pythonw.exe")
                runner = pyw if os.path.isfile(pyw) else py_exe
                script = os.path.abspath(__file__)
                cmd = f'"{runner}" "{script}" --no-browser'
                winreg.SetValueEx(key, RUN_REG_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, RUN_REG_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def start_server_threads():
    from logging_setup import configure_logging
    configure_logging(config.LOG_DIR)
    db.init_db()
    sayim_app.start_backup_scheduler()

    def _serve():
        try:
            from waitress import serve
            serve(sayim_app.app, host=config.HOST, port=config.PORT, threads=config.WAITRESS_THREADS)
        except ImportError:
            sayim_app.app.run(host=config.HOST, port=config.PORT, threaded=True, use_reloader=False)

    t = threading.Thread(target=_serve, name="sayim-waitress", daemon=True)
    t.start()
    return t


def wait_for_server(timeout: float = 5.0) -> bool:
    import socket
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", config.PORT), timeout=0.3):
                return True
        except OSError:
            time.sleep(0.15)
    return False


def run_win32_tray(open_browser_on_start: bool = True):
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32

    WM_DESTROY = 0x0002
    WM_COMMAND = 0x0111
    WM_USER = 0x0400
    WM_TRAYICON = WM_USER + 20
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205

    NIM_ADD = 0x00000000
    NIM_MODIFY = 0x00000001
    NIM_DELETE = 0x00000002
    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004
    NIF_INFO = 0x00000010

    MF_STRING = 0x00000000
    MF_SEPARATOR = 0x00000800
    MF_CHECKED = 0x00000008
    TPM_RIGHTBUTTON = 0x0002
    IDI_APPLICATION = 32512

    WNDPROCTYPE = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    user32.LoadIconW.restype = wintypes.HICON

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t

    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wintypes.HWND, wintypes.LPRECT,
    ]
    user32.TrackPopupMenu.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROCTYPE),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wintypes.ATOM

    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
        ]

    nid = NOTIFYICONDATAW()

    def show_balloon(title: str, msg: str):
        nid.uFlags = NIF_INFO | NIF_TIP
        nid.szInfoTitle = title[:63]
        nid.szInfo = msg[:255]
        nid.dwInfoFlags = 0x01
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def show_context_menu(hwnd):
        menu = user32.CreatePopupMenu()
        lan_url = get_primary_lan_url()
        user32.AppendMenuW(menu, MF_STRING, ID_OPEN_WEB, f"Sayım Ekranını Aç ({get_local_url()})")
        user32.AppendMenuW(menu, MF_STRING, ID_COPY_LAN, f"Ağ Adresini Kopyala ({lan_url})")
        user32.AppendMenuW(menu, MF_STRING, ID_BACKUP_NOW, "Şimdi Veritabanı Yedeği Al")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        auto_flags = MF_STRING | (MF_CHECKED if is_autostart_enabled() else 0)
        user32.AppendMenuW(menu, auto_flags, ID_AUTOSTART, "Windows Açılışında Başlat")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_EXIT, "Sunucuyu Güvenli Kapat")

        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(hwnd)
        user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None)
        user32.DestroyMenu(menu)

    def wnd_proc(hwnd, msg, wparam, lparam):
        if msg == WM_TRAYICON:
            if lparam == WM_LBUTTONDBLCLK:
                webbrowser.open(get_local_url())
                return 0
            if lparam == WM_RBUTTONUP:
                show_context_menu(hwnd)
                return 0
        elif msg == WM_COMMAND:
            cmd = wparam & 0xFFFF
            if cmd == ID_OPEN_WEB:
                webbrowser.open(get_local_url())
            elif cmd == ID_COPY_LAN:
                url = get_primary_lan_url()
                if copy_to_clipboard(url):
                    show_balloon("Sayım — Ağ Adresi Kopyalandı", url)
            elif cmd == ID_BACKUP_NOW:
                try:
                    info = db.create_backup()
                    with db.get_conn() as conn:
                        db.audit(conn, None, "tepsi_yedek_alindi", info["filename"])
                    show_balloon("Yedekleme Tamamlandı", info["filename"])
                except Exception as exc:
                    show_balloon("Yedekleme Hatası", str(exc))
            elif cmd == ID_AUTOSTART:
                next_state = not is_autostart_enabled()
                if set_autostart(next_state):
                    show_balloon(
                        "Başlangıç Ayarı",
                        "Windows açılışında otomatik başlatma açıldı." if next_state else "Otomatik başlatma kapatıldı.",
                    )
            elif cmd == ID_EXIT:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                user32.DestroyWindow(hwnd)
            return 0
        elif msg == WM_DESTROY:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    wnd_proc_cb = WNDPROCTYPE(wnd_proc)
    hinst = kernel32.GetModuleHandleW(None)
    class_name = "SayimTrayWindowClass"
    hicon = user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION, wintypes.LPCWSTR))

    wc = WNDCLASSW()
    wc.lpfnWndProc = wnd_proc_cb
    wc.hInstance = hinst
    wc.hIcon = hicon
    wc.lpszClassName = class_name
    user32.RegisterClassW(ctypes.byref(wc))

    hwnd = user32.CreateWindowExW(0, class_name, APP_TITLE, 0, 0, 0, 0, 0, None, None, hinst, None)
    if not hwnd:
        if open_browser_on_start:
            wait_for_server(5.0)
            webbrowser.open(get_local_url())
        threading.Event().wait()
        return

    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    nid.hWnd = hwnd
    nid.uID = 1
    nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
    nid.uCallbackMessage = WM_TRAYICON
    nid.hIcon = hicon
    nid.szTip = f"Sayım — Stok & İTS Takip ({get_primary_lan_url()})"[:127]
    shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    show_balloon("Sayım Sunucusu Çalışıyor", f"Ağ Adresi: {get_primary_lan_url()}")
    if open_browser_on_start:
        wait_for_server(5.0)
        webbrowser.open(get_local_url())

    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


if __name__ == "__main__":
    start_server_threads()
    no_browser = "--no-browser" in sys.argv
    if sys.platform == "win32":
        run_win32_tray(open_browser_on_start=not no_browser)
    else:
        if not no_browser:
            webbrowser.open(get_local_url())
        threading.Event().wait()
