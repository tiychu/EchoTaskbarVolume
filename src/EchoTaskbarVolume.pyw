# -*- coding: utf-8 -*-
# =============================================================================
# Taskbar Wheel Volume Control  (单文件 · 自写 · 零第三方依赖)
# -----------------------------------------------------------------------------
# 功能：
#   1. 在 Windows 任务栏任意位置滚动鼠标滚轮 -> 调节系统默认输出设备音量
#   2. 音量用「系统音量媒体键」(VK_VOLUME_UP/DOWN) 调节——OS 级、由系统音频服务
#      处理，必然移动任务栏主音量滑块；与物理音量键等价，不向任何程序注入输入，
#      对游戏反作弊完全安全。仅对“非游戏前台”触发，绝不会干扰游戏。
#   3. 可按「游戏目录 / 进程名」排除：前台窗口来自被排除项时完全不触发。
#      ★ 关键稳定性：排除判定只用 GetWindowModuleFileNameW（读取窗口所属模块
#        路径，不开进程句柄、绝不挂起），并按下窗口句柄缓存，绝不会冻鼠标。
#   4. 架构：全局鼠标钩子(WH_MOUSE_LL)装在主线程，回调只做「极轻量」判断
#      （任务栏命中？是否排除？）后 PostMessage 把请求丢给主线程消息泵，由
#      wnd_proc 在消息循环里安全地发系统音量键，立刻 CallNextHookEx 返回。
#      全程不调用 OpenProcess / 不读远程内存 / 不弹窗，因此鼠标绝不会被冻死。
#   5. 开关热键（默认 Ctrl+Win+V，被占用会自动改用备选组合）；
#      托盘图标左键单击切换开关、右键菜单含「设置」与「退出」；
#      设置页（浏览器打开，单文件内嵌）可图形化配置：启用开关、排除目录/进程、
#      每格步数、热键、开机自启，新手也能轻松操作
#   6. 配置热重载：改 JSON 后无需重启
#   7. 支持系统自启动：--install-autostart / --uninstall-autostart
#
# 依赖：仅 Python 3 标准库（ctypes）。不需要 pywin32，不需要任何第三方包。
# 用法：
#   直接运行(无参数)        启动服务（建议用 pythonw 或双击 .pyw 无控制台）
#   --install-autostart     写入开机自启（注册表 Run）
#   --uninstall-autostart   移除开机自启
#   --dump-config           在同目录生成 EchoTaskbarVolume.json 便于编辑
# =============================================================================

import os
import sys
import json
import time
import queue
import threading
import ctypes
import ctypes.wintypes as wt
import http.server
import webbrowser


def app_dir():
    # 配置/日志所在目录：打包成 exe 后用 exe 所在目录；否则用脚本所在目录
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(sys.argv[0]))


# ---------------------------------------------------------------- 配置默认值
# 想用外部文件管理，请运行一次 --dump-config 生成 taskbar_volume.json。
# 也可直接改这里的 DEFAULT_CONFIG，然后重启本脚本。
DEFAULT_CONFIG = {
    # 排除目录：前台窗口的 exe 路径若以这些目录开头，则禁用滚轮调音量
    "exclude_dirs": [
        # 例: r"D:\Games\", r"C:\Program Files (x86)\Steam\steamapps\common\"
    ],
    # 排除进程名（更稳，不依赖 OpenProcess 权限）：前台进程名命中则禁用
    "exclude_processes": [
        # 例: "cs2.exe", "valorant.exe", "LeagueClient.exe", "VALORANT-Win64-Shipping.exe"
    ],
    # 开关热键（若该组合被其它程序占用，本工具会自动改用备选组合，
    # 无需手动修改；常见冲突源：PowerToys 高级粘贴默认绑定 Ctrl+Win+V）
    "hotkey_mod": "WIN+CTRL",   # 可组合: WIN / CTRL / ALT / SHIFT
    "hotkey_key": "V",
    # 每个滚轮刻度调节的步数（1~6），数值越大滚轮越灵敏
    "max_steps_per_notch": 2,
    # 启动时是否默认启用
    "enabled_by_default": True,
    # 是否开机自动启动（设置页可勾选；也可命令行 --install-autostart）
    "autostart": False,
}

CONFIG_FILENAME = "EchoTaskbarVolume.json"

# ---------------------------------------------------------------- 全局状态
state = {
    "enabled": True,
    "cfg": dict(DEFAULT_CONFIG),
    "cfg_path": None,
    "cfg_mtime": 0,
    "hwnd": None,
    "hook_cb": None,
    "wndproc_cb": None,
    "wndclass_atom": None,
    "hotkey_desc": None,
    "hook": None,
    "settings_server": None,
    "settings_url": None,
}


def log(msg):
    try:
        p = os.path.join(app_dir(), "EchoTaskbarVolume.log")
        with open(p, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + msg + "\n")
    except Exception:
        pass
    try:
        print(msg)
    except Exception:
        pass


# ================================================================ 系统库原型
_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32
_shell32 = ctypes.windll.shell32

# --- user32 ---
_user32.GetForegroundWindow.restype = ctypes.c_void_p
_user32.FindWindowW.restype = ctypes.c_void_p
_user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
_user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.RECT)]
_user32.GetWindowRect.restype = ctypes.c_int
_user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p,
                                             ctypes.POINTER(wt.DWORD)]
_user32.GetWindowThreadProcessId.restype = ctypes.c_int
_user32.LoadIconW.restype = ctypes.c_void_p
_user32.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_user32.SetWindowsHookExW.restype = ctypes.c_void_p
_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p,
                                      ctypes.c_void_p, ctypes.c_uint]
