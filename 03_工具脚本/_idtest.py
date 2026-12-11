# -*- coding: utf-8 -*-
"""
改 ID 全链路测试：假电机 + 真界面（不连硬件）
============================================
    python 03_工具脚本/_idtest.py
"""
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HOST_DIR = os.path.join(ROOT, "02_上位机")
sys.path.insert(0, HERE)
sys.path.insert(0, HOST_DIR)

import tkinter as tk

from _flashtest import load_host, crc8                 # noqa: E402

m = load_host()

ok = True


def chk(name, cond, extra=""):
    global ok
    print(("  OK  " if cond else "  FAIL") + "  " + name + (("  " + extra) if extra else ""))
    ok = ok and bool(cond)


class IdMotor:
    """假电机：认地址、回状态帧；AA 55 53 连收 5 帧才改地址"""

    def __init__(self, addr=1):
        self.addr = addr
        self.rx = bytearray()
        self.lock = threading.RLock()      # write() 里回包会重入，必须可重入
        self.writes = 0
        self.id_writes = 0
        self.id_burst = 0
        self.write_timeout = 0.02
        self.read_to = 0.02

    # ---- 串口接口
    def reset_input_buffer(self):
        with self.lock:
            self.rx.clear()

    def flush(self):
        pass

    def close(self):
        pass

    def write(self, data):
        d = bytes(data)
        with self.lock:
            self.writes += 1
            if d.startswith(b"\xAA\x55\x53"):
                self.id_writes += 1
                self._on_id_frame(d[3])
            else:
                for i in range(0, len(d) - 9, 10):
                    fr = d[i:i + 10]
                    if crc8(fr[:9]) == fr[9]:
                        self._on_frame(fr)
            return len(d)

    def read(self, n=1):
        with self.lock:
            if self.rx:
                k = min(n, len(self.rx))
                out = bytes(self.rx[:k])
                del self.rx[:k]
                return out
        time.sleep(0.002)
        return b""

    # ---- 协议
    def _send(self, frame):
        with self.lock:
            self.rx += frame

    def _on_id_frame(self, new_id):
        self.id_burst += 1
        if self.id_burst >= 5:
            self.addr = new_id
            self.id_burst = 0

    def _on_frame(self, fr):
        if fr[0] in (self.addr, 0xC8):
            resp = bytes([self.addr, 0x02, 0x00, 0x26, 0x00, 0x00, 0x02, 0x12, 0x00])
            self._send(resp + bytes([crc8(resp)]))


def make_app(dev, connected=True):
    root = tk.Tk()
    root.withdraw()
    app = m.App(root)
    root.update()
    app.cb_port.delete(0, "end")
    app.cb_port.insert(0, "COM-FAKE")
    if connected:
        app.link.ser = dev
        app.link.port = "COM-FAKE"
        app.connected = True
        app.lbl_link.configure(text="● 已连接 FAKE", fg=m.C_OK)
        app.btn_conn.configure(text="断开")
        app.btn_flash.configure(text=app._flash_btn_text())
    return root, app


def press(root, app, which="yes", value=None, delay=0.3, tries=60):
    """对话框是模态的（wait_window），得挂定时器去点；按钮还没建好就再等一轮"""
    def fire(t=0):
        btn = getattr(app, "_dlg_id_yes" if which == "yes" else "_dlg_id_no", None)
        try:
            alive = btn is not None and btn.winfo_exists()
        except Exception:
            alive = False
        if alive:
            if value is not None:
                app._dlg_id_var.set(value)
            btn.invoke()
        elif t < tries:
            root.after(50, lambda: fire(t + 1))
    root.after(int(delay * 1000), fire)


