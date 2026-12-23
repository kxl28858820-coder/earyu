# -*- coding: utf-8 -*-
"""耳语 —— 无线耳机开关机自动切换音频输出（带设置界面）

托盘常驻 + tkinter 设置窗口。
"""

import sys, os, time, json, datetime, threading, ctypes, subprocess, queue, winreg

import hid

APP_NAME = "耳语"
APP_VER = "3.0"

import learn  # 学习模式：报文指纹学习与匹配
TARGET_USAGE_PAGE = 0xFF90
RECEIVER_HINTS = ["mchose", "v9 pro", "wireless", "2.4g", "dongle"]
POWERSHELL = "powershell.exe"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
CREATION_NO_WINDOW = 0x08000000

ENUM_CMD = (
    "$items = Get-PnpDevice -Class AudioEndpoint | "
    "Where-Object { $_.Status -eq 'OK' -and $_.InstanceId -like 'SWD\\MMDEVAPI\\{0.0.0.*' }; "
    "foreach ($i in $items) { $id = ($i.InstanceId -replace '^.*MMDEVAPI\\\\',''); "
    "Write-Output ($i.FriendlyName + '||' + $id) }"
)


# ---------------------------------------------------------------- 路径
def _base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _resource(name):
    packed = getattr(sys, "_MEIPASS", None)
    if packed:
        p = os.path.join(packed, name)
        if os.path.exists(p):
            return p
    return os.path.join(BASE_DIR, name)


BASE_DIR = _base_dir()
SWITCH_SCRIPT = _resource("AutoSwitch.ps1")
QUERY_SCRIPT = _resource("GetDefaultPlayback.ps1")
QR_IMAGE = _resource("qrcode.jpg")
ICON_FILE = _resource("app.ico")
LOG = os.path.join(BASE_DIR, "耳语.log")
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
PROFILE_PATH = os.path.join(BASE_DIR, "profile.json")   # 学习得到的指纹
LEARN = learn.Session()                                 # 学习状态机（唯一实例）

CONFIG = {
    "headphone_name": "", "headphone_id": "",
    "speaker_name": "", "speaker_id": "",
    "receiver_path": "", "min_switch_interval": 10.0,
    "autostart": False, "start_minimized": True,
}

LOGQ = queue.Queue(maxsize=2000)
STOP = threading.Event()
UI_HOOK = {"set": lambda t: None}


def UI_STATUS(t):
    try:
        UI_HOOK["set"](t)
    except Exception:
        pass


# ---------------------------------------------------------------- 基础工具
def log(msg):
    line = "[%s] %s" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        with open(LOG, "a", encoding="utf-8-sig") as f:
            f.write(line + "\n")
    except Exception:
        pass
    try:
        LOGQ.put_nowait(line)
    except Exception:
        pass


def _as_str(v):
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8", "ignore")
        except Exception:
            return v.decode("latin-1", "ignore")
    return str(v)


def msgbox(text, title=APP_NAME, flags=0x40):
    try:
        ctypes.windll.user32.MessageBoxW(None, text, title, flags)
    except Exception:
        pass


# ---------------------------------------------------------------- 配置
def load_config():
    global CONFIG
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
                cfg = json.load(f)
        except Exception as e:
            log("config read error: %s" % e)
            cfg = {}
    CONFIG = {
        "headphone_name": str(cfg.get("headphone_name", "")).strip(),
        "headphone_id": str(cfg.get("headphone_id", "")).strip(),
        "speaker_name": str(cfg.get("speaker_name", "")).strip(),
        "speaker_id": str(cfg.get("speaker_id", "")).strip(),
        "receiver_path": str(cfg.get("receiver_path", "")).strip(),
        "min_switch_interval": float(cfg.get("min_switch_interval", 10.0) or 10.0),
        "autostart": bool(cfg.get("autostart", False)),
        "start_minimized": bool(cfg.get("start_minimized", True)),
    }
    return CONFIG