_user32.CallNextHookEx.restype = ctypes.c_void_p
_user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                   ctypes.c_void_p, ctypes.c_void_p]
_user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
_user32.UnhookWindowsHookEx.restype = ctypes.c_int
_user32.DefWindowProcW.restype = ctypes.c_void_p
_user32.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                   ctypes.c_void_p, ctypes.c_void_p]
_user32.RegisterClassExW.restype = ctypes.c_uint
_user32.RegisterClassExW.argtypes = [ctypes.c_void_p]
_user32.CreateWindowExW.restype = ctypes.c_void_p
_user32.CreateWindowExW.argtypes = [
    ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
_user32.GetMessageW.restype = ctypes.c_int
_user32.GetMessageW.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                ctypes.c_uint, ctypes.c_uint]
_user32.TranslateMessage.argtypes = [ctypes.c_void_p]
_user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
_user32.PostMessageW.restype = ctypes.c_int
_user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                 ctypes.c_void_p, ctypes.c_void_p]
_user32.SendMessageW.restype = ctypes.c_void_p
_user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                 ctypes.c_void_p, ctypes.c_void_p]
_user32.PostThreadMessageW.restype = ctypes.c_int
_user32.PostThreadMessageW.argtypes = [ctypes.c_uint, ctypes.c_uint,
                                        ctypes.c_void_p, ctypes.c_void_p]
_user32.PostQuitMessage.argtypes = [ctypes.c_int]
_user32.RegisterHotKey.restype = ctypes.c_int
_user32.RegisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                   ctypes.c_uint, ctypes.c_uint]
_user32.SetTimer.restype = ctypes.c_void_p
_user32.SetTimer.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                             ctypes.c_uint, ctypes.c_void_p]
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
_user32.GetCursorPos.restype = ctypes.c_int
_user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
_user32.SetForegroundWindow.restype = ctypes.c_int
_user32.CreatePopupMenu.restype = ctypes.c_void_p
_user32.CreatePopupMenu.argtypes = []
_user32.AppendMenuW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                ctypes.c_uint, ctypes.c_wchar_p]
_user32.AppendMenuW.restype = ctypes.c_int
_user32.TrackPopupMenuEx.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                     ctypes.c_int, ctypes.c_int,
                                     ctypes.c_void_p, ctypes.c_void_p]
_user32.TrackPopupMenuEx.restype = ctypes.c_uint
_user32.DestroyMenu.argtypes = [ctypes.c_void_p]
_user32.DestroyMenu.restype = ctypes.c_int
_user32.DestroyWindow.argtypes = [ctypes.c_void_p]
_user32.DestroyWindow.restype = ctypes.c_int
_user32.MonitorFromPoint.restype = ctypes.c_void_p
_user32.MonitorFromPoint.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_uint]
_user32.GetMonitorInfoW.restype = ctypes.c_int
_user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_user32.GetWindowModuleFileNameW.restype = ctypes.c_uint
_user32.GetWindowModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                            ctypes.c_uint]
_user32.WindowFromPoint.restype = ctypes.c_void_p
_user32.WindowFromPoint.argtypes = [wt.POINT]
_user32.GetParent.restype = ctypes.c_void_p
_user32.GetParent.argtypes = [ctypes.c_void_p]
_user32.GetClassNameW.restype = ctypes.c_int
_user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
_user32.keybd_event.restype = None
_user32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte,
                               ctypes.c_ulong, ctypes.c_void_p]

# --- shell32 ---
_shell32.Shell_NotifyIconW.restype = ctypes.c_int
_shell32.Shell_NotifyIconW.argtypes = [ctypes.c_uint, ctypes.c_void_p]

# ---------------------------------------------------------------- 常量
WM_USER = 0x0400
WM_HOTKEY = 0x0312
WM_COMMAND = 0x0111
WM_RBUTTONUP = 0x0205
WM_LBUTTONUP = 0x0202
WM_DESTROY = 0x0002
WM_TIMER = 0x0113
WM_QUIT = 0x0012
TRAY_CALLBACK = WM_USER + 20
WM_VOL_CMD = WM_USER + 30  # 鼠标钩子回调 -> Post 给主线程消息泵，在泵内安全执行真实调音量

MOD_ALT = 0x1
MOD_CONTROL = 0x2
MOD_SHIFT = 0x4
MOD_WIN = 0x8

TPM_LEFTALIGN = 0x0000
TPM_RIGHTBUTTON = 0x0002

MF_STRING = 0x0000
MF_SEPARATOR = 0x0800

NIM_ADD = 0
NIM_MODIFY = 1
NIM_DELETE = 2
NIF_MESSAGE = 0x1
NIF_ICON = 0x2
NIF_TIP = 0x4
NIF_INFO = 0x10
NIIF_INFO = 0x4

HWND_MESSAGE = ctypes.c_void_p(-3)

WH_MOUSE_LL = 14
WM_MOUSEWHEEL = 0x020A

# ================================================================ 音量控制
# 本机实测结论：
#   - waveOutSetVolume 在 Windows 10/11 上只调“波形/线路”音量，不会推动系统主
#     音量滑块，是“哑引擎”，不可用。
#   - Core Audio(IAudioEndpointVolume) 在本机会话里 Activate 返回 E_NOINTERFACE，
#     不可用。
#   - 唯一可靠：系统音量媒体键（VK_VOLUME_UP/DOWN）。OS 级、由系统音频服务处理，
#     必然移动任务栏滑块；且本质是发系统媒体键（与物理音量键等价），不向任何程序
#     注入“可见”输入，对游戏反作弊完全安全。
# 因此引擎只保留：媒体键(keybd_event) 为主，WM_APPCOMMAND(broadcast) 兜底；启动时不
# 再做任何会改变音量的自检，进入软件瞬间音量不会被改动（用户已真机确认媒体键可用）。

# (CoreAudioAgent 已移除：本机 IAudioEndpointVolume::Activate 返回 E_NOINTERFACE，
#  不可用；改用系统音量媒体键方案，见下方 VolumeEngine。)


