import serial, time
from serial.tools import list_ports
print("端口清单:")
for p in list_ports.comports():
    print("  %s  %s  [%s]" % (p.device, p.description, p.hwid))
try:
    s = serial.Serial("COM3", 115200, timeout=0.3)
except Exception as e:
    print("打开失败:", e); raise SystemExit(2)
time.sleep(0.2)
s.reset_input_buffer()
q = bytes([0xC8,0x64,0,0,0,0,0,0,0,0xDE])
for i in range(5):
    s.write(q); time.sleep(0.05)
data = s.read(200)
print("发送 5 次查询 0xC8，收到 %d 字节: %s" % (len(data), data.hex(" ").upper() if data else "(空)"))
s.close()