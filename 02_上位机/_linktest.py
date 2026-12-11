# -*- coding: utf-8 -*-
import importlib.util, time, threading, queue
p = r"F:\Deep Seek Work\本末M6_上位机\02_上位机\m6_host.py"
spec = importlib.util.spec_from_file_location("m6host", p)
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

ok = True
def chk(n, c):
    global ok
    print(("  OK  " if c else "  FAIL") + "  " + n); ok = ok and c

body = bytes([0x01, 0x02, 0x00, 0x00, 0x00, 50, 25, 0x00, 0x00])
REPLY = body + bytes([m.crc8(body)])

class FakeSer:
    def __init__(self): self.writes = []
    def write(self, b): self.writes.append(bytes(b)); return len(b)
    def read(self, n):
        time.sleep(0.02)
        return REPLY if len(self.writes) % 2 == 1 else b""
    def close(self): pass

lk = m.Link(); lk.ser = FakeSer(); lk.run_evt.set()
lk.th = threading.Thread(target=lk._loop, daemon=True); lk.th.start()
lk.set_hz(20); lk.set_frame(m.frame_speed(1, 50))
time.sleep(0.52)
lk.set_frame(None)
time.sleep(0.15)
lk.run_evt.clear(); lk.th.join(timeout=0.6)
n_tx = len(lk.ser.writes)
got = []
while True:
    try: got.append(lk.replies.get_nowait())
    except queue.Empty: break

print("  下发 %d 帧 / 0.52 s" % n_tx)
chk("节奏 8~13 帧", 8 <= n_tx <= 13)
chk("全为 10 字节 0x64 帧", all(len(w) == 10 and w[1] == 0x64 for w in lk.ser.writes))
chk("有回包且解析 rpm=50", got and got[0]["rpm"] == 50)
chk("rx_count == 队列长度", lk.rx_count == len(got))
chk("线程已退出", not lk.th.is_alive())

mx = m.Link()
r = m.parse_reply(b"\x01\x02\x03" + REPLY)[0]
chk("缓冲区带垃圾仍能定位", r and r["rpm"] == 50)
print("\n结果:", "全部通过" if ok else "有失败")
raise SystemExit(0 if ok else 1)