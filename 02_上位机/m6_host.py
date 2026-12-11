# -*- coding: utf-8 -*-
"""
本末 M6 定制电机 · RS-485 上位机
=================================
协议来源：实测 + 官方手册（M0601C/M0602C 系列，CRC-8/MAXIM，10 字节定长帧）

铁律（写死在代码里，别改）：
  1. 驱动指令（0x64）必须周期性重发，间隔 < 200 ms，否则固件自动回刹车态 → 电机不动
  2. 切模式（0xA0）只发一次，且该帧 CRC 必须等于模式值（用 DATA[8] 填充位反解）
  3. 切位置环前转速必须 < 10 rpm，否则指令被静默忽略
  4. 断线/关闭窗口时自动补发「0 速 + 刹车」

运行：双击同目录 启动上位机.bat，或 python m6_host.py
"""
import os
import sys
import time
import queue
import hashlib
import threading
from collections import deque

import tkinter as tk
from tkinter import ttk, messagebox, filedialog

import serial
from serial.tools import list_ports


def _fatal(msg):
    """pythonw 启动时没有控制台，任何异常都要弹窗告诉用户，否则表现为「双击没反应」"""
    try:
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror("本末 M6 上位机 · 启动失败", msg.strip()[-1800:])
        r.destroy()
    except Exception:
        pass


def _excepthook(tp, val, tb):
    import traceback
    _fatal("".join(traceback.format_exception(tp, val, tb)))


sys.excepthook = _excepthook

APP_TITLE = "本末 M6 定制电机 · 485 上位机"
APP_VER = "v1.3"

# ---------------------------------------------------------------- 配色
C_BG      = "#0F1A2E"
C_PANEL   = "#16233B"
C_PANEL2  = "#1D2C48"
C_LINE    = "#2A3A5A"
C_TEXT    = "#E6ECF5"
C_MUTED   = "#8FA0B8"
C_ACCENT  = "#E8A33D"
C_OK      = "#3FB950"
C_ERR     = "#F85149"
C_BLUE    = "#4C9AFF"
C_DIM     = "#5B6B85"

FONT      = "Microsoft YaHei UI"
FONT_MONO = "Consolas"


# ================================================================ 协议层
def crc8(bs):
    """CRC-8/MAXIM：多项式 0x31（反射 0x8C），初值 0，无反射进出，无末异或"""
    c = 0
    for b in bs:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0x8C if (c & 1) else (c >> 1)
    return c


def make_frame(mid, op, d2=0, d3=0, d4=0, d5=0, d6=0, d7=0, d8=0):
    """拼 10 字节帧，第 10 字节自动补 CRC"""
    body = bytes([mid & 0xFF, op & 0xFF, d2 & 0xFF, d3 & 0xFF,
                  d4 & 0xFF, d5 & 0xFF, d6 & 0xFF, d7 & 0xFF, d8 & 0xFF])
    return body + bytes([crc8(body)])


def _i16(v):
    v = int(v)
    return (v >> 8) & 0xFF, v & 0xFF


def frame_speed(mid, rpm, accel=0):
    """DATA[6] = 加速度（官方文档：单位 RPM/0.1 ms，0 = 固件默认）"""
    hi, lo = _i16(rpm)
    return make_frame(mid, 0x64, hi, lo, 0, 0, accel)


def frame_current(mid, ma):
    """±8000 mA 对应 ±32767 计数"""
    counts = int(round(ma * 32767.0 / 8000.0))
    counts = max(-32768, min(32767, counts))
    hi, lo = _i16(counts)
    return make_frame(mid, 0x64, hi, lo)


def frame_pos(mid, deg, accel=0):
    """0~360° 对应 0~32767（单圈，负角按 360° 环折返）
    DATA[6] 在位置环下的含义官方没写，推测是「到位速度上限」，待实测确认"""
    counts = int(round((deg % 360.0) * 32767.0 / 360.0)) & 0xFFFF
    return make_frame(mid, 0x64, (counts >> 8) & 0xFF, counts & 0xFF, 0, 0, accel)


def frame_query(mid):
    return make_frame(mid, 0x74)


def frame_brake(mid):
    return make_frame(mid, 0x64, 0, 0, 0, 0, 0, 0xFF, 0)


_MODE_FILL = {}


def frame_mode(mid, mode):
    """0xA0 切模式。固件把 DATA[9] 当模式值，但整帧 CRC 也得对上 →
    用 DATA[8] 当填充位反解，使 CRC(前9字节) == 模式值。"""
    key = (mid, mode)
    if key not in _MODE_FILL:
        found = None
        for b8 in range(256):
            cand = make_frame(mid, 0xA0, 0, 0, 0, 0, 0, 0, b8)
            if cand[9] == mode:
                found = b8
                break
        _MODE_FILL[key] = found if found is not None else 0
    filler = _MODE_FILL[key]
    return make_frame(mid, 0xA0, 0, 0, 0, 0, 0, 0, filler)[:9] + bytes([mode & 0xFF])


def parse_reply(buf):
    """从缓冲区找一帧合法回包，返回 (dict, 消耗字节数) 或 (None, 丢弃字节数)"""
    n = len(buf)
    if n < 10:
        return None, 0
    for i in range(0, n - 9):
        cand = buf[i:i + 10]
        if cand[0] == 0 or cand[0] > 0x20:
            continue
        if crc8(cand[:9]) != cand[9]:
            continue
        cur = (cand[2] << 8) | cand[3]
        spd = (cand[4] << 8) | cand[5]
        if cur > 32767:
            cur -= 65536
        if spd > 32767:
            spd -= 65536
        a16 = (cand[6] << 8) | cand[7]
        d = {
            "id": cand[0], "mode": cand[1],
            "ma": cur * 8000.0 / 32767.0,
            "rpm": spd,
            "d6": cand[6], "d7": cand[7],
            "a16": a16,
            "deg16": a16 * 360.0 / 32767.0,
            "deg8": cand[7] * 360.0 / 256.0,
            "temp": cand[6],
            "fault": cand[8],
            "raw": bytes(cand),
            "op": 0x64,
        }
        d["deg"] = d["deg16"]
        return d, i + 10
    return None, max(1, n - 9)


FAULT_BITS = [(0, "传感器"), (1, "母线过流"), (2, "相过流"), (3, "堵转"), (4, "过温")]

MODE_NAMES = {1: "电流环", 2: "速度环", 3: "位置环"}
CMD_NAMES = {0x53: "写参数", 0x64: "给定", 0x74: "查询", 0xA0: "切模式"}


def cmd_name(op):
    return CMD_NAMES.get(op, "0x%02X" % op)


def fault_text(v):
    if v == 0:
        return "正常"
    return " / ".join(n for b, n in FAULT_BITS if v & (1 << b)) or ("0x%02X" % v)


def hexs(bs, sep=" "):
    return sep.join("%02X" % b for b in bs)


# ================================================================ IAP 烧录
# 协议来自厂商上位机 Form1.cs（见 03_工具脚本/_flash.py，已实测可用）：
#   进 bootloader : AA 55 64 C8            -> 回 AA 55 FF
#   数据包        : AA 55 <2048B> <CRC8>   -> 回 AA 55 AA 成功 / AA 55 FF 校验失败
#   收尾/跳转     : AA 55 FA               -> 电机重启进新固件
# 关键差别：这里不关串口、不断电，直接在已打开的句柄上走流程 —— 实测不用断电重启。
IAP_HS = bytes([0xAA, 0x55, 0x64, 0xC8])
IAP_OK = bytes([0xAA, 0x55, 0xAA])
IAP_ERR = bytes([0xAA, 0x55, 0xFF])
IAP_END = bytes([0xAA, 0x55, 0xFA])
IAP_PKT = 2048


class IapError(Exception):
    pass


