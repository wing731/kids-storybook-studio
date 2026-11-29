#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Geometric Silhouette Guard
=====================================================================
静态扫描 5号·郑合成 的后期合成脚本，拦截「用几何图元直接手画粒子矢量剪影」。

禁用图元清单的**唯一来源**是同目录 manifest.json 的
`banned_geometric_primitives`，与 watercolor_sprite_compositor.py 共用，
避免口径漂移。本模块只用标准库，不强依赖 numpy / Pillow / cv2。

唯一豁免：允许的细碎点状 bokeh 柔光**光晕层**，需在代码行显式标注
`# sprite-law:allow-glow`；guard 只对该行豁免并记入报告，Gate 3 仍须复核该调用
确实位于光晕层、未用来画出叶片/花瓣/羽毛形状。

用法：
    python geometric_silhouette_guard.py path/to/build_stage5.py [more.py ...]
    python geometric_silhouette_guard.py path/to/vfx_dir --json
退出码：0 = PASS，1 = FAIL_GEOMETRIC_SILHOUETTE，2 = 参数/读取错误
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Iterable, List, Sequence

ROOT = Path(__file__).resolve().parent
MANIFEST_PATH = ROOT / "manifest.json"

# 执法模块自身含禁令字符串字面量，扫描时按文件名豁免（不参与生产合成）
SELF_EXEMPT = frozenset({
    "geometric_silhouette_guard.py",
    "watercolor_sprite_compositor.py",
})
ALLOW_MARKER = "sprite-law:allow-glow"


def load_banned_primitives(root=None) -> List[str]:
    p = Path(root) if root else MANIFEST_PATH
    if p.is_dir():
        p = p / "manifest.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        items = data.get("banned_geometric_primitives")
        if isinstance(items, list) and items:
            return [str(x) for x in items]
    except (OSError, ValueError):
        pass
    # manifest 不可用时退回内置清单（与 manifest 同口径），保证 guard 永不静默失效
    return [
        "cv2.fillPoly", "cv2.polylines", "cv2.ellipse", "cv2.circle",
        "ImageDraw.polygon", "ImageDraw.ellipse", "ImageDraw.regular_polygon",
        "<polygon", "<ellipse", "<circle",
    ]


def scan_text(text: str, filename: str, banned: Sequence[str]) -> List[dict]:
    findings: List[dict] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith("#") or stripped.startswith("//"):
            continue
        low = line.lower()
        glow_declared = ALLOW_MARKER in low
        for primitive in banned:
            if primitive.lower() in low:
                findings.append({
                    "file": filename,
                    "line": lineno,
                    "primitive": primitive,
                    "glow_carve_out_declared": glow_declared,
                    "text": stripped[:200],
                })
                break
    return findings


def _iter_py_files(paths: Iterable[str]) -> List[Path]:
    out: List[Path] = []
    seen = set()
    for raw in paths:
        p = Path(raw)
        candidates = sorted(p.rglob("*.py")) if p.is_dir() else [p]
        for f in candidates:
            if "__pycache__" in f.parts or f.name in SELF_EXEMPT:
                continue
            key = str(f.resolve())
            if key not in seen:
                seen.add(key)
                out.append(f)
    return out


def scan_paths(paths: Iterable[str], root=None) -> dict:
    banned = load_banned_primitives(root)
    scanned: List[str] = []
    read_errors: List[dict] = []
    findings: List[dict] = []

    for f in _iter_py_files(paths):
        if not f.exists() or not f.is_file():
            read_errors.append({"file": str(f), "error": "not_a_file"})
            continue
        try:
            text = f.read_text(encoding="utf-8-sig", errors="replace")
        except OSError as exc:
            read_errors.append({"file": str(f), "error": str(exc)})
            continue
        scanned.append(str(f))
        findings.extend(scan_text(text, str(f), banned))

    hard = [x for x in findings if not x["glow_carve_out_declared"]]
    glow = [x for x in findings if x["glow_carve_out_declared"]]
    verdict = "FAIL_GEOMETRIC_SILHOUETTE" if hard else "PASS"

    return {
        "law": "Watercolor Sprite Sheet Law",
        "verdict": verdict,
        "banned_primitives": banned,
        "scanned_files": scanned,
        "exempt_files": sorted(SELF_EXEMPT),
        "hard_violations": hard,
        "glow_carve_out_for_gate3_review": glow,
        "read_errors": read_errors,
        "note": (
            "PASS 不代表素材合格：还须 load_sprite_sheet() 四指标校验通过 + "
            "qa_report.md 记录 sprite id/md5 + 放大局部目视复核纸纹与晕染边。"
            "glow_carve_out 条目须由 Gate 3 复核确实为光晕层。"
        ),
    }


def main(argv: Sequence[str]) -> int:
    args = [a for a in argv[1:] if a != "--json"]
    if not args:
        print(json.dumps({
            "verdict": "ERROR",
            "error": "no paths given",
            "usage": "python geometric_silhouette_guard.py <build_script.py|dir> [...]",
        }, ensure_ascii=False, indent=2))
        return 2

    report = scan_paths(args)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["read_errors"]:
        return 2
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
