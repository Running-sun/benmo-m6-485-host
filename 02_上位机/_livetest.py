# -*- coding: utf-8 -*-
import importlib.util, time, sys, queue
p = r"F:\Deep Seek Work\本末M6_上位机\02_上位机\m6_host.py"
spec = importlib.util.spec_from_file_location("m6host", p)
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

lk = m.Link()
try:
    lk.open("COM3", 115200)
except Exception as e:
    print("无法打开串口:", e); sys.exit(2)

def drain():
    out = []
    while True:
        try: out.append(lk.replies.get_nowait())
        except queue.Empty: break
    return out

print("切速度环帧:", m.hexs(m.frame_mode(1, 2)))
lk.set_hz(20)
lk.send_once(m.frame_mode(1, 2)); time.sleep(0.3)
drain()

allf = []
for rpm in (60, 120, -60):
    lk.set_frame(m.frame_speed(1, rpm))
    time.sleep(1.5)
    got = drain(); allf += got
    r = got[-1] if got else None
    print("目标 %+4d rpm -> " % rpm,
          ("实测 %+4d rpm | %7.1f mA | mode=%d | temp=%d | fault=0x%02X"
           % (r["rpm"], r["ma"], r["mode"], r["temp"], r["fault"])) if r else "无回包")

lk.set_frame(None)
for _ in range(3):
    lk.send_once(m.frame_speed(1, 0)); time.sleep(0.03)
time.sleep(0.5)
got = drain(); allf += got
r = got[-1] if got else None
print("停止后:", ("%+d rpm" % r["rpm"]) if r else "无回包", "| 本轮回包 %d 帧" % len(allf))
lk.close()
print("OK")