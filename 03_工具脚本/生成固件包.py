# -*- coding: utf-8 -*-
"""
把 04_固件/*.bin 编成内嵌固件模块 02_上位机/m6_fwdata.py
=========================================================
上位机里点「一键烧录」时用的就是这里编进去的字节，运行期不再读磁盘上的 .bin。
改了固件就重跑这个脚本，然后把 m6_fwdata.py 一起发出去。

    python 03_工具脚本/生成固件包.py
"""
import base64
import hashlib
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FW_DIR = os.path.join(ROOT, "04_固件")
OUT = os.path.join(ROOT, "02_上位机", "m6_fwdata.py")

# 只编这一个进上位机：它就是 2026-12-09 起一直在跑、已实测可用的官方固件。
# thr200.bin 会把电机刷到进不了使能，故意不编进来。
DEFAULT = "01a_no_temperature"
CANDIDATES = [("01a_no_temperature", "官方 M0601C 固件 · 无温度阈值（当前在跑）")]

HEAD = '''# -*- coding: utf-8 -*-
"""本末 M6 内嵌固件包 —— 自动生成，请勿手改。

生成：03_工具脚本/生成固件包.py
用途：上位机「一键烧录」直接用这里的字节，不依赖 04_固件/*.bin 是否存在。
"""
import base64
import hashlib

DEFAULT = %r

# name -> {label, file, size, sha256, b64}
IMAGES = {
'''

TAIL = '''}


def image(name=DEFAULT):
    """取固件字节，并做长度 + SHA256 双校验（防止源码被改坏）"""
    d = IMAGES[name]
    data = base64.b64decode(d["b64"])
    if len(data) != d["size"]:
        raise ValueError("内嵌固件 %s 长度不符：%d != %d" % (name, len(data), d["size"]))
    h = hashlib.sha256(data).hexdigest()
    if h != d["sha256"]:
        raise ValueError("内嵌固件 %s SHA256 不符：%s != %s" % (name, h, d["sha256"]))
    return data


def info(name=DEFAULT):
    """固件元数据（给确认框/日志用）"""
    d = IMAGES[name]
    return {"name": name, "file": d["file"], "label": d["label"],
            "size": d["size"], "sha256": d["sha256"]}


def names():
    return sorted(IMAGES)
'''


def b64lines(raw):
    s = base64.b64encode(raw).decode("ascii")
    out = []
    for i in range(0, len(s), 96):
        out.append('        "%s"' % s[i:i + 96])
    return "\n".join(out)


def main():
    parts = [HEAD % DEFAULT]
    for name, label in CANDIDATES:
        path = os.path.join(FW_DIR, name + ".bin")
        if not os.path.exists(path):
            print("[FAIL] 找不到 %s" % path)
            return 1
        raw = open(path, "rb").read()
        digest = hashlib.sha256(raw).hexdigest()
        parts.append('    %r: {\n' % name)
        parts.append('        "label": %r,\n' % label)
        parts.append('        "file": %r,\n' % (name + ".bin"))
        parts.append('        "size": %d,\n' % len(raw))
        parts.append('        "sha256": %r,\n' % digest)
        parts.append('        "b64": (\n%s\n        ),\n' % b64lines(raw))
        parts.append('    },\n')
        print("[OK] %-24s %6d B  sha256=%s" % (name, len(raw), digest[:16] + "..."))
    parts.append(TAIL)

    text = "".join(parts)
    with io.open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print("[OK] 已写入 %s（%d 字节）" % (OUT, len(text.encode("utf-8"))))

    # 自检：导入并解出来比一比
    sys.path.insert(0, os.path.join(ROOT, "02_上位机"))
    import m6_fwdata
    for name in m6_fwdata.names():
        got = m6_fwdata.image(name)
        want = open(os.path.join(FW_DIR, name + ".bin"), "rb").read()
        if got != want:
            print("[FAIL] %s 回读不一致" % name)
            return 1
        print("[OK] 回读 %s 一致（%d 字节）" % (name, len(got)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
