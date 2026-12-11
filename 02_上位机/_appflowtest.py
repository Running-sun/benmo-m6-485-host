# -*- coding: utf-8 -*-
import importlib.util, time, tkinter as tk, traceback
p = r"F:\Deep Seek Work\本末M6_上位机\02_上位机\m6_host.py"
spec = importlib.util.spec_from_file_location("m6host", p)
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

ok = True
def chk(n, c):
    global ok
    print(("  OK  " if c else "  FAIL") + "  " + n); ok = ok and c

root = tk.Tk(); root.withdraw()
app = m.App(root)
root.update()

t0 = time.time()
app.cb_port.set("COM3")
app.connect()
root.update()
chk("connect() 耗时 %.2fs，connected=%s" % (time.time()-t0, app.connected), app.connected)
chk("连接后自动切到速度环", app.mode.get() == "2")
chk("当前帧标签已刷新", app.lbl_frame is not None and "当前帧" in app.lbl_frame.cget("text"))

app._on_speed(80.0)
root.update()
chk("设 80rpm 后 frame 非空", app.link.tx_frame is not None and app.link.tx_frame[1] == 0x64)

app.set_mode(3, silent=True); root.update()
chk("切位置环", app.mode.get() == "3" and app.link.tx_frame[1] == 0x64)
app.set_mode(1, silent=True); root.update()
chk("切电流环", app.mode.get() == "1")

app.do_query(); root.update()
app.do_brake(); root.update()
chk("刹车后停止下发", app.link.tx_frame is None)
app.streaming.set(True); app.set_mode(2, silent=True); root.update()
app.do_stop(); root.update()
chk("急停后 tx_frame 为空", app.link.tx_frame is None)

t1 = time.time()
app.disconnect(); root.update()
chk("disconnect() 耗时 %.2fs，connected=%s" % (time.time()-t1, app.connected), not app.connected)
chk("断开后串口已释放", app.link.ser is None)

# 再连一次，确认可重入
app.connect(); root.update()
chk("二次连接 OK", app.connected)
app.disconnect(); root.update()
root.destroy()

print("\n结果:", "全部通过" if ok else "有失败")
raise SystemExit(0 if ok else 1)