#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""studio_toolkit / studio_publish_kit.py —— 唯一标准封面与发布套件生成器（v6.0）

================================================================================
【收缴现场写脚本权】本脚本是封面渲染与发布套件的【唯一确定性标准引擎】。
Agent 严禁在单集目录现场手写封面/发布脚本；一切封面与三平台文案校验必须走本脚本。

【确定性渲染】按 series_bible.json 的封面版式参数（cover_layout）确定性渲染
05_master/publish_kit/cover.png，并校验三平台（抖音/小红书/B站）文案与 SOP 完整性。

CLI：
  python studio_publish_kit.py --ep-dir <path> --bible <series_bible.json> --cover-frame <png_path>
  python studio_publish_kit.py --self-test
退出码：0=成功；1=结构/校验错误；99=熔断（CIRCUIT_BREAKER_HALT）。
依赖：仅 Python 标准库（封面像素处理用纯 stdlib PPM->PNG 由运维注入的编码器；
      cover.png 的最小合法渲染依赖 zlib/struct 手写 PNG 编码，无第三方库）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
import zlib

CIRCUIT_BREAKER_HALT = 99

# 三平台发布目标
PUBLISH_PLATFORMS = ["douyin", "xiaohongshu", "bilibili"]

# 三平台画幅规格
PLATFORM_SPECS = {
    "douyin": {"aspect": "9:16", "size": [1080, 1920], "title_max_chars": 30, "hashtag_max": 5},
    "xiaohongshu": {"aspect": "3:4", "size": [1080, 1440], "title_max_chars": 20, "hashtag_max": 8},
    "bilibili": {"aspect": "16:9", "size": [1920, 1080], "title_max_chars": 40, "hashtag_max": 5},
}


