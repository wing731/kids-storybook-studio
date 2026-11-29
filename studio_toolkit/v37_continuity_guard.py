# -*- coding: utf-8 -*-
"""视觉连续性四铁律机检器（通用版 · v5.0 Universal Studio Architecture）。

两个入口
--------
validate_stage2a_pre(shot, anchors, camera_tree, character_baseline) -> dict
    STAGE_2A_PRE：出图前，纯结构 / 路径判据，失败即拒绝生成（省 Flow 视频积分）。
validate_gate2a_post(frame_path, root_frame_path, anchor_paths, expected_frozen_md5) -> dict
    GATE_2A_POST：首帧落盘后，尺寸 / 像素 / md5 复验，失败即打回重绘。

固化铁律（全系列通用，不绑定任何项目 IP）
----------------------------------------
M1 Clean-Background Portrait Isolation   —— 纯净背景角色锚点隔离
M2 Deterministic Reference Selector     —— 基于 vis_char_ids 的确定性参考图选择器
M3 Camera Tree Root-Frame Locking       —— 同机位根镜头锁死（只锁环境与道具）
M4 Character Baseline Law               —— 角色基线锁（跨集形象一致性，优先级最高）

本通用版【不硬编码任何项目专属 IP】：
  - EXPECTED_SIZE / 外形锁 token / 长吻禁令 / 基线源文件名，一律从
    `--bible <series_bible.json>` 动态加载（无则用通用 DEFAULT_BIBLE 占位符）；
  - self_test 使用通用占位符（Char_Lead / Char_Mentor / Loc_Home_Bed / Prop_KeyItem）。

依赖：仅标准库（zlib / struct / hashlib）；PIL 完全可选。
CLI：python v37_continuity_guard.py --self-test [--bible <series_bible.json>]
"""

import hashlib
import json
import os
import struct
import sys
import zlib

try:
    from PIL import Image
    _PIL_AVAILABLE = True
except Exception:                                    # pragma: no cover
    Image = None
    _PIL_AVAILABLE = False

# 通用默认（无 --bible 兜底；实战必须传 --bible）
DEFAULT_BIBLE = {
    "frame": {"expected_size": [1080, 1920]},
    "frozen_frame_count": 5,
    "character_baseline": {
        "law": "Character Baseline Law",
        "exterior_lock_token": "very short rounded muzzle",
        "long_snout_bans": [
            "long narrow snout", "elongated muzzle", "long nasal bridge",
            "realistic head proportions", "adult proportions", "pointed sharp face",
            "small narrow eyes", "semi-realistic wildlife illustration",
        ],
        "anchor_basename": "anchor_lead.png",
    },
    "forbidden_frame_reference": "first_frame_01",
}

FROZEN_FRAME_COUNT = 5


def load_bible(path):
    cfg = json.loads(json.dumps(DEFAULT_BIBLE))
    if path and os.path.isfile(path):
        try:
            data = json.load(open(path, encoding="utf-8-sig"))
        except Exception as e:
            raise SystemExit("series_bible.json 解析失败：%s" % e)
        if isinstance(data, dict):
            cfg = _deep_merge(cfg, data)
    return cfg