def save_config():
    tmp = CONFIG_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8-sig") as f:
            json.dump(CONFIG, f, ensure_ascii=False, indent=2)
        if os.path.exists(CONFIG_PATH):
            os.remove(CONFIG_PATH)
        os.rename(tmp, CONFIG_PATH)
    except Exception as e:
        log("config write error: %s" % e)


# ---------------------------------------------------------------- 音频设备
def enum_render_endpoints():
    items = []
    try:
        r = subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ENUM_CMD],
            capture_output=True, text=True, timeout=30, creationflags=CREATION_NO_WINDOW)
        for ln in (r.stdout or "").splitlines():
            ln = ln.strip()
            if "||" not in ln:
                continue
            name, dev_id = ln.split("||", 1)
            name, dev_id = name.strip(), dev_id.strip()
            if name and dev_id.startswith("{"):
                items.append({"name": name, "id": dev_id})
    except Exception as e:
        log("enum endpoints error: %s" % e)
    return items


def autofill_devices(items):
    hp_kw = ["mchose", "v9 pro", "headset", "headphone", "耳机"]
    sp_kw = ["soundbar", "edifier", "speaker", "音箱", "声吧"]
    if not CONFIG.get("headphone_id"):
        cand = [x for x in items if any(k in x["name"].lower() for k in hp_kw)]
        if cand:
            CONFIG["headphone_name"], CONFIG["headphone_id"] = cand[0]["name"], cand[0]["id"]
    if not CONFIG.get("speaker_id"):
        cand = [x for x in items if any(k in x["name"].lower() for k in sp_kw)]
        if cand:
            CONFIG["speaker_name"], CONFIG["speaker_id"] = cand[0]["name"], cand[0]["id"]
    save_config()


def switch(target):
    """target: headphone / speaker"""
    try:
        r = subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", SWITCH_SCRIPT, "-Target", target, "-ConfigPath", CONFIG_PATH],
            capture_output=True, text=True, timeout=30, creationflags=CREATION_NO_WINDOW)
        out = (r.stdout or "").strip()
        log("switch_call target=%s rc=%d out=%s" % (target, r.returncode, out))
        return r.returncode == 0 and out.startswith("OK")
    except Exception as e:
        log("switch_call error: %s" % e)
        return False


def get_default_playback():
    try:
        r = subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", QUERY_SCRIPT],
            capture_output=True, text=True, timeout=20, creationflags=CREATION_NO_WINDOW)
        out = (r.stdout or "").strip()
        if out:
            return out.splitlines()[-1].strip()
    except Exception as e:
        log("query_default error: %s" % e)
    return ""


# ---------------------------------------------------------------- HID
def _open_hid(path):
    dev = hid.device()
    try:
        dev.open_path(path)
        return dev
    except Exception:
        if isinstance(path, str):
            dev = hid.device()
            dev.open_path(path.encode("utf-8"))
            return dev
        raise


PROFILE = None                       # 当前生效的指纹（学习得到，或内置）
_LAST_ON = [0.0]                     # 最近一次开机心跳时间，供超时兜底判定


def reload_profile():
    """重新加载 profile.json；没有就用内置指纹。"""
    global PROFILE
    PROFILE = learn.load_profile(PROFILE_PATH)
    if PROFILE:
        log("profile loaded: source=%s on=%s off=%s mode=%s" % (
            PROFILE.get("source"), learn.mask_text(PROFILE.get("on")),
            " / ".join(learn.mask_text(m) for m in (PROFILE.get("off") or [])) or "(无)",
            PROFILE.get("off_mode")))
    else:
        log("no learned profile, using builtin fingerprints")
    return PROFILE


def classify(data):
    if not data:
        return None
    ev = learn.match_event(list(data), PROFILE or learn.BUILTIN)
    if ev == "power_on":
        _LAST_ON[0] = time.time()
    return ev