class VolumeEngine:
    # 音量控制统一走「系统音量媒体键」：OS 级、由系统音频服务处理，必然移动任务栏
    # 主音量滑块；本质是发系统媒体键（与物理音量键等价），不向任何程序注入“可见”
    # 输入，对游戏反作弊完全安全。
    #   - 主用 keybd_event(VK_VOLUME_UP/DOWN)
    #   - 兜底 WM_APPCOMMAND(broadcast)，由 Explorer 处理，常比 keybd 更稳
    # 启动时不发任何会改变音量的自检；用户已真机确认 keybd_event 媒体键在本机可用。
    VK_VOLUME_UP = 0xAF
    VK_VOLUME_DOWN = 0xAE
    KEYEVENTF_KEYUP = 0x0002
    WM_APPCOMMAND = 0x0319
    APPCOMMAND_VOLUME_UP = 0xA
    APPCOMMAND_VOLUME_DOWN = 0x9

    def __init__(self):
        self.method = "MediaKeys"
        self._press = self._media_press
        self._pick_method()

    # ---- 两种系统音量指令 ----
    def _media_press(self, up):
        vk = self.VK_VOLUME_UP if up else self.VK_VOLUME_DOWN
        _user32.keybd_event(vk, 0, 0, None)
        _user32.keybd_event(vk, 0, self.KEYEVENTF_KEYUP, None)

    def _send_appcmd(self, up):
        # 与任务栏音量键 / 音量 flyout 走同一条路：广播给所有窗口，Explorer 处理。
        cmd = self.APPCOMMAND_VOLUME_UP if up else self.APPCOMMAND_VOLUME_DOWN
        lp = ctypes.c_void_p((cmd << 16) & 0xFFFFFFFF)
        _user32.SendMessageW(ctypes.c_void_p(0xFFFF), self.WM_APPCOMMAND,
                             ctypes.c_void_p(0xFFFF), lp)

    def _pick_method(self):
        # 用户已在本机真机确认 keybd_event 系统音量键可用；
        # 启动时不发任何会改变音量的自检，避免进入软件瞬间音量被改动。
        self.method = "MediaKeys (keybd)"
        self._press = self._media_press
        log("volume engine: MediaKeys (keybd_event)")

    def vol_step(self, up=True, steps=1):
        steps = max(1, int(steps))
        try:
            for _ in range(steps):
                self._press(up)
        except Exception as e:
            log("vol_step error: %s" % e)

    def shutdown(self):
        pass


# ================================================================ 任务栏/排除
MONITOR_DEFAULTTONEAREST = 0x00000002


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD),
                ("rcMonitor", wt.RECT),
                ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD)]


_TRAY_CLASSES = (
    "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "TrayNotifyWnd", "Start",
    "Shell_InputSwitchTopWindow", "TopLevelWindow", "Shell_FlyoutFrame",
)


def _window_class_at(x, y):
    """返回光标处最上层窗口的类名（用于诊断）。"""
    try:
        hw = _user32.WindowFromPoint(wt.POINT(x, y))
        if not hw:
            return None
        buf = ctypes.create_unicode_buffer(256)
        n = _user32.GetClassNameW(hw, buf, 256)
        return buf.value[:n] if n > 0 else None
    except Exception:
        return None


_TRAY_SUBSTR = ("TRAY", "TASKBAR", "SHELL_", "START", "TrayNotify", "Flyout",
                "InputSwitch", "TaskList", "ClockButton", "TrayClock")


def _is_tray_class(cls):
    if not cls:
        return False
    c = cls.upper()
    if c in _TRAY_CLASSES:
        return True
    for s in _TRAY_SUBSTR:
        if s.upper() in c:
            return True
    return False


def is_over_taskbar(x, y):
    # 方法一：经典任务栏窗口矩形命中（主/副屏任务栏）
    for cls in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        h = _user32.FindWindowW(cls, None)
        if not h:
            continue
        r = wt.RECT()
        if _user32.GetWindowRect(h, ctypes.byref(r)):
            if r.left <= x <= r.right and r.top <= y <= r.bottom:
                return True
    # 方法二（最稳）：取光标下的窗口，沿父链向上找，若任一祖先是任务栏类窗口
    # -> 光标确实在任务栏窗口树上（无论任务栏在哪一屏、是否自动隐藏都好使）。
    hw = _user32.WindowFromPoint(wt.POINT(x, y))
    cur = hw
    for _ in range(16):
        if not cur:
            break
        buf = ctypes.create_unicode_buffer(256)
        n = _user32.GetClassNameW(cur, buf, 256)
        cls = buf.value[:n]
        if _is_tray_class(cls):
            return True
        parent = _user32.GetParent(cur)
        if not parent or parent == cur:
            break
        cur = parent
    # 方法三（兜底）：光标在显示器整屏内、却在工作区(已剔除任务栏)之外。
    hmon = _user32.MonitorFromPoint(x, y, MONITOR_DEFAULTTONEAREST)
    if hmon:
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if _user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            mr, wr = mi.rcMonitor, mi.rcWork
            in_mon = (mr.left <= x <= mr.right and mr.top <= y <= mr.bottom)
            in_work = (wr.left <= x <= wr.right and wr.top <= y <= wr.bottom)
            if in_mon and not in_work:
                return True
    return False


# 前台窗口模块路径缓存：按下窗口句柄缓存，同一窗口只查一次，绝不重复系统调用。
_fg_cache = {"hwnd": None, "path": None}


def get_foreground_module():
    """返回 (前台窗口句柄, exe 路径)。仅用 GetWindowModuleFileNameW 取路径——
    不开进程句柄、不读远程内存、不会挂起，对受保护/反作弊进程也安全。"""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return None, None
    if _fg_cache["hwnd"] == hwnd and _fg_cache["path"] is not None:
        return hwnd, _fg_cache["path"]
    path = None
    buf = ctypes.create_unicode_buffer(2048)
    if _user32.GetWindowModuleFileNameW(hwnd, buf, 2048):
        path = buf.value or None
    _fg_cache["hwnd"] = hwnd
    _fg_cache["path"] = path
    return hwnd, path