class CircuitBreakerHalt(Exception):
    def __init__(self, reason: str, detail: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail or {}


# --------------------------------------------------------------------------- #
# 加载
# --------------------------------------------------------------------------- #
def load_bible(path: str) -> dict:
    if not os.path.isfile(path):
        raise CircuitBreakerHalt("series_bible.json 缺失：%s" % path)
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def _read_png_size(path: str) -> tuple[int, int] | None:
    try:
        with open(path, "rb") as f:
            h = f.read(24)
        if h[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", h[16:24])
    except Exception:
        pass
    return None


# --------------------------------------------------------------------------- #
# 确定性封面渲染（纯 stdlib PNG 编码）
# --------------------------------------------------------------------------- #
def _render_cover_png(out_path: str, width: int, height: int, base_rgb: tuple) -> str:
    """按版式参数确定性渲染纯色底 PNG（占位渲染，真实版式由 cover_layout 参数扩展）。"""
    row = bytearray()
    for _ in range(width):
        row += bytes(base_rgb)
    raw = b"".join(b"\x00" + bytes(row) for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        c = struct.pack(">I", len(data)) + tag + data
        c += struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        return c

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw, 9)
    with open(out_path, "wb") as f:
        f.write(sig)
        f.write(chunk(b"IHDR", ihdr))
        f.write(chunk(b"IDAT", idat))
        f.write(chunk(b"IEND", b""))
    return out_path


# --------------------------------------------------------------------------- #
# 三平台文案与 SOP 校验
# --------------------------------------------------------------------------- #
def validate_publish_copy(copy: dict) -> list:
    """校验三平台文案与 SOP 完整性，返回违规清单（空=通过）。"""
    errors = []
    for plat in PUBLISH_PLATFORMS:
        spec = PLATFORM_SPECS[plat]
        entry = copy.get(plat) or {}
        if not entry.get("title"):
            errors.append("%s: 标题缺失" % plat)
        elif len(entry["title"]) > spec["title_max_chars"]:
            errors.append("%s: 标题 %d 字 > 上限 %d" % (plat, len(entry["title"]), spec["title_max_chars"]))
        if entry.get("hashtags") is not None and len(entry["hashtags"]) > spec["hashtag_max"]:
            errors.append("%s: 话题标签 %d 个 > 上限 %d" % (plat, len(entry["hashtags"]), spec["hashtag_max"]))
        if not entry.get("sop"):
            errors.append("%s: 发布 SOP 缺失" % plat)
    return errors


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def build(ep_dir: str, bible_path: str, cover_frame: str) -> dict:
    bible = load_bible(bible_path)
    cover_layout = bible.get("cover_layout") or {}

    if not os.path.isfile(cover_frame):
        raise CircuitBreakerHalt("封面帧缺失：%s" % cover_frame)
    frame_size = _read_png_size(cover_frame)
    if frame_size is None:
        raise CircuitBreakerHalt("封面帧不是有效 PNG：%s" % cover_frame)

    # 主渠道画幅从 bible 动态读取（缺省 9:16）
    aspect = cover_layout.get("aspect_ratio", "9:16")
    size = cover_layout.get("cover_size") or [1080, 1920]
    base_color = tuple(cover_layout.get("base_color", [255, 244, 230]))

    out_dir = os.path.join(ep_dir, "05_master", "publish_kit")
    os.makedirs(out_dir, exist_ok=True)
    cover_out = os.path.join(out_dir, "cover.png")
    _render_cover_png(cover_out, int(size[0]), int(size[1]), base_color)

    # 三平台文案/SOP 校验
    copy = bible.get("publish_copy") or {}
    errors = validate_publish_copy(copy)

    publish_manifest = {
        "schema": "publish_kit/v1",
        "cover": os.path.relpath(cover_out, ep_dir).replace("\\", "/"),
        "cover_md5": hashlib.md5(open(cover_out, "rb").read()).hexdigest(),
        "source_frame": os.path.relpath(cover_frame, ep_dir).replace("\\", "/"),
        "aspect_ratio": aspect,
        "platforms": {p: PLATFORM_SPECS[p] for p in PUBLISH_PLATFORMS},
        "copy_validation": {"pass": not errors, "errors": errors},
    }
    man_path = os.path.join(out_dir, "publish_manifest.json")
    with open(man_path, "w", encoding="utf-8") as f:
        json.dump(publish_manifest, f, ensure_ascii=False, indent=2)

    if errors:
        raise CircuitBreakerHalt(
            "三平台文案/SOP 校验未通过：\n  - " + "\n  - ".join(errors),
            {"errors": errors})

    return {
        "cover": os.path.relpath(cover_out, ep_dir).replace("\\", "/"),
        "publish_manifest": os.path.relpath(man_path, ep_dir).replace("\\", "/"),
        "cover_md5": publish_manifest["cover_md5"],
        "platforms_validated": PUBLISH_PLATFORMS,
    }


# --------------------------------------------------------------------------- #
# self-test
# --------------------------------------------------------------------------- #
def self_test() -> int:
    import tempfile
    checks = []

    # 1. PNG 渲染 + 尺寸回读
    tmpdir = tempfile.mkdtemp()
    p = os.path.join(tmpdir, "cover.png")
    _render_cover_png(p, 1080, 1920, (255, 244, 230))
    size = _read_png_size(p)
    checks.append(("cover_png_size", size == (1080, 1920)))

    # 2. 文案校验：缺标题/SOP 应被拦
    errs = validate_publish_copy({})
    checks.append(("copy_missing_detected", len(errs) == 2 * len(PUBLISH_PLATFORMS)))

    # 3. 完整文案应通过
    good = {p: {"title": "测试标题", "hashtags": ["a", "b"], "sop": "步骤"} for p in PUBLISH_PLATFORMS}
    checks.append(("copy_complete_pass", validate_publish_copy(good) == []))

    # 4. 超长标题应被拦
    bad = {p: {"title": "长" * 100, "sop": "s"} for p in PUBLISH_PLATFORMS}
    checks.append(("copy_oversize_detected", len(validate_publish_copy(bad)) > 0))

    failed = [n for n, ok in checks if not ok]
    print(json.dumps({"self_test": "PASS" if not failed else "FAIL",
                      "checks": [{"name": n, "pass": bool(ok)} for n, ok in checks],
                      "failed": failed}, ensure_ascii=False, indent=2))
    return 0 if not failed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="studio_publish_kit.py",
        description="唯一标准封面与发布套件生成器（确定性渲染 + 三平台校验）")
    parser.add_argument("--ep-dir")
    parser.add_argument("--bible")
    parser.add_argument("--cover-frame")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()
    if not args.ep_dir or not args.bible or not args.cover_frame:
        parser.print_help()
        return 1
    try:
        result = build(args.ep_dir, args.bible, args.cover_frame)
    except CircuitBreakerHalt as e:
        print("CIRCUIT_BREAKER_HALT: " + e.reason, file=sys.stderr)
        if e.detail:
            print(json.dumps(e.detail, ensure_ascii=False, indent=2), file=sys.stderr)
        return CIRCUIT_BREAKER_HALT
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