def _deep_merge(base, extra):
    out = dict(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _bible_field(cfg, *keys):
    cur = cfg
    for k in keys:
        cur = cur.get(k, {}) if isinstance(cur, dict) else {}
    return cur


def _expected_size(cfg):
    return tuple(cfg["frame"]["expected_size"])


# --------------------------------------------------------------------------- #
# 基础工具                                                                     #
# --------------------------------------------------------------------------- #
def _norm(p):
    return str(p or "").replace("\\", "/")


def _ck(cid, ok, detail, skipped=False):
    d = {"id": cid, "pass": bool(ok), "detail": detail}
    if skipped:
        d["skipped"] = True
    return d


def _finish(checks):
    errors = [{"id": c["id"], "detail": c["detail"]} for c in checks if not c["pass"]]
    warnings = [{"id": c["id"], "detail": c["detail"]} for c in checks if c.get("skipped")]
    return {
        "pass": all(c["pass"] for c in checks),
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
        "skipped_checks": [c["id"] for c in checks if c.get("skipped")],
    }


def _png_size(path):
    try:
        with open(path, "rb") as f:
            h = f.read(24)
        if h[:8] == b"\x89PNG\r\n\x1a\n" and h[12:16] == b"IHDR":
            return struct.unpack(">II", h[16:24])
    except Exception:
        pass
    return None


_CORNER_CACHE = {}


def _png_corner_min_stdlib(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            return ("unsupported", "not_png")
        pos, w, h, bit_depth, color_type, interlace, idat = 8, 0, 0, None, None, None, []
        while pos + 8 <= len(data):
            ln = struct.unpack(">I", data[pos:pos + 4])[0]
            typ = data[pos + 4:pos + 8]
            chunk = data[pos + 8:pos + 8 + ln]
            pos += 12 + ln
            if typ == b"IHDR":
                w, h, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", chunk)
            elif typ == b"IDAT":
                idat.append(chunk)
            elif typ == b"IEND":
                break
        if bit_depth != 8 or color_type not in (2, 6) or interlace != 0:
            return ("unsupported", "bit_depth=%r color_type=%r interlace=%r"
                    % (bit_depth, color_type, interlace))
        bpp = 3 if color_type == 2 else 4
        stride = w * bpp
        raw = zlib.decompress(b"".join(idat))
        if len(raw) < (stride + 1) * h:
            return ("error", "truncated_idat: %d < %d" % (len(raw), (stride + 1) * h))
        filters = [raw[y * (stride + 1)] for y in range(h)]

        if all(ft == 0 for ft in filters):
            def px(x, y):
                off = y * (stride + 1) + 1 + x * bpp
                return (raw[off], raw[off + 1], raw[off + 2])
        else:
            prev = bytearray(stride)
            rows = {}
            for y in range(h):
                ft = filters[y]
                off = y * (stride + 1) + 1
                cur = bytearray(raw[off:off + stride])
                if ft == 1:
                    for i in range(bpp, stride):
                        cur[i] = (cur[i] + cur[i - bpp]) & 0xFF
                elif ft == 2:
                    for i in range(stride):
                        cur[i] = (cur[i] + prev[i]) & 0xFF
                elif ft == 3:
                    for i in range(stride):
                        left = cur[i - bpp] if i >= bpp else 0
                        cur[i] = (cur[i] + ((left + prev[i]) >> 1)) & 0xFF
                elif ft == 4:
                    for i in range(stride):
                        a = cur[i - bpp] if i >= bpp else 0
                        b = prev[i]
                        c = prev[i - bpp] if i >= bpp else 0
                        p = a + b - c
                        pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                        pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                        cur[i] = (cur[i] + pr) & 0xFF
                elif ft != 0:
                    return ("error", "bad_filter_type_%d_at_row_%d" % (ft, y))
                if y in (0, h - 1):
                    rows[y] = bytes(cur)
                prev = cur

            def px(x, y):
                off = x * bpp
                r = rows[y]
                return (r[off], r[off + 1], r[off + 2])

        corners = [px(0, 0), px(w - 1, 0), px(0, h - 1), px(w - 1, h - 1)]
        return ("ok", [min(c) for c in corners])
    except Exception as e:                                   # pragma: no cover
        return ("error", str(e))


def _corner_pixels(path):
    key = _norm(path)
    if key in _CORNER_CACHE:
        return _CORNER_CACHE[key]
    status, vals = _png_corner_min_stdlib(path)
    if status == "ok":
        result = ("ok", vals)
    elif status == "unsupported" and _PIL_AVAILABLE:
        try:
            with Image.open(path) as im:
                rgb = im.convert("RGB")
                w, h = rgb.size
                pts = [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]
                result = ("ok", [min(rgb.getpixel(p)) for p in pts])
        except Exception as e:                               # pragma: no cover
            result = ("error", str(e))
    elif status == "unsupported":
        result = ("unavailable", vals)
    else:
        result = ("error", vals)
    _CORNER_CACHE[key] = result
    return result


def _md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_solid_png(path, w, h, rgb=(255, 255, 255)):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9))
    png += chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)
    return path


