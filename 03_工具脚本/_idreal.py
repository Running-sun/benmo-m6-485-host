# -*- coding: utf-8 -*-
"""
真机改 ID 验证
==============
    python 03_工具脚本/_idreal.py COM3              # 只巡检读回当前 ID（不写）
    python 03_工具脚本/_idreal.py COM3 --write 1    # 把 ID 写成 1（写进 FLASH，掉电保持）

ID 可取 1~254（固件只挡 0xFF）；避开 170=0xAA、200=0xC8。

注意：M0601C 每次上电只认一次 ID 设置 —— 想真改，先上电、写一次，再断电重上电生效校验。
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "02_上位机"))

import tkinter as tk                                       # noqa: E402
from _flashtest import load_host                           # noqa: E402

m = load_host()


def main():
    args = [a for a in sys.argv[1:]]
    port = "COM3"
    write = None
    show_only = True
    if args and not args[0].startswith("-"):
        port = args.pop(0)
    if "--write" in args:
        show_only = False
        write = int(args[args.index("--write") + 1])

    root = tk.Tk()
    root.withdraw()
    app = m.App(root)
    app.link.open(port)
    app.connected = True
    try:
        time.sleep(0.2)
        cur = app._read_id()
        print("巡检（0xC8 别名）读回当前 ID:", cur, flush=True)
        if cur is None:
            print("电机没应答，检查端口/波特率/接线", flush=True)
            return 2
        if show_only:
            print("只读模式，没有写任何字节。真要改：--write <1..254>", flush=True)
            return 0
        print("写 ID = %d（连发 5 帧 AA 55 53 …）…" % write, flush=True)
        t0 = time.time()
        app._write_id(write)
        time.sleep(0.2)
        got = app._read_id()
        print("写入耗时 %.2f s，复核读回: %s（期望 %d）→ %s"
              % (time.time() - t0, got, write, "一致" if got == write else "不一致"), flush=True)
        return 0 if got == write else 3
    finally:
        try:
            app.link.close()
        except Exception:
            pass
        try:
            app.on_close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
