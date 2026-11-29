#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Watercolor Sprite Sheet Compositor
=====================================================================
高光粒子特效「真水彩精灵图」法则的校验与合成实现。

铁律：后期粒子的**本体像素**必须来自 2号·苏美术 交付的真实水彩透明 PNG 精灵，
5号 只做变换（三维透视旋转 / 景深缩放）与混合（高斯柔光 screen / soft-light），
严禁重绘轮廓。本模块在合成入口硬断言 sprite 来自已校验的 SpriteSheet。

依赖：numpy + Pillow（cv2 非必需）
用法：
    from watercolor_sprite_compositor import (
        load_sprite_sheet, assert_real_watercolor_sprite,
        assert_no_geometric_silhouette, composite_watercolor_sprite,
    )
    sheet = load_sprite_sheet()                 # 逐张校验，FAIL 抛 SpriteLawError
    sprite = sheet.get("leaf_goodnight_glow")   # 缺槽位抛 SpriteLawError
    frame = composite_watercolor_sprite(
        frame_rgb, sprite, center=(540, 760), scale=0.85,
        angle_deg=18, tilt_deg=12, glow_radius=6.0, blend="screen",
    )
自检：
    python watercolor_sprite_compositor.py --selftest
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent
MANIFEST_PATH = ROOT / "manifest.json"
SPRITES_DIR = ROOT / "sprites"
_RESAMPLE = getattr(Image, "Resampling", Image)

_FALLBACK_BANNED: Tuple[str, ...] = (
    "cv2.fillPoly", "cv2.polylines", "cv2.ellipse", "cv2.circle",
    "ImageDraw.polygon", "ImageDraw.ellipse", "ImageDraw.regular_polygon",
    "<polygon", "<ellipse", "<circle",
)

_DEFAULT_THRESHOLDS: Dict[str, float] = {
    "background_alpha_tolerance": 8.0,
    "min_soft_edge_ratio": 0.06,
    "min_paper_grain_std": 3.0,
    "min_high_frequency_energy": 1.0,
}


class SpriteLawError(RuntimeError):
    """命中真水彩精灵图法则的硬禁令。"""


class GeometricSilhouetteError(SpriteLawError):
    """合成脚本中使用了几何图元直接手画粒子剪影。"""


# --------------------------------------------------------------------------
# 禁令清单：唯一来源是 manifest.json，避免两份 py 模块口径漂移
# --------------------------------------------------------------------------

def _as_manifest_path(root) -> Path:
    p = Path(root) if root else MANIFEST_PATH
    return p / "manifest.json" if p.is_dir() else p


def load_manifest(root=None) -> dict:
    return json.loads(_as_manifest_path(root).read_text(encoding="utf-8-sig"))


def load_banned_primitives(root=None) -> Tuple[str, ...]:
    try:
        items = load_manifest(root).get("banned_geometric_primitives")
        if isinstance(items, list) and items:
            return tuple(str(x) for x in items)
    except (OSError, ValueError):
        pass
    return _FALLBACK_BANNED


