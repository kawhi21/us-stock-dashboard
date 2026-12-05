#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
美股指数决策助手 — 本地一键启动与数据服务 (V2.2)
1. 自动执行 sync_market_data.py 获取最新权威实盘数据
2. 启动轻量多线程本地 Web 服务器 (默认 127.0.0.1:8088，端口冲突自动顺延)
3. 自动在系统默认浏览器中唤起决策看板
"""

import argparse
import functools
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser

DEFAULT_PORT = 8088
MAX_PORT_SCAN = 10
HOST = "127.0.0.1"
DIR = os.path.dirname(os.path.abspath(__file__))
SYNC_LOCK = threading.Lock()


def configure_console_utf8():
    """确保 Windows GBK 控制台下输出 Emoji 与中文不报错"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


class DashboardRequestHandler(http.server.SimpleHTTPRequestHandler):
    """自定义静态文件处理器：静默访问日志并禁止缓存 JSON 实时数据"""

    verbose = False

    def end_headers(self):
        path_only = self.path.split("?", 1)[0].lower()
        if path_only.endswith(".json") or path_only == "/api/sync":
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        super().end_headers()

    def do_POST(self):
        path_only = self.path.split("?", 1)[0]
        if path_only != "/api/sync":
            self.send_error(404, "Not Found")
            return

        with SYNC_LOCK:
            ok = sync_data(timeout_sec=120)
            json_path = os.path.join(DIR, "market_data.json")
            try:
                with open(json_path, "r", encoding="utf-8") as f:
                    payload = json.load(f)
                payload["ok"] = True
                payload["syncedLive"] = bool(ok)
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                err_body = json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(err_body)))
                self.end_headers()
                self.wfile.write(err_body)

    def log_message(self, format, *args):
        if self.verbose:
            super().log_message(format, *args)


class ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def sync_data(timeout_sec=120):
    sync_script = os.path.join(DIR, "sync_market_data.py")
    if not os.path.exists(sync_script):
        print(f"⚠️ 未找到数据同步脚本: {sync_script}，将直接使用现有本地数据。")
        return False

    print("⚡ [1/2] 正在自动同步并核验最新美股实盘数据...")
    try:
        subprocess.run([sys.executable, sync_script], check=True, timeout=timeout_sec)
        print("✅ 实盘数据核验同步完成！")
        return True
    except subprocess.TimeoutExpired:
        print(f"⚠️ 数据同步超时（>{timeout_sec}s），将使用本地最近核验数据启动。")
    except subprocess.CalledProcessError as exc:
        print(f"⚠️ 数据同步脚本返回非零退出码 ({exc.returncode})，将使用本地最近核验数据启动。")
    except OSError as exc:
        print(f"⚠️ 无法启动数据同步进程 ({exc})，将使用本地最近核验数据启动。")
    return False


def bind_server(start_port, handler_cls):
    """尝试绑定本地端口；若已被占用则向后顺延扫描"""
    last_err = None
    for offset in range(MAX_PORT_SCAN):
        port = start_port + offset
        try:
            httpd = ReusableThreadingHTTPServer((HOST, port), handler_cls)
            if offset > 0:
                print(f"ℹ️ 端口 {start_port} 已被占用，已自动切换至端口 {port}。")
            return httpd, port
        except OSError as exc:
            last_err = exc
    raise OSError(
        f"端口 {start_port}–{start_port + MAX_PORT_SCAN - 1} 均不可用，最后错误: {last_err}"
    )


def start_server(port=DEFAULT_PORT, open_browser_flag=True, verbose=False):
    DashboardRequestHandler.verbose = verbose
    handler_factory = functools.partial(DashboardRequestHandler, directory=DIR)

    try:
        httpd, bound_port = bind_server(port, handler_factory)
    except OSError as exc:
        print(f"❌ 无法启动本地决策看板服务: {exc}")
        sys.exit(1)

    with httpd:
        url = f"http://{HOST}:{bound_port}/investment-decision-assistant.html"
        print(f"🚀 [2/2] 本地决策看板服务已启动: {url}")
        print("     提示: 随时按 Ctrl+C 可停止本地服务。\n")

        if open_browser_flag:
            def open_browser():
                time.sleep(0.6)
                webbrowser.open(url)

            threading.Thread(target=open_browser, daemon=True).start()

        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n👋 本地决策服务已安全退出。")


def main():
    configure_console_utf8()

    parser = argparse.ArgumentParser(description="美股指数决策助手 — 本地启动服务")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"监听端口（默认 {DEFAULT_PORT}）")
    parser.add_argument("--no-sync", action="store_true", help="跳过启动前的数据同步步骤")
    parser.add_argument("--no-browser", action="store_true", help="启动服务但不自动打开浏览器")
    parser.add_argument("--verbose", action="store_true", help="输出 HTTP 访问日志")
    args = parser.parse_args()

    if not args.no_sync:
        sync_data()
    start_server(port=args.port, open_browser_flag=not args.no_browser, verbose=args.verbose)


if __name__ == "__main__":
    main()