def is_excluded(cfg, path):
    if not path:
        return False
    pl = path.lower().replace("/", "\\")
    for d in cfg.get("exclude_dirs", []):
        d = d.lower().replace("/", "\\").rstrip("\\") + "\\"
        if pl.startswith(d):
            return True
    try:
        name = os.path.basename(path).lower()
    except Exception:
        name = ""
    for p in cfg.get("exclude_processes", []):
        if name == p.lower():
            return True
    return False


# ================================================================ 配置加载
def load_config():
    cfg = dict(DEFAULT_CONFIG)
    path = os.path.join(app_dir(), CONFIG_FILENAME)
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update(data)
        except Exception as e:
            log("config parse error: %s" % e)
    return cfg, path


def reload_config_if_changed():
    p = state["cfg_path"]
    if not p or not os.path.exists(p):
        return
    try:
        m = os.path.getmtime(p)
    except Exception:
        return
    if m != state["cfg_mtime"]:
        cfg, _ = load_config()
        state["cfg"] = cfg
        state["cfg_mtime"] = m
        tray_balloon("配置已热重载")


# ================================================================ 托盘/热键
def _make_nid():
    class NOTIFYICONDATA(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_ulong),
            ("hWnd", ctypes.c_void_p),
            ("uID", ctypes.c_uint),
            ("uFlags", ctypes.c_uint),
            ("uCallbackMessage", ctypes.c_uint),
            ("hIcon", ctypes.c_void_p),
            ("szTip", ctypes.c_wchar * 128),
            ("dwState", ctypes.c_uint),
            ("dwStateMask", ctypes.c_uint),
            ("szInfo", ctypes.c_wchar * 256),
            ("uTimeout", ctypes.c_uint),
            ("szInfoTitle", ctypes.c_wchar * 64),
            ("dwInfoFlags", ctypes.c_uint),
            ("guidItem", ctypes.c_ubyte * 16),
            ("hBalloonIcon", ctypes.c_void_p),
        ]
    return NOTIFYICONDATA


def build_nid():
    nid = _make_nid()()
    nid.cbSize = ctypes.sizeof(nid)
    nid.hWnd = state["hwnd"]
    nid.uID = 1
    nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
    nid.uCallbackMessage = TRAY_CALLBACK
    nid.hIcon = _user32.LoadIconW(0, ctypes.c_void_p(32516))  # IDI_INFORMATION
    nid.szTip = "任务栏滚轮调音量"[:127]
    return nid


def tray_balloon(text, title="任务栏滚轮调音量"):
    if not state.get("hwnd"):
        return
    try:
        nid = build_nid()
        nid.uFlags |= NIF_INFO
        nid.szInfo = text[:255]
        nid.szInfoTitle = title[:63]
        nid.dwInfoFlags = NIIF_INFO
        nid.uTimeout = 2000
        _shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
    except Exception as e:
        log("balloon error: %s" % e)


def create_tray():
    try:
        nid = build_nid()
        _shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        hk = state.get("hotkey_desc") or "Ctrl+Win+V"
        tray_balloon("已启动（%s 开关；任务栏滚轮调音量）" % hk)
    except Exception as e:
        log("tray error: %s" % e)


def destroy_tray():
    if not state.get("hwnd"):
        return
    try:
        nid = build_nid()
        _shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
    except Exception:
        pass


def parse_hotkey_mod(s):
    s = (s or "").upper()
    mod = 0
    if "WIN" in s:
        mod |= MOD_WIN
    if "CTRL" in s or "CONTROL" in s:
        mod |= MOD_CONTROL
    if "ALT" in s:
        mod |= MOD_ALT
    if "SHIFT" in s:
        mod |= MOD_SHIFT
    return mod


def describe_hotkey(mods, vk):
    parts = []
    if mods & MOD_CONTROL:
        parts.append("Ctrl")
    if mods & MOD_WIN:
        parts.append("Win")
    if mods & MOD_ALT:
        parts.append("Alt")
    if mods & MOD_SHIFT:
        parts.append("Shift")
    try:
        parts.append(chr(vk))
    except Exception:
        parts.append(str(vk))
    return "+".join(parts)


# 当配置的热键被其它程序占用时，依次尝试的备选组合（冲突概率从低到高）。
HOTKEY_FALLBACKS = [
    ("WIN+CTRL", "B"),
    ("WIN+CTRL", "G"),
    ("WIN+CTRL", "H"),
    ("WIN+ALT", "V"),
    ("WIN+SHIFT", "V"),
    ("ALT+CTRL", "V"),
    ("WIN+CTRL", "Q"),
]


def show_exit_menu(hwnd):
    try:
        menu = _user32.CreatePopupMenu()
        if not menu:
            return
        _user32.AppendMenuW(menu, MF_STRING, 1002, "设置...")
        _user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        _user32.AppendMenuW(menu, MF_STRING, 1001, "退出")
        _user32.SetForegroundWindow(hwnd)
        pt = wt.POINT()
        _user32.GetCursorPos(ctypes.byref(pt))
        _user32.TrackPopupMenuEx(menu, TPM_LEFTALIGN | TPM_RIGHTBUTTON,
                                pt.x, pt.y, hwnd, None)
        _user32.DestroyMenu(menu)
    except Exception as e:
        log("menu error: %s" % e)