# --------------------------------------------------------------------------- #
# shot / ref 解析                                                                  #
# --------------------------------------------------------------------------- #
def _ref_char_id(r):
    if isinstance(r, dict):
        return r.get("char_id") or r.get("name") or r.get("id")
    return str(r)


def _ref_path(r, anchors):
    if isinstance(r, dict):
        p = r.get("path") or r.get("image")
        if p:
            return p
        cid = _ref_char_id(r)
    else:
        cid = str(r)
    return (anchors.get(cid) or {}).get("path")


def _is_char_ref(r, anchors):
    if isinstance(r, dict):
        aid = str(r.get("asset_id") or "")
        kind = str(r.get("kind") or "")
        if aid.startswith("Char_") or kind == "char_anchor":
            return True
        if r.get("char_id") or r.get("name") or r.get("id"):
            return True
        p = r.get("path") or r.get("image") or ""
        if "portrait_anchors" in _norm(p).lower() or "/characters/" in _norm(p).lower():
            return True
        return False
    s = str(r)
    if s.startswith("Char_"):
        return True
    if s.startswith("Loc_") or s.startswith("Prop_"):
        return False
    return s in (anchors or {})


def _is_first_frame_path(p):
    return "first_frame" in _norm(p).lower()


def _all_ref_paths(shot, anchors):
    paths = []
    for r in shot.get("scene_references") or []:
        p = _ref_path(r, anchors)
        if p:
            paths.append(p)
    sb = shot.get("scene_base")
    if isinstance(sb, dict) and sb.get("path"):
        paths.append(sb["path"])
    elif isinstance(sb, str):
        paths.append(sb)
    return paths


def _any_cycle(cameras):
    parents = {c.get("idx"): c.get("parent_cam_idx") for c in cameras}
    for start in list(parents):
        seen, cur = set(), start
        while parents.get(cur) is not None:
            if cur in seen:
                return True
            seen.add(cur)
            cur = parents.get(cur)
            if cur is None:
                break
    return False


