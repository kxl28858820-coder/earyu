# -*- coding: utf-8 -*-
"""耳语 v3.0 学习模式 —— 报文指纹学习与匹配

核心思路
--------
接收器的私有 HID 报文里混着两类东西：
  1. 真实事件（开机 / 关机）—— 只在动作发生的那一刻出现
  2. 周期性心跳 —— 耳机在线时每隔几十秒重复一次，内容会随电量变化

如果把心跳当成开机事件，就会每隔几十秒无意义地重设一次默认设备，
表现为音频流反复重建（0.3~0.5 秒断声）。所以学习模式必须能把两者分开。

做法不是"记住某一条报文"，而是记住"哪条报文只在开机时出现、
哪条只在关机时出现"。具体靠采集窗口归属：

  - 开机窗口  = 耳机静默很久之后，收到第一条报文的那一刻开始采样
  - 关机窗口  = 提示用户关掉耳机之后的采样

任何在两个窗口都出现过的报文，一律判定为心跳 / 无关报文并剔除。
只有单一窗口独有的报文才会成为指纹。

指纹不是精确字符串，而是带通配符的字节掩码。例如电量字节会浮动，
学到 55 65 3C 02 / 55 65 50 02 两条后合并为 55 65 ?? 02，
这样以后电量变成别的值也能命中，同时不会误命中 55 65 00 1A（关机）。

如果某型号的接收器关机时根本不发报文，off 指纹会学成空，
此时自动降级为"超时判定"：连续 timeout 秒收不到开机心跳，就认为已关机。
"""

import json
import time

# ---------------------------------------------------------------- 参数
SILENCE_GAP = 20.0      # 静默多久算"耳机已关"，等这么久才提示用户开机
ON_CAP = 10.0           # 抓开机首包后，继续观察多久
OFF_CAP = 15.0          # 提示关机后，观察多久
ROUNDS = 3              # 重复几轮，用于交叉验证
KEY_LEN = 8             # 报文形态只看前 8 字节（后面全是填充）

# ---------------------------------------------------------------- 掩码工具


def shape(data):
    """报文形态：取前 KEY_LEN 字节，去掉尾部 0，用于归组比较。"""
    d = list(data)[:KEY_LEN]
    while len(d) > 1 and d[-1] == 0:
        d.pop()
    return bytes(d)


def mask_from(shapes):
    """把一组形态合并成掩码；同一位置上取值不一致的字节标为 None（通配）。"""
    shapes = list(shapes)
    if not shapes:
        return None
    n = max(len(s) for s in shapes)
    out = []
    for i in range(n):
        vals = set(s[i] for s in shapes if i < len(s))
        out.append(vals.pop() if len(vals) == 1 else None)
    return out


def matches(mask, data):
    """报文是否命中掩码。"""
    if not mask:
        return False
    for i, v in enumerate(mask):
        if v is None:
            continue
        if i >= len(data) or data[i] != v:
            return False
    return True


def mask_text(mask):
    """人类可读的掩码串，例如 55 65 ?? 02。"""
    if not mask:
        return "(无)"
    return " ".join("??" if v is None else "%02X" % v for v in mask)


def consistent(shapes):
    """一组形态能否合并成不冲突的单一掩码：要求除通配位外没有互相矛盾的定值。

    这里用更严格的标准：两两比较，差异字节数必须 <= 1（只允许电量类浮动），
    差异更多的视为不同事件，不做合并，避免把开机和关机糊成一条。
    """
    shapes = [list(s) for s in shapes]
    for i in range(len(shapes)):
        for j in range(i + 1, len(shapes)):
            a, b = shapes[i], shapes[j]
            if len(a) != len(b):
                return False
            diff = sum(1 for x, y in zip(a, b) if x != y)
            if diff > 1:
                return False
    return True


def cluster(shapes):
    """按相似度把形态聚成若干簇，每簇内部差异不超过 1 字节。"""
    shapes = [list(s) for s in shapes]
    clusters = []
    for s in shapes:
        placed = False
        for c in clusters:
            rep = c[0]
            if len(rep) == len(s) and sum(1 for x, y in zip(rep, s) if x != y) <= 1:
                c.append(s)
                placed = True
                break
        if not placed:
            clusters.append([s])
    return clusters


# ---------------------------------------------------------------- 学习会话


