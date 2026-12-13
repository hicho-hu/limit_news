#!/usr/bin/env python3
"""Manage the user's macOS LaunchAgent; no administrator account required."""

from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LABEL = "com.limit-news.collector"


def bootstrap(domain, target):
    # bootout 返回时旧进程可能仍在退出，立即 bootstrap 会短暂返回 EIO。
    result = None
    for delay in [0, 0.25, 0.5, 1, 2, 3]:
        if delay:
            time.sleep(delay)
        result = subprocess.run(["launchctl", "bootstrap", domain, str(target)], capture_output=True, text=True)
        if result.returncode == 0:
            return
        if result.returncode != 5:
            break
    raise RuntimeError("后台任务启动失败：" + (result.stderr.strip() if result else "未知错误"))


def specification(component="collector", port=8765):
    logs = ROOT / "data" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    label = LABEL if component == "collector" else "com.limit-news.web"
    command = ["schedule"] if component == "collector" else ["serve", "--port", str(port)]
    log_prefix = "service" if component == "collector" else "web"
    return {
        "Label": label,
        "ProgramArguments": [str(ROOT / ".venv" / "bin" / "python"), str(ROOT / "main.py"), *command],
        "WorkingDirectory": str(ROOT),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 60,
        "ProcessType": "Background",
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
        "StandardOutPath": str(logs / (log_prefix + "-stdout.log")),
        "StandardErrorPath": str(logs / (log_prefix + "-stderr.log")),
    }


def main():
    parser = argparse.ArgumentParser(description="管理 macOS 用户级新闻采集后台任务")
    parser.add_argument("action", choices=["render", "install", "status", "stop", "start", "uninstall"])
    parser.add_argument("--component", choices=["collector", "web"], default="collector")
    parser.add_argument("--port", type=int, default=8765, help="本地页面端口，默认 8765")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("此脚本仅适用于 macOS；其它系统请使用 main.py schedule")
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1–65535 之间")
    spec = specification(args.component, args.port)
    label = spec["Label"]
    domain = f"gui/{os.getuid()}"
    service = domain + "/" + label
    target = Path.home() / "Library" / "LaunchAgents" / (label + ".plist")
    if args.action == "render":
        rendered = ROOT / "data" / (label + ".plist")
        rendered.parent.mkdir(parents=True, exist_ok=True)
        rendered.write_bytes(plistlib.dumps(spec))
        print(rendered)
        return
    if args.action == "status":
        raise SystemExit(subprocess.run(["launchctl", "print", service]).returncode)
    if target.exists():
        existing = plistlib.loads(target.read_bytes())
        if existing.get("ProgramArguments", [])[:2] != spec["ProgramArguments"][:2]:
            parser.error("已存在同名的其它项目后台任务，未作更改")
    if args.action in {"install", "uninstall", "stop"}:
        loaded = subprocess.run(["launchctl", "print", service], capture_output=True).returncode == 0
        if loaded:
            subprocess.run(["launchctl", "bootout", service], check=True)
    if args.action == "install":
        if not (ROOT / ".venv" / "bin" / "python").exists():
            parser.error("请先创建 .venv 并安装依赖")
        rendered = ROOT / "data" / (label + ".plist")
        rendered.write_bytes(plistlib.dumps(spec))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(rendered, target)
        subprocess.run(["launchctl", "enable", service], check=True)
        bootstrap(domain, target)
        if args.component == "web":
            print(f"已启动本地新闻页面：http://127.0.0.1:{args.port}")
        else:
            print(f"已安装并启动 {label}；间隔读取项目 .env（默认 10 分钟）")
    elif args.action == "start":
        if not target.is_file():
            parser.error("后台任务尚未安装，请先运行 install")
        if subprocess.run(["launchctl", "print", service], capture_output=True).returncode != 0:
            bootstrap(domain, target)
        print("后台任务已启动")
    elif args.action == "stop":
        print("后台任务已停止；下次登录会恢复，可用 uninstall 完全移除")
    elif args.action == "uninstall":
        if target.exists():
            target.unlink()
        print("后台任务已移除；新闻数据库和图片保留")


if __name__ == "__main__":
    main()