class Iap(object):
    """IAP 刷写器：只借用 ser，不负责开关端口（端口由 Link 持有）"""

    def __init__(self, ser, log=None, prog=None, hs_wait=10.0, ack_timeout=2.0):
        self.ser = ser
        self.log = log if log is not None else (lambda m: None)
        self.prog = prog if prog is not None else (lambda done, total: None)
        self.hs_wait = float(hs_wait)
        self.ack_timeout = float(ack_timeout)
        self.buf = bytearray()

    # ---------- 底层读写
    def send(self, data):
        self.ser.write(data)
        try:
            self.ser.flush()
        except Exception:
            pass

    def _pull(self, timeout):
        """读一批字节进缓冲；读不到就在 timeout 内空转"""
        end = time.time() + timeout
        while time.time() < end:
            try:
                chunk = self.ser.read(64)
            except Exception as e:
                raise IapError("串口读取失败：%s" % e)
            if chunk:
                self.buf.extend(chunk)
                return len(chunk)
            time.sleep(0.005)
        return 0

    def wait(self, seq, timeout):
        """在接收流里找 seq；找到就吃掉它之前的全部字节"""
        end = time.time() + timeout
        while True:
            i = self.buf.find(seq)
            if i >= 0:
                del self.buf[:i + len(seq)]
                return True
            left = end - time.time()
            if left <= 0:
                return False
            self._pull(min(0.05, left))
            if len(self.buf) > 8192:      # 电机回包源源不断，别无限涨
                del self.buf[:-128]

    def flush(self):
        try:
            self.ser.reset_input_buffer()
        except Exception:
            try:
                self.ser.read(4096)
            except Exception:
                pass
        self.buf.clear()

    @staticmethod
    def packets(data):
        return (len(data) + IAP_PKT - 1) // IAP_PKT

    # ---------- 流程
    def handshake(self):
        t0 = time.time()
        said = 0.0
        while time.time() - t0 < self.hs_wait:
            self.send(IAP_HS)
            if self.wait(IAP_ERR, 0.3):      # bootloader 用 AA 55 FF 报到
                return time.time() - t0
            el = time.time() - t0
            if el - said >= 3.0:
                said = el
                self.log("等待电机进入 bootloader … %.0f s" % el)
        raise IapError("握手超时：%.1f s 内没收到 AA 55 FF\n"
                       "· 确认串口选的是电机那一路、波特率 115200\n"
                       "· 电机要有 18 V 供电（只插 USB-485 不够）" % self.hs_wait)

    def run(self, data):
        if not data:
            raise IapError("固件是空的")
        # 2048 B 一包在 115200 上要写 ~0.18 s，Link 默认 write_timeout 太小会误报
        old_wto = getattr(self.ser, "write_timeout", None)
        try:
            self.ser.write_timeout = 5.0
        except Exception:
            old_wto = None
        try:
            return self._run(data)
        finally:
            if old_wto is not None:
                try:
                    self.ser.write_timeout = old_wto
                except Exception:
                    pass

    def _run(self, data):
        self.flush()
        t_hs = self.handshake()
        self.log("已进 bootloader（%.2f s），共 %d 包 / %d 字节"
                 % (t_hs, self.packets(data), len(data)))
        self.buf.clear()

        total = self.packets(data)
        t0 = time.time()
        for i in range(total):
            chunk = data[IAP_PKT * i: IAP_PKT * (i + 1)]
            pkt = b"\xAA\x55" + chunk + bytes([crc8(chunk)])
            done = False
            reason = "无应答"
            for attempt in range(1, 4):
                self.send(pkt)
                if self.wait(IAP_OK, self.ack_timeout):
                    done = True
                    break
                if self.wait(IAP_ERR, 0.05):
                    reason = "校验失败"
                self.log("  包 %d/%d %s，重发 %d/3" % (i + 1, total, reason, attempt))
            if not done:
                raise IapError("包 %d/%d 连续 3 次失败，已中止\n"
                               "电机还停在 bootloader 里：再点一次烧录即可，不用断电"
                               % (i + 1, total))
            self.prog(i + 1, total)

        # 收尾：跳新固件。电机复位后可能先发一遍开机播报 AA 55 FF
        self.send(IAP_END)
        time.sleep(1.0)
        self._pull(0.6)
        tail = bytes(self.buf[:24])
        return {"elapsed": time.time() - t0, "tail": tail, "packets": total}


# ================================================================ 通信线程
class Link:
    """一个线程同时负责按节拍下发 + 收取回包"""

    def __init__(self):
        self.ser = None
        self.port = None          # 实际打开的口，烧录确认框以此为准
        self.th = None
        self.run_evt = threading.Event()
        self.lock = threading.Lock()
        self.tx_frame = None      # 当前要循环下发的帧
        self.tx_hz = 20.0
        self.replies = queue.Queue()
        self.events = queue.Queue()   # 文本日志
        self.rx_count = 0
        self.tx_count = 0
        self.last_err = None
        self.last_op = 0x64      # 最近一次发出去的指令码，决定回包怎么解释
        self.paused = False      # 烧录期间让出串口，下发线程停转但不关端口
        self.log_detail = False  # 日志「逐帧」开关：打开后每帧收发都记
        self._rx_log_t = 0.0
        self._rx_log_key = None
        self._tx_log_t = 0.0

    # ---------- 开关
    def open(self, port, baud=115200):
        self.close()
        self.ser = serial.Serial(port, baud, timeout=0.02, write_timeout=0.5)
        self.port = port
        self.run_evt.set()
        self.th = threading.Thread(target=self._loop, daemon=True)
        self.th.start()
        self.events.put(("系统", "已连接 %s @ %d" % (port, baud)))

    def close(self):
        self.paused = False
        self.port = None
        self.run_evt.clear()
        if self.th and self.th.is_alive():
            self.th.join(timeout=0.6)
        self.th = None
        if self.ser:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None
            self.events.put(("系统", "已断开"))

    def pause(self):
        """停掉下发线程，但把串口句柄留着（烧录要独占收发）"""
        self.paused = True
        self.run_evt.clear()
        if self.th and self.th.is_alive():
            self.th.join(timeout=1.0)
        self.th = None
        self.tx_frame = None

    def resume(self):
        """烧录完把下发线程拉起来（端口一直没关，电机也就没断电）"""
        if self.ser is None:
            return
        self.paused = False
        self.run_evt.set()
        self.th = threading.Thread(target=self._loop, daemon=True)
        self.th.start()
        self.events.put(("系统", "串口已恢复"))

    def set_frame(self, frame):
        with self.lock:
            self.tx_frame = frame

    def set_hz(self, hz):
        with self.lock:
            self.tx_hz = max(2.0, min(500.0, float(hz)))

    def send_once(self, frame):
        if not self.ser or self.paused:
            return
        try:
            self.last_op = frame[1]
            self.ser.write(frame)
            self.tx_count += 1
            self.events.put(("发", "%s %s" % (cmd_name(frame[1]), hexs(frame))))
        except Exception as e:
            self.last_err = str(e)

    def _log_rx(self, rep):
        """把回包记进日志。默认限流 ~3 行/秒；故障或模式一变立刻记一条。"""
        now = time.time()
        key = (rep.get("fault"), rep.get("mode"))
        changed = key != self._rx_log_key
        if not changed and not self.log_detail and now - self._rx_log_t < 0.34:
            return
        if self.log_detail and now - self._rx_log_t < 0.03:
            return
        self._rx_log_t = now
        prev_fault = None if self._rx_log_key is None else self._rx_log_key[0]
        self._rx_log_key = key
        head = ""
        if changed and prev_fault is not None:
            if key[0] != prev_fault:
                head = "★故障变化 "
            else:
                head = "★模式→%s " % MODE_NAMES.get(rep["mode"], "模式%d" % rep["mode"])
        elif rep.get("fault"):
            head = "★故障 "
        body = "ID%02d %s  %+.2fmA  %+drpm  %s" % (
            rep["id"], MODE_NAMES.get(rep["mode"], "模式%d" % rep["mode"]),
            rep["ma"], rep["rpm"], fault_text(rep["fault"]))
        if self.log_detail:
            body += "  角度 %.2f°  │ %s" % (rep["deg16"], hexs(rep["raw"]))
        self.events.put(("收", head + body))

    # ---------- 线程主体
    def _loop(self):
        buf = bytearray()
        next_tx = 0.0
        while self.run_evt.is_set():
            with self.lock:
                fr = self.tx_frame
                hz = self.tx_hz
            now = time.time()
            if fr is not None and now >= next_tx:
                try:
                    self.last_op = fr[1]
                    self.ser.write(fr)
                    self.tx_count += 1
                    if self.log_detail and now - self._tx_log_t >= 0.05:
                        self._tx_log_t = now
                        self.events.put(("发", "%s %s" % (cmd_name(fr[1]), hexs(fr))))
                except Exception as e:
                    self.last_err = str(e)
                    self.run_evt.clear()
                    self.events.put(("错误", "发送失败：%s" % e))
                    break
                next_tx = now + 1.0 / max(hz, 1.0)
            try:
                chunk = self.ser.read(64)
            except Exception as e:
                self.last_err = str(e)
                self.run_evt.clear()
                self.events.put(("错误", "读取失败：%s" % e))
                break
            if chunk:
                buf.extend(chunk)
                while True:
                    rep, used = parse_reply(buf)
                    if used:
                        del buf[:used]
                    if rep is None:
                        break
                    # 0x64 的回包：[6][7] 是 16 位角度（本固件实测有效）
                    op = self.last_op
                    rep["op"] = op
                    if op == 0x74:
                        rep["show_deg"] = None      # 0x74 的 8 位角度与 16 位角不同源，不覆盖显示
                    else:
                        rep["show_deg"] = rep["deg16"]
                    self.rx_count += 1
                    self.replies.put(rep)
                    self._log_rx(rep)


