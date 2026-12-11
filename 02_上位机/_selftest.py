# -*- coding: utf-8 -*-
import sys, importlib.util, time
p = r"F:\Deep Seek Work\本末M6_上位机\02_上位机\m6_host.py"
spec = importlib.util.spec_from_file_location("m6host", p)
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

ok = True
def chk(n, c):
    global ok
    print(("  OK  " if c else "  FAIL") + "  " + n); ok = ok and c

# 用协议函数造一帧合法回包：id=1 mode=2 cur=9 spd=100 temp=24 deg=64 fault=0
body = bytes([0x01, 0x02, 0x00, 0x09, 0x00, 0x64, 24, 64, 0x00])
good = body + bytes([m.crc8(body)])
rep, used = m.parse_reply(good)
chk("合法帧解析 rpm=100", rep and rep["rpm"] == 100)
chk("deg=90", rep and abs(rep["deg"] - 90.0) < 0.01)
chk("ma≈2.196", rep and abs(rep["ma"] - 9*8000.0/32767.0) < 0.01)
chk("mode=2 temp=24", rep and rep["mode"] == 2 and rep["temp"] == 24)
chk("消耗 10 字节", used == 10)

pre = bytes([0xAA, 0x55, 0xFF]) + good
rep2, used2 = m.parse_reply(pre)
chk("跳过启动播报", rep2 and rep2["rpm"] == 100 and used2 == 13)
rep3, d3 = m.parse_reply(b"\x00" * 20)
chk("全零不误判", rep3 is None and d3 >= 1)

print("== GUI ==")
import tkinter as tk
root = tk.Tk(); root.withdraw()
app = m.App(root)
root.update_idletasks(); root.update()
for i in range(80):
    app.t_hist.append(time.time() + i*0.02)
    app.rpm_hist.append(int(100*__import__("math").sin(i/8.0)))
    app.ma_hist.append(120.0)
app._draw_plot(); root.update()
chk("窗口尺寸 = %dx%d" % (root.winfo_reqwidth(), root.winfo_reqheight()), True)
app.set_mode(2, silent=True)
root.update()
chk("set_mode 不炸", app.mode.get() == "2")
root.destroy()

print("\n结果:", "全部通过" if ok else "有失败")
sys.exit(0 if ok else 1)