#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
本末 M6 定制电机（M0601C 固件）485 控制工具 —— 已实测可用

关键点：驱动指令必须「周期重复下发」才会持续出力（约 200ms 无指令即自动刹车）。
本工具内部用后台线程以 50Hz 持续重发同一帧，主线程 20Hz 查询状态并打印。

用法：
    python m6.py query                      # 只读状态
    python m6.py speed 100  --sec 5         # 速度环 100rpm 跑 5 秒
    python m6.py speed -50  --sec 5         # 反转
    python m6.py pos 90     --sec 3         # 位置环到 90 度
    python m6.py torque 0.5 --sec 2         # 电流环 0.5A
    python m6.py stop                       # 停车（刹车）
    可选：--port COM3  --hz 50
"""
import sys, time, struct, threading, argparse

try:
    import serial
except ImportError:
    sys.exit("缺少 pyserial：pip install pyserial")

ID_DEFAULT = 1
CURRENT_LSB_A = 8.0 / 32767.0      # 电流环：-32768..32767 ↔ -8A..8A
POS_LSB_DEG = 360.0 / 32767.0      # 位置环：0..32767 ↔ 0..360°


def crc8(data):
    """CRC-8/MAXIM：poly 0x31(reflected 0x8C)，init 0x00，无反转，无 xorout"""
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = ((c >> 1) ^ 0x8C) if (c & 1) else (c >> 1)
    return c


def frame(addr, head9):
    """head9 = [addr, op, d2..d8]，自动补 CRC → 10 字节"""
    f = bytearray(head9)
    f.append(crc8(f))
    return bytes(f)


def f_drive(addr, val16, accel=0, brake=0):
    """0x64 驱动指令：D2/D3 = 给定值(大端)，D6 = 加速，D7 = 刹车(0xFF)"""
    return frame(addr, [addr, 0x64,
                        (val16 >> 8) & 0xFF, val16 & 0xFF, 0, 0,
                        accel & 0xFF, brake & 0xFF, 0])


def f_mode(addr, mode):
    """0xA0 切模式：最后一字节 = 1 电流 / 2 速度 / 3 位置（这一帧无 CRC）"""
    return bytes([addr, 0xA0, 0, 0, 0, 0, 0, 0, 0, mode & 0xFF])


def f_query(addr):
    """0x74 查询：回 10 字节状态"""
    return frame(addr, [addr, 0x74, 0, 0, 0, 0, 0, 0, 0])


def parse(b):
    if len(b) < 10 or crc8(bytes(b[:9])) != b[9]:
        return None
    return dict(mode=b[1],
                i=struct.unpack(">h", bytes(b[2:4]))[0],
                rpm=struct.unpack(">h", bytes(b[4:6]))[0],
                temp=b[6], ang8=b[7], fault=b[8])


class Streamer(threading.Thread):
    """后台按固定频率重发同一帧；可随时换帧。"""
    def __init__(self, ser, hz):
        super().__init__(daemon=True)
        self.ser, self.period, self.payload, self.alive = ser, 1.0 / hz, None, True
        self.lock = threading.Lock()

    def set(self, payload):
        with self.lock:
            self.payload = payload

    def run(self):
        while self.alive:
            with self.lock:
                p = self.payload
            if p:
                try:
                    self.ser.write(p)
                except Exception:
                    pass
            time.sleep(self.period)

    def stop(self):
        self.alive = False


def collect(ser, streamer, cmd, sec, quiet=False):
    t0 = time.time()
    last = None
    while time.time() - t0 < sec:
        if cmd is not None:
            streamer.set(cmd)
        ser.write(f_query(ID_DEFAULT))
        time.sleep(0.03)
        n = ser.in_waiting
        if n >= 10:
            buf = ser.read(n)
            for k in range(0, len(buf) - 9):
                d = parse(buf[k:k + 10])
                if d and buf[k] == ID_DEFAULT and d["mode"] in (1, 2, 3):
                    last = d
                    if not quiet:
                        print("  t=%4.1fs  mode=%d  %+5d rpm  %+7.2f A  %3dC  ang8=%3d(%.0f°)  fault=0x%02X"
                              % (time.time() - t0, d["mode"], d["rpm"],
                                 d["i"] * CURRENT_LSB_A, d["temp"],
                                 d["ang8"], d["ang8"] * POS_LSB_DEG, d["fault"]))
                    break
    return last


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["query", "speed", "pos", "torque", "stop"])
    ap.add_argument("value", nargs="?", type=float, default=None)
    ap.add_argument("--port", default="COM3")
    ap.add_argument("--sec", type=float, default=5.0)
    ap.add_argument("--hz", type=float, default=50.0, help="指令重发频率，低于 5Hz 会掉速")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    ser = serial.Serial(a.port, 115200, timeout=0.1)
    time.sleep(0.3)
    st = Streamer(ser, a.hz)
    st.start()
    try:
        if a.action == "query":
            collect(ser, st, None, 0.5, a.quiet)
            return

        if a.action == "stop":
            st.set(f_drive(ID_DEFAULT, 0, 0, 0xFF))   # 刹车
            time.sleep(0.5)
            st.set(f_drive(ID_DEFAULT, 0))
            collect(ser, st, None, 0.3, a.quiet)
            return

        if a.action == "speed":
            mode, val = 2, int(round(a.value))
        elif a.action == "pos":
            mode, val = 3, int(round(a.value / POS_LSB_DEG)) & 0xFFFF
        else:                                          # torque
            mode, val = 1, int(round(a.value / CURRENT_LSB_A)) & 0xFFFF

        ser.write(f_mode(ID_DEFAULT, mode)); ser.flush()
        time.sleep(0.2)
        cmd = f_drive(ID_DEFAULT, val)
        if not a.quiet:
            print("切到模式 %d，目标值 %d，持续 %.1fs（%.0fHz 重发）" % (mode, val, a.sec, a.hz))
        last = collect(ser, st, cmd, a.sec, a.quiet)
        if last and not a.quiet:
            print("结束：%+d rpm，%+.2f A" % (last["rpm"], last["i"] * CURRENT_LSB_A))
    finally:
        try:
            st.set(f_drive(ID_DEFAULT, 0))
            time.sleep(0.15)
        except Exception:
            pass
        st.stop()
        ser.close()


if __name__ == "__main__":
    main()