def off_timeout_event(now):
    """超时兜底：某些接收器关机不发报文，只能靠长时间没心跳推断。"""
    prof = PROFILE or learn.BUILTIN
    if prof.get("off_mode") != "timeout":
        return None
    if not _LAST_ON[0]:
        return None
    if now - _LAST_ON[0] >= float(prof.get("timeout", 75.0)):
        _LAST_ON[0] = 0.0
        log("off detected by timeout (%.0fs without heartbeat)" % float(prof.get("timeout", 75.0)))
        return "power_off"
    return None


def find_ff90_path():
    cached = CONFIG.get("receiver_path") or ""
    if cached and os.environ.get("AAS_FORCE_SCAN") != "1":
        return cached
    try:
        best = None
        for d in hid.enumerate():
            if d.get("usage_page") != TARGET_USAGE_PAGE:
                continue
            info = ("%s %s %s" % (d.get("product_string") or "", d.get("serial_number") or "",
                                  d.get("index_string") or "")).lower()
            dev_path = _as_str(d["path"])
            if any(h in info for h in RECEIVER_HINTS):
                CONFIG["receiver_path"] = dev_path
                save_config()
                log("receiver auto-detected: %s" % dev_path)
                return dev_path
            if best is None:
                best = dev_path
        if best:
            CONFIG["receiver_path"] = best
            save_config()
            log("receiver fallback-detected: %s" % best)
            return best
    except Exception as e:
        log("hid_enumerate error: %s" % e)
    return None


def listen_loop(post):
    """HID 事件监听线程。post(fn) 把回调丢回 UI 线程。"""
    last_state = None
    last_switch = 0.0
    while not STOP.is_set():
        path = find_ff90_path()
        if not path:
            log("FF90 receiver not found, retry in 30s")
            time.sleep(30)
            continue
        dev = None
        try:
            dev = _open_hid(path)
            log("FF90 interface opened")
            post(lambda: UI_STATUS("监听中"))
            last_state = None
            while not STOP.is_set():
                now = time.time()
                data = dev.read(64, 1000)
                LEARN.tick(now)
                if not data:
                    if LEARN.active:
                        continue
                    ev = off_timeout_event(now)
                    if not ev:
                        continue
                else:
                    LEARN.feed(data, now)
                    if LEARN.active:
                        continue          # 学习期间不切设备
                    ev = classify(data)
                    if not ev:
                        continue
                if ev == last_state:
                    continue
                last_state = ev
                target = "headphone" if ev == "power_on" else "speaker"
                log("HID event %s raw=%s target=%s" % (ev, list(data), target))
                if now - last_switch < CONFIG["min_switch_interval"]:
                    log("cooldown active, skip switch")
                    continue
                tid = CONFIG.get("headphone_id" if target == "headphone" else "speaker_id")
                cur = get_default_playback()
                if tid and cur and cur.strip().lower() == tid.strip().lower():
                    log("already on target endpoint %s, switch skipped" % target)
                    continue
                ok = switch(target)
                if ok:
                    last_switch = time.time()
                    post(lambda: post_status("监听中"))
        except Exception as e:
            log("hid loop error: %s" % e)
            time.sleep(5)
        finally:
            try:
                if dev:
                    dev.close()
            except Exception:
                pass


# ---------------------------------------------------------------- 开机启动
def get_exe_path():
    if getattr(sys, "frozen", False):
        return sys.executable
    return os.path.abspath(sys.argv[0])


def is_autostart():
    try:
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY)
        try:
            v, _ = winreg.QueryValueEx(k, APP_NAME)
            return bool(v)
        finally:
            winreg.CloseKey(k)
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_autostart(on):
    try:
        k = winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY)
        try:
            if on:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, '"%s" --silent' % get_exe_path())
            else:
                try:
                    winreg.DeleteValue(k, APP_NAME)
                except FileNotFoundError:
                    pass
        finally:
            winreg.CloseKey(k)
        return True
    except Exception as e:
        log("set autostart error: %s" % e)
        return False