def assert_no_geometric_silhouette(
    source_code: str, filename: str = "<build_script>", root=None
) -> List[dict]:
    """静态扫描一段合成脚本源码。命中未豁免的几何图元即抛 GeometricSilhouetteError。

    返回被显式 `# sprite-law:allow-glow` 豁免的发现列表（供 Gate 3 复核）。
    """
    findings: List[dict] = []
    for lineno, line in enumerate(source_code.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith("#") or stripped.startswith("//"):
            continue
        low = line.lower()
        glow_declared = "sprite-law:allow-glow" in low
        for primitive in load_banned_primitives(root):
            if primitive.lower() in low:
                findings.append({
                    "file": filename,
                    "line": lineno,
                    "primitive": primitive,
                    "text": stripped[:160],
                    "glow_carve_out_declared": glow_declared,
                })
                break

    hard = [f for f in findings if not f["glow_carve_out_declared"]]
    if hard:
        raise GeometricSilhouetteError(
            "FAIL_GEOMETRIC_SILHOUETTE: " + json.dumps(hard, ensure_ascii=False)
        )
    return findings


# --------------------------------------------------------------------------
# 四指标硬验收：真实水彩纸纹 / 晕染边缘 / 细节纹理 / RGBA 真透明底
# --------------------------------------------------------------------------

def _box_blur(lum: np.ndarray) -> np.ndarray:
    padded = np.pad(lum, 1, mode="edge")
    h, w = lum.shape
    acc = np.zeros_like(lum)
    for dy in range(3):
        for dx in range(3):
            acc += padded[dy:dy + h, dx:dx + w]
    return acc / 9.0


def assert_real_watercolor_sprite(
    sprite_meta: dict,
    sprite_path,
    *,
    thresholds: Optional[dict] = None,
    root=None,
) -> Tuple[np.ndarray, dict]:
    """校验单张精灵 PNG。返回 (RGBA uint8 数组, 实测 metrics)；不合格抛 SpriteLawError。

    机检阈值是**下限**，人工亲审结论优先级更高（见 README 第三节）。
    """
    p = Path(sprite_path)
    if not p.is_absolute():
        p = (Path(root) if root else ROOT) / p
    if not p.exists():
        raise SpriteLawError(f"SPRITE_MISSING: {p}")
    if p.suffix.lower() != ".png":
        raise SpriteLawError(f"SPRITE_NOT_PNG: {p}")

    raw = p.read_bytes()
    actual_md5 = hashlib.md5(raw).hexdigest()
    declared = str(sprite_meta.get("md5", "")).strip().lower()
    if not declared:
        raise SpriteLawError("SPRITE_MD5_MISSING: manifest 未登记 md5")
    if declared != actual_md5:
        raise SpriteLawError(
            f"SPRITE_MD5_MISMATCH: declared={declared} actual={actual_md5}"
        )

    manifest = load_manifest(root)
    th = dict(_DEFAULT_THRESHOLDS)
    th.update(manifest.get("validation_thresholds", {}) or {})
    if thresholds:
        th.update(thresholds)

    with Image.open(p) as im:
        if "A" not in im.mode and "transparency" not in im.info:
            raise SpriteLawError(f"SPRITE_NO_ALPHA: {p} mode={im.mode}")
        rgba = np.asarray(im.convert("RGBA"), dtype=np.uint8)

    if rgba.ndim != 3 or rgba.shape[2] != 4:
        raise SpriteLawError(f"SPRITE_NOT_RGBA: {p} shape={rgba.shape}")
    h, w, _ = rgba.shape
    if h < 8 or w < 8:
        raise SpriteLawError(f"SPRITE_TOO_SMALL: {p} {w}x{h}")

    alpha = rgba[..., 3].astype(np.float32)
    rgb = rgba[..., :3].astype(np.float32)
    lum = 0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]

    border = np.concatenate((
        alpha[:2, :].ravel(), alpha[-2:, :].ravel(),
        alpha[:, :2].ravel(), alpha[:, -2:].ravel(),
    ))
    background_alpha_max = float(border.max())

    visible = alpha > 0
    soft = (alpha > 16) & (alpha < 240)
    soft_edge_ratio = float(soft.sum()) / max(1.0, float(visible.sum()))

    opaque = alpha >= 200
    n_opaque = int(opaque.sum())
    if n_opaque >= 32:
        paper_grain_std = float(lum[opaque].std())
        high_frequency_energy = float(np.abs(lum - _box_blur(lum))[opaque].mean())
    else:
        paper_grain_std = 0.0
        high_frequency_energy = 0.0

    ys, xs = np.where(visible)
    if len(xs):
        sub = alpha[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        rect_fill = float((sub >= 250).mean())
        hard_rect_border = bool(rect_fill > 0.92 and soft_edge_ratio < 0.02)
    else:
        hard_rect_border = True

    tex = sprite_meta.get("texture") or {}
    ac = sprite_meta.get("alpha") or {}
    declared_checks = {
        "paper_grain_present": tex.get("paper_grain_present") is True,
        "bleeding_edge_present": tex.get("bleeding_edge_present") is True,
        "detail_veins_present": tex.get("detail_veins_present") is True,
        "alpha_mode_rgba": ac.get("mode") == "RGBA",
        "alpha_background_zero": ac.get("background_alpha_max", -1) == 0,
        "alpha_no_hard_rect": ac.get("hard_rect_border") is False,
        "human_review_verified": sprite_meta.get("human_review_verified") is True,
    }

    machine_checks = {
        "background_transparent": background_alpha_max <= float(th["background_alpha_tolerance"]),
        "no_hard_rect_border": not hard_rect_border,
        "paper_grain_std": paper_grain_std >= float(th["min_paper_grain_std"]),
        "soft_edge_ratio": soft_edge_ratio >= float(th["min_soft_edge_ratio"]),
        "high_frequency_energy": high_frequency_energy >= float(th["min_high_frequency_energy"]),
    }

    failed = [k for k, v in {**declared_checks, **machine_checks}.items() if not v]
    metrics = {
        "sprite_id": sprite_meta.get("id"),
        "path": str(p),
        "md5": actual_md5,
        "size_px": [w, h],
        "background_alpha_max": background_alpha_max,
        "soft_edge_ratio": round(soft_edge_ratio, 6),
        "paper_grain_std": round(paper_grain_std, 4),
        "high_frequency_energy": round(high_frequency_energy, 4),
        "hard_rect_border": hard_rect_border,
        "declared_checks": declared_checks,
        "machine_checks": machine_checks,
        "failed": failed,
        "verdict": "PASS" if not failed else "FAIL_TEXTURE_CONTRACT",
    }
    if failed:
        raise SpriteLawError(
            "FAIL_TEXTURE_CONTRACT: " + json.dumps(metrics, ensure_ascii=False)
        )
    return rgba, metrics


# --------------------------------------------------------------------------
# SpriteSheet：唯一合法的合成素材来源
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Sprite:
    sprite_id: str
    path: Path
    rgba: np.ndarray
    meta: dict
    metrics: dict
    verified: bool = False
    test_fixture_only: bool = False


@dataclass
class SpriteSheet:
    root: Path
    manifest: dict
    sprites: Dict[str, Sprite] = field(default_factory=dict)
    metrics: Dict[str, dict] = field(default_factory=dict)

    def ids(self) -> List[str]:
        return sorted(self.sprites)

    def get(self, sprite_id: str) -> Sprite:
        if sprite_id not in self.sprites:
            raise SpriteLawError(
                f"SPRITE_NOT_AVAILABLE: '{sprite_id}' 未产出或未登记；"
                "按真水彩精灵图法则必须停合成上报 Gate 3，严禁降级用几何图元顶替。"
            )
        return self.sprites[sprite_id]

    def pending(self) -> List[str]:
        return [x.get("id", "") for x in self.manifest.get("pending_slots", [])]


def load_sprite_sheet(root=None) -> SpriteSheet:
    """加载并逐张校验 manifest.json 登记的全部精灵。

    出厂状态 sprites=[] 时返回空表（合法）；5号 调 get() 时会被明确拦下。
    """
    rootp = Path(root) if root else ROOT
    if rootp.is_file():
        rootp = rootp.parent
    manifest = load_manifest(rootp)
    sheet = SpriteSheet(root=rootp, manifest=manifest)
    th = manifest.get("validation_thresholds", {}) or {}
    for meta in manifest.get("sprites", []):
        sid = meta["id"]
        rgba, metrics = assert_real_watercolor_sprite(
            meta, meta["path"], thresholds=th, root=rootp
        )
        sheet.sprites[sid] = Sprite(
            sprite_id=sid,
            path=(rootp / meta["path"]),
            rgba=rgba,
            meta=meta,
            metrics=metrics,
            verified=True,
        )
        sheet.metrics[sid] = metrics
    return sheet


# --------------------------------------------------------------------------
# 合成：三维透视旋转 / 景深缩放 / 逐片相位 / 高斯柔光混合
# --------------------------------------------------------------------------

def _solve_perspective(src_quad: Sequence[Tuple[float, float]],
                       dst_quad: Sequence[Tuple[float, float]]) -> Tuple[float, ...]:
    """求 PIL PERSPECTIVE 的 8 系数（把输出 dst 映射回输入 src）。"""
    src = np.asarray(src_quad, dtype=float)
    dst = np.asarray(dst_quad, dtype=float)
    rows, rhs = [], []
    for (u, v), (x, y) in zip(src, dst):
        rows.append([u, v, 1, 0, 0, 0, -u * x, -v * x]); rhs.append(x)
        rows.append([0, 0, 0, u, v, 1, -u * y, -v * y]); rhs.append(y)
    h8 = np.linalg.solve(np.asarray(rows, dtype=float), np.asarray(rhs, dtype=float))
    H = np.append(h8, 1.0).reshape(3, 3)      # src -> dst
    Hi = np.linalg.inv(H)                      # dst -> src (PIL 需要)
    Hi = Hi / Hi[2, 2]
    return tuple(float(x) for x in Hi.ravel()[:8])


def _warp_sprite(rgba: np.ndarray, scale: float,
                 angle_deg: float, tilt_deg: float) -> np.ndarray:
    """只变换真实像素，绝不重绘轮廓。"""
    img = Image.fromarray(rgba)
    if scale != 1.0:
        nw = max(1, int(round(img.width * scale)))
        nh = max(1, int(round(img.height * scale)))
        img = img.resize((nw, nh), _RESAMPLE.LANCZOS)
    if angle_deg:
        img = img.rotate(angle_deg, resample=_RESAMPLE.BICUBIC, expand=True)

    w, h = img.size
    if tilt_deg:
        t = math.radians(max(-80.0, min(80.0, tilt_deg)))
        squeeze = max(0.2, math.cos(t))
        inset = w * (1.0 - squeeze) / 2.0
        src_quad = [(0, 0), (w, 0), (w, h), (0, h)]
        dst_quad = [(inset, 0), (w - inset, 0), (w, h), (0, h)]
        minx = min(p[0] for p in dst_quad)
        miny = min(p[1] for p in dst_quad)
        dst_quad = [(x - minx, y - miny) for x, y in dst_quad]
        out_w = int(math.ceil(max(p[0] for p in dst_quad))) + 1
        out_h = int(math.ceil(max(p[1] for p in dst_quad))) + 1
        coeffs = _solve_perspective(src_quad, dst_quad)
        img = img.transform(
            (out_w, out_h), Image.Transform.PERSPECTIVE, coeffs,
            resample=_RESAMPLE.BICUBIC, fillcolor=(0, 0, 0, 0),
        )
    return np.asarray(img, dtype=np.uint8)


def _blend(base: np.ndarray, src: np.ndarray, a: np.ndarray, mode: str) -> np.ndarray:
    """base/src/a 均为 float32 [0,1]，a 带通道维。"""
    if mode == "normal":
        mixed = base * (1.0 - a) + src * a
    elif mode == "screen":
        mixed = 1.0 - (1.0 - base) * (1.0 - src * a)
    elif mode == "soft_light":
        b, s = base, src
        d = np.where(b > 0.25, np.sqrt(np.maximum(b, 1e-6)),
                     ((16.0 * b - 12.0) * b + 4.0) * b)
        low = b - (1.0 - 2.0 * s) * b * (1.0 - b)
        high = b + (2.0 * s - 1.0) * (d - b)
        r = np.where(s <= 0.5, low, high)
        mixed = b * (1.0 - a) + r * a
    else:
        raise ValueError(f"unsupported blend mode: {mode}")
    return np.clip(mixed, 0.0, 1.0)


def composite_watercolor_sprite(
    frame: np.ndarray,
    sprite: Sprite,
    *,
    center: Tuple[float, float],
    scale: float = 1.0,
    angle_deg: float = 0.0,
    tilt_deg: float = 0.0,
    opacity: float = 1.0,
    glow_radius: float = 0.0,
    glow_strength: float = 0.5,
    blend: str = "screen",
) -> np.ndarray:
    """把一张**已校验**的真实水彩精灵合成到 RGB 帧上，返回新帧（uint8 HxWx3）。

    硬断言：sprite 必须来自 load_sprite_sheet() 且 verified=True；
    任何绕开四指标校验的裸数组都会被拒绝。
    """
    if not isinstance(sprite, Sprite) or not sprite.verified:
        raise SpriteLawError(
            "UNVERIFIED_SPRITE: 必须传入 load_sprite_sheet() 校验通过的 Sprite，"
            "严禁把裸 np.ndarray / 几何绘制图元塞进合成层。"
        )
    f = np.asarray(frame, dtype=np.uint8)
    if f.ndim != 3 or f.shape[2] != 3:
        raise ValueError("frame 必须是 uint8 RGB (H, W, 3)")

    H, W, _ = f.shape
    warped = _warp_sprite(sprite.rgba, scale, angle_deg, tilt_deg)
    sh, sw, _ = warped.shape
    x0 = int(round(float(center[0]) - sw / 2.0))
    y0 = int(round(float(center[1]) - sh / 2.0))

    sx0, sy0 = max(0, -x0), max(0, -y0)
    sx1, sy1 = min(sw, W - x0), min(sh, H - y0)
    if sx1 <= sx0 or sy1 <= sy0:
        return f.copy()

    dx0, dy0 = x0 + sx0, y0 + sy0
    tile = warped[sy0:sy1, sx0:sx1]
    out = f.copy()
    base = out[dy0:dy0 + tile.shape[0], dx0:dx0 + tile.shape[1]].astype(np.float32) / 255.0
    src = tile[..., :3].astype(np.float32) / 255.0
    opacity = float(max(0.0, min(1.0, opacity)))

    # 高斯柔光仅作光晕层：绝不充当粒子本体轮廓
    if glow_radius > 0:
        glow = np.asarray(
            Image.fromarray(tile).filter(ImageFilter.GaussianBlur(float(glow_radius))),
            dtype=np.uint8,
        )
        ga = (glow[..., 3].astype(np.float32) / 255.0
              * float(glow_strength) * opacity)
        ga = np.clip(ga, 0.0, 1.0)[..., None]
        base = _blend(base, glow[..., :3].astype(np.float32) / 255.0, ga, "screen")

    a = np.clip(tile[..., 3].astype(np.float32) / 255.0 * opacity,
                0.0, 1.0)[..., None]
    merged = _blend(base, src, a, blend)
    out[dy0:dy0 + tile.shape[0], dx0:dx0 + tile.shape[1]] = (
        np.clip(merged, 0.0, 1.0) * 255.0
    ).astype(np.uint8)
    return out


# --------------------------------------------------------------------------
# CLI / 自检
# --------------------------------------------------------------------------

def _selftest() -> int:
    """验证禁令扫描、透视变换与混合数学。使用内存数学夹具，绝不作为成片素材。"""
    print("[1] manifest / 禁令清单")
    m = load_manifest()
    print("    law =", m["law"], "| banned =", len(m["banned_geometric_primitives"]))
    print("    factory sprites =", len(m["sprites"]), "| pending =", len(m["pending_slots"]))

    print("[2] assert_no_geometric_silhouette：几何剪影必须被拦下")
    bad = "import cv2\nleaf = cv2.fillPoly(frame, [pts], (255, 200, 90))\n"
    try:
        assert_no_geometric_silhouette(bad, "bad_build.py")
        print("    FAIL: 未拦下 cv2.fillPoly")
        return 1
    except GeometricSilhouetteError:
        print("    PASS: cv2.fillPoly -> FAIL_GEOMETRIC_SILHOUETTE")
    clean = "from watercolor_sprite_compositor import load_sprite_sheet\nsheet = load_sprite_sheet()\n"
    assert_no_geometric_silhouette(clean, "clean_build.py")
    print("    PASS: 纯精灵加载脚本放行")
    glow = "cv2.circle(glow_layer, (x, y), r, (255, 220, 160), -1)  # sprite-law:allow-glow\n"
    allowed = assert_no_geometric_silhouette(glow, "glow_build.py")
    print("    PASS: 光晕豁免声明生效，待 Gate3 复核 =", len(allowed))

    print("[3] load_sprite_sheet：出厂空表合法，get() 必须拦下")
    sheet = load_sprite_sheet()
    try:
        sheet.get("leaf_goodnight_glow")
        print("    FAIL: 空槽位未拦下")
        return 1
    except SpriteLawError:
        print("    PASS: SPRITE_NOT_AVAILABLE 停合成上报")

    print("[4] _warp_sprite + composite_watercolor_sprite 数学夹具")
    rng = np.random.default_rng(20261114)
    h, w = 48, 48
    yy, xx = np.mgrid[0:h, 0:w]
    # 有机噪声 alpha（非几何多边形）；仅用于验证变换/混合数学
    alpha = np.clip(
        (1.0 - np.sqrt(((xx - 23.5) / 20.0) ** 2 + ((yy - 23.5) / 16.0) ** 2))
        * 255.0 + rng.normal(0, 12, (h, w)), 0, 255,
    ).astype(np.uint8)
    color = np.clip(rng.normal(180, 25, (h, w, 3)), 0, 255).astype(np.uint8)
    fixture_rgba = np.dstack((color, alpha))
    fixture = Sprite("__math_fixture__", ROOT / "__math_fixture__",
                     fixture_rgba, {}, {}, verified=True, test_fixture_only=True)
    frame = np.full((120, 160, 3), 24, dtype=np.uint8)
    out = composite_watercolor_sprite(
        frame, fixture, center=(80, 60), scale=1.3, angle_deg=25, tilt_deg=18,
        opacity=0.9, glow_radius=3.0, glow_strength=0.4, blend="screen",
    )
    changed = int((out != frame).any(axis=2).sum())
    print("    PASS: 透视/旋转/缩放/柔光合成完成，受影响像素 =", changed,
          "| shape =", out.shape, "| dtype =", out.dtype)
    if changed <= 0 or out.shape != frame.shape:
        return 1
    for mode in ("normal", "screen", "soft_light"):
        composite_watercolor_sprite(frame, fixture, center=(80, 60), blend=mode)
    print("    PASS: normal / screen / soft_light 三种混合可用")

    print("[5] 未校验 sprite 硬断言")
    try:
        composite_watercolor_sprite(frame, object(), center=(80, 60))
        print("    FAIL: 裸对象未被拒绝")
        return 1
    except SpriteLawError:
        print("    PASS: UNVERIFIED_SPRITE 被拒绝")
    print("\nSELFTEST PASS (数学夹具仅用于验证变换，不作为成片素材)")
    return 0


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
    sheet = load_sprite_sheet()
    print(json.dumps({
        "law": sheet.manifest["law"],
        "verified_sprites": sheet.ids(),
        "pending_slots": sheet.pending(),
        "metrics": sheet.metrics,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
