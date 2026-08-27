#!/bin/sh
# 后端容器入口：先拉起一个虚拟显示（Xvfb），再 exec 真正的命令（uvicorn）。
# 目的：让流水线在无显示器的容器里也能对生成的 GUI 产物做无头构造冒烟 + 回调冒烟
# （tkinter.Tk() 需要一个 X DISPLAY，否则 TclError → 冒烟退回 skipped）。
# 优雅降级：Xvfb 起不来也不影响后端启动——DISPLAY 无效时 Tk() 失败 → 冒烟照旧 skipped，不拦产物。
set -e

if command -v Xvfb >/dev/null 2>&1; then
    Xvfb :99 -screen 0 1024x768x24 >/tmp/xvfb.log 2>&1 &
    export DISPLAY=:99
    # 给 Xvfb 一点启动时间（非阻塞，失败也无所谓）
    sleep 1 || true
fi

exec "$@"