def main():
    global ok
    dialogs = []
    m.messagebox.showinfo = lambda *a, **k: dialogs.append(("info",) + a)
    m.messagebox.showerror = lambda *a, **k: dialogs.append(("error",) + a)
    m.messagebox.showwarning = lambda *a, **k: dialogs.append(("warn",) + a)

    print("== 1. 巡检读回当前 ID ==")
    dev = IdMotor(1)
    root, app = make_app(dev)
    r = app._read_id()
    chk("0xC8 别名巡检读回 1", r == 1, "got=%r" % (r,))
    chk("读 ID 没改地址", dev.addr == 1 and dev.id_writes == 0)

    print("== 2. 改 ID：1 → 3（真弹窗点「写入」）==")
    dialogs.clear()
    press(root, app, "yes", 3)
    t0 = time.time()
    app.do_change_id()
    chk("连发恰好 5 帧", dev.id_writes == 5, "%d 帧 / %.2fs" % (dev.id_writes, time.time() - t0))
    chk("电机地址已变 3", dev.addr == 3, "addr=%r" % (dev.addr,))
    chk("界面 ID 跟着变", app.mid.get() == 3, "mid=%r" % (app.mid.get(),))
    chk("复核读回 3", app._read_id() == 3)
    chk("日志有「改 ID 成功」", "改 ID 成功" in app.log.get("1.0", "end"))
    chk("弹了成功提示", any(d[0] == "info" and "成功" in str(d) for d in dialogs),
        str([d[:2] for d in dialogs]))
    chk("按钮已解锁", "disabled" not in app.btn_id.state())
    app.on_close()

    print("== 3. 取消 ==")
    dialogs.clear()
    dev = IdMotor(1)
    root, app = make_app(dev)
    press(root, app, "no")
    app.do_change_id()
    chk("取消后一帧没发", dev.id_writes == 0 and dev.addr == 1)
    chk("日志有「已取消」", "已取消改 ID" in app.log.get("1.0", "end"))
    app.on_close()

    print("== 4. 新 ID 跟旧的一样 → 不下发 ==")
    dialogs.clear()
    dev = IdMotor(2)
    root, app = make_app(dev)
    press(root, app, "yes", 2)
    app.do_change_id()
    chk("同 ID 不发帧", dev.id_writes == 0, "仍 %d 帧" % dev.id_writes)
    chk("日志有「ID 没变」", "ID 没变" in app.log.get("1.0", "end"))
    app.on_close()

    print("== 5. 没连串口 → 不许改，也不许偷偷连 ==")
    dialogs.clear()
    called = []
    root, app = make_app(None, connected=False)
    app.connect = lambda *a, **k: called.append(1)
    app.do_change_id()
    chk("没自动去连串口", not called, "connect() 被调 %d 次" % len(called))
    chk("弹了「先连接串口」", any(d[0] == "info" and "先连接串口" in str(d[1]) for d in dialogs),
        str([d[:2] for d in dialogs]))
    chk("提示语按动作切换", any("点「改 ID」" in str(d) for d in dialogs), str(dialogs))
    app.on_close()

    print("== 6. 5 帧规则（4 帧不该生效）==")
    dev = IdMotor(1)
    root, app = make_app(dev)
    fr = bytes([0xAA, 0x55, 0x53, 4] + [0] * 6)
    for _ in range(4):
        dev.write(fr)
    chk("只发 4 帧：地址不变", dev.addr == 1, "addr=%r" % (dev.addr,))
    dev.write(fr)
    chk("第 5 帧到：地址变 4", dev.addr == 4)
    app.on_close()

    print("== 7. 写 ID 帧格式 ==")
    dev = IdMotor(1)
    root, app = make_app(dev)
    app._write_id(3)
    chk("帧 = AA 55 53 03 00×6、无 CRC，恰好 5 帧", dev.addr == 3 and dev.writes == 5,
        "%d 帧" % dev.writes)
    app.on_close()

    print("== 8. 超过 4 的 ID 也能改（1 → 7）==")
    dialogs.clear()
    dev = IdMotor(1)
    root, app = make_app(dev)
    press(root, app, "yes", 7)
    app.do_change_id()
    chk("7 号写入成功", dev.addr == 7 and app.mid.get() == 7, "addr=%r mid=%r" % (dev.addr, app.mid.get()))
    chk("复核读回 7", app._read_id() == 7)
    app.on_close()

    print("== 9. 巡检能读出大号 ID（100）==")
    dev = IdMotor(100)
    root, app = make_app(dev)
    chk("读回 100", app._read_id() == 100)
    app.on_close()

    print("== 10. 特殊地址 170 / 200 必须挡掉 ==")
    for bad in (170, 200):
        dialogs.clear()
        dev = IdMotor(1)
        root, app = make_app(dev)
        press(root, app, "yes", bad)
        app.do_change_id()
        chk("%d 被拦下、一帧没发" % bad,
            dev.id_writes == 0 and any("这个地址要避开" in str(d) for d in dialogs),
            str([d[:2] for d in dialogs]))
        app.on_close()

    print("")
    print("全部通过" if ok else "有失败项")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