# --------------------------------------------------------------------------- #
# 入口 1：STAGE_2A_PRE                                                         #
# --------------------------------------------------------------------------- #
def validate_stage2a_pre(shot, anchors, camera_tree, character_baseline, bible=None):
    cfg = bible or DEFAULT_BIBLE
    shot = shot or {}
    anchors = anchors or {}
    camera_tree = camera_tree or {}
    character_baseline = character_baseline or {}
    checks = []

    vis = shot.get("vis_char_ids")
    refs = shot.get("scene_references")
    refs = refs if isinstance(refs, list) else []
    char_refs = [r for r in refs if _is_char_ref(r, anchors)]
    loc_prop_refs = [r for r in refs if not _is_char_ref(r, anchors)]
    char_paths = [_ref_path(r, anchors) for r in char_refs]
    char_ids = [_ref_char_id(r) for r in char_refs]
    vis_empty = isinstance(vis, list) and len(vis) == 0

    checks.append(_ck(
        "VIS_CHAR_IDS_IS_LIST", isinstance(vis, list),
        "vis_char_ids 必须是 list；纯奇观空镜必须显式写 []，不得为 None。实得 %r" % (vis,)))
    checks.append(_ck(
        "VIS_CHAR_IDS_NO_DUP",
        isinstance(vis, list) and len(vis) == len(set(vis)),
        "vis_char_ids 不得重复。实得 %r" % (vis,)))

    checks.append(_ck(
        "CHAR_REF_SET_EQUALS_VIS_IDS",
        set(char_ids) == set(vis or []),
        "set(角色锚点集合) == set(vis_char_ids)。char_refs=%r vis=%r" % (char_ids, vis)))
    checks.append(_ck(
        "CHAR_REF_COUNT_EQUALS_VIS_IDS",
        len(char_refs) == len(vis or []),
        "角色锚点数量必须等于 vis_char_ids 数量。 len(char_refs)=%d len(vis)=%d"
        % (len(char_refs), len(vis or []))))
    checks.append(_ck(
        "EMPTY_SHOT_NO_CHAR_ASSETS", (not vis_empty) or (len(char_refs) == 0),
        "vis_char_ids == [] 时 scene_references 不得含任何 Char_* 角色资产；"
        "但允许且应当挂 Loc_* / Prop_* 场景与道具资产。char_refs=%r" % (char_refs,)))
    if vis_empty:
        asset_ids = [str(r.get("asset_id") or "") if isinstance(r, dict) else str(r)
                     for r in loc_prop_refs]
        has_loc = any(a.startswith("Loc_") for a in asset_ids)
        has_prop = any(a.startswith("Prop_") for a in asset_ids)
        checks.append(_ck(
            "PURE_WONDER_HAS_LOC_PROP", has_loc and has_prop,
            "纯奇观镜须挂 Loc_* 场景空镜 + Prop_* 核心道具。asset_ids=%r has_loc=%s has_prop=%s"
            % (asset_ids, has_loc, has_prop)))
    else:
        checks.append(_ck(
            "PURE_WONDER_HAS_LOC_PROP", True,
            "非纯奇观镜，该判据不适用（N/A，显式标注）。"))

    bad_isolation = [p for p in char_paths if p and _is_first_frame_path(p)]
    checks.append(_ck(
        "ANCHOR_PATH_ISOLATION", not bad_isolation,
        "角色锚点路径不得落在任何 first_frames/ 目录下。命中=%r" % (bad_isolation,)))
    not_in_portrait = [p for p in char_paths if p and "portrait_anchors" not in _norm(p).lower()]
    checks.append(_ck(
        "ANCHOR_IN_PORTRAIT_ANCHORS_DIR", not not_in_portrait,
        "角色锚点必须存放在 portrait_anchors/ 目录。违规=%r" % (not_in_portrait,)))
    missing_files = [p for p in char_paths if not p or not os.path.isfile(p)]
    checks.append(_ck(
        "ANCHOR_FILES_EXIST", not missing_files,
        "所有角色锚点文件必须真实存在。缺失=%r" % (missing_files,)))

    cams = camera_tree.get("cameras") or []
    root_count = sum(1 for c in cams if c.get("parent_cam_idx") is None)
    sub = {
        "root_unique": (root_count == 1) if cams else True,
        "no_self_parent": all(c.get("parent_cam_idx") != c.get("idx") for c in cams),
        "no_cycle": not _any_cycle(cams),
        "cam_idx_consistent": (shot.get("cam_idx") == camera_tree.get("root_cam_idx")
                               == camera_tree.get("cam_idx")),
    }
    bad_sub = [k for k, v in sub.items() if not v]
    checks.append(_ck(
        "CAMERA_TREE_STRUCTURE", not bad_sub,
        "Camera Tree 结构判据。失败子项=%r 明细=%r" % (bad_sub, sub)))

    members = camera_tree.get("member_shot_ids")
    need_root = (not bool(shot.get("is_root"))) and (members is None or shot.get("shot_id") in members)
    sb = shot.get("scene_base")
    sb_path = sb.get("path") if isinstance(sb, dict) else sb
    sb_role = sb.get("role") if isinstance(sb, dict) else None
    root_frame = camera_tree.get("root_frame")
    if not need_root:
        root_ok, root_detail = True, "本镜为 root 或非同树镜，无需挂载 scene_base（M3）。"
    else:
        root_ok = (sb is not None and sb_path == root_frame and sb_role == "RootFrame")
        root_detail = ("同 Camera Tree 镜必须挂 root frame 作 scene_base（role=RootFrame）。"
                       "实得 scene_base=%r root_frame=%r" % (sb, root_frame))
    checks.append(_ck("ROOT_FRAME_LOCKED", root_ok, root_detail))

    checks.append(_ck(
        "SCENE_REFERENCES_MAX_8", len(refs) <= 8,
        "len(scene_references) <= 8。实得 %d" % len(refs)))
    norm_all = [_norm(p) for p in _all_ref_paths(shot, anchors)]
    checks.append(_ck(
        "NO_DUPLICATE_REFERENCE_PATHS", len(norm_all) == len(set(norm_all)),
        "参考图路径不得重复。全部参考=%r" % (norm_all,)))

    # M4：角色基线锁（通用化）
    cb = cfg.get("character_baseline") or {}
    baseline_law = cb.get("law", "Character Baseline Law")
    checks.append(_ck(
        "BASELINE_LAW", character_baseline.get("law") == baseline_law,
        "character_baseline.law 必须等于 %r。实得 %r"
        % (baseline_law, character_baseline.get("law"),)))
    lead_src = (character_baseline.get("lead_source")
                or (anchors.get("Lead") or {}).get("source") or "")
    anchor_basename = cb.get("anchor_basename", "anchor_lead.png")
    checks.append(_ck(
        "LEAD_SOURCE_IS_EP01_ANCHOR",
        os.path.basename(_norm(lead_src)) == anchor_basename,
        "主角权威基线源必须为 %r（第一集形象）。实得 %r" % (anchor_basename, lead_src)))
    exterior_lock_token = cb.get("exterior_lock_token", "very short rounded muzzle")
    base_lock = str(character_baseline.get("exterior_lock") or "")
    prompt = str(shot.get("visual_prompt") or "")
    lock_ok = (exterior_lock_token in base_lock
               and (len(vis or []) == 0 or exterior_lock_token in prompt))
    checks.append(_ck(
        "EXTERIOR_LOCK_PRESENT", lock_ok,
        "外形锁须含 %r；每镜 visual_prompt 必须逐字写全角色外形锁。"
        "baseline_has_token=%s prompt_has_token=%s"
        % (exterior_lock_token, exterior_lock_token in base_lock,
           exterior_lock_token in prompt)))
    long_snout_bans = cb.get("long_snout_bans") or []
    neg_blob = " ".join([str(shot.get("negative_prompt") or ""),
                         str(character_baseline.get("negative") or "")]).lower()
    ban_hits = [b for b in long_snout_bans if b in neg_blob]
    checks.append(_ck(
        "NEGATIVE_HAS_LONG_SNOUT_BAN", len(ban_hits) >= 1,
        "negative 必须含外形漂移禁令（M4）。命中=%r" % (ban_hits,)))
    checks.append(_ck(
        "CHARACTER_PROPORTION_NOT_INHERITED",
        camera_tree.get("character_proportion_must_not_be_inherited") is True,
        "root frame 只作环境与道具基准，character_proportion_must_not_be_inherited 必须为 True。"
        "实得 %r" % (camera_tree.get("character_proportion_must_not_be_inherited"),)))

    forbidden_ref = cfg.get("forbidden_frame_reference", "first_frame_01")
    ff01_hits = [p for p in _all_ref_paths(shot, anchors)
                 if forbidden_ref in _norm(p).lower()]
    checks.append(_ck(
        "FORBIDDEN_FRAME_NOT_REFERENCED", not ff01_hits,
        "带复杂背景的成片帧（%r）不得出现在任何参考里。命中=%r" % (forbidden_ref, ff01_hits)))

    return _finish(checks)