class Session:
    """一次学习过程的状态机。由 HID 监听线程持续 feed()/tick() 驱动。"""

    def __init__(self):
        self.reset()

    def reset(self):
        self.active = False
        self.state = "idle"
        self.round = 0
        self.msg = ""
        self.state_start = 0.0
        self.deadline = 0.0
        self.last_rx = 0.0
        self.round_on = None        # 本轮抓到的开机首包形态
        self.round_off = []         # 本轮关机窗口内收到的形态
        self.round_hb = []          # 本轮开机后观察到的形态（心跳基线）
        self.rounds_on = []         # 每轮开机首包
        self.rounds_off = []        # 每轮关机窗口报文集
        self.rounds_hb = []         # 每轮心跳基线
        self.silence_seen = False   # 本轮是否已经等到静默
        self.done = False
        self.error = ""
        self.profile = None

    # ---- 对外
    def start(self, now=None):
        self.reset()
        now = time.time() if now is None else now
        self.active = True
        self.done = False
        self.state = "wait_silence"
        self.round = 1
        self.state_start = now
        self.last_rx = now
        self.msg = "第 1/%d 轮：正在确认耳机状态，请保持耳机电源关闭（本窗口期间不要操作）" % ROUNDS

    def stop(self):
        self.active = False
        self.state = "idle"

    def progress_text(self):
        return self.msg

    # ---- 事件喂入
    def feed(self, data, now):
        """监听线程每收到一条报文调用一次。"""
        if not self.active:
            return
        self.last_rx = now
        s = shape(data)

        if self.state == "wait_on":
            # 静默之后的第一包 = 真正的开机信号
            self.round_on = s
            self.round_hb = []
            self.round_off = []          # 开机后的心跳不进关机窗口，避免污染
            self.state = "on_cap"
            self.state_start = now
            self.deadline = now + ON_CAP
            self.msg = "第 %d/%d 轮：已收到开机报文 %s，正在确认（请勿操作）" % (
                self.round, ROUNDS, mask_text(list(s)))

        elif self.state == "on_cap":
            # 开机后紧跟的报文多半是心跳，记下来作为黑名单
            if s != self.round_on:
                self.round_hb.append(s)

        elif self.state == "wait_off":
            self.round_off.append(s)      # 关机窗口内的全部报文

    def tick(self, now):
        """定时推进；由监听循环在每次 read 超时后调用。"""
        if not self.active:
            return

        if self.state == "wait_silence":
            if now - self.last_rx >= SILENCE_GAP:
                self.silence_seen = True
                self.state = "wait_on"
                self.state_start = now
                self.msg = "第 %d/%d 轮：现在请打开耳机电源" % (self.round, ROUNDS)
            elif now - self.state_start > 120:
                self._fail("等待耳机静默超时（%d 秒内一直有报文）。请确认耳机电源确实处于关闭状态后重新学习。" % 120)

        elif self.state == "wait_on":
            if now - self.state_start > 120:
                self._fail("等待开机报文超时（%d 秒内没收到任何报文）。请确认耳机已打开、接收器已插好。" % 120)

        elif self.state == "on_cap":
            if now >= self.deadline:
                self.state = "wait_off"
                self.state_start = now
                self.deadline = now + OFF_CAP
                self.msg = "第 %d/%d 轮：现在请关闭耳机电源" % (self.round, ROUNDS)

        elif self.state == "wait_off":
            if now >= self.deadline:
                self.rounds_on.append(self.round_on)
                self.rounds_off.append(list(self.round_off))
                self.rounds_hb.append(list(self.round_hb))
                if self.round >= ROUNDS:
                    self._finish(now)
                else:
                    self.round += 1
                    self.state = "wait_silence"
                    self.state_start = now
                    self.last_rx = now
                    self.msg = "第 %d/%d 轮：正在等待耳机静默" % (self.round, ROUNDS)

    def _fail(self, reason):
        self.active = False
        self.done = True
        self.state = "failed"
        self.error = reason
        self.msg = "学习失败：" + reason

    # ---- 汇总
    def _finish(self, now):
        self.active = False
        self.done = True
        self.state = "done"
        try:
            self.profile = build_profile(self.rounds_on, self.rounds_off, self.rounds_hb)
            if self.profile.get("ok"):
                self.msg = "学习完成"
            else:
                self.state = "failed"
                self.error = self.profile.get("reason", "学习失败")
                self.msg = "学习失败：" + self.error
        except Exception as e:
            self.state = "failed"
            self.error = "分析报文时出错：%s" % e
            self.msg = "学习失败：" + self.error