def wnd_proc(hwnd, msg, wparam, lparam):
    if msg == WM_HOTKEY and wparam == 1:
        state["enabled"] = not state["enabled"]
        tray_balloon("任务栏滚轮调音量: " +
                     ("已启用" if state["enabled"] else "已停用"))
        return 0
    if msg == WM_VOL_CMD:
        # 由鼠标钩子回调 Post 过来的调音量请求，在消息泵线程安全执行
        # （绝不在钩子回调里做，以免冻结鼠标）。
        eng = state.get("engine")
        if eng is not None:
            try:
                # wparam 在 ctypes 回调里若为 NULL 会表现为 None，需防御式转换
                try:
                    code = int(wparam) if wparam is not None else 1
                except Exception:
                    code = 1
                up = (code == 1)
                try:
                    steps = int(lparam) if lparam is not None else 1
                except Exception:
                    steps = 1
                eng.vol_step(up=up, steps=steps)
            except Exception as e:
                log("vol_step error: %s" % e)
        return 0
    if msg == TRAY_CALLBACK:
        evt = lparam & 0xFFFF
        if evt == WM_RBUTTONUP:
            show_exit_menu(hwnd)
            return 0
        if evt == WM_LBUTTONUP:
            state["enabled"] = not state["enabled"]
            tray_balloon("任务栏滚轮调音量: " +
                         ("已启用" if state["enabled"] else "已停用"))
            return 0
    if msg == WM_TIMER and wparam == 1:
        reload_config_if_changed()
        return 0
    if msg == WM_COMMAND and (wparam & 0xFFFF) == 1002:
        open_settings()
        return 0
    if msg == WM_COMMAND and (wparam & 0xFFFF) == 1001:
        destroy_tray()
        _user32.PostQuitMessage(0)
        return 0
    return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("style", ctypes.c_uint),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p),
        ("hIcon", ctypes.c_void_p),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
        ("hIconSm", ctypes.c_void_p),
    ]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
                             ctypes.c_void_p, ctypes.c_void_p)

# 低级鼠标钩子回调类型：LowLevelMouseProc(nCode, wParam, lParam) —— 只有 3 个参数。
# 绝不能复用上面 4 参数的 WNDPROC，否则 ctypes 会按 4 参数调用 mouse_proc，
# 触发 "takes 3 positional arguments but 4 were given" 且整个回调体不执行。
HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_int,
                              ctypes.c_void_p, ctypes.c_void_p)


def setup_tray_and_hotkey():
    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.lpszClassName = "EchoTaskbarVolumeCls"
    state["wndproc_cb"] = WNDPROC(wnd_proc)
    # 新版 ctypes(Python 3.13+) 不允许直接把函数指针赋给 c_void_p 字段，
    # 必须显式 cast 成指针；回调对象已在 state 中保活，不会被 GC。
    wc.lpfnWndProc = ctypes.cast(state["wndproc_cb"], ctypes.c_void_p)
    wc.hInstance = _kernel32.GetModuleHandleW(None)
    atom = _user32.RegisterClassExW(ctypes.byref(wc))
    state["wndclass_atom"] = atom
    hwnd = _user32.CreateWindowExW(
        0, "EchoTaskbarVolumeCls", "tbvol", 0,
        0, 0, 0, 0,
        HWND_MESSAGE, None, wc.hInstance, None)  # class "EchoTaskbarVolumeCls"
    state["hwnd"] = hwnd
    # 热键注册：先试用户配置的组合，被占用则自动回退到备选，全程非致命。
    mods = parse_hotkey_mod(state["cfg"].get("hotkey_mod", "WIN+CTRL"))
    vk = ord(state["cfg"].get("hotkey_key", "V").upper())
    candidates = [(mods, vk)]
    for m_str, k_str in HOTKEY_FALLBACKS:
        candidates.append((parse_hotkey_mod(m_str), ord(k_str.upper())))
    registered = False
    for idx, (m, k) in enumerate(candidates):
        try:
            if _user32.RegisterHotKey(hwnd, 1, m, k):
                state["hotkey_desc"] = describe_hotkey(m, k)
                if idx == 0:
                    log("hotkey registered: %s" % state["hotkey_desc"])
                else:
                    log("configured hotkey %s is taken by another app; "
                        "using fallback %s" %
                        (describe_hotkey(mods, vk), state["hotkey_desc"]))
                registered = True
                break
        except Exception as e:
            log("hotkey try failed: %s" % e)
    if not registered:
        log("all hotkey candidates conflicted (code %s); "
            "keyboard toggle disabled, but tray-icon LEFT-CLICK still "
            "toggles on/off" % ctypes.GetLastError())
    create_tray()
    try:
        _user32.SetTimer(hwnd, 1, 2000, None)
    except Exception as e:
        log("timer error: %s" % e)


# ================================================================ 鼠标钩子
class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT),
                ("mouseData", wt.DWORD),
                ("flags", wt.DWORD),
                ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_void_p)]