# --------------------------------------------------------------------------- #
# 入口 2：GATE_2A_POST                                                         #
# --------------------------------------------------------------------------- #
def validate_gate2a_post(frame_path, root_frame_path, anchor_paths, expected_frozen_md5, bible=None):
    cfg = bible or DEFAULT_BIBLE
    expected_size = _expected_size(cfg)
    anchor_paths = list(anchor_paths or [])
    expected_frozen_md5 = dict(expected_frozen_md5 or {})
    checks = []
    fsize = _png_size(frame_path)

    checks.append(_ck(
        "FRAME_SIZE_EXPECTED", fsize == expected_size,
        "成图尺寸必须为 %r 竖屏 PNG。实得 %r" % (list(expected_size), fsize)))
    checks.append(_ck(
        "PORTRAIT_ORIENTATION", bool(fsize and fsize[0] < fsize[1]),
        "必须竖屏 w < h。实得 %r" % (fsize,)))

    rsize = _png_size(root_frame_path)
    checks.append(_ck(
        "ROOT_SIZE_EQUALS_FRAME", bool(fsize and rsize == fsize),
        "root 与成图尺寸必须一致。root=%r frame=%r" % (rsize, fsize)))

    bad_sizes = [p for p in anchor_paths if _png_size(p) != fsize or fsize is None]
    checks.append(_ck(
        "ALL_REFERENCE_SIZES_MATCH", not bad_sizes,
        "所有参考图尺寸必须与成图一致。不一致=%r" % (bad_sizes,)))

    corner_fail, corner_skip, corner_err = [], [], []
    for p in anchor_paths:
        status, vals = _corner_pixels(p)
        if status == "ok":
            if not all(v >= 250 for v in vals):
                corner_fail.append({"path": _norm(p), "corners": vals})
        elif status == "unavailable":
            corner_skip.append(_norm(p))
        else:
            corner_err.append({"path": _norm(p), "error": vals})
    if corner_err:
        checks.append(_ck("PURE_WHITE_ANCHOR_CORNERS", False,
                          "锚点解码失败（不静默通过）：%r" % (corner_err,)))
    elif corner_skip:
        checks.append(_ck(
            "PURE_WHITE_ANCHOR_CORNERS", True,
            "STDLIB unsupported PNG variant -> WHITE-CORNER CHECK SKIPPED。skipped_paths=%r"
            % (corner_skip,), skipped=True))
    else:
        checks.append(_ck(
            "PURE_WHITE_ANCHOR_CORNERS", not corner_fail,
            "纯白底锚点四角像素 min(px) >= 250。未达标=%r" % (corner_fail,)))

    checks.append(_ck(
        "ROOT_FILE_NON_EMPTY",
        os.path.isfile(root_frame_path) and os.path.getsize(root_frame_path) > 0,
        "root 文件必须存在且非空。path=%r" % (_norm(root_frame_path),)))

    frozen_count = cfg.get("frozen_frame_count", FROZEN_FRAME_COUNT)
    checks.append(_ck(
        "FROZEN_FRAME_COUNT_EXPECTED", len(expected_frozen_md5) == frozen_count,
        "人类锁定保留的冻结首帧必须恰为 %d 张。实得 %d"
        % (frozen_count, len(expected_frozen_md5))))

    for p, exp in sorted(expected_frozen_md5.items(), key=lambda kv: _norm(kv[0])):
        cid = "FROZEN_MD5:" + os.path.basename(_norm(p))
        if not os.path.isfile(p):
            checks.append(_ck(cid, False, "冻结图文件缺失：%s" % _norm(p)))
            continue
        actual = _md5(p)
        checks.append(_ck(
            cid, actual == str(exp),
            "冻结图 md5 与期望一致。path=%s expected=%s actual=%s"
            % (_norm(p), exp, actual)))

    return _finish(checks)


