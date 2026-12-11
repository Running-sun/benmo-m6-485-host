# -*- coding: utf-8 -*-
"""
一键烧录的离线测试：用一个假串口模拟电机 bootloader，把 m6_host.Iap 整条流程跑通
================================================================================
不插硬件也能验：握手 → 10 个 2048 字节包 → CRC → 丢 ACK 重发 → 校验失败重发 → 结束帧。

    python 03_工具脚本/_flashtest.py
"""
import importlib.util
import os
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HOST_DIR = os.path.join(ROOT, "02_上位机")


def load_host():
    if HOST_DIR not in sys.path:
        sys.path.insert(0, HOST_DIR)
    spec = importlib.util.spec_from_file_location("m6host",
                                                  os.path.join(HOST_DIR, "m6_host.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def crc8(bs):
    """独立实现（照抄 _flash.py），用来交叉验证上位机里的同名函数"""
    c = 0
    for b in bs:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0x8C if (c & 1) else (c >> 1)
    return c


class FakeM6(object):
    """假电机：app 阶段只认握手帧；进了 boot 之后一帧一 write、按包号写镜像"""

    def __init__(self, drop_acks=0, corrupt_pkts=()):
        self.state = "app"
        self.out = bytearray()
        self.image = bytearray()
        self.pkt_i = 0
        self.done = False
        self.drop_acks = drop_acks          # 前 N 个包故意不回 ACK（模拟丢包）
        self.corrupt_pkts = set(corrupt_pkts)
        self.writes = 0
        self.hs_count = 0
        # 和真串口一样：写一包超过 write_timeout 秒就抛 Write timeout
        self.write_timeout = 0.1

    # ---------- pyserial 兼容的最小接口
    def write(self, data):
        data = bytes(data)
        need = 10.0 * len(data) / 115200.0
        if self.write_timeout is not None and need > self.write_timeout:
            from serial import SerialTimeoutException
            raise SerialTimeoutException("Write timeout")
        self.writes += 1
        if self.state == "app":
            if data == b"\xAA\x55\x64\xC8":
                self.hs_count += 1
                self.state = "boot"
                self.out.extend(b"\xAA\x55\xFF")
            return                          # 其它（驱动帧）一律忽略
        if data[:3] == b"\xAA\x55\xFA":
            self.done = True
            self.state = "app"
            self.out.extend(b"\xAA\x55\xFF")   # 复位后的开机播报
            return
        if data[:2] != b"\xAA\x55" or len(data) < 3:
            return
        payload, crc = data[2:-1], data[-1]
        if self.pkt_i in self.corrupt_pkts:     # 模拟这一包传坏了
            self.corrupt_pkts.discard(self.pkt_i)
            self.out.extend(b"\xAA\x55\xFF")
            return
        if crc8(payload) != crc:
            self.out.extend(b"\xAA\x55\xFF")
            return
        off = self.pkt_i * 2048
        need = off + len(payload) - len(self.image)
        if need > 0:
            self.image.extend(b"\x00" * need)
        if self.drop_acks:
            # 模拟「这一包在串口上丢了」：下位机没收到 → 既不回包也不推进写指针，
            # 上位机超时重发同一包，地址正好对上（_flash.py 的重发逻辑就靠这个前提）
            self.drop_acks -= 1
            return
        self.image[off:off + len(payload)] = payload
        self.pkt_i += 1
        self.out.extend(b"\xAA\x55\xAA")

    def flush(self):
        pass

    def reset_input_buffer(self):
        self.out.clear()

    def read(self, n=64):
        if not self.out:
            time.sleep(0.002)
            return b""
        chunk = bytes(self.out[:n])
        del self.out[:n]
        return chunk

    @property
    def in_waiting(self):
        return len(self.out)


class DeadM6(FakeM6):
    """永远不进 bootloader：用来测握手超时"""

    def write(self, data):
        self.writes += 1
        return


def main():
    m = load_host()
    import m6_fwdata
    data = m6_fwdata.image()
    ok = True

    def chk(name, cond, extra=""):
        nonlocal ok
        print(("  OK  " if cond else "  FAIL") + "  " + name + (("  " + extra) if extra else ""))
        ok = ok and bool(cond)

    print("== 1. 内嵌固件 ==")
    chk("固件长度 18616", len(data) == 18616, "%d B" % len(data))
    chk("分包数 = 10", m.Iap.packets(data) == 10, "%d" % m.Iap.packets(data))

    print("== 2. 正常烧录 ==")
    dev = FakeM6()
    logs, progs = [], []
    iap = m.Iap(dev, log=logs.append, prog=lambda d, t: progs.append((d, t)), hs_wait=2.0)
    info = iap.run(data)
    chk("握手一次成功", dev.hs_count == 1, "%d 次" % dev.hs_count)
    chk("镜像与内嵌固件逐字节相同", bytes(dev.image) == data,
        "%d vs %d" % (len(dev.image), len(data)))
    chk("收到结束帧、电机已重启", dev.done)
    chk("进度回调 1..10", progs == [(i, 10) for i in range(1, 11)], str(progs[-1]))
    chk("返回耗时>0", info["elapsed"] > 0, "%.2fs" % info["elapsed"])

    print("== 3. 丢 ACK → 重发同一包 ==")
    dev = FakeM6(drop_acks=1)
    logs2 = []
    iap = m.Iap(dev, log=logs2.append, hs_wait=2.0, ack_timeout=0.4)
    iap.run(data)
    chk("丢了 1 个 ACK 仍成功", dev.done and bytes(dev.image) == data)
    chk("日志里有重发记录", any("重发" in s for s in logs2), str([s for s in logs2 if "重发" in s][:1]))
    chk("包数没被重复写入", len(dev.image) == len(data), "%d B" % len(dev.image))

    print("== 4. 包传坏 → 下位机回 AA55FF → 重发 ==")
    dev = FakeM6(corrupt_pkts=(2,))
    logs3 = []
    iap = m.Iap(dev, log=logs3.append, hs_wait=2.0, ack_timeout=0.4)
    iap.run(data)
    chk("坏包重发后镜像正确", bytes(dev.image) == data)
    chk("日志标了校验失败", any("校验失败" in s for s in logs3),
        str([s for s in logs3 if "校验失败" in s][:1]))

    print("== 5. 握手超时 ==")
    try:
        m.Iap(DeadM6(), hs_wait=0.5).run(data)
        chk("应当抛 IapError", False)
    except m.IapError as e:
        chk("抛 IapError 且提示可读", "握手超时" in str(e), str(e).splitlines()[0])

    print("== 6. CRC 实现一致（与 _flash.py 同一张表）==")
    chk("CRC(C8 64 00*8) == 0xDE", m.crc8(bytes.fromhex("C86400000000000000")) == 0xDE)
    chk("上位机 CRC 与独立实现一致", crc8(data[:2048]) == m.crc8(data[:2048]))

    print("\n结果:", "全部通过" if ok else "有失败")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