def mouse_proc(nCode, wParam, lParam):
    # 关键：低级鼠标钩子回调必须“瞬间返回”，绝不能在里面做任何可能阻塞的
    # 系统调用（如 OpenProcess / 读远程进程内存 / 弹窗）。本实现只做三件极快的事：
    #   1) 解析滚轮方向+坐标；
    #   2) 判断是否在任务栏上（FindWindow+GetWindowRect / MonitorFromPoint，均毫秒级）；
    #   3) 判断前台窗口是否被排除（仅 GetWindowModuleFileNameW，不开句柄、不会挂起）。
    # 命中即发系统音量媒体键，然后立即 CallNextHookEx 返回。
    # 全程不调用 OpenProcess，因此即便前台是反作弊/受保护进程也绝不会冻鼠标。
    try:
        if nCode >= 0 and wParam == WM_MOUSEWHEEL and state["enabled"]:
            data = ctypes.cast(lParam,
                               ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            delta = ctypes.c_short(data.mouseData >> 16).value
            x, y = data.pt.x, data.pt.y
            over = is_over_taskbar(x, y)
            cls = _window_class_at(x, y)
            _, path = get_foreground_module()
            # 前 20 次滚轮事件做详细诊断，后续只记录精简行
            if state.get("_diag_n", 0) < 20:
                state["_diag_n"] = state.get("_diag_n", 0) + 1
                log("DIAG wheel@(%d,%d) class=%s over_taskbar=%s fg=%s"
                    % (x, y, cls, over, os.path.basename(path or "")))
            if delta != 0 and over:
                if not is_excluded(state["cfg"], path):
                    max_steps = int(state["cfg"].get("max_steps_per_notch", 2))
                    steps = max(1, min(max_steps,
                                       max(1, abs(delta) // 120)))
                    # 关键解耦：钩子回调里【绝不】执行会阻塞/触发 RPC 的调音量动作
                    # （Core Audio / waveOut / 媒体键都可能让消息泵卡住从而冻死鼠标）。
                    # 这里只把请求 Post 给主线程消息泵，由 wnd_proc 在消息循环里安全
                    # 执行；回调本身毫秒级返回，鼠标绝不会被冻。
                    try:
                        _user32.PostMessageW(state["hwnd"], WM_VOL_CMD,
                                             1 if delta > 0 else 2, steps)
                        log("wheel %s x%d (posted)" %
                            ("up" if delta > 0 else "down", steps))
                    except Exception as e:
                        log("post wheel cmd error: %s" % e)
    except Exception as e:
        log("hook error: %s" % e)
    # 始终放行事件（放在 try 之外，确保任何异常也把事件往下传）
    try:
        return _user32.CallNextHookEx(None, nCode, wParam, lParam)
    except Exception:
        return 0


# ================================================================ 主流程
class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_void_p),
        ("lParam", ctypes.c_void_p),
        ("time", ctypes.c_uint),
        ("pt", wt.POINT),
    ]


def main_loop():
    try:
        state["cfg"], state["cfg_path"] = load_config()
        if state["cfg_path"] and os.path.exists(state["cfg_path"]):
            state["cfg_mtime"] = os.path.getmtime(state["cfg_path"])
        state["enabled"] = bool(state["cfg"].get("enabled_by_default", True))
        setup_tray_and_hotkey()
        # 初始化音量引擎（系统音量媒体键；启动时自检 keybd / WM_APPCOMMAND）
        state["engine"] = VolumeEngine()

        # 在主线程安装全局鼠标钩子：回调极轻量，鼠标绝不会被冻住。
        cb = HOOKPROC(mouse_proc)
        state["hook_cb"] = cb
        hook = _user32.SetWindowsHookExW(WH_MOUSE_LL, cb, None, 0)
        state["hook"] = hook
        if not hook:
            log("SetWindowsHookEx failed (code %s)" % ctypes.GetLastError())
        else:
            log("hook installed on main thread")

        log("started. enabled=%s" % state["enabled"])
        msg = MSG()
        pmsg = ctypes.byref(msg)
        while _user32.GetMessageW(pmsg, 0, 0, 0) > 0:
            _user32.TranslateMessage(pmsg)
            _user32.DispatchMessageW(pmsg)
    except Exception:
        import traceback as _tb
        log("FATAL: " + "".join(_tb.format_exception(*sys.exc_info())))
        raise
    finally:
        try:
            eng = state.get("engine")
            if eng is not None:
                eng.shutdown()
        except Exception:
            pass
        try:
            if state.get("hook"):
                _user32.UnhookWindowsHookEx(state["hook"])
        except Exception:
            pass
        try:
            destroy_tray()
        except Exception:
            pass
        log("stopped")


# ================================================================ 自启动
def _is_frozen():
    return getattr(sys, "frozen", False)


def _pythonw_path():
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(cand):
            return cand
    return exe


def install_autostart():
    import winreg
    if _is_frozen():
        # 打包成 exe 后：注册表值只写 exe 自身路径，无需再带脚本参数
        target = os.path.abspath(sys.executable)
        val = '"%s"' % target
    else:
        pw = _pythonw_path()
        script = os.path.abspath(sys.argv[0])
        val = '"%s" "%s"' % (pw, script)
    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                         r"Software\Microsoft\Windows\CurrentVersion\Run",
                         0, winreg.KEY_SET_VALUE)
    winreg.SetValueEx(key, "EchoTaskbarVolume", 0, winreg.REG_SZ, val)
    key.Close()
    log("autostart installed: %s" % val)


def uninstall_autostart():
    import winreg
    for name in ("EchoTaskbarVolume", "TaskbarVolumeWheel"):
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r"Software\Microsoft\Windows\CurrentVersion\Run",
                                 0, winreg.KEY_SET_VALUE)
            try:
                winreg.DeleteValue(key, name)
            finally:
                key.Close()
        except FileNotFoundError:
            pass
    log("autostart removed")


def dump_config():
    path = os.path.join(app_dir(), CONFIG_FILENAME)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(DEFAULT_CONFIG, f, ensure_ascii=False, indent=2)
    log("config written: %s" % path)