# --------------------------------------------------------------------------- #
# self_test                                                                     #
# --------------------------------------------------------------------------- #
def _fixtures(td):
    portrait = os.path.join(td, "portrait_anchors")
    ff_dir = os.path.join(td, "assets", "first_frames")
    os.makedirs(portrait, exist_ok=True)
    os.makedirs(ff_dir, exist_ok=True)

    lead = _write_solid_png(os.path.join(portrait, "lead_pure_white.png"), 1080, 1920)
    mentor = _write_solid_png(os.path.join(portrait, "mentor_pure_white.png"), 1080, 1920)
    nonwhite = _write_solid_png(os.path.join(portrait, "lead_colored_bg.png"), 1080, 1920, (10, 20, 30))
    ff01 = _write_solid_png(os.path.join(ff_dir, "first_frame_01.png"), 1080, 1920, (60, 60, 80))
    root = _write_solid_png(os.path.join(ff_dir, "first_frame_03.png"), 1080, 1920, (30, 40, 60))
    frame = _write_solid_png(os.path.join(td, "first_frame_redraw.png"), 1080, 1920, (200, 210, 220))
    frame_wrong = _write_solid_png(os.path.join(td, "frame_1600x900.png"), 1600, 900)
    vault_loc = _write_solid_png(
        os.path.join(td, "vault", "locations", "Loc_Home_Bed.png"), 1080, 1920, (20, 30, 60))
    vault_prop = _write_solid_png(
        os.path.join(td, "vault", "props", "Prop_KeyItem.png"), 1080, 1920, (200, 170, 90))

    frozen = {}
    for name in ("first_frame_01.png", "first_frame_02.png", "first_frame_04.png",
                 "first_frame_08.png", "first_frame_09.png"):
        p = _write_solid_png(os.path.join(td, "frozen", name), 1080, 1920, (90, 100, 120))
        frozen[p] = _md5(p)

    lead_src = os.path.join(td, "ep01", "assets", "anchor_lead.png")
    return {
        "lead": lead, "mentor": mentor, "nonwhite": nonwhite, "ff01": ff01,
        "root": root, "frame": frame, "frame_wrong": frame_wrong,
        "loc": vault_loc, "prop": vault_prop,
        "frozen": frozen, "lead_src": lead_src,
    }