# ================================================================ 界面
class App:
    def __init__(self, root):
        self.root = root
        self.link = Link()
        self.mid = tk.IntVar(value=1)
        self.connected = False
        self.mode = tk.StringVar(value="2")        # 当前固件模式
        self.streaming = tk.BooleanVar(value=True)

        self.target = {"speed": 0, "pos": 0.0, "current": 0}
        self.last = {"rpm": 0, "ma": 0.0, "deg": 0.0, "temp": 0, "fault": 0, "mode": 2}

        self.t_hist = deque(maxlen=6000)
        self.rpm_hist = deque(maxlen=6000)
        self.ma_hist = deque(maxlen=6000)
        self.accel = tk.IntVar(value=0)      # DATA[6]
        self.accel.trace_add("write", lambda *_: self._hz_changed())
        self.plot_window = 10.0              # 曲线显示最近多少秒
        self.last_plot = 0.0
        self.lbl_frame = None      # 控件在 ⑥ 号卡片里创建，滑块初始化时会先调用 _apply_frame

        self.flashing = False      # 烧录进行中：锁按钮、禁断开、不让下发抢串口
        self.flash_q = queue.Queue()   # 烧录线程 → UI 线程的消息

        self._build_style()
        self._build_ui()
        self._refresh_ports()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._tick_id = self.root.after(50, self.tick)

    # ------------------------------------------------------------ 样式
    def _build_style(self):
        st = ttk.Style()
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure(".", background=C_BG, foreground=C_TEXT, font=(FONT, 10))
        st.configure("Card.TFrame", background=C_PANEL, relief="flat")
        st.configure("Card2.TFrame", background=C_PANEL2, relief="flat")
        st.configure("TLabel", background=C_PANEL, foreground=C_TEXT, font=(FONT, 10))
        st.configure("Dim.TLabel", background=C_PANEL, foreground=C_MUTED, font=(FONT, 9))
        st.configure("CardTitle.TLabel", background=C_PANEL, foreground=C_ACCENT,
                     font=(FONT, 10, "bold"))
        st.configure("Big.TLabel", background=C_PANEL2, foreground=C_TEXT,
                     font=(FONT_MONO, 22, "bold"))
        st.configure("BigU.TLabel", background=C_PANEL2, foreground=C_MUTED, font=(FONT, 9))
        st.configure("TButton", background=C_PANEL2, foreground=C_TEXT,
                     borderwidth=0, focusthickness=0, padding=(10, 6), font=(FONT, 10))
        st.map("TButton",
               background=[("active", C_LINE), ("pressed", C_ACCENT)],
               foreground=[("active", C_TEXT), ("pressed", C_BG)])
        st.configure("Accent.TButton", background=C_ACCENT, foreground="#1A1206",
                     font=(FONT, 10, "bold"))
        st.map("Accent.TButton", background=[("active", "#F2B45A")],
               foreground=[("active", "#1A1206")])
        st.configure("Danger.TButton", background="#5A2230", foreground="#FFB4B4")
        st.map("Danger.TButton", background=[("active", "#7A2C3E")])
        st.configure("Flash.TButton", background="#8E3B5C", foreground="#FFE3EC",
                     font=(FONT, 10, "bold"))
        st.map("Flash.TButton",
               background=[("disabled", "#3A2A33"), ("active", "#A8476C"), ("pressed", C_ACCENT)],
               foreground=[("disabled", C_DIM), ("active", "#FFFFFF"), ("pressed", "#1A1206")])
        st.configure("TCheckbutton", background=C_PANEL, foreground=C_TEXT, font=(FONT, 10))
        st.map("TCheckbutton", background=[("active", C_PANEL)])
        st.configure("TCombobox", fieldbackground=C_PANEL2, background=C_PANEL2,
                     foreground=C_TEXT, arrowcolor=C_TEXT, bordercolor=C_LINE)
        st.configure("TSpinbox", fieldbackground=C_PANEL2, background=C_PANEL2,
                     foreground=C_TEXT, arrowcolor=C_TEXT, bordercolor=C_LINE)
        st.configure("Horizontal.TScale", background=C_PANEL, troughcolor=C_PANEL2,
                     bordercolor=C_PANEL, lightcolor=C_ACCENT, darkcolor=C_ACCENT)
        st.configure("TEntry", fieldbackground=C_PANEL2, foreground=C_TEXT,
                     bordercolor=C_LINE, insertcolor=C_TEXT)

    # ------------------------------------------------------------ 布局
    def _build_ui(self):
        r = self.root
        r.title(APP_TITLE)
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        w = max(1000, min(1220, sw - 80))
        h = max(640, min(sh - 120, 940))
        r.geometry("%dx%d+%d+%d" % (w, h, max(0, (sw - w) // 2), max(0, (sh - h) // 2 - 30)))
        r.minsize(1000, 640)
        r.configure(bg=C_BG)

        # 顶部标题条
        head = tk.Frame(r, bg=C_BG, height=58)
        head.pack(fill="x", side="top")
        tk.Label(head, text="本末 M6 定制电机", bg=C_BG, fg=C_TEXT,
                 font=(FONT, 16, "bold")).pack(side="left", padx=(18, 8), pady=12)
        tk.Label(head, text="RS-485 控制上位机  " + APP_VER, bg=C_BG, fg=C_MUTED,
                 font=(FONT, 10)).pack(side="left", pady=(18, 0))
        self.lbl_link = tk.Label(head, text="● 未连接", bg=C_BG, fg=C_ERR, font=(FONT, 10, "bold"))
        self.lbl_link.pack(side="right", padx=18)

        # 顶栏烧录：左键 = 烧内嵌固件（一键），右键 = 选外部 .bin
        self.lbl_flash = tk.Label(head, text="", bg=C_BG, fg=C_MUTED, font=(FONT, 9, "bold"))
        self.lbl_flash.pack(side="right", padx=(10, 0))
        self.btn_flash = ttk.Button(head, text="⚡ 一键烧录", style="Flash.TButton",
                                    command=self.do_flash)
        self.btn_flash.pack(side="right", padx=(8, 0))
        self.btn_flash.bind("<Button-3>", self._flash_pick_file)
        tk.Frame(r, bg=C_ACCENT, height=2).pack(fill="x")

        body = tk.Frame(r, bg=C_BG)
        body.pack(fill="both", expand=True, padx=14, pady=12)
        leftwrap = tk.Frame(body, bg=C_BG, width=392)
        leftwrap.pack(side="left", fill="y")
        leftwrap.pack_propagate(False)
        self._cv_left = tk.Canvas(leftwrap, bg=C_BG, highlightthickness=0, bd=0, width=372)
        vsb = ttk.Scrollbar(leftwrap, orient="vertical", command=self._cv_left.yview)
        self._cv_left.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self._cv_left.pack(side="left", fill="both", expand=True)
        left = tk.Frame(self._cv_left, bg=C_BG)
        self._win_left = self._cv_left.create_window((0, 0), window=left, anchor="nw", width=372)
        left.bind("<Configure>",
                  lambda e: self._cv_left.configure(scrollregion=self._cv_left.bbox("all")))
        self._cv_left.bind("<Configure>",
                           lambda e: self._cv_left.itemconfigure(self._win_left, width=e.width))
        self._cv_left.bind("<Enter>", lambda e: self._cv_left.bind_all("<MouseWheel>", self._on_wheel))
        self._cv_left.bind("<Leave>", lambda e: self._cv_left.unbind_all("<MouseWheel>"))
        right = tk.Frame(body, bg=C_BG)
        right.pack(side="left", fill="both", expand=True, padx=(14, 0))

        self._build_left(left)
        self._build_right(right)
        self._hz_changed()

    def _on_wheel(self, e):
        try:
            self._cv_left.yview_scroll(int(-1 * (e.delta / 120)), "units")
        except Exception:
            pass

    # ---- 左侧控制区
    def _card(self, parent, title):
        f = ttk.Frame(parent, style="Card.TFrame", padding=(12, 10))
        f.pack(fill="x", pady=(0, 10))
        ttk.Label(f, text=title, style="CardTitle.TLabel").pack(anchor="w", pady=(0, 8))
        return f

    def _build_left(self, p):
        # 串口
        c = self._card(p, "① 串口连接")
        row = ttk.Frame(c, style="Card.TFrame")
        row.pack(fill="x")
        self.cb_port = ttk.Combobox(row, width=14, state="readonly", values=[])
        self.cb_port.pack(side="left")
        ttk.Button(row, text="刷新", width=5, command=self._refresh_ports).pack(side="left", padx=6)
        self.btn_conn = ttk.Button(row, text="连接", style="Accent.TButton", command=self.toggle_conn)
        self.btn_conn.pack(side="left", fill="x", expand=True)

        row2 = ttk.Frame(c, style="Card.TFrame")
        row2.pack(fill="x", pady=(8, 0))
        ttk.Label(row2, text="电机 ID", style="Dim.TLabel").pack(side="left")
        ttk.Spinbox(row2, from_=1, to=255, width=4, textvariable=self.mid).pack(
            side="left", padx=(6, 14))     # 上限放到 255：填 200 = 0xC8，走别名救援
        ttk.Label(row2, text="下发频率", style="Dim.TLabel").pack(side="left")
        self.sp_hz = ttk.Spinbox(row2, from_=5, to=500, increment=10, width=5,
                                 command=self._hz_changed)
        self.sp_hz.set("100")
        self.sp_hz.bind("<Return>", lambda _e: self._hz_changed())
        self.sp_hz.pack(side="left", padx=6)
        ttk.Label(row2, text="Hz", style="Dim.TLabel").pack(side="left")

        row3 = ttk.Frame(c, style="Card.TFrame")
        row3.pack(fill="x", pady=(6, 0))
        self.btn_id = ttk.Button(row3, text="改 ID", style="TButton", command=self.do_change_id)
        self.btn_id.pack(side="right")
        self.lbl_hz_eff = ttk.Label(row3, text="实际下发 100 Hz", style="Dim.TLabel",
                                    font=(FONT_MONO, 8))
        self.lbl_hz_eff.pack(side="left")

        # 模式
        c = self._card(p, "② 控制模式")
        mrow = ttk.Frame(c, style="Card.TFrame")
        mrow.pack(fill="x")
        self.btn_modes = {}
        for i, (nm, mv) in enumerate((("速度环", 2), ("位置环", 3), ("电流环", 1))):
            b = ttk.Button(mrow, text=nm, command=lambda m=mv: self.set_mode(m))
            b.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 5, 0))
            mrow.columnconfigure(i, weight=1)
            self.btn_modes[mv] = b
        self.lbl_mode = ttk.Label(c, text="固件当前模式：—", style="Dim.TLabel")
        self.lbl_mode.pack(anchor="w", pady=(8, 0))

        # 速度
        c = self._card(p, "③ 速度给定（速度环）")
        f, self.var_speed = self._slider(c, -330, 330, 0, "rpm", self._on_speed)
        self.frm_speed = f

        # 位置：左 -360° / 中 0 / 右 +360°
        c = self._card(p, "④ 角度给定（位置环）")
        f, self.var_pos = self._slider(c, -360, 360, 0, "°", self._on_pos, marks=5)
        self.frm_pos = f
        self.lbl_pos_eff = ttk.Label(c, text="等效角度 0.0°  →  计数 0 (0x0000)",
                                     style="Dim.TLabel", font=(FONT_MONO, 8))
        self.lbl_pos_eff.pack(anchor="w", pady=(2, 0))
        ttk.Label(c, text="角度取自回包 [6][7] 拼成的 16 位值，分辨率 0.011°\n"
                          "（实测目标 90° 稳在 90.01°，波动 ±0.03°）",
                  style="Dim.TLabel", justify="left",
                  foreground="#4E9A6B").pack(anchor="w", pady=(2, 0))

        # —— 相对移动（绝对角度不可读，按增量走最稳）
        ttk.Separator(c, orient="horizontal").pack(fill="x", pady=(10, 8))
        ttk.Label(c, text="相对移动（推荐）", style="Dim.TLabel").pack(anchor="w")

        r1 = ttk.Frame(c, style="Card.TFrame")
        r1.pack(fill="x", pady=(6, 0))
        for i, d in enumerate((-45, -10, 10, 45)):
            ttk.Button(r1, text=("%+d°" % d), width=6,
                       command=lambda x=d: self._rel_step(x)).grid(
                row=0, column=i, padx=(0, 4), sticky="ew")
            r1.columnconfigure(i, weight=1)

        r2 = ttk.Frame(c, style="Card.TFrame")
        r2.pack(fill="x", pady=(6, 0))
        ttk.Label(r2, text="走", style="Dim.TLabel").pack(side="left")
        self.sp_rel = ttk.Spinbox(r2, from_=-360, to=360, width=6, increment=1)
        self.sp_rel.set("10")
        self.sp_rel.pack(side="left", padx=6)
        ttk.Label(r2, text="°", style="Dim.TLabel").pack(side="left")
        ttk.Button(r2, text="走", width=5,
                   command=self._rel_go).pack(side="left", padx=(8, 0))
        ttk.Button(r2, text="归零", width=6,
                   command=self._rel_reset).pack(side="left", padx=(6, 0))

        self.lbl_rel = ttk.Label(c, text="当前绝对目标 0.0°", style="Dim.TLabel",
                                 font=(FONT_MONO, 8))
        self.lbl_rel.pack(anchor="w", pady=(6, 0))
        ttk.Label(c, text="增量是加在「上一次目标」上的，所以不依赖角度读数\n"
                          "第一次动作前先点一次「归零」，把基准对齐到你现在看到的位置",
                  style="Dim.TLabel", justify="left").pack(anchor="w", pady=(2, 0))

        # 电流
        c = self._card(p, "⑤ 电流给定（电流环）")
        f, self.var_cur = self._slider(c, -8000, 8000, 0, "mA", self._on_cur)
        self.frm_cur = f

        # 加速度 / 到位速度
        c = self._card(p, "⑥ 加速时间 / 到位斜坡（DATA[6]）")
        arow = ttk.Frame(c, style="Card.TFrame")
        arow.pack(fill="x")
        ttk.Label(arow, text="值", style="Dim.TLabel").pack(side="left")
        self.sp_accel = ttk.Spinbox(arow, from_=0, to=255, width=5,
                                    textvariable=self.accel, command=self._apply_frame)
        self.sp_accel.pack(side="left", padx=6)
        self.sp_accel.bind("<Return>", lambda _e: self._apply_frame())
        ttk.Label(arow, text="0 = 固件默认", style="Dim.TLabel").pack(side="left")

        prow = ttk.Frame(c, style="Card.TFrame")
        prow.pack(fill="x", pady=(6, 0))
        for i, v in enumerate((0, 1, 10, 50, 200)):
            ttk.Button(prow, text=("默认" if v == 0 else str(v)), width=5,
                       command=lambda x=v: self._set_accel(x)).grid(
                row=0, column=i, padx=(0, 4), sticky="ew")
            prow.columnconfigure(i, weight=1)

        ttk.Label(c, text="这是「时间」，不是速度：0 = 最快（固件默认）\n"
                          "速度环：加速时间，数字越大加速越慢\n"
                          "位置环：到位斜坡时间，越大到位越慢（实测）",
                  style="Dim.TLabel", justify="left").pack(anchor="w", pady=(6, 0))
        self.lbl_acc_warn = ttk.Label(
            c, text="位置环实测上限 = 10：20 开始抖，50 以上直接自激\n"
                    "（200 时摆幅 25°~115°，与下发频率无关，是 DATA[6] 本身的问题）",
            style="Dim.TLabel", justify="left", foreground="#B08A4A")
        self.lbl_acc_warn.pack(anchor="w", pady=(4, 0))

        # 动作
        c = self._card(p, "⑦ 动作 / 安全")
        arow = ttk.Frame(c, style="Card.TFrame")
        arow.pack(fill="x")
        ttk.Button(arow, text="刹车", style="Danger.TButton",
                   command=self.do_brake).grid(row=0, column=0, sticky="ew", padx=(0, 5))
        ttk.Button(arow, text="急停（0 速）",
                   command=self.do_stop).grid(row=0, column=1, sticky="ew")
        arow.columnconfigure(0, weight=1)
        arow.columnconfigure(1, weight=1)

        arow2 = ttk.Frame(c, style="Card.TFrame")
        arow2.pack(fill="x", pady=(6, 0))
        ttk.Button(arow2, text="查询一次", command=self.do_query).grid(
            row=0, column=0, sticky="ew", padx=(0, 5))
        ttk.Checkbutton(arow2, text="持续下发", variable=self.streaming,
                        command=self._apply_frame).grid(row=0, column=1, sticky="w")
        arow2.columnconfigure(0, weight=1)

        self.lbl_frame = ttk.Label(c, text="当前帧：—", style="Dim.TLabel",
                                   font=(FONT_MONO, 9), wraplength=330)
        self.lbl_frame.pack(anchor="w", pady=(8, 0))

    def _slider(self, parent, lo, hi, init, unit, cb, marks=0):
        holder = ttk.Frame(parent, style="Card.TFrame")
        top = ttk.Frame(holder, style="Card.TFrame")
        top.pack(fill="x")
        var = tk.DoubleVar(value=init)
        ent = ttk.Entry(top, width=9, justify="right")
        ent.pack(side="right")
        ent.insert(0, str(int(init)))
        ttk.Label(top, text=unit, style="Dim.TLabel").pack(side="right", padx=(0, 6))

        # 滑块先建好（command 稍后再挂），这样 on_entry 里就能反向驱动它
        s = ttk.Scale(holder, from_=lo, to=hi, orient="horizontal")
        syncing = [False]        # 防止 on_entry → s.set() → on_scale 重复回调

        def show(v):
            """把值回写输入框；同时处理「输 999 被夹到 330 却还显示 999」"""
            ent.delete(0, "end")
            ent.insert(0, str(int(round(v))))

        def on_entry(_e=None):
            try:
                v = float(ent.get())
            except ValueError:
                show(var.get())          # 输的不是数字，还原成当前值
                return
            v = max(lo, min(hi, v))
            var.set(v)
            show(v)                      # 夹取后的值立刻回写
            syncing[0] = True
            try:
                s.set(v)                 # ← 手输数字，滑块跟着走
            finally:
                syncing[0] = False
            cb(v)
            self._apply_frame()

        ent.bind("<Return>", on_entry)
        ent.bind("<FocusOut>", on_entry)
        ent.bind("<KP_Enter>", on_entry)

        def on_scale(v):
            if syncing[0]:
                return                   # 上面 on_entry 已经处理过，别回调两次
            val = float(v)
            var.set(val)
            show(val)
            cb(val)
            self._apply_frame()

        s.set(init)
        s.configure(command=on_scale)    # 先 set 再挂 command，避免启动时就触发一次下发
        s.pack(fill="x", pady=(8, 2))
        if marks and marks > 1:
            mr = ttk.Frame(holder, style="Card.TFrame")
            mr.pack(fill="x")
            for i in range(marks):
                v = lo + (hi - lo) * i / (marks - 1)
                if i == 0:
                    st, an = "w", "w"
                elif i == marks - 1:
                    st, an = "e", "e"
                else:
                    st, an = "nsew", "center"
                ttk.Label(mr, text=("%g" % v), style="Dim.TLabel",
                          font=(FONT_MONO, 7), anchor=an).grid(
                    row=0, column=i, sticky=st)
                mr.columnconfigure(i, weight=1)
        holder.pack(fill="x")
        holder._entry = ent
        holder._scale = s
        holder._commit = on_entry      # 供自动化测试直接调用，等价于按回车
        holder._setdisabled = lambda d: (ent.state(["disabled"] if d else ["!disabled"]),
                                         s.state(["disabled"] if d else ["!disabled"]))
        return holder, var

    # ---- 右侧显示区
    def _build_right(self, p):
        stats = tk.Frame(p, bg=C_BG)
        stats.pack(fill="x")
        self.stat_labels = {}
        specs = [("rpm", "转速", "rpm", C_ACCENT), ("ma", "电流", "mA", C_BLUE),
                 ("deg", "角度", "°", "#C792EA"), ("fault", "故障", "", C_OK)]
        for key, name, unit, color in specs:
            card = tk.Frame(stats, bg=C_PANEL2, highlightthickness=1,
                            highlightbackground=C_LINE)
            card.pack(side="left", fill="both", expand=True, padx=(0, 8))
            tk.Label(card, text=name, bg=C_PANEL2, fg=C_MUTED, font=(FONT, 9)).pack(
                anchor="w", padx=10, pady=(7, 0))
            v = tk.Label(card, text="—", bg=C_PANEL2, fg=color, font=(FONT_MONO, 20, "bold"))
            v.pack(anchor="w", padx=10)
            tk.Label(card, text=unit, bg=C_PANEL2, fg=C_MUTED, font=(FONT, 8)).pack(
                anchor="w", padx=10, pady=(0, 7))
            self.stat_labels[key] = v

        # 曲线（纯 tkinter Canvas 手绘，零第三方依赖）
        pw = tk.Frame(p, bg=C_PANEL, highlightthickness=1, highlightbackground=C_LINE)
        pw.pack(fill="both", expand=True, pady=10)
        tk.Label(pw, text="实时曲线", bg=C_PANEL, fg=C_ACCENT,
                 font=(FONT, 9, "bold")).pack(anchor="w", padx=10, pady=(6, 0))
        self.cv = tk.Canvas(pw, bg=C_PANEL, highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True, padx=6, pady=(2, 6))
        self.cv.bind("<Configure>", lambda e: self._draw_plot())

        # 日志
        lw = tk.Frame(p, bg=C_PANEL, highlightthickness=1, highlightbackground=C_LINE)
        lw.pack(fill="both", expand=False)
        bar = tk.Frame(lw, bg=C_PANEL)
        bar.pack(fill="x")
        tk.Label(bar, text="收发日志", bg=C_PANEL, fg=C_ACCENT,
                 font=(FONT, 9, "bold")).pack(side="left", padx=10, pady=5)
        ttk.Button(bar, text="清空", width=5, command=lambda: self.log.delete("1.0", "end")).pack(
            side="right", padx=6, pady=4)
        self.var_detail = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="逐帧", variable=self.var_detail,
                        command=self._toggle_detail).pack(side="right", padx=(0, 8), pady=4)
        self.log = tk.Text(lw, height=7, bg="#0B1424", fg=C_MUTED, insertbackground=C_TEXT,
                           font=(FONT_MONO, 9), borderwidth=0, highlightthickness=0, wrap="none")
        self.log.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.log.tag_configure("发", foreground=C_ACCENT)
        self.log.tag_configure("收", foreground=C_BLUE)
        self.log.tag_configure("系统", foreground=C_OK)
        self.log.tag_configure("错误", foreground=C_ERR)

        sb = tk.Frame(p, bg=C_BG)
        sb.pack(fill="x")
        self.lbl_stat = tk.Label(sb, text="就绪", bg=C_BG, fg=C_MUTED, font=(FONT, 9))
        self.lbl_stat.pack(side="left")

    # ------------------------------------------------------------ 交互
    def _toggle_detail(self):
        self.link.log_detail = bool(self.var_detail.get())
        self._log("系统", "日志切换为「逐帧」" if self.link.log_detail else "日志恢复「摘要」：只记关键回包")

    def _log(self, tag, msg):
        t = time.strftime("%H:%M:%S") + ".%03d" % int((time.time() % 1) * 1000)
        self.log.insert("end", "[%s] %s  %s\n" % (t, tag, msg), tag)
        self.log.see("end")
        if int(self.log.index("end-1c").split(".")[0]) > 400:
            self.log.delete("1.0", "80.0")

    def _refresh_ports(self):
        ports = []
        for p in list_ports.comports():
            ports.append("%s  (%s)" % (p.device, p.description[:26]))
        self.cb_port["values"] = ports or ["未发现串口"]
        if ports:
            self.cb_port.current(0)

    def _port_name(self):
        v = self.cb_port.get()
        return v.split()[0] if v and v != "未发现串口" else None

    def toggle_conn(self):
        if self.connected:
            self.disconnect()
        else:
            self.connect()

    def connect(self):
        port = self._port_name()
        if not port:
            messagebox.showwarning("没有串口", "没找到可用串口，请插好 USB-485 模块后点『刷新』。")
            return
        try:
            self.link.open(port)
        except Exception as e:
            messagebox.showerror("打开串口失败", "%s\n\n常见原因：\n"
                                 "· 串口被别的程序占着（串口助手/调试助手要先关掉）\n"
                                 "· 模块没插好或驱动没装" % e)
            return
        self.connected = True
        self.btn_conn.configure(text="断开")
        self.btn_flash.configure(text=self._flash_btn_text())
        self.lbl_link.configure(text="● 已连接 " + port, fg=C_OK)
        self.link.set_hz(float(self.sp_hz.get() or 20))
        self.set_mode(2, silent=True)

    def disconnect(self):
        if not self.connected:
            return
        if self.flashing:      # 烧录中不许断（端口一关电机就停在 bootloader）
            self._log("系统", "烧录进行中，暂不断开")
            return
        try:
            self.link.set_frame(None)
            self.link.send_once(frame_speed(self.mid.get(), 0))
            self.link.send_once(frame_brake(self.mid.get()))
            time.sleep(0.05)
        except Exception:
            pass
        self.link.close()
        self.connected = False
        self.btn_conn.configure(text="连接")
        self.btn_flash.configure(text=self._flash_btn_text())
        self.lbl_link.configure(text="● 未连接", fg=C_ERR)

    def _eff_hz(self):
        """下发频率：直接用用户设的值。
        早先认为是「重发太快把运动规划反复重置」，实测推翻了这个猜想：
        同一 DATA[6] 下 20 Hz 反而比 100 Hz 更抖（20Hz 3.54° vs 100Hz 1.87°），
        真正决定稳定的是 DATA[6] 的大小，所以这里不做限速。"""
        try:
            return float(self.sp_hz.get() or 20)
        except Exception:
            return 20.0

    def _hz_changed(self):
        try:
            self.link.set_hz(self._eff_hz())
            if getattr(self, "lbl_hz_eff", None) is not None:
                self.lbl_hz_eff.configure(text="实际下发 %.0f Hz" % self._eff_hz(),
                                          foreground="#5B6B85")
        except Exception:
            pass

    # ------------------------------------------------------------ 改电机 ID
    ID_SET_LEN = 5          # 手册：AA 55 53 必须连发 5 帧才认，写 FLASH

    def _xfer(self, frame, timeout=0.6, want=10):
        """独占串口发一帧、收 want 字节（调用前必须已 link.pause()）"""
        ser = self.link.ser
        try:
            ser.reset_input_buffer()
        except Exception:
            pass
        ser.write(frame)
        try:
            ser.flush()
        except Exception:
            pass
        buf = b""
        t0 = time.time()
        while len(buf) < want and time.time() - t0 < timeout:
            try:
                chunk = ser.read(64)
            except Exception:
                break
            if chunk:
                buf += chunk
            else:
                time.sleep(0.005)
        return buf

    def _read_id(self, timeout=0.6):
        """用 0xC8 别名巡检，读回电机当前 ID；读不到返回 None。
        回包首字节就是电机自己的 ID（用别名问也是回真 ID）。"""
        if not self.connected or self.link.ser is None:
            return None
        body = bytes([0xC8, 0x64] + [0] * 7)
        self.link.pause()
        try:
            buf = self._xfer(body + bytes([crc8(body)]), timeout)
        finally:
            self.link.resume()
        for i in range(max(0, len(buf) - 9)):
            cand = buf[i:i + 10]
            if crc8(cand[:9]) == cand[9] and 0 < cand[0] < 0xFF:
                return cand[0]
        return None

    def _write_id(self, new_id):
        """连发 5 帧 AA 55 53 <id> 00×6（无 CRC），写 FLASH"""
        fr = bytes([0xAA, 0x55, 0x53, new_id & 0xFF] + [0] * 6)
        self.link.pause()
        try:
            for _ in range(self.ID_SET_LEN):
                self.link.ser.write(fr)
                try:
                    self.link.ser.flush()
                except Exception:
                    pass
                time.sleep(0.1)
        finally:
            self.link.resume()
        return fr

    def do_change_id(self):
        """① 串口连接 里的「改 ID」：先巡检读回当前 ID → 选新 ID → 连发 5 帧 → 巡检复核"""
        if self.flashing:
            self._log("系统", "烧录进行中，等刷完再改 ID")
            return
        if not self.connected:
            self._need_port("改 ID")
            return
        self.btn_id.state(["disabled"])
        try:
            cur = self._read_id()
            if cur is None:
                messagebox.showwarning(
                    "读不到 ID",
                    "电机没应答 0xC8 巡检帧。检查：\n"
                    "· 端口、115200 波特率、A/B 线没接反\n"
                    "· 总线上只能挂这一台电机\n"
                    "· 可以先在 ① 里看有没有正常回包")
                return
            self.mid.set(cur)          # 读回来的为准，免得界面上的 ID 跟实际不一致
            self._log("系统", "巡检：当前电机 ID = %d" % cur)
            new = self._id_dialog(cur)
            if new is None:
                self._log("系统", "已取消改 ID")
                return
            if new in (0xAA, 0xC8):
                messagebox.showwarning(
                    "这个地址要避开",
                    "%d = 0x%02X 是特殊地址（0xAA 是同步头、0xC8 是永久别名），\n"
                    "写进去会跟协议打架。换 1~169、171~199、201~254 里的任意一个。"
                    % (new, new))
                return
            if new == cur:
                self._log("系统", "ID 没变（还是 %d），不下发" % cur)
                return
            self._log("系统", "===== 改 ID：%d → %d，连发 %d 帧" % (cur, new, self.ID_SET_LEN))
            try:
                self._write_id(new)
            except Exception as e:
                messagebox.showerror("改 ID 失败", "串口写入失败：%s" % e)
                return
            time.sleep(0.15)
            got = self._read_id()
            if got == new:
                self.mid.set(new)
                self._log("系统", "改 ID 成功：%d → %d（已写进 FLASH，掉电保持）" % (cur, new))
                messagebox.showinfo(
                    "改 ID 成功",
                    "电机 ID 已改成 %d，已写进 FLASH（掉电保持）。\n"
                    "「电机 ID」也自动切成 %d 了，现在就能继续用。\n\n"
                    "注意：本次上电的「设置额度」已经用掉，想再改请先断电重上电。\n"
                    "万一哪天忘了 ID：把「电机 ID」填 200（=0xC8）走别名，照样能读能控。" % (new, new))
            else:
                self._log("错误", "改 ID 后巡检读到 %s（期望 %d）" % (got, new))
                messagebox.showwarning(
                    "ID 可能没写进去",
                    "连发了 %d 帧，但用 0xC8 巡检读回来的是 %s（期望 %d）。\n\n"
                    "常见原因：\n"
                    "· 本次上电已经写过一次 —— 额度就用掉了（写成功与否都算），断电 2 秒再上电重试\n"
                    "· 写入是**立即生效**的，不用重启；巡检还是旧 ID 就是没写进去\n"
                    "· 总线上还有别的电机在抢答\n\n"
                    "`AA AA` 不会重启电机（实测），清额度只能真断电。" % (self.ID_SET_LEN, got, new))
        finally:
            try:
                self.btn_id.state(["!disabled"])
            except Exception:
                pass

    def _id_dialog(self, cur):
        """暗色模态框：选 1~254，返回新 ID；取消返回 None"""
        dlg = tk.Toplevel(self.root)
        dlg.title("改电机 ID")
        dlg.configure(bg=C_PANEL)
        dlg.transient(self.root)
        dlg.resizable(False, False)
        say = {"id": None}

        box = tk.Frame(dlg, bg=C_PANEL, padx=26, pady=20)
        box.pack(fill="both", expand=True)
        tk.Label(box, text="把电机 ID 改成几号？", bg=C_PANEL, fg=C_TEXT,
                 font=(FONT, 12, "bold")).pack(anchor="w")

        row = tk.Frame(box, bg=C_PANEL)
        row.pack(anchor="w", pady=(16, 0))
        tk.Label(row, text="当前 ID", bg=C_PANEL, fg=C_MUTED,
                 font=(FONT, 9)).pack(side="left")
        tk.Label(row, text=str(cur), bg=C_PANEL, fg=C_ACCENT,
                 font=(FONT_MONO, 11)).pack(side="left", padx=(6, 20))
        tk.Label(row, text="新 ID", bg=C_PANEL, fg=C_MUTED,
                 font=(FONT, 9)).pack(side="left")
        var = tk.IntVar(value=cur)
        sp = tk.Spinbox(row, from_=1, to=254, width=4, textvariable=var,
                        bg=C_PANEL2, fg=C_TEXT, insertbackground=C_TEXT,
                        buttonbackground=C_LINE, relief="flat", justify="center",
                        font=(FONT_MONO, 11), highlightthickness=1,
                        highlightbackground=C_LINE, highlightcolor=C_ACCENT)
        sp.pack(side="left", padx=6)
        self._dlg_id_var = var       # 测试里要能设定值

        for i, txt in enumerate((
                "ID 1~254（避开 170 / 200），写完立即生效、掉电保持。",
                "每次上电只有一次机会 —— 想再改先断电重上电。",
                "总线上只能挂这一台电机；忘了 ID 就用 200（0xC8）别名救援。")):
            tk.Label(box, text=txt, bg=C_PANEL, fg=C_MUTED, font=(FONT, 9),
                     justify="left").pack(anchor="w", pady=(10 if i == 0 else 4, 0))

        bar = tk.Frame(box, bg=C_PANEL)
        bar.pack(anchor="e", pady=(18, 0))

        def close(val):
            say["id"] = val
            try:
                dlg.grab_release()
            except Exception:
                pass
            dlg.destroy()

        self._dlg_id_no = ttk.Button(bar, text="取消", style="TButton",
                                     command=lambda: close(None))
        self._dlg_id_no.pack(side="left", padx=(0, 10))
        self._dlg_id_yes = ttk.Button(bar, text="写入新 ID", style="Danger.TButton",
                                      command=lambda: close(int(var.get())))
        self._dlg_id_yes.pack(side="left")

        dlg.bind("<Escape>", lambda e: close(None))
        dlg.bind("<Return>", lambda e: close(int(var.get())))

        dlg.update_idletasks()
        try:
            px, py = self.root.winfo_rootx(), self.root.winfo_rooty()
            pw, ph = self.root.winfo_width(), self.root.winfo_height()
            w, h = dlg.winfo_width(), dlg.winfo_height()
            dlg.geometry("+%d+%d" % (px + max(0, (pw - w) // 2), py + max(0, (ph - h) // 3)))
        except Exception:
            pass
        sp.focus_set()
        try:
            dlg.grab_set()
        except Exception:
            pass
        self.root.wait_window(dlg)
        return say["id"]

    def _on_speed(self, v):
        self.target["speed"] = int(round(v))

    def _on_pos(self, v):
        self.target["pos"] = float(v)
        lbl = getattr(self, "lbl_pos_eff", None)
        if lbl is not None:
            d = float(v) % 360.0
            c = int(round(d * 32767.0 / 360.0)) & 0xFFFF
            lbl.configure(text="等效角度 %.1f°  →  计数 %d (0x%04X)" % (d, c, c))

    def _set_pos_silent(self, deg):
        """把位置目标同步到滑块/输入框，不触发 Tk 回调造成的递归"""
        deg = float(deg) % 360.0
        self.target["pos"] = deg
        disp = deg if deg <= 180.0 else deg - 360.0
        try:
            self.var_pos.set(disp)
        except Exception:
            pass
        h = getattr(self, "frm_pos", None)
        if h is not None and hasattr(h, "_entry"):
            h._entry.delete(0, "end")
            h._entry.insert(0, str(int(round(disp))))
        self._on_pos(deg)
        if getattr(self, "lbl_rel", None) is not None:
            self.lbl_rel.configure(text="当前绝对目标 %.1f°" % deg)

    def _rel_step(self, delta):
        """相对移动：在「上一次目标」上加减，不依赖角度读数"""
        if self._cur_mode() != 3:
            self.set_mode(3)
            self._log("系统", "相对移动 → 自动切到位置环")
        if not self.streaming.get():
            self.streaming.set(True)
        cur = float(self.target.get("pos", 0.0))
        new = (cur + float(delta)) % 360.0
        self._set_pos_silent(new)
        self._apply_frame()
        self._log("系统", "相对移动 %+g° → 绝对目标 %.1f°" % (float(delta), new))

    def _rel_go(self):
        try:
            v = float(self.sp_rel.get())
        except ValueError:
            return
        if v:
            self._rel_step(v)

    def _rel_reset(self):
        """把基准拉回到滑块当前位置（不清电机状态，只重置软件基准）"""
        self._set_pos_silent(0.0)
        self._log("系统", "基准归零 → 绝对目标 0.0°")

    def _set_accel(self, v):
        self.accel.set(int(v))
        self._hz_changed()
        self._apply_frame()

    def _on_cur(self, v):
        self.target["current"] = int(round(v))

    def _set_acc_warn(self, clamped):
        lb = getattr(self, "lbl_acc_warn", None)
        if lb is None:
            return
        if clamped:
            lb.configure(text="已把 DATA[6] 夹到 10 再下发（您设的值会让固件自激）",
                         foreground="#D9534F")
        else:
            lb.configure(text="位置环实测上限 = 10：20 开始抖，50 以上直接自激\n"
                              "（200 时摆幅 25°~115°，与下发频率无关，是 DATA[6] 本身的问题）",
                         foreground="#B08A4A")

    def _cur_mode(self):
        try:
            return int(float(self.mode.get()))
        except Exception:
            return 2

    def set_mode(self, mode, silent=False):
        """切模式：该帧只发一次"""
        fr = frame_mode(self.mid.get(), mode)
        if self.connected:
            self.link.send_once(fr)
        self.mode.set(str(mode))
        self.lbl_mode.configure(text="固件当前模式：%s" %
                                {1: "电流环", 2: "速度环", 3: "位置环"}.get(mode, "?"))
        for mv, b in self.btn_modes.items():
            b.configure(style="Accent.TButton" if mv == mode else "TButton")
        try:
            self.sp_accel.configure(to=(10 if mode == 3 else 255))
        except Exception:
            pass
        if not silent:
            self._log("系统", "切模式 → " + {1: "电流环", 2: "速度环", 3: "位置环"}.get(mode, "?"))
        self._apply_frame()

    def _apply_frame(self):
        """根据当前模式 + 目标值，生成要循环下发的帧"""
        self._hz_changed()          # 关键：不管从哪条路径改了 DATA[6]，都要同步限速
        if not self.connected or not self.streaming.get():
            self.link.set_frame(None)
            if self.lbl_frame is not None:
                self.lbl_frame.configure(text="当前帧：未下发")
            return
        m = self._cur_mode()
        acc = self.accel.get()
        clamped = False
        if m == 3 and acc > 10:          # 实测 >=50 必自激，20 已开始抖，10 最稳
            acc = 10
            clamped = True
        self._set_acc_warn(clamped)
        if m == 2:
            fr = frame_speed(self.mid.get(), self.target["speed"], acc)
        elif m == 3:
            fr = frame_pos(self.mid.get(), self.target["pos"], acc)
        else:
            fr = frame_current(self.mid.get(), self.target["current"])
        self.link.set_frame(fr)
        if self.lbl_frame is not None:
            self.lbl_frame.configure(text="当前帧：%s  ×%.0f Hz" % (hexs(fr), self._eff_hz()))

    def do_brake(self):
        if not self.connected:
            return
        self.streaming.set(False)
        self.link.set_frame(None)
        self.link.send_once(frame_brake(self.mid.get()))
        self._log("系统", "已刹车")

    def do_stop(self):
        if not self.connected:
            return
        self.streaming.set(False)
        self.link.set_frame(None)
        self.link.send_once(frame_speed(self.mid.get(), 0))
        for _ in range(3):
            self.link.send_once(frame_speed(self.mid.get(), 0))
            time.sleep(0.03)
        self._log("系统", "已发 0 速")

    def do_query(self):
        if not self.connected:
            return
        self.link.send_once(frame_query(self.mid.get()))

    # ------------------------------------------------------------ 一键烧录
    def _confirm_flash(self, label, size, digest, port, external=False):
        """烧录前二次确认：必须用鼠标点「确认烧录」，回车/Esc 一律当取消"""
        dlg = tk.Toplevel(self.root)
        dlg.title("确认烧录")
        dlg.configure(bg=C_PANEL)
        dlg.transient(self.root)
        dlg.resizable(False, False)
        dlg.attributes("-topmost", True)
        say = {"ok": False}

        box = tk.Frame(dlg, bg=C_PANEL, padx=24, pady=20)
        box.pack(fill="both", expand=True)
        tk.Label(box, text="确实要把固件刷进这台电机吗？", bg=C_PANEL, fg=C_TEXT,
                 font=(FONT, 14, "bold")).grid(row=0, column=0, columnspan=2,
                                               sticky="w", pady=(0, 14))

        rows = [("串口", (port or "—") + "（已连接）"),
                ("固件", label),
                ("大小", "%d 字节 / %d 包" % (size, (size + IAP_PKT - 1) // IAP_PKT)),
                ("校验", digest[:16] + "…"),
                ("来源", "外部文件" if external else "上位机内嵌")]
        for i, (k, v) in enumerate(rows, start=1):
            tk.Label(box, text=k, bg=C_PANEL, fg=C_MUTED, font=(FONT, 9),
                     anchor="e").grid(row=i, column=0, sticky="e", padx=(0, 12), pady=2)
            tk.Label(box, text=v, bg=C_PANEL, fg=C_TEXT, font=(FONT_MONO, 10),
                     anchor="w").grid(row=i, column=1, sticky="w", pady=2)

        tk.Label(box, text="确认后会立刻覆盖电机里的固件。刷写途中别断电、别关窗口。",
                 bg=C_PANEL, fg=C_ERR, font=(FONT, 9), justify="left").grid(
                     row=len(rows) + 1, column=0, columnspan=2, sticky="w", pady=(16, 16))

        bar = tk.Frame(box, bg=C_PANEL)
        bar.grid(row=len(rows) + 2, column=0, columnspan=2, sticky="e")

        def close(yes):
            say["ok"] = yes
            try:
                dlg.grab_release()
            except Exception:
                pass
            dlg.destroy()

        self._dlg_flash_no = ttk.Button(bar, text="取消", style="TButton",
                                        command=lambda: close(False))
        self._dlg_flash_no.pack(side="left", padx=(0, 10))
        self._dlg_flash_yes = ttk.Button(bar, text="确认烧录", style="Danger.TButton",
                                         command=lambda: close(True))
        self._dlg_flash_yes.pack(side="left")

        dlg.bind("<Escape>", lambda e: close(False))
        dlg.bind("<Return>", lambda e: close(False))   # 回车不给过，防手滑
        dlg.protocol("WM_DELETE_WINDOW", lambda: close(False))

        dlg.update_idletasks()
        try:
            px, py = self.root.winfo_rootx(), self.root.winfo_rooty()
            pw, ph = self.root.winfo_width(), self.root.winfo_height()
            w, h = dlg.winfo_width(), dlg.winfo_height()
            dlg.geometry("+%d+%d" % (px + max(0, (pw - w) // 2), py + max(0, (ph - h) // 3)))
        except Exception:
            pass
        self._dlg_flash_no.focus_set()
        try:
            dlg.grab_set()
        except Exception:
            pass
        self.root.wait_window(dlg)
        return say["ok"]

    def _fw_payload(self, path=None):
        """返回 (字节, 显示名, sha256)：path 为空就取内嵌固件"""
        if path:
            data = open(path, "rb").read()
            return data, os.path.basename(path), hashlib.sha256(data).hexdigest()
        import m6_fwdata as fw
        meta = fw.info()
        return fw.image(), meta["file"], meta["sha256"]

    def _flash_btn_text(self):
        """顶栏烧录键上带出目标口，免得「不知道要刷的是哪个口」"""
        port = getattr(self.link, "port", None) if self.connected else None
        return "⚡ 一键烧录  " + port if port else "⚡ 一键烧录"

    def _need_port(self, action="烧录"):
        """没连串口就不让动手：绝不自动挑口、自动连接，避免刷错/改错设备"""
        cur = self.cb_port.get() or "未选择"
        messagebox.showinfo(
            "先连接串口",
            "还没连电机。\n\n"
            "请先在 ① 串口连接 里选好端口（现在选的是 %s），点「连接」，\n"
            "看到转速/故障有读数（说明确实是这台电机）后，再回来%s。\n\n"
            "程序不会替你自动挑串口，也不会自动连接去做这件事。"
            % (cur, "按「⚡ 一键烧录」" if action == "烧录" else "点「改 ID」"))
        try:
            self.cb_port.focus_set()
        except Exception:
            pass

    def do_flash(self, path=None):
        """顶栏「⚡ 一键烧录」：左键 = 内嵌固件直接烧；path 非空 = 烧外部 .bin"""
        if self.flashing:
            return
        if not self.connected:            # 必须先自己连好、确认是这台电机
            self._need_port()
            return
        try:
            data, label, digest = self._fw_payload(path)
        except Exception as e:
            messagebox.showerror(
                "读取固件失败",
                "%s\n\n内嵌固件放在 02_上位机\\m6_fwdata.py（用 03_工具脚本\\生成固件包.py 生成）；\n"
                "也可以右键烧录键，改烧 04_固件 里的外部 .bin。" % e)
            return
        # 二次确认：点了按钮不算数，还要在弹窗里再点一次「确认烧录」
        if not self._confirm_flash(label, len(data), digest, self.link.port,
                                   external=bool(path)):
            self._log("系统", "已取消烧录（固件没动）")
            return

        # ① 先停稳：停循环下发 + 0 速 + 刹车（烧录期间电机不能再被驱动帧打断）
        self.flashing = True
        self.btn_flash.state(["disabled"])
        self.streaming.set(False)
        self.link.set_frame(None)
        try:
            self.link.send_once(frame_speed(self.mid.get(), 0))
            self.link.send_once(frame_brake(self.mid.get()))
            time.sleep(0.05)
        except Exception:
            pass
        self.lbl_flash.configure(text="准备烧录…", fg=C_ACCENT)
        self._log("系统", "===== 开始烧录 %s（%d 字节 / %d 包, sha256 %s…）"
                  % (label, len(data), Iap.packets(data), digest[:12]))

        # ② 让出串口句柄（不关端口 → 电机不掉电、不用断电重启），交给烧录线程
        self.link.pause()
        threading.Thread(target=self._flash_worker, args=(data, label, digest),
                         daemon=True).start()

    def _flash_pick_file(self, _e=None):
        """右键烧录键：临时改烧一个外部 .bin"""
        if self.flashing:
            return
        d = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                                         "04_固件"))
        p = filedialog.askopenfilename(
            title="选择要烧录的固件（.bin）",
            initialdir=d if os.path.isdir(d) else os.getcwd(),
            filetypes=[("固件镜像", "*.bin"), ("所有文件", "*.*")])
        if p:
            self.do_flash(path=p)

    def _flash_worker(self, data, label, digest):
        """烧录线程：只碰 Link.ser，所有 UI 更新都丢队列给 tick()"""
        q = self.flash_q
        try:
            iap = Iap(self.link.ser,
                      log=lambda m: q.put(("log", m)),
                      prog=lambda done, total: q.put(("prog", done, total)))
            info = iap.run(data)
            q.put(("ok", label, len(data), digest, info))
        except Exception as e:
            q.put(("fail", str(e)))
        finally:
            try:
                self.link.resume()
            except Exception:
                pass

    def _flash_finish(self, ok, label="", size=0, digest="", info=None, err=""):
        self.flashing = False
        self.btn_flash.state(["!disabled"])
        self.btn_flash.configure(text=self._flash_btn_text())
        if ok:
            el = float((info or {}).get("elapsed", 0.0))
            self.lbl_flash.configure(text="烧录完成 ✓", fg=C_OK)
            self._log("系统", "===== 烧录完成 %s（%d 字节, %.1f s）" % (label, size, el))
            tail = (info or {}).get("tail") or b""
            if tail:
                self._log("收", hexs(tail))
            try:
                self.link.send_once(frame_query(self.mid.get()))   # 只查询，不自动驱动
            except Exception:
                pass
            self._flash_timer = self.root.after(5000, lambda: self.lbl_flash.configure(text=""))
            messagebox.showinfo(
                "烧录完成",
                "已烧录 %s\n%d 字节，用时 %.1f s。\n\n"
                "电机已自动重启进新固件，串口一直连着。\n"
                "下发已暂停：确认没问题后再勾「持续下发」。" % (label, size, el))
        else:
            self.lbl_flash.configure(text="烧录失败", fg=C_ERR)
            self._log("错误", "烧录失败：" + err.replace("\n", " / "))
            self._flash_timer = self.root.after(8000, lambda: self.lbl_flash.configure(text=""))
            messagebox.showerror("烧录失败", err)

    # ------------------------------------------------------------ 主循环
    def tick(self):
        # 烧录进度 / 结果（烧录线程只往队列里塞消息）
        try:
            while True:
                ev = self.flash_q.get_nowait()
                kind = ev[0]
                if kind == "log":
                    self._log("系统", ev[1])
                elif kind == "prog":
                    self.lbl_flash.configure(text="烧录中 %d/%d" % (ev[1], ev[2]), fg=C_ACCENT)
                elif kind == "ok":
                    self._flash_finish(True, ev[1], ev[2], ev[3], ev[4])
                elif kind == "fail":
                    self._flash_finish(False, err=ev[1])
        except queue.Empty:
            pass

        # 日志 / 连接状态
        try:
            while True:
                tag, msg = self.link.events.get_nowait()
                self._log(tag, msg)
                if tag == "错误":
                    self.disconnect()
        except queue.Empty:
            pass

        # 回包
        got = 0
        try:
            while True:
                rep = self.link.replies.get_nowait()
                got += 1
                self.last.update(rep)
                self.t_hist.append(time.time())
                self.rpm_hist.append(rep["rpm"])
                self.ma_hist.append(rep["ma"])
        except queue.Empty:
            pass

        if got:
            L = self.last
            self.stat_labels["rpm"].configure(text="%+d" % L["rpm"])
            self.stat_labels["ma"].configure(text="%+.2f" % L["ma"])
            deg = L.get("show_deg")
            if deg is not None:
                if deg > 359.95:
                    deg = 0.0
                self.stat_labels["deg"].configure(text="%.2f" % deg)
            self.stat_labels["fault"].configure(
                text=fault_text(L["fault"]),
                fg=C_OK if L["fault"] == 0 else C_ERR)
            self.lbl_mode.configure(text="固件当前模式：%s" %
                                    {1: "电流环", 2: "速度环", 3: "位置环"}.get(L["mode"], "?"))

        # 曲线重绘（限流 6 Hz）
        now = time.time()
        if got and now - self.last_plot > 0.05 and len(self.t_hist) > 1:
            self.last_plot = now
            self._draw_plot()

        self.lbl_stat.configure(
            text="RX %d 帧   TX %d 帧   队列 %d" %
                 (self.link.rx_count, self.link.tx_count, len(self.t_hist)))
        self._tick_id = self.root.after(50, self.tick)

    # ------------------------------------------------------------ 曲线
    def _draw_plot(self):
        cv = self.cv
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 90 or h < 90 or len(self.t_hist) < 2:
            return
        cv.delete("all")
        tmax = self.t_hist[-1]
        i0 = 0
        for i in range(len(self.t_hist) - 1, -1, -1):
            if tmax - self.t_hist[i] > self.plot_window:
                i0 = i + 1
                break
        rpm = list(self.rpm_hist)[i0:]
        ma = list(self.ma_hist)[i0:]
        if len(rpm) < 2:
            return
        pl, pr, pt, pb, gap = 58, 12, 10, 8, 18
        avail = h - pt - pb - gap
        h1 = int(avail * 0.55)
        h2 = avail - h1
        self._panel(pl, pr, pt, pt + h1, w, rpm, C_ACCENT, "转速 rpm", 30, "%+d")
        y2 = pt + h1 + gap
        self._panel(pl, pr, y2, y2 + h2, w, ma, C_BLUE, "电流 mA", 300, "%+.0f")
        cv.create_text(w - pr, h - 2, text="窗口 %.0f s / %d 点" % (self.plot_window, len(rpm)),
                       anchor="se", fill=C_MUTED, font=(FONT_MONO, 7))

    def _panel(self, pl, pr, y0, y1, w, data, color, title, min_abs, fmt):
        cv = self.cv
        hh = y1 - y0
        if hh < 24 or not data:
            return
        peak = max(min_abs, max(abs(v) for v in data))
        for frac in (0.0, 0.5, 1.0):
            y = y0 + hh * frac
            cv.create_line(pl, y, w - pr, y, fill=C_LINE)
            cv.create_text(pl - 6, y, text=fmt % (peak * (1 - 2 * frac)),
                           anchor="e", fill=C_MUTED, font=(FONT_MONO, 7))
        n = len(data)
        span = max(1, n - 1)
        pts = []
        for i, v in enumerate(data):
            pts.append(pl + (w - pl - pr) * i / span)
            pts.append(y0 + hh * (0.5 - 0.5 * v / peak))
        if len(pts) >= 4:
            cv.create_line(*pts, fill=color, width=1.5)
        cv.create_text(pl + 4, y0 + 1, text=title, anchor="nw",
                       fill=C_MUTED, font=(FONT, 8))

    def on_close(self):
        if self.flashing:
            messagebox.showwarning("正在烧录", "固件还在写，等进度走完再关窗口。\n"
                                               "中途关掉会让电机停在 bootloader（再刷一次即可恢复）。")
            return
        try:
            self.disconnect()
        finally:
            for attr in ("_tick_id", "_flash_timer"):
                tid = getattr(self, attr, None)
                if tid:
                    try:
                        self.root.after_cancel(tid)
                    except Exception:
                        pass
            self.root.destroy()


def main():
    try:
        root = tk.Tk()
        App(root)
        root.mainloop()
    except Exception:
        import traceback
        _fatal(traceback.format_exc())
        raise


if __name__ == "__main__":
    main()