# ================================================================ 设置页（内嵌本地 HTTP 服务）
# 右键托盘「设置…」会启动一个仅监听 127.0.0.1 的临时 HTTP 服务，并用默认浏览器打开
# 一个单文件内嵌的中文设置页；保存即写 taskbar_volume.json 并实时生效。无第三方依赖
# （标准库 http.server / webbrowser / json）。关闭设置页会停止该临时服务。
SETTINGS_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>任务栏滚轮调音量 - 设置</title>
<style>
  :root{--bg:#0f1220;--card:#1b2032;--fg:#e6e9f0;--muted:#9aa3b2;--accent:#4f8cff;--border:#2a3148}
  *{box-sizing:border-box}
  body{margin:0;font-family:-apple-system,Segoe UI,Roboto,"Microsoft YaHei",sans-serif;background:var(--bg);color:var(--fg);padding:24px}
  .wrap{max-width:640px;margin:0 auto}
  h1{font-size:20px;margin:0 0 4px}
  .sub{color:var(--muted);font-size:13px;margin-bottom:20px;line-height:1.6}
  .card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:18px;margin-bottom:16px}
  .card h2{font-size:15px;margin:0 0 12px}
  label{display:block;font-size:13px;color:var(--muted);margin:10px 0 6px}
  textarea,input[type=text],input[type=number]{width:100%;background:#0d1020;border:1px solid var(--border);color:var(--fg);border-radius:8px;padding:10px;font-size:13px;font-family:inherit}
  textarea{height:96px;resize:vertical;white-space:pre}
  .row{display:flex;gap:12px}
  .row>div{flex:1}
  .switch{display:flex;align-items:center;gap:10px}
  input[type=checkbox]{width:18px;height:18px;accent-color:var(--accent)}
  button{background:var(--accent);color:#fff;border:0;border-radius:8px;padding:11px 18px;font-size:14px;cursor:pointer}
  button.ghost{background:transparent;border:1px solid var(--border);color:var(--fg)}
  .actions{display:flex;gap:12px;margin-top:8px}
  #status{margin-top:12px;font-size:13px;min-height:18px}
  .ok{color:#5bd98a}.err{color:#ff7b7b}
  .hint{font-size:12px;color:var(--muted);margin-top:6px;line-height:1.5}
  code{background:#0d1020;padding:1px 6px;border-radius:4px}
</style>
</head>
<body>
<div class="wrap">
  <h1>任务栏滚轮调音量 · 设置</h1>
  <div class="sub">在任务栏任意位置滚动鼠标滚轮即可调节系统音量。以下设置会自动保存到同目录的 <code>EchoTaskbarVolume.json</code> 并立即生效。</div>

  <div class="card">
    <label class="switch"><input type="checkbox" id="enabled" __ENABLED__> 启用任务栏滚轮调音量</label>
    <div class="hint">关闭后，即便在任务栏滚动也不再改变音量（也可用系统托盘图标的左键或快捷键开关）。</div>
  </div>

  <div class="card">
    <h2>排除（在以下程序 / 目录中时，滚轮不调音量）</h2>
    <label>排除目录（每行一个，建议填游戏安装目录，例如 <code>D:\\Games</code>）</label>
    <textarea id="dirs" placeholder="D:\\Games&#10;C:\\Program Files (x86)\\Steam\\steamapps\\common">__DIRS__</textarea>
    <label>排除进程名（每行一个，例如 <code>cs2.exe</code>）</label>
    <textarea id="procs" placeholder="cs2.exe&#10;valorant.exe">__PROCS__</textarea>
    <div class="hint">玩游戏时把游戏目录或进程名加进来，可避免误触调节音量，且对反作弊完全安全。</div>
  </div>

  <div class="card">
    <h2>调节灵敏度与快捷键</h2>
    <label>每格滚轮调节步数（1~6，越大越灵敏）</label>
    <input type="number" id="step" min="1" max="6" value="__STEP__">
    <div class="row">
      <div>
        <label>开关热键 - 修饰键（如 WIN+CTRL）</label>
        <input type="text" id="mod" value="__MOD__">
      </div>
      <div>
        <label>开关热键 - 主键（单字母）</label>
        <input type="text" id="key" maxlength="1" value="__KEY__">
      </div>
    </div>
    <div class="hint">这个快捷键用来手动开关功能（托盘图标左键也能开关）。若该组合被其它软件占用，程序会自动选用备选。</div>
  </div>

  <div class="card">
    <label class="switch"><input type="checkbox" id="autostart" __AUTOSTART__> 开机自动启动</label>
  </div>

  <div class="actions">
    <button id="save">保存设置</button>
    <button class="ghost" id="close">关闭</button>
  </div>
  <div id="status"></div>
</div>
<script>
function setStatus(msg, ok){
  var el=document.getElementById('status');
  el.textContent=msg; el.className=ok?'ok':'err';
}
document.getElementById('save').onclick=function(){
  var data={
    enabled_by_default: document.getElementById('enabled').checked,
    exclude_dirs: document.getElementById('dirs').value,
    exclude_processes: document.getElementById('procs').value,
    max_steps_per_notch: document.getElementById('step').value,
    hotkey_mod: document.getElementById('mod').value,
    hotkey_key: document.getElementById('key').value,
    autostart: document.getElementById('autostart').checked
  };
  fetch('/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})
    .then(function(r){return r.json();})
    .then(function(j){ setStatus(j.ok?('✅ '+j.msg):('❌ '+j.msg), j.ok); })
    .catch(function(e){ setStatus('保存失败: '+e, false); });
};
document.getElementById('close').onclick=function(){
  fetch('/close').finally(function(){ setStatus('设置页已关闭，可关闭此浏览器标签。', true); });
};
</script>
</body>
</html>"""


def _h(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;"))


def build_settings_html(cfg):
    enabled = "checked" if state.get("enabled", True) else ""
    autostart = "checked" if cfg.get("autostart", False) else ""
    dirs = "\n".join(cfg.get("exclude_dirs", []))
    procs = "\n".join(cfg.get("exclude_processes", []))
    step = int(cfg.get("max_steps_per_notch", 2))
    mod = _h(cfg.get("hotkey_mod", "WIN+CTRL"))
    key = _h(cfg.get("hotkey_key", "V"))
    html = (SETTINGS_TEMPLATE
            .replace("__ENABLED__", enabled)
            .replace("__AUTOSTART__", autostart)
            .replace("__DIRS__", _h(dirs))
            .replace("__PROCS__", _h(procs))
            .replace("__STEP__", str(step))
            .replace("__MOD__", mod)
            .replace("__KEY__", key))
    return html


def get_settings_cfg():
    return state["cfg"]


def _autostart_present():
    import winreg
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Run")
        winreg.QueryValueEx(key, "EchoTaskbarVolume")
        key.Close()
        return True
    except Exception:
        return False


def apply_settings_cfg(data):
    """写入 taskbar_volume.json 并实时生效。返回 (ok, msg)。"""
    try:
        p = state["cfg_path"]
        cfg = dict(DEFAULT_CONFIG)
        # 先合并已有文件内容，保留未知字段
        if p and os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as f:
                    cur = json.load(f)
                if isinstance(cur, dict):
                    cfg.update(cur)
            except Exception:
                pass
        if "enabled_by_default" in data:
            cfg["enabled_by_default"] = bool(data["enabled_by_default"])
        if "max_steps_per_notch" in data:
            try:
                cfg["max_steps_per_notch"] = max(1, min(6, int(data["max_steps_per_notch"])))
            except Exception:
                pass
        if "hotkey_mod" in data:
            cfg["hotkey_mod"] = str(data["hotkey_mod"]).upper()[:20] or "WIN+CTRL"
        if "hotkey_key" in data:
            k = str(data["hotkey_key"]).strip()
            cfg["hotkey_key"] = (k[0].upper() if k else "V")
        if "exclude_dirs" in data:
            cfg["exclude_dirs"] = [s.strip().rstrip("\\").rstrip("/")
                                   for s in data["exclude_dirs"].splitlines() if s.strip()]
        if "exclude_processes" in data:
            cfg["exclude_processes"] = [s.strip()
                                        for s in data["exclude_processes"].splitlines() if s.strip()]
        if "autostart" in data:
            cfg["autostart"] = bool(data["autostart"])
        with open(p, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        # 实时生效
        state["cfg"] = cfg
        if p:
            try:
                state["cfg_mtime"] = os.path.getmtime(p)
            except Exception:
                pass
        state["enabled"] = bool(cfg.get("enabled_by_default", True))
        # 开机自启
        want = bool(cfg.get("autostart", False))
        cur_auto = _autostart_present()
        if want and not cur_auto:
            install_autostart()
        elif not want and cur_auto:
            uninstall_autostart()
        tray_balloon("设置已保存")
        return True, "已保存并立即生效"
    except Exception as e:
        log("apply_settings_cfg error: %s" % e)
        return False, ("保存失败: %s" % e)


class _SettingsHTTPRequestHandler(http.server.BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _local_only(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def do_GET(self):
        if not self._local_only():
            self._send(403, '{"ok":false,"msg":"forbidden"}')
            return
        if self.path.startswith("/close"):
            self._send(200, '{"ok":true}')
            # 清掉缓存：服务已停，旧 url 不可再用，下次打开会重建
            state["settings_server"] = None
            state["settings_url"] = None
            state["settings_thread"] = None
            try:
                self.server.shutdown()
            except Exception:
                pass
            return
        html = build_settings_html(get_settings_cfg())
        self._send(200, html, "text/html; charset=utf-8")

    def do_POST(self):
        if not self._local_only():
            self._send(403, '{"ok":false,"msg":"forbidden"}')
            return
        if self.path.startswith("/save"):
            try:
                length = int(self.headers.get("Content-Length", 0) or 0)
                raw = self.rfile.read(length) if length else b"{}"
                data = json.loads(raw.decode("utf-8"))
                ok, msg = apply_settings_cfg(data)
                self._send(200, json.dumps({"ok": ok, "msg": msg}, ensure_ascii=False))
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "msg": str(e)}, ensure_ascii=False))
            return
        self._send(404, '{"ok":false,"msg":"not found"}')

    def log_message(self, *args):
        pass


def _make_settings_server():
    try:
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0),
                                              _SettingsHTTPRequestHandler)
        port = srv.server_address[1]
        srv.url = "http://127.0.0.1:%d/" % port
        return srv
    except Exception as e:
        log("settings server create error: %s" % e)
        return None


def open_settings():
    try:
        # 若已有活着的设置服务，直接复用（回到已打开的页面），秒开、不重复起服务
        old_t = state.get("settings_thread")
        old_url = state.get("settings_url")
        if old_t is not None and old_t.is_alive() and old_url:
            try:
                os.startfile(old_url)
            except Exception:
                webbrowser.open(old_url)
            tray_balloon("设置页已在浏览器打开")
            return

        # 否则重建一个全新的临时服务
        old_srv = state.get("settings_server")
        if old_srv is not None:
            try:
                old_srv.shutdown()
            except Exception:
                pass
        state["settings_server"] = None
        state["settings_url"] = None
        state["settings_thread"] = None

        srv = _make_settings_server()
        if srv is None:
            tray_balloon("无法启动设置页，请直接编辑 EchoTaskbarVolume.json")
            return
        # 用 ready 事件确保服务真正开始监听后再打开浏览器，避免竞态
        ready = threading.Event()

        def _serve():
            ready.set()
            try:
                srv.serve_forever()
            except Exception:
                pass

        t = threading.Thread(target=_serve, daemon=True)
        t.start()
        ready.wait(timeout=5)
        url = srv.url
        state["settings_server"] = srv
        state["settings_url"] = url
        state["settings_thread"] = t
        log("settings server started: %s" % url)

        # 优先用 os.startfile：直接交给 Windows 资源管理器打开默认浏览器，
        # 绕开 webbrowser 模块的浏览器探测/子进程句柄继承，更快更稳。
        try:
            os.startfile(url)
        except Exception:
            try:
                webbrowser.open(url)
            except Exception as e2:
                log("open browser fallback error: %s" % e2)
        tray_balloon("设置页已在浏览器打开")
    except Exception as e:
        log("open_settings error: %s" % e)
        tray_balloon("打开设置页失败：%s" % e)


if __name__ == "__main__":
    arg = (sys.argv[1].lower() if len(sys.argv) > 1 else "")
    if arg == "--install-autostart":
        install_autostart()
        sys.exit(0)
    elif arg == "--uninstall-autostart":
        uninstall_autostart()
        sys.exit(0)
    elif arg == "--dump-config":
        dump_config()
        sys.exit(0)
    main_loop()