def _baseline(fx, with_token=True):
    cb = DEFAULT_BIBLE["character_baseline"]
    return {
        "law": cb["law"],
        "lead_source": fx["lead_src"],
        "exterior_lock": (
            "big round head, very short rounded muzzle, small round black nose, tiny mouth, "
            "huge round eyes, wide fluffy cheeks, rounded chibi cute cartoon" if with_token
            else "big round head, long narrow snout"),
        "negative": ", ".join(cb["long_snout_bans"]),
    }


def _anchors(fx, lead_path=None):
    return {
        "Lead": {"path": lead_path or fx["lead"], "source": fx["lead_src"]},
        "Mentor": {"path": fx["mentor"], "source": os.path.join(os.path.dirname(fx["lead_src"]), "anchor_mentor.png")},
    }


def _camera_tree(fx):
    return {
        "root_frame": fx["root"],
        "root_cam_idx": 0,
        "cam_idx": 0,
        "member_shot_ids": ["shot_%02d" % i for i in range(1, 10)],
        "character_proportion_must_not_be_inherited": True,
        "cameras": [
            {"idx": 0, "parent_cam_idx": None, "parent_shot_idx": None},
            {"idx": 1, "parent_cam_idx": 0, "parent_shot_idx": 0},
        ],
    }


def _shot(fx, shot_id, vis, refs, with_lock=True, with_negative=True):
    cb = DEFAULT_BIBLE["character_baseline"]
    return {
        "shot_id": shot_id,
        "vis_char_ids": vis,
        "scene_references": refs,
        "scene_base": {"role": "RootFrame", "path": fx["root"]},
        "cam_idx": 0,
        "is_root": False,
        "visual_prompt": (
            "soft watercolor, big round head, very short rounded muzzle, small round black nose, "
            "huge round eyes, wide fluffy cheeks, rounded chibi cute cartoon" if with_lock
            else "soft watercolor night sky, no character described"),
        "negative_prompt": ", ".join(cb["long_snout_bans"]) if with_negative else "",
    }


def _fail_ids(result):
    return [c["id"] for c in result["checks"] if not c["pass"]]