# ---------------------------------------------------------------- 分析


def _near(s, ref, tol=1):
    """两个形态是否近似（逐字节差异不超过 tol）。用于识别同一族的心跳。"""
    if len(s) != len(ref):
        return False
    return sum(1 for x, y in zip(s, ref) if x != y) <= tol


def build_profile(rounds_on, rounds_off, rounds_hb=None):
    """根据 3 轮采集结果生成 profile。

    rounds_on: 每轮开机首包形态
    rounds_off: 每轮关机窗口内的形态列表
    rounds_hb: 每轮开机后观察到的形态（心跳黑名单）
    """
    rounds_hb = rounds_hb or []
    ons = [s for s in rounds_on if s]
    if len(ons) < 2:
        return {"ok": False, "reason": "开机报文采集不足（%d/%d 轮），请重试" % (len(ons), len(rounds_on))}

    # ---- 开机指纹
    if not consistent(ons):
        return {"ok": False,
                "reason": "开机报文三次不一致（%s），可能操作节奏与提示不同步，请重试"
                          % " / ".join(mask_text(list(s)) for s in ons)}
    on_mask = mask_from(ons)

    # ---- 心跳黑名单：开机后紧跟的报文，任何与它们近似的形态都不许当关机指纹
    hb = []
    for lst in rounds_hb:
        hb.extend(lst)
    # 开关机指纹本身不算黑名单
    hb = [s for s in hb if not matches(on_mask, s)]

    def is_heartbeat(s):
        return any(_near(s, h) for h in hb)

    # ---- 关机指纹
    # 关机窗口里出现过的所有形态，剔除心跳族（那是没关成功时残留的心跳）
    off_pool = []
    for lst in rounds_off:
        for s in lst:
            if on_mask and matches(on_mask, s):
                continue
            if is_heartbeat(s):
                continue
            off_pool.append(s)

    off_masks = []
    off_mode = "packet"
    if off_pool:
        from collections import Counter
        cand = Counter(off_pool)
        # 必须在至少 2 轮里出现，偶发噪声不算
        picked = [s for s, c in cand.items() if c >= 2] or list(cand.keys())
        for cl in cluster(picked):
            m = mask_from(cl)
            if m and not matches(m, bytes(ons[0])):
                off_masks.append(m)
    if not off_masks:
        off_mode = "timeout"

    # ---- 冲突自检：开机指纹不能命中关机指纹
    for m in off_masks:
        if matches(m, bytes(ons[0])):
            return {"ok": False,
                    "reason": "开机与关机指纹冲突（%s 同时命中两者），该型号可能无法区分，请重试或改用手动切换"
                              % mask_text(m)}

    prof = {
        "ok": True,
        "version": 3,
        "source": "learned",
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "on": on_mask,
        "off": off_masks,
        "off_mode": off_mode,
        "timeout": 75.0,
        "rounds_on": [list(s) for s in ons],
        "rounds_off": [[list(s) for s in lst] for lst in rounds_off],
    }
    if off_mode == "timeout":
        prof["note"] = "该型号关机时不发报文，已自动改为超时判定：连续 %d 秒未收到开机心跳即视为关机" % int(prof["timeout"])
    return prof


# ---------------------------------------------------------------- 运行期匹配


def load_profile(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict) or not d.get("on"):
            return None
        return d
    except Exception:
        return None


def save_profile(path, prof):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False, indent=2)


# 内置指纹：MCHOSE V9 PRO 2.4G 接收器（从真实日志统计得出，作为不学习时的默认值）
BUILTIN = {
    "ok": True,
    "version": 3,
    "source": "builtin",
    "on": [0x55, 0x11, None, None],          # 55 11 xx xx 开机
    "on_alt": [0x55, 0x65, None, 0x02],      # 55 65 xx 02 在线心跳（也按开机处理）
    "off": [[0x55, 0x65, 0x00, 0x1A]],       # 55 65 00 1A 关机
    "off_mode": "packet",
    "timeout": 75.0,
}


def match_event(data, prof):
    """返回 'power_on' / 'power_off' / None。

    关机优先判定：关机报文是明确的信号，不能被开机心跳覆盖。
    """
    prof = prof or BUILTIN
    for m in (prof.get("off") or []):
        if matches(m, data):
            return "power_off"
    if matches(prof.get("on"), data):
        return "power_on"
    alt = prof.get("on_alt")
    if alt and matches(alt, data):
        return "power_on"
    return None
