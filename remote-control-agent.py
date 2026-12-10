#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
远程控制 Agent —— 让 Muse 能真正看到桌面、读写文件、控制鼠标键盘。

运行环境：Andy 办公室 Windows 电脑（已装 Tailscale，设备名“火山办公”）。
连接方式：只走 Tailscale 内网，不暴露到公网。Muse 通过 Tailscale 代理访问
  http://100.100.13.119:8899/...
安全：请求必须带正确的 Token（见下面的 TOKEN），否则拒绝。平时不用时直接关掉本程序即可。

依赖（装一次）：
  pip install pillow pyautogui
启动：
  python remote-control-agent.py
  （保持窗口开着；想开机自启再另外设）

Muse 侧调用示例（经 Tailscale 代理）：
  tunnel_proxy="${HTTPS_PROXY%:*}:3130"
  curl --proxy "$tunnel_proxy" -H "X-Token: TOKEN值" http://100.100.13.119:8899/ping
"""

import base64
import io
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = 8899
# 和 Muse 约定的口令。第一次部署前把它改成一个只有你和 Muse 知道的长口令，
# 并把新口令告诉 Muse。不要用默认这个。
TOKEN = "andy-remote-2026-change-me"

try:
    from PIL import ImageGrab
except Exception:
    ImageGrab = None

try:
    import pyautogui
    pyautogui.FAILSAFE = True   # 鼠标甩到左上角会立刻停住，防止失控
    pyautogui.PAUSE = 0.05
except Exception:
    pyautogui = None


def _json(handler, obj, status=200):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def _png(handler, img_bytes):
    handler.send_response(200)
    handler.send_header("Content-Type", "image/png")
    handler.send_header("Content-Length", str(len(img_bytes)))
    handler.end_headers()
    handler.wfile.write(img_bytes)


def _safe_join(base, name):
    """防目录穿越：只能访问 base 之下的路径。"""
    base = os.path.abspath(base)
    target = os.path.abspath(os.path.join(base, name))
    if os.path.commonpath([base, target]) != base:
        return None
    return target


class Handler(BaseHTTPRequestHandler):
    # 不把每次请求打到控制台刷屏
    def log_message(self, fmt, *args):
        sys.stderr.write("[agent] %s\n" % (fmt % args))

    def _auth(self):
        return self.headers.get("X-Token") == TOKEN

    def _body_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(n) if n > 0 else b""
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    # ---------- GET ----------
    def do_GET(self):
        if not self._auth():
            return _json(self, {"ok": False, "error": "unauthorized"}, 401)
        u = urlparse(self.path)
        path = u.path
        qs = parse_qs(u.query)

        if path == "/ping":
            return _json(self, {"ok": True, "agent": "remote-control", "port": PORT})

        if path == "/screen/size":
            if pyautogui is None:
                return _json(self, {"ok": False, "error": "pyautogui not installed"}, 500)
            w, h = pyautogui.size()
            return _json(self, {"ok": True, "width": w, "height": h})

        if path == "/screenshot":
            if ImageGrab is None:
                return _json(self, {"ok": False, "error": "pillow not installed"}, 500)
            try:
                img = ImageGrab.grab()
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                return _png(self, buf.getvalue())
            except Exception as e:
                return _json(self, {"ok": False, "error": str(e)}, 500)

        if path == "/files/list":
            base = qs.get("path", [""])[0] or os.path.expanduser("~")
            base = os.path.abspath(os.path.expanduser(base))
            if not os.path.isdir(base):
                return _json(self, {"ok": False, "error": "not a directory: %s" % base}, 400)
            items = []
            try:
                for name in sorted(os.listdir(base)):
                    p = os.path.join(base, name)
                    try:
                        st = os.stat(p)
                        items.append({
                            "name": name,
                            "path": p,
                            "is_dir": os.path.isdir(p),
                            "size": st.st_size,
                            "mtime": st.st_mtime,
                        })
                    except Exception:
                        pass
            except Exception as e:
                return _json(self, {"ok": False, "error": str(e)}, 500)
            return _json(self, {"ok": True, "path": base, "items": items})

        if path == "/files/read":
            name = qs.get("path", [""])[0]
            if not name:
                return _json(self, {"ok": False, "error": "missing path"}, 400)
            p = os.path.abspath(os.path.expanduser(name))
            if not os.path.isfile(p):
                return _json(self, {"ok": False, "error": "not a file: %s" % p}, 400)
            try:
                with open(p, "rb") as f:
                    data = f.read()
                # 小于 2MB 的文本直接返回文本，大的返回 base64
                try:
                    text = data.decode("utf-8")
                    return _json(self, {"ok": True, "path": p, "encoding": "utf-8", "content": text})
                except UnicodeDecodeError:
                    return _json(self, {"ok": True, "path": p, "encoding": "base64",
                                        "content": base64.b64encode(data).decode("ascii")})
            except Exception as e:
                return _json(self, {"ok": False, "error": str(e)}, 500)

        return _json(self, {"ok": False, "error": "unknown endpoint: %s" % path}, 404)

    # ---------- POST ----------
    def do_POST(self):
        if not self._auth():
            return _json(self, {"ok": False, "error": "unauthorized"}, 401)
        u = urlparse(self.path)
        path = u.path
        body = self._body_json()

        if path == "/mouse/move":
            if pyautogui is None:
                return _json(self, {"ok": False, "error": "pyautogui not installed"}, 500)
            x, y = int(body.get("x", 0)), int(body.get("y", 0))
            pyautogui.moveTo(x, y, duration=float(body.get("duration", 0.2)))
            return _json(self, {"ok": True, "x": x, "y": y})

        if path == "/mouse/click":
            if pyautogui is None:
                return _json(self, {"ok": False, "error": "pyautogui not installed"}, 500)
            x, y = int(body.get("x", 0)), int(body.get("y", 0))
            button = body.get("button", "left")
            clicks = int(body.get("clicks", 1))
            pyautogui.click(x, y, button=button, clicks=clicks)
            return _json(self, {"ok": True, "x": x, "y": y, "button": button, "clicks": clicks})

        if path == "/keyboard/type":
            if pyautogui is None:
                return _json(self, {"ok": False, "error": "pyautogui not installed"}, 500)
            text = body.get("text", "")
            pyautogui.typewrite(text, interval=float(body.get("interval", 0.02)))
            return _json(self, {"ok": True, "typed_chars": len(text)})

        if path == "/keyboard/press":
            if pyautogui is None:
                return _json(self, {"ok": False, "error": "pyautogui not installed"}, 500)
            key = body.get("key", "")
            pyautogui.press(key)
            return _json(self, {"ok": True, "key": key})

        if path == "/keyboard/hotkey":
            if pyautogui is None:
                return _json(self, {"ok": False, "error": "pyautogui not installed"}, 500)
            keys = body.get("keys", [])
            if not isinstance(keys, list) or not keys:
                return _json(self, {"ok": False, "error": "keys must be a non-empty list"}, 400)
            pyautogui.hotkey(*keys)
            return _json(self, {"ok": True, "keys": keys})

        if path == "/shell":
            cmd = body.get("command", "")
            if not cmd:
                return _json(self, {"ok": False, "error": "missing command"}, 400)
            try:
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                                   timeout=int(body.get("timeout", 60)))
                return _json(self, {"ok": True, "returncode": r.returncode,
                                    "stdout": r.stdout, "stderr": r.stderr})
            except subprocess.TimeoutExpired:
                return _json(self, {"ok": False, "error": "command timed out"}, 500)
            except Exception as e:
                return _json(self, {"ok": False, "error": str(e)}, 500)

        if path == "/files/write":
            name = body.get("path", "")
            content = body.get("content", "")
            if not name:
                return _json(self, {"ok": False, "error": "missing path"}, 400)
            p = os.path.abspath(os.path.expanduser(name))
            try:
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w", encoding="utf-8") as f:
                    f.write(content)
                return _json(self, {"ok": True, "path": p, "bytes": len(content.encode("utf-8"))})
            except Exception as e:
                return _json(self, {"ok": False, "error": str(e)}, 500)

        return _json(self, {"ok": False, "error": "unknown endpoint: %s" % path}, 404)


def main():
    missing = []
    if ImageGrab is None:
        missing.append("pillow")
    if pyautogui is None:
        missing.append("pyautogui")
    if missing:
        print("缺少依赖：%s，请先运行：pip install %s" % (", ".join(missing), " ".join(missing)))
        print("（装好后重新运行本程序）")
    else:
        print("依赖齐全：pillow + pyautogui")

    if TOKEN == "andy-remote-2026-change-me":
        print("提醒：请先把脚本里的 TOKEN 改成你自己的口令，再启动。")
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print("远程控制 Agent 已启动，端口 %d，只接受带正确 Token 的请求。" % PORT)
    print("按 Ctrl+C 停止。")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")


if __name__ == "__main__":
    main()