def self_test(bible=None):
    import tempfile
    bible = bible or DEFAULT_BIBLE
    positives, negatives, failed = [], [], []

    with tempfile.TemporaryDirectory(prefix="v37_guard_") as td:
        fx = _fixtures(td)
        bl = _baseline(fx)
        an = _anchors(fx)
        ct = _camera_tree(fx)

        pos_defs = [
            ("pos_shot_03_single_lead",
             _shot(fx, "shot_03", ["Lead"], [{"char_id": "Lead", "path": fx["lead"]}])),
            ("pos_shot_05_single_lead",
             _shot(fx, "shot_05", ["Lead"], [{"char_id": "Lead", "path": fx["lead"]}])),
            ("pos_shot_07_two_chars",
             _shot(fx, "shot_07", ["Lead", "Mentor"],
                   [{"char_id": "Lead", "path": fx["lead"]},
                    {"char_id": "Mentor", "path": fx["mentor"]}])),
            ("pos_shot_06_pure_wonder_loc_prop",
             _shot(fx, "shot_06", [],
                   [{"asset_id": "Loc_Home_Bed", "path": fx["loc"]},
                    {"asset_id": "Prop_KeyItem", "path": fx["prop"]}])),
        ]
        for name, shot in pos_defs:
            r = validate_stage2a_pre(shot, an, ct, bl, bible)
            rec = {"case": name, "pass": r["pass"], "failing_checks": _fail_ids(r),
                   "checks_total": len(r["checks"])}
            positives.append(rec)
            if not r["pass"]:
                failed.append(name)

        post = validate_gate2a_post(fx["frame"], fx["root"],
                                    [fx["lead"], fx["mentor"]], fx["frozen"], bible)
        rec = {"case": "pos_gate2a_post_frozen_md5_correct", "pass": post["pass"],
               "failing_checks": _fail_ids(post), "checks_total": len(post["checks"]),
               "skipped_checks": post["skipped_checks"]}
        positives.append(rec)
        if not post["pass"]:
            failed.append("pos_gate2a_post_frozen_md5_correct")

        neg_cases = []
        s = _shot(fx, "shot_06", [], [{"char_id": "Lead", "path": fx["lead"]}])
        neg_cases.append(("neg_shot06_has_lead", validate_stage2a_pre(s, an, ct, bl, bible)))
        s = _shot(fx, "shot_07", ["Lead", "Mentor"],
                  [{"char_id": "Lead", "path": fx["lead"]}])
        neg_cases.append(("neg_shot07_missing_mentor", validate_stage2a_pre(s, an, ct, bl, bible)))
        s = _shot(fx, "shot_03", ["Lead"], [{"char_id": "Lead", "path": fx["ff01"]}])
        neg_cases.append(("neg_anchor_is_forbidden_frame",
                          validate_stage2a_pre(s, _anchors(fx, fx["ff01"]), ct, bl, bible)))
        neg_cases.append(("neg_frame_1600x900",
                          validate_gate2a_post(fx["frame_wrong"], fx["root"],
                                               [fx["lead"], fx["mentor"]], fx["frozen"], bible)))
        s = _shot(fx, "shot_03", ["Lead"],
                  [{"char_id": "Lead", "path": fx["lead"]}], with_lock=False)
        neg_cases.append(("neg_missing_exterior_lock", validate_stage2a_pre(s, an, ct, bl, bible)))
        neg_cases.append(("neg_nonwhite_anchor",
                          validate_gate2a_post(fx["frame"], fx["root"],
                                               [fx["nonwhite"], fx["mentor"]], fx["frozen"], bible)))

        for name, r in neg_cases:
            caught = (r["pass"] is False)
            rec = {"case": name, "caught_FAIL": caught, "triggered_fail_ids": _fail_ids(r)}
            negatives.append(rec)
            if not caught:
                failed.append(name)

    report = {
        "self_test": "PASS" if not failed else "FAIL",
        "guard_version": "v37_continuity_guard.py (v5.0 universal)",
        "pil_available": _PIL_AVAILABLE,
        "pil_required": False,
        "positive_cases": positives,
        "negative_cases": negatives,
        "failed_cases": failed,
        "positive_count": len(positives),
        "negative_count": len(negatives),
    }
    print(json.dumps(report, ensure_ascii=True, indent=2))
    print("SELF_TEST_RESULT=%s positives=%d negatives=%d failed=%d"
          % (report["self_test"], len(positives), len(negatives), len(failed)))
    return 0 if not failed else 1


if __name__ == "__main__":
    args = sys.argv[1:]
    bible = None
    if "--bible" in args:
        bible = load_bible(args[args.index("--bible") + 1])
    if "--self-test" in args:
        raise SystemExit(self_test(bible))
    print("usage: python v37_continuity_guard.py --self-test [--bible <series_bible.json>]")