# ---------------------------------------------------------------- 单实例
_MUTEX = "Global\\Earyu_SingleInstance"


def acquire_single_instance():
    try:
        k32 = ctypes.windll.kernel32
        h = k32.CreateMutexW(None, True, _MUTEX)
        if not h:
            return True
        return k32.GetLastError() != 183
    except Exception:
        return True


# ---------------------------------------------------------------- UI
import tkinter as tk
from tkinter import ttk, messagebox


class App:
    def __init__(self, silent=False, force_show=False):
        self.silent = silent
        self.force_show = force_show
        self.devices = []
        self.uiq = queue.Queue()
        self.status_text = "启动中"

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

        self.root = tk.Tk()
        self.root.title("耳语  v%s" % APP_VER)
        self.root.geometry("540x600")
        self.root.minsize(520, 560)
        try:
            self.root.iconbitmap(ICON_FILE)
        except Exception:
            pass
        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)

        self.var_cur = tk.StringVar(value="读取中…")
        self.var_status = tk.StringVar(value="启动中")
        self.var_hp = tk.StringVar()
        self.var_sp = tk.StringVar()
        self.var_cool = tk.IntVar(value=int(CONFIG.get("min_switch_interval", 10)))
        self.var_auto = tk.BooleanVar(value=is_autostart())
        self.var_mini = tk.BooleanVar(value=CONFIG.get("start_minimized", True))

        self._build_ui()
        UI_HOOK["set"] = self.var_status.set
        self._load_devices()

        threading.Thread(target=listen_loop, args=(self.post,), daemon=True).start()
        threading.Thread(target=self._tray_thread, daemon=True).start()

        self.root.after(150, self._drain)
        self.root.after(500, self.refresh_current)

        if (not self.force_show) and (silent or CONFIG.get("start_minimized", True)):
            self.hide_window()

    # ---- 线程安全的 UI 投递
    def post(self, fn):
        self.uiq.put(fn)

    def _drain(self):
        try:
            while True:
                fn = self.uiq.get_nowait()
                try:
                    fn()
                except Exception as e:
                    log("ui callback error: %s" % e)
        except queue.Empty:
            pass
        # 日志队列
        lines = []
        try:
            while len(lines) < 200:
                lines.append(LOGQ.get_nowait())
        except queue.Empty:
            pass
        if lines:
            self.txt_log.configure(state="normal")
            self.txt_log.insert("end", "\n".join(lines) + "\n")
            self.txt_log.see("end")
            n = int(self.txt_log.index("end-1c").split(".")[0])
            if n > 500:
                self.txt_log.delete("1.0", "%d.0" % (n - 400))
            self.txt_log.configure(state="disabled")
        self.root.after(300, self._drain)

    # ---- 界面
    def _build_ui(self):
        st = ttk.Style()
        try:
            st.theme_use("vista")
        except Exception:
            pass
        st.configure(".", font=("Microsoft YaHei UI", 9))

        nb = ttk.Notebook(self.root)
        nb.pack(fill="both", expand=True, padx=10, pady=(10, 4))

        # ---- 设置页
        p1 = ttk.Frame(nb, padding=12)
        nb.add(p1, text="  设置  ")

        box = ttk.LabelFrame(p1, text=" 当前状态 ", padding=10)
        box.pack(fill="x")
        ttk.Label(box, text="默认播放设备：").grid(row=0, column=0, sticky="w")
        ttk.Label(box, textvariable=self.var_cur, foreground="#1565c0",
                  font=("Microsoft YaHei UI", 10, "bold")).grid(row=0, column=1, sticky="w")
        ttk.Label(box, text="监听状态：").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Label(box, textvariable=self.var_status, foreground="#2e7d32").grid(
            row=1, column=1, sticky="w", pady=(6, 0))

        row = ttk.Frame(p1)
        row.pack(fill="x", pady=10)
        ttk.Button(row, text="立即切到耳机", width=16,
                   command=lambda: self.manual_switch("headphone")).pack(side="left")
        ttk.Button(row, text="立即切到音箱", width=16,
                   command=lambda: self.manual_switch("speaker")).pack(side="left", padx=8)
        ttk.Button(row, text="重新扫描设备", width=14, command=self.rescan).pack(side="left")

        box2 = ttk.LabelFrame(p1, text=" 设备映射 ", padding=10)
        box2.pack(fill="x")
        ttk.Label(box2, text="耳机设备：").grid(row=0, column=0, sticky="w")
        self.cb_hp = ttk.Combobox(box2, textvariable=self.var_hp, state="readonly", width=38)
        self.cb_hp.grid(row=0, column=1, sticky="we", pady=2)
        self.cb_hp.bind("<<ComboboxSelected>>", lambda e: self.on_device_change("headphone"))
        ttk.Label(box2, text="音箱设备：").grid(row=1, column=0, sticky="w")
        self.cb_sp = ttk.Combobox(box2, textvariable=self.var_sp, state="readonly", width=38)
        self.cb_sp.grid(row=1, column=1, sticky="we", pady=2)
        self.cb_sp.bind("<<ComboboxSelected>>", lambda e: self.on_device_change("speaker"))
        ttk.Label(box2, text="切换冷却：").grid(row=2, column=0, sticky="w", pady=(6, 0))
        cool = ttk.Frame(box2)
        cool.grid(row=2, column=1, sticky="w", pady=(6, 0))
        ttk.Spinbox(cool, from_=1, to=300, width=6, textvariable=self.var_cool,
                    command=self.on_cool_change).pack(side="left")
        ttk.Label(cool, text=" 秒（两次切换的最小间隔）").pack(side="left")
        box2.columnconfigure(1, weight=1)

        box3 = ttk.LabelFrame(p1, text=" 启动 ", padding=10)
        box3.pack(fill="x", pady=10)
        ttk.Checkbutton(box3, text="开机自动启动（当前用户，不需要管理员权限）",
                        variable=self.var_auto, command=self.on_autostart).pack(anchor="w")
        ttk.Checkbutton(box3, text="启动时直接进托盘，不自动弹出窗口",
                        variable=self.var_mini, command=self.on_mini).pack(anchor="w", pady=(6, 0))

        ttk.Label(p1, text="提示：关掉这个窗口不会退出程序，程序仍在托盘里工作。"
                           "要真正退出请右键托盘图标 → 退出。",
                  foreground="#888").pack(anchor="w", pady=(4, 0))

        # ---- 学习页
        self._build_learn_tab(nb)

        # ---- 日志页
        p2 = ttk.Frame(nb, padding=12)
        nb.add(p2, text="  运行日志  ")
        bar = ttk.Frame(p2)
        bar.pack(fill="x")
        ttk.Button(bar, text="打开日志文件", command=lambda: self.open_text(LOG)).pack(side="left")
        ttk.Button(bar, text="清空显示", command=self.clear_log).pack(side="left", padx=8)
        ttk.Button(bar, text="打开程序目录", command=lambda: os.startfile(BASE_DIR)).pack(side="left")
        self.txt_log = tk.Text(p2, height=22, font=("Consolas", 9), wrap="none",
                               state="disabled", bg="#fbfbfb")
        sb = ttk.Scrollbar(p2, orient="vertical", command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=sb.set)
        self.txt_log.pack(side="left", fill="both", expand=True, pady=(8, 0))
        sb.pack(side="right", fill="y", pady=(8, 0))

        # ---- 打赏页
        p3 = ttk.Frame(nb, padding=12)
        nb.add(p3, text="  关于 / 打赏  ")
        ttk.Label(p3, text="耳语  v%s" % APP_VER,
                  font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w")
        ttk.Label(p3, foreground="#666", justify="left",
                  text="免费使用，按现状提供，不承诺适配任何特定硬件、不承诺无故障。\n"
                       "本程序只监听 2.4G 接收器的私有 HID 报文，不适配纯蓝牙耳机。").pack(
            anchor="w", pady=(6, 10))
        ttk.Separator(p3, orient="horizontal").pack(fill="x", pady=6)
        ttk.Label(p3, text="如果它真的帮助到了你，请推荐给自己的朋友",
                  font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w", pady=(4, 0))
        ttk.Label(p3, justify="left", wraplength=470,
                  text="如果您觉得我的努力值得您的肯定，也可以凭心情随意打赏。感谢您的使用。\n"
                       "本应用为免费应用，请勿买卖获利，违者必究。\n"
                       "本软件没有任何广告，请从作者处获取，勿从来路不明的渠道下载。",
                  foreground="#555").pack(anchor="w", pady=(2, 10))
        try:
            from PIL import Image, ImageTk
            im = Image.open(QR_IMAGE)
            w = 200
            h = int(im.height * w / im.width)
            im = im.resize((w, h), Image.LANCZOS)
            self.qr_img = ImageTk.PhotoImage(im)
            ttk.Label(p3, image=self.qr_img).pack()
        except Exception as e:
            log("qrcode load error: %s" % e)
            ttk.Label(p3, text="（收款码图片缺失）", foreground="#c00").pack()

        # 底部状态条
        bar2 = ttk.Frame(self.root)
        bar2.pack(fill="x", side="bottom")
        ttk.Label(bar2, text="  v%s    配置：%s" % (APP_VER, os.path.basename(CONFIG_PATH)),
                  foreground="#999").pack(side="left", pady=4)

    # ---- 学习模式
    def _build_learn_tab(self, nb):
        p = ttk.Frame(nb, padding=12)
        nb.add(p, text="  学习模式  ")
        ttk.Label(p, justify="left", wraplength=470, foreground="#555",
                  text="不同型号的接收器报文格式都不一样。学习模式会采集三轮「开机 / 关机」，"
                       "自动找出只属于你这款耳机的开关机报文，之后按它切换音箱。\n"
                       "只监听 2.4G 接收器的私有报文，纯蓝牙耳机不适用。").pack(anchor="w")

        box = ttk.LabelFrame(p, text=" 当前指纹 ", padding=10)
        box.pack(fill="x", pady=10)
        self.var_prof = tk.StringVar(value="")
        ttk.Label(box, textvariable=self.var_prof, justify="left", wraplength=450,
                  font=("Consolas", 9)).pack(anchor="w")
        ttk.Button(box, text="恢复内置指纹", command=self.on_reset_profile).pack(anchor="w", pady=(8, 0))

        box2 = ttk.LabelFrame(p, text=" 开始学习 ", padding=10)
        box2.pack(fill="x")
        ttk.Label(box2, justify="left", wraplength=450,
                  text="流程：先让耳机电源处于关闭状态 → 点下面的按钮 → 按提示打开、关闭，"
                       "反复三轮，约两分钟。\n学习期间不会切换音箱。").pack(anchor="w")
        self.var_learn = tk.StringVar(value="未开始")
        ttk.Label(box2, textvariable=self.var_learn, wraplength=450, justify="left",
                  font=("Microsoft YaHei UI", 10, "bold"), foreground="#0a6").pack(anchor="w", pady=(8, 6))
        self.btn_learn = ttk.Button(box2, text="开始学习（三轮）", command=self.on_learn)
        self.btn_learn.pack(anchor="w")

        ttk.Label(p, justify="left", wraplength=470, foreground="#888",
                  text="若学习后仍没反应，说明这款接收器关机时不发报文，"
                       "程序会自动改用超时判定，具体以界面提示为准。").pack(anchor="w", pady=(8, 0))
        self._show_profile()

    def _show_profile(self):
        prof = PROFILE
        if not prof:
            txt = "内置指纹（未学习）\n开机：%s\n关机：%s" % (
                learn.mask_text(learn.BUILTIN["on"]),
                " / ".join(learn.mask_text(m) for m in learn.BUILTIN["off"]))
        else:
            lines = ["已学习 %s" % prof.get("built_at", "")]
            lines.append("开机：%s" % learn.mask_text(prof.get("on")))
            offs = prof.get("off") or []
            if offs:
                lines.append("关机：%s" % " / ".join(learn.mask_text(m) for m in offs))
            else:
                lines.append("关机：该型号不发报文，改用超时 %d 秒判定" % int(prof.get("timeout", 75)))
            txt = "\n".join(lines)
        self.var_prof.set(txt)

    def on_learn(self):
        if LEARN.active:
            return
        LEARN.start()
        self.btn_learn.state(["disabled"])
        self.var_learn.set(LEARN.msg)
        log("learn started")
        self.root.after(300, self._poll_learn)

    def _poll_learn(self):
        self.var_learn.set(LEARN.msg)
        if LEARN.active:
            self.root.after(300, self._poll_learn)
            return
        if LEARN.done:
            LEARN.done = False
            self.btn_learn.state(["!disabled"])
            log("learn finished state=%s err=%s" % (LEARN.state, LEARN.error))
            if LEARN.profile and LEARN.profile.get("ok"):
                try:
                    learn.save_profile(PROFILE_PATH, LEARN.profile)
                    reload_profile()
                    self._show_profile()
                    self.var_learn.set("学习完成，新指纹已生效。现在开关一次耳机试试。")
                except Exception as e:
                    self.var_learn.set("学习完成，但保存失败：%s" % e)
            else:
                self._show_profile()
                self.var_learn.set("学习失败：%s" % (LEARN.error or LEARN.msg))

    def on_reset_profile(self):
        try:
            if os.path.exists(PROFILE_PATH):
                os.remove(PROFILE_PATH)
                log("profile.json removed")
        except Exception as e:
            log("remove profile failed: %s" % e)
        reload_profile()
        self._show_profile()
        self.var_learn.set("已恢复为内置指纹")

    # ---- 数据
    def _load_devices(self):
        def work():
            items = enum_render_endpoints()
            self.devices = items
            names = [x["name"] for x in items]
            self.post(lambda: self._fill_combos(names))
            if not CONFIG.get("headphone_id") or not CONFIG.get("speaker_id"):
                autofill_devices(items)
                self.post(lambda: self._fill_combos(names))
        threading.Thread(target=work, daemon=True).start()

    def _fill_combos(self, names):
        self.cb_hp["values"] = names
        self.cb_sp["values"] = names
        self.var_hp.set(CONFIG.get("headphone_name") or (names[0] if names else ""))
        self.var_sp.set(CONFIG.get("speaker_name") or (names[-1] if names else ""))

    def on_device_change(self, kind):
        name = self.var_hp.get() if kind == "headphone" else self.var_sp.get()
        for d in self.devices:
            if d["name"] == name:
                if kind == "headphone":
                    CONFIG["headphone_name"], CONFIG["headphone_id"] = d["name"], d["id"]
                else:
                    CONFIG["speaker_name"], CONFIG["speaker_id"] = d["name"], d["id"]
                break
        save_config()
        log("device mapping changed: %s -> %s" % (kind, name))

    def on_cool_change(self):
        try:
            v = int(self.var_cool.get())
        except Exception:
            v = 10
        v = max(1, min(300, v))
        CONFIG["min_switch_interval"] = float(v)
        save_config()

    def on_autostart(self):
        on = bool(self.var_auto.get())
        if set_autostart(on) is False:
            msgbox("设置开机启动失败，请检查权限。")
            self.var_auto.set(is_autostart())
            return
        CONFIG["autostart"] = on
        save_config()
        log("autostart -> %s" % on)

    def on_mini(self):
        CONFIG["start_minimized"] = bool(self.var_mini.get())
        save_config()

    def rescan(self):
        CONFIG["receiver_path"] = ""
        save_config()
        log("rescan requested, receiver path cleared")
        self.var_status.set("重新扫描中…")
        self._load_devices()

    def manual_switch(self, target):
        self.var_status.set("切换中…")

        def work():
            ok = switch(target)
            self.post(lambda: UI_STATUS("监听中") if not STOP.is_set() else UI_STATUS("已停止"))
            self.post(self.refresh_current)
            if not ok:
                self.post(lambda: msgbox("切换失败，详见运行日志。"))
        threading.Thread(target=work, daemon=True).start()

    def refresh_current(self):
        if not self.root.winfo_viewable():
            self.root.after(3000, self.refresh_current)
            return

        def work():
            cur = get_default_playback()
            name = cur
            for d in self.devices:
                if d["id"].strip().lower() == (cur or "").strip().lower():
                    name = d["name"]
                    break
            if not cur:
                name = "读取失败"
            self.post(lambda: self.var_cur.set(name))
        threading.Thread(target=work, daemon=True).start()
        self.root.after(4000, self.refresh_current)

    def set_status(self, t):
        self.var_status.set(t)

    def clear_log(self):
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")

    def open_text(self, p):
        try:
            if not os.path.exists(p):
                messagebox.showinfo(APP_NAME, "文件还没有生成：\n" + p)
                return
            subprocess.Popen(["notepad.exe", p])
        except Exception as e:
            log("open text error: %s" % e)

    # ---- 窗口
    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(300, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()
        self.refresh_current()

    def hide_window(self):
        self.root.withdraw()
        try:
            self.tray.notify("程序仍在后台运行，双击托盘图标可重新打开设置。", APP_NAME)
        except Exception:
            pass

    # ---- 托盘
    def _tray_thread(self):
        try:
            import pystray
            from pystray import MenuItem, Menu
        except Exception as e:
            log("tray unavailable: %s" % e)
            return
        try:
            from PIL import Image, ImageDraw
            img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            d.ellipse((2, 2, 61, 61), fill=(38, 50, 66, 255))
            d.arc((16, 14, 47, 45), start=180, end=360, fill=(255, 255, 255, 255), width=6)
            d.rounded_rectangle((13, 30, 24, 49), radius=5, fill=(90, 190, 255, 255))
            d.rounded_rectangle((39, 30, 50, 49), radius=5, fill=(90, 190, 255, 255))
        except Exception:
            color = (38, 50, 66, 255)
            try:
                from PIL import Image
                img = Image.new("RGBA", (64, 64), color)
            except Exception:
                log("tray icon build failed")
                return

        menu = Menu(
            MenuItem("打开设置", lambda i, it: self.post(self.show_window), default=True),
            Menu.SEPARATOR,
            MenuItem("切到耳机", lambda i, it: self.manual_switch("headphone")),
            MenuItem("切到音箱", lambda i, it: self.manual_switch("speaker")),
            Menu.SEPARATOR,
            MenuItem("退出", lambda i, it: self.post(self.quit_app)),
        )
        try:
            self.tray = pystray.Icon(APP_NAME, img, "耳语 - 双击打开设置", menu)
            self.tray.run()
        except Exception as e:
            log("tray run error: %s" % e)

    # ---- 生命周期
    def quit_app(self):
        STOP.set()
        log("exit requested")
        try:
            self.tray.stop()
        except Exception:
            pass
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def run(self):
        self.root.mainloop()


def main():
    silent = "--silent" in sys.argv[1:]
    if not acquire_single_instance():
        msgbox("程序已经在后台运行了。\n\n双击任务栏右下角的耳机图标（可能在「^」里）可打开设置窗口。")
        return
    first_run = not os.path.exists(CONFIG_PATH)
    load_config()
    reload_profile()
    if first_run:
        CONFIG["start_minimized"] = False
        save_config()
    App(silent=silent, force_show=first_run).run()


if __name__ == "__main__":
    main()
