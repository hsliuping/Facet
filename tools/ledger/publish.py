#!/usr/bin/env python3
"""统一发布入口：校验账本 → 渲染产物 → 签名（薄封装，复用 render.py / sign.py）。

一条命令完成发版前的渲染签名（center-status §42 流程的第一、二步）：

    python tools/ledger/publish.py                    # 无私钥：只渲染，产物不带 .sig
    python tools/ledger/publish.py --key-file k.pem   # 私钥从文件读（PEM 文本）
    LEDGER_SIGNING_KEY=... python tools/ledger/publish.py   # CI 用法（release.yml）

约定：
  * render.py / sign.py 保持独立 CLI 与库不改，本文件只做编排；
  * 签名依赖 cryptography，按需惰性导入——没装也能纯渲染；
  * 私钥来源优先级：--key-file > --key > 环境变量 LEDGER_SIGNING_KEY；
  * 签名文件清单仍由 sign.py 的 SIGNED_FILES 定义（registry.json / intel.json，
    intel.xml 由 intel.json 派生不重复签）。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from validate import DEFAULT_LEDGER, validate_ledger  # noqa: E402


def resolve_key(args: argparse.Namespace) -> str:
    """私钥内容：--key-file 读文件 > --key 直传 > 环境变量。"""
    if args.key_file:
        return args.key_file.read_text(encoding="utf-8")
    if args.key:
        return args.key
    return os.environ.get("LEDGER_SIGNING_KEY", "")


def selftest() -> int:
    """依次运行 render.py / sign.py 的自测（子进程，两脚本保持零改动）。"""
    here = Path(__file__).resolve().parent
    failures: list[str] = []
    for name in ("render.py", "sign.py"):
        print("--- %s --selftest ---" % name)
        proc = subprocess.run([sys.executable, str(here / name), "--selftest"],
                              capture_output=True, text=True)
        if proc.stdout:
            print(proc.stdout, end="" if proc.stdout.endswith("\n") else "\n")
        if proc.returncode == 0:
            print("  ok   %s 自测通过" % name)
        elif name == "sign.py" and proc.returncode == 2:
            print("  skip %s 自测跳过（未安装 cryptography，仅渲染模式可用）" % name)
        else:
            failures.append(name)
            if proc.stderr:
                print(proc.stderr, end="" if proc.stderr.endswith("\n") else "\n")
            print("  FAIL %s 自测失败（exit %d）" % (name, proc.returncode))
    if failures:
        print("publish 自测失败：%s" % "、".join(failures))
        return 1
    print("publish 自测全部通过")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER,
                        help="账本目录（默认仓库根 ledger/）")
    parser.add_argument("--out", type=Path,
                        default=Path(__file__).resolve().parents[2] / "render",
                        help="产物输出目录（默认仓库根 render/）")
    parser.add_argument("--key", default="",
                        help="私钥内容（PEM 文本或 base64 PKCS8 DER），"
                             "默认读环境变量 LEDGER_SIGNING_KEY")
    parser.add_argument("--key-file", type=Path,
                        help="私钥文件路径（读取内容，等价 --key）")
    parser.add_argument("--selftest", action="store_true",
                        help="运行 render.py 与 sign.py 的自测")
    args = parser.parse_args(argv)

    if args.selftest:
        return selftest()

    out = args.out.resolve()

    # 1. 校验账本（与 render.py 同样的拒绝渲染语义）
    ledger = args.ledger.resolve()
    errors = validate_ledger(ledger)
    if errors:
        print(f"账本校验失败，{len(errors)} 个错误（拒绝渲染）：")
        for e in errors:
            print(f"  - {e}")
        return 1

    # 2. 渲染三份产物
    from render import render_all
    stats = render_all(ledger, out)
    print(f"渲染完成：{out}（vendors={stats['vendors']}，"
          f"activities={stats['activities']}，changes={stats['changes']}）")

    # 3. 有私钥才签名（cryptography 惰性导入，缺库时降级为纯渲染）
    try:
        key = resolve_key(args)
    except OSError as e:
        print(f"私钥文件读取失败：{e}", file=sys.stderr)
        return 1
    if not key:
        print("未提供私钥（--key-file / --key / LEDGER_SIGNING_KEY），"
              "产物未签名，勿直接分发")
        return 0

    try:
        import sign
    except SystemExit as e:
        print(f"签名失败：cryptography 未安装（exit {e.code}）", file=sys.stderr)
        return e.code or 2

    return sign.main(["--data-dir", str(out), "--key", key])


if __name__ == "__main__":
    sys.exit(main())
