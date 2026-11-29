#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""studio_toolkit / studio_flow_driver.py —— 资产硬绑定 + 同场景接力锁单器（v6.0 M6.3）

================================================================================
【维度 3 + 维度 9】确定性锁单器 + 回执强校验器（Deterministic Plan-Lock & Receipt-Verifier）

架构务实原则（严禁写假 Mock）：flow-mcp 由 Agent 宿主层调用，Python 无法直接通过
本地端口/CLI 调通。故本脚本【不伪造假网络请求】，只负责：
  1. plan-frame   生成首帧执行锁单 02_assets/flow_frame_plan.json（项目单例锁 + 资产硬指针
                  绑定 + 同场景跨镜自动接力垫图）；
  2. plan-video   生成 I2V 视频执行锁单 04_clips/flow_video_plan.json（first_frame 硬绑定）；
  3. verify-receipt 强校验实际产出与锁单一致（缺挂/偏差即 EXIT 99）。

CLI：
  python studio_flow_driver.py plan-frame --ep-dir <path> --bible <path> [--shot <id> | --all]
  python studio_flow_driver.py plan-video --ep-dir <path> --bible <path>
  python studio_flow_driver.py verify-receipt --plan <plan.json> --receipt <receipt.json>
  python studio_flow_driver.py --self-test
退出码：0=成功；1=参数错误；99=熔断（CIRCUIT_BREAKER_HALT）。
依赖：仅 Python 标准库。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

CIRCUIT_BREAKER_HALT = 99


class CircuitBreakerHalt(Exception):
    def __init__(self, reason: str, detail: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail or {}


# --------------------------------------------------------------------------- #
# 工具
# --------------------------------------------------------------------------- #
def _read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def _md5_file(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve_storyboard(ep_dir: str) -> str:
    for p in (os.path.join(ep_dir, "01_story", "storyboard.json"),
              os.path.join(ep_dir, "storyboard.json")):
        if os.path.isfile(p):
            return p
    raise CircuitBreakerHalt("storyboard.json 缺失（ep-dir=%s）" % ep_dir)


def _resolve_compiled(ep_dir: str) -> dict:
    p = os.path.join(ep_dir, "02_assets", "compiled_prompts.json")
    if not os.path.isfile(p):
        raise CircuitBreakerHalt("compiled_prompts.json 缺失，请先运行 prompt_compiler.py")
    return _read_json(p)


def _assert_compiled_fresh(ep_dir: str, bible_path: str, compiled: dict) -> None:
    """plan-frame/plan-video 读取 compiled_prompts.json 前强制校验其 storyboard_md5 /
    bible_md5 与磁盘一致，脱节即熔断（严禁基于过期编译产物锁单）。"""
    sb_path = _resolve_storyboard(ep_dir)
    sb_md5 = _md5_file(sb_path)
    bible_md5 = _md5_file(bible_path)
    if compiled.get("storyboard_md5") != sb_md5:
        raise CircuitBreakerHalt(
            "compiled_prompts.json 与 storyboard.json 脱节，请重新运行 prompt_compiler.py",
            {"compiled": compiled.get("storyboard_md5"), "disk": sb_md5})
    if compiled.get("bible_md5") != bible_md5:
        raise CircuitBreakerHalt(
            "compiled_prompts.json 与 series_bible.json 脱节，请重新运行 prompt_compiler.py",
            {"compiled": compiled.get("bible_md5"), "disk": bible_md5})


def _flow_project(bible: dict) -> dict:
    fp = (bible.get("flow_project") or {})
    return fp


# --------------------------------------------------------------------------- #
# 角色资产硬指针（消除 asset:asset: 双前缀）
# --------------------------------------------------------------------------- #
def _asset_tag(char_ids: dict, c: str) -> str:
    raw = str(char_ids.get(c, c))
    return raw if raw.startswith("asset:") else "asset:" + raw


# --------------------------------------------------------------------------- #
# plan-frame
# --------------------------------------------------------------------------- #
def plan_frame(ep_dir: str, bible_path: str, shot_filter: str | None) -> dict:
    bible = _read_json(bible_path)
    sb_path = _resolve_storyboard(ep_dir)
    sb = _read_json(sb_path)
    compiled = _resolve_compiled(ep_dir)
    _assert_compiled_fresh(ep_dir, bible_path, compiled)

    fp = _flow_project(bible)
    flow_project_url = fp.get("flow_project_url")
    if not flow_project_url:
        raise CircuitBreakerHalt(
            "flow_project_url 未配置（series_bible.json#flow_project），严禁 Agent 擅自新建项目",
            {"flow_project": fp})

    shots = sb.get("shots") or []
    compiled_by_id = {c.get("shot_id"): c for c in compiled.get("shots", [])}
    char_ids = bible.get("character_asset_ids") or {}

    # 场景锚点路径（locations 兼容 dict / list）
    location_anchors = {}
    locs = bible.get("locations") or {}
    if isinstance(locs, dict):
        for k, v in locs.items():
            if isinstance(v, dict):
                location_anchors[k] = v.get("empty_plate_path") or v.get("asset_path")
    elif isinstance(locs, list):
        for l in locs:
            if isinstance(l, dict):
                location_anchors[l.get("loc_id")] = l.get("empty_plate_path") or l.get("asset_path")
    # location_anchor_paths 显式映射优先
    lap = bible.get("location_anchor_paths") or {}
    if isinstance(lap, dict):
        location_anchors.update(lap)

    # 已落盘首帧索引（shot_id -> first_frame_path），只收录磁盘真实存在非空的
    landed_first_frames = {}
    style_lock = os.path.join(ep_dir, "02_assets", "style_lock.json")
    if os.path.isfile(style_lock):
        try:
            sl = _read_json(style_lock)
            for va in (sl.get("shot_visual_assets") or []):
                sid = va.get("shot_id")
                ffp = va.get("first_frame_path")
                if sid and ffp:
                    abs_ffp = ffp if os.path.isabs(ffp) else os.path.join(ep_dir, ffp)
                    if os.path.isfile(abs_ffp) and os.path.getsize(abs_ffp) > 0:
                        landed_first_frames[sid] = ffp
        except Exception:
            pass

    plan_shots = []
    for idx, shot in enumerate(shots):
        sid = shot.get("shot_id") or ("shot_%02d" % (idx + 1))
        if shot_filter and shot_filter != sid:
            continue

        ckeys = shot.get("character_keys") or []
        required_asset_ids = [_asset_tag(char_ids, c) for c in ckeys]

        # 同场景跨镜自动接力垫图（Dimension 9）：扫描当前镜之前、同 scene_id 的首个已落盘镜
        scene_id = shot.get("scene_id", "")
        required_reference_images = []
        relay_source = None
        relay_pending = None
        # 先找同场景前序已落盘首帧
        for j in range(idx):
            prev = shots[j]
            if prev.get("scene_id") == scene_id and scene_id:
                prev_sid = prev.get("shot_id")
                if prev_sid in landed_first_frames:
                    required_reference_images.append({
                        "path": landed_first_frames[prev_sid],
                        "relay_source": "sibling_shot_%s" % prev_sid,
                    })
                    relay_source = "sibling_shot_%s" % prev_sid
                    break
        # 同场景前序镜存在但尚未落盘 → 显式标记 relay_pending（禁止静默退化为 scene_plate）
        if not required_reference_images:
            for j in range(idx):
                prev = shots[j]
                if prev.get("scene_id") == scene_id and scene_id:
                    prev_sid = prev.get("shot_id")
                    relay_pending = "sibling_shot_%s" % prev_sid
                    break
        # 无前序同场景镜 → 回退场景母版空镜
        if not required_reference_images and relay_pending is None \
                and scene_id in location_anchors and location_anchors[scene_id]:
            required_reference_images.append({
                "path": location_anchors[scene_id],
                "relay_source": "scene_plate_%s" % scene_id,
            })
            relay_source = "scene_plate_%s" % scene_id

        comp = compiled_by_id.get(sid, {})
        shot_entry = {
            "shot_id": sid,
            "scene_id": scene_id,
            "character_keys": ckeys,
            "required_asset_ids": required_asset_ids,
            "required_reference_images": required_reference_images,
            "relay_source": relay_source,
            "prompt": comp.get("nano_banana_prompt", ""),
        }
        if relay_pending is not None:
            shot_entry["relay_pending"] = relay_pending
        plan_shots.append(shot_entry)

    # --shot 增量合并：读取已有 flow_frame_plan.json，仅更新对应镜头，不擦除其他已锁镜头
    out_path = os.path.join(ep_dir, "02_assets", "flow_frame_plan.json")
    if shot_filter and os.path.isfile(out_path):
        existing = _read_json(out_path)
        existing_shots = {s.get("shot_id"): s for s in existing.get("shots", [])}
        for entry in plan_shots:
            existing_shots[entry["shot_id"]] = entry
        # 保持原始镜头顺序：先现有顺序，再追加新锁镜头
        ordered = [existing_shots[k] for k in existing_shots]
        plan_shots = ordered

    plan = {
        "schema": "flow_frame_plan/v1",
        "flow_project_url": flow_project_url,
        "flow_project_id": fp.get("flow_project_id"),
        "required_action": "flow_open_project",
        "forbid_new_project": True,
        "shots": plan_shots,
    }
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)
    return plan


# --------------------------------------------------------------------------- #
# plan-video
# --------------------------------------------------------------------------- #
def plan_video(ep_dir: str, bible_path: str) -> dict:
    bible = _read_json(bible_path)
    sb_path = _resolve_storyboard(ep_dir)
    sb = _read_json(sb_path)
    compiled = _resolve_compiled(ep_dir)
    _assert_compiled_fresh(ep_dir, bible_path, compiled)

    fp = _flow_project(bible)
    flow_project_url = fp.get("flow_project_url")
    if not flow_project_url:
        raise CircuitBreakerHalt(
            "flow_project_url 未配置，严禁 Agent 擅自新建项目", {"flow_project": fp})

    shots = sb.get("shots") or []
    compiled_by_id = {c.get("shot_id"): c for c in compiled.get("shots", [])}

    # 已落盘首帧（style_lock）
    first_frames = {}
    style_lock = os.path.join(ep_dir, "02_assets", "style_lock.json")
    if os.path.isfile(style_lock):
        sl = _read_json(style_lock)
        for va in (sl.get("shot_visual_assets") or []):
            sid = va.get("shot_id")
            ffp = va.get("first_frame_path")
            if sid and ffp:
                first_frames[sid] = ffp

    plan_shots = []
    for idx, shot in enumerate(shots):
        sid = shot.get("shot_id") or ("shot_%02d" % (idx + 1))
        route = shot.get("route_type", "generative")
        if route != "generative":
            # 非 generative（programmatic）镜不进 I2V 锁单
            continue
        ffp = first_frames.get(sid)
        if not ffp:
            raise CircuitBreakerHalt(
                "generative 镜缺少已验收 first_frame_path，禁止退化为静态图",
                {"shot_id": sid})
        abs_ffp = ffp if os.path.isabs(ffp) else os.path.join(ep_dir, ffp)
        if not os.path.isfile(abs_ffp) or os.path.getsize(abs_ffp) == 0:
            raise CircuitBreakerHalt(
                "first_frame 文件缺失或空：%s" % abs_ffp, {"shot_id": sid})
        comp = compiled_by_id.get(sid, {})
        plan_shots.append({
            "shot_id": sid,
            "first_frame_path": ffp,
            "first_frame_md5": _md5_file(abs_ffp),
            "veo_i2v_prompt": comp.get("veo_i2v_prompt", ""),
            "forbid_static": True,
        })

    plan = {
        "schema": "flow_video_plan/v1",
        "flow_project_url": flow_project_url,
        "flow_project_id": fp.get("flow_project_id"),
        "required_action": "flow_open_project",
        "forbid_new_project": True,
        "shots": plan_shots,
    }
    out_path = os.path.join(ep_dir, "04_clips", "flow_video_plan.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)
    return plan


# --------------------------------------------------------------------------- #
# verify-receipt
# --------------------------------------------------------------------------- #
def verify_receipt(plan_path: str, receipt_path: str) -> dict:
    if not os.path.isfile(plan_path):
        raise CircuitBreakerHalt("锁单缺失：%s" % plan_path)
    if not os.path.isfile(receipt_path):
        raise CircuitBreakerHalt("回执缺失：%s" % receipt_path)
    plan = _read_json(plan_path)
    receipt = _read_json(receipt_path)

    schema = plan.get("schema", "")
    problems = []

    # 项目单例锁（两种 schema 均校验）
    if receipt.get("flow_project_url") != plan.get("flow_project_url"):
        problems.append({"field": "flow_project_url",
                         "expect": plan.get("flow_project_url"),
                         "actual": receipt.get("flow_project_url")})
    if receipt.get("flow_project_id") != plan.get("flow_project_id"):
        problems.append({"field": "flow_project_id",
                         "expect": plan.get("flow_project_id"),
                         "actual": receipt.get("flow_project_id")})

    plan_shots = {s.get("shot_id"): s for s in plan.get("shots", [])}
    receipt_shots = {s.get("shot_id"): s for s in receipt.get("shots", [])}

    # plan_path 所在单集根目录（flow_frame_plan.json 位于 <ep>/02_assets/ 下，
    # 故根目录为 02_assets 的上一级），用于相对路径回退解析。
    plan_root = os.path.dirname(os.path.dirname(os.path.abspath(plan_path)))

    def _resolve_prod(p: str) -> str:
        """产物路径解析：绝对路径直接用；相对路径先按 cwd 试，再回退 plan_root。"""
        if os.path.isabs(p):
            return p
        if os.path.isfile(p):
            return p
        return os.path.join(plan_root, p)

    if schema == "flow_frame_plan/v1":
        for sid, ps in plan_shots.items():
            rs = receipt_shots.get(sid)
            if rs is None:
                problems.append({"shot_id": sid, "error": "回执缺该镜"})
                continue
            # ① relay_pending 非空 → 前序镜尚未落盘，直接判违规熔断
            if ps.get("relay_pending"):
                problems.append({"shot_id": sid, "error": "relay_pending 未消解",
                                 "relay_pending": ps.get("relay_pending"),
                                 "hint": "须待前序镜落盘后重跑 plan-frame --shot %s 再生成" % sid})
            # 资产硬绑定校验
            bound = set(rs.get("bound_asset_ids") or [])
            required = set(ps.get("required_asset_ids") or [])
            if required - bound:
                problems.append({"shot_id": sid, "error": "漏挂资产",
                                 "missing_asset_ids": sorted(required - bound)})
            # 参考图校验
            ref_plan = [r.get("path") for r in ps.get("required_reference_images", [])]
            ref_receipt = [r.get("path") for r in rs.get("reference_images", [])]
            missing_ref = [r for r in ref_plan if r not in ref_receipt]
            if missing_ref:
                problems.append({"shot_id": sid, "error": "漏挂参考图",
                                 "missing_reference_images": missing_ref})
            # ②③ 产物文件磁盘存在非空（output_path / first_frame_path / generated_video_path / output_files）
            out_candidates = []
            for k in ("output_path", "first_frame_path", "generated_video_path"):
                if rs.get(k):
                    out_candidates.append(rs[k])
            out_candidates += rs.get("output_files") or rs.get("outputs") or []
            if not out_candidates:
                problems.append({"shot_id": sid, "error": "回执缺产物路径"})
            for out in out_candidates:
                abs_out = _resolve_prod(out)
                if not os.path.isfile(abs_out) or os.path.getsize(abs_out) == 0:
                    problems.append({"shot_id": sid, "error": "产物文件缺失或空",
                                     "file": out})
    elif schema == "flow_video_plan/v1":
        for sid, ps in plan_shots.items():
            rs = receipt_shots.get(sid)
            if rs is None:
                problems.append({"shot_id": sid, "error": "回执缺该镜"})
                continue
            # first_frame_path / first_frame_md5 与锁单一致
            if rs.get("first_frame_path") != ps.get("first_frame_path"):
                problems.append({"shot_id": sid, "error": "first_frame_path 与锁单不一致",
                                 "expect": ps.get("first_frame_path"),
                                 "actual": rs.get("first_frame_path")})
            if rs.get("first_frame_md5") != ps.get("first_frame_md5"):
                problems.append({"shot_id": sid, "error": "first_frame_md5 与锁单不一致",
                                 "expect": ps.get("first_frame_md5"),
                                 "actual": rs.get("first_frame_md5")})
            if not rs.get("first_frame_md5"):
                problems.append({"shot_id": sid, "error": "回执缺 first_frame_md5"})
            # 首帧文件磁盘真实存在非空（相对路径按 plan_root 回退解析）
            ffp = rs.get("first_frame_path")
            if ffp:
                abs_ffp = _resolve_prod(ffp)
                if not os.path.isfile(abs_ffp) or os.path.getsize(abs_ffp) == 0:
                    problems.append({"shot_id": sid, "error": "first_frame_path 磁盘缺失或空",
                                     "file": ffp})
            # is_static 不得为 true（forbid_static 未被违背）
            if ps.get("forbid_static") and rs.get("is_static") is True:
                problems.append({"shot_id": sid, "error": "违背 forbid_static，is_static=true"})
            # output_video_path 磁盘真实存在非空（相对路径按 plan_root 回退解析）
            ovp = rs.get("output_video_path")
            if not ovp:
                problems.append({"shot_id": sid, "error": "回执缺 output_video_path"})
            else:
                abs_ovp = _resolve_prod(ovp)
                if not os.path.isfile(abs_ovp) or os.path.getsize(abs_ovp) == 0:
                    problems.append({"shot_id": sid, "error": "output_video_path 缺失或空",
                                     "file": ovp})
    else:
        raise CircuitBreakerHalt("未知锁单 schema：%s" % schema)

    if problems:
        raise CircuitBreakerHalt(
            "verify-receipt 熔断：回执与锁单不一致，拦截放行",
            {"problems": problems})

    return {"schema": "verify_receipt/v1", "verified": True,
            "plan": os.path.basename(plan_path), "receipt": os.path.basename(receipt_path),
            "shot_count": len(plan_shots)}


# --------------------------------------------------------------------------- #
# self-test
# --------------------------------------------------------------------------- #
def self_test() -> int:
    import tempfile
    checks = []
    tmp = tempfile.mkdtemp()

    # 构造 2 镜同 scene_id 夹具
    bible = {
        "series_id": "test", "art_style": {"style_prefix_prompt": "soft", "negative_prompt": []},
        "character_asset_ids": {"char_a": "Char_A"},
        "locations": {"loc_1": {"empty_plate_path": "02_assets/plate_loc1.png"}},
        "flow_project": {"flow_project_id": "fp_1", "flow_project_url": "https://flow/1",
                         "singleton_locked": True},
        "voice_bindings": {"narrator": {"voice_id": "v", "calibrated_speed": 0.92}},
    }
    shots = [
        {"shot_id": "shot_01", "scene_id": "loc_1", "character_keys": ["char_a"],
         "voice_key": "narrator", "t0_first_frame_onset": "a", "t1_motion_trajectory": "b",
         "camera_move_enum": "STATIC", "sfx_foley": "x", "dialogue_text": "你好"},
        {"shot_id": "shot_02", "scene_id": "loc_1", "character_keys": ["char_a"],
         "voice_key": "narrator", "t0_first_frame_onset": "c", "t1_motion_trajectory": "d",
         "camera_move_enum": "STATIC", "sfx_foley": "y", "dialogue_text": "你好"},
    ]
    ep_dir = os.path.join(tmp, "ep01")
    os.makedirs(os.path.join(ep_dir, "01_story"), exist_ok=True)
    os.makedirs(os.path.join(ep_dir, "02_assets"), exist_ok=True)
    os.makedirs(os.path.join(ep_dir, "04_clips"), exist_ok=True)
    bible_path = os.path.join(tmp, "series_bible.json")
    sb_path = os.path.join(ep_dir, "01_story", "storyboard.json")
    with open(bible_path, "w", encoding="utf-8") as f:
        json.dump(bible, f, ensure_ascii=False)
    with open(sb_path, "w", encoding="utf-8") as f:
        json.dump({"shots": shots}, f, ensure_ascii=False)

    # 生成 compiled_prompts（用手写最小结构模拟，含 storyboard_md5/bible_md5 供 fresh 校验）
    sb_md5 = _md5_file(sb_path)
    bible_md5 = _md5_file(bible_path)
    compiled = {
        "storyboard_md5": sb_md5,
        "bible_md5": bible_md5,
        "shots": [
            {"shot_id": "shot_01", "nano_banana_prompt": "p1", "veo_i2v_prompt": "v1"},
            {"shot_id": "shot_02", "nano_banana_prompt": "p2", "veo_i2v_prompt": "v2"},
        ]
    }
    with open(os.path.join(ep_dir, "02_assets", "compiled_prompts.json"), "w",
              encoding="utf-8-sig") as f:
        json.dump(compiled, f, ensure_ascii=False)

    # 写入 style_lock（shot_01 已落盘首帧，供 shot_02 接力）
    ff_path = os.path.join(ep_dir, "02_assets", "first_frame_01.png")
    with open(ff_path, "wb") as f:
        f.write(b"pngbytes")
    style_lock = {"shot_visual_assets": [{"shot_id": "shot_01", "first_frame_path": ff_path}]}
    with open(os.path.join(ep_dir, "02_assets", "style_lock.json"), "w", encoding="utf-8") as f:
        json.dump(style_lock, f, ensure_ascii=False)

    # 测 plan-frame：shot_02 应自动接力 shot_01 首帧
    try:
        plan = plan_frame(ep_dir, bible_path, None)
        shots_plan = {s["shot_id"]: s for s in plan["shots"]}
        s02 = shots_plan["shot_02"]
        checks.append(("frame_plan_forbid_new_project", plan["forbid_new_project"] is True))
        checks.append(("frame_plan_required_action", plan["required_action"] == "flow_open_project"))
        checks.append(("frame_plan_asset_bind", "asset:Char_A" in s02["required_asset_ids"]))
        relayed = any(r.get("relay_source", "").startswith("sibling_shot") for r in s02["required_reference_images"])
        checks.append(("frame_plan_relay_sibling", relayed))
    except CircuitBreakerHalt as e:
        checks.append(("frame_plan_relay_sibling", False))

    # 测 verify-receipt：漏挂资产应熔断
    plan_path = os.path.join(ep_dir, "02_assets", "flow_frame_plan.json")
    receipt = {
        "flow_project_url": "https://flow/1", "flow_project_id": "fp_1",
        "shots": [{"shot_id": "shot_01", "bound_asset_ids": [], "reference_images": []},
                  {"shot_id": "shot_02", "bound_asset_ids": [], "reference_images": []}],
    }
    receipt_path = os.path.join(tmp, "receipt.json")
    with open(receipt_path, "w", encoding="utf-8") as f:
        json.dump(receipt, f, ensure_ascii=False)
    try:
        verify_receipt(plan_path, receipt_path)
        checks.append(("verify_receipt_missing_asset_halt", False))
    except CircuitBreakerHalt:
        checks.append(("verify_receipt_missing_asset_halt", True))

    # 正确回执应 PASS（含产物路径，指向真实存在文件）
    receipt2 = {
        "flow_project_url": "https://flow/1", "flow_project_id": "fp_1",
        "shots": [
            {"shot_id": "shot_01", "bound_asset_ids": ["asset:Char_A"],
             "reference_images": [{"path": "02_assets/plate_loc1.png"}],
             "output_path": ff_path},
            {"shot_id": "shot_02", "bound_asset_ids": ["asset:Char_A"],
             "reference_images": [{"path": ff_path}],
             "output_path": ff_path},
        ],
    }
    with open(receipt_path, "w", encoding="utf-8") as f:
        json.dump(receipt2, f, ensure_ascii=False)
    try:
        r = verify_receipt(plan_path, receipt_path)
        checks.append(("verify_receipt_pass", r["verified"] is True))
    except CircuitBreakerHalt:
        checks.append(("verify_receipt_pass", False))

    # 视频锁单负例：缺 first_frame_md5 的回执应熔断
    vplan = {
        "schema": "flow_video_plan/v1",
        "flow_project_url": "https://flow/1", "flow_project_id": "fp_1",
        "shots": [{"shot_id": "shot_01", "first_frame_path": ff_path,
                   "first_frame_md5": _md5_file(ff_path),
                   "veo_i2v_prompt": "v1", "forbid_static": True}],
    }
    vplan_path = os.path.join(ep_dir, "04_clips", "flow_video_plan.json")
    with open(vplan_path, "w", encoding="utf-8") as f:
        json.dump(vplan, f, ensure_ascii=False)
    vreceipt_bad = {
        "flow_project_url": "https://flow/1", "flow_project_id": "fp_1",
        "shots": [{"shot_id": "shot_01", "first_frame_path": ff_path,
                   "output_video_path": os.path.join(ep_dir, "04_clips", "shot_01.mp4")}],
    }
    with open(receipt_path, "w", encoding="utf-8") as f:
        json.dump(vreceipt_bad, f, ensure_ascii=False)
    try:
        verify_receipt(vplan_path, receipt_path)
        checks.append(("verify_receipt_video_missing_md5_halt", False))
    except CircuitBreakerHalt:
        checks.append(("verify_receipt_video_missing_md5_halt", True))

    # 视频锁单负例：output_video_path 不存在应熔断
    with open(os.path.join(ep_dir, "04_clips", "shot_01.mp4"), "wb") as f:
        f.write(b"mp4bytes")
    vreceipt_bad2 = {
        "flow_project_url": "https://flow/1", "flow_project_id": "fp_1",
        "shots": [{"shot_id": "shot_01", "first_frame_path": ff_path,
                   "first_frame_md5": _md5_file(ff_path),
                   "output_video_path": os.path.join(ep_dir, "04_clips", "nonexistent.mp4")}],
    }
    with open(receipt_path, "w", encoding="utf-8") as f:
        json.dump(vreceipt_bad2, f, ensure_ascii=False)
    try:
        verify_receipt(vplan_path, receipt_path)
        checks.append(("verify_receipt_video_missing_output_halt", False))
    except CircuitBreakerHalt:
        checks.append(("verify_receipt_video_missing_output_halt", True))

    failed = [n for n, ok in checks if not ok]
    print(json.dumps({"self_test": "PASS" if not failed else "FAIL",
                      "checks": [{"name": n, "pass": bool(ok)} for n, ok in checks],
                      "failed": failed}, ensure_ascii=False, indent=2))
    return 0 if not failed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="studio_flow_driver.py",
        description="资产硬绑定 + 同场景接力锁单器（plan-frame / plan-video / verify-receipt）")
    parser.add_argument("--self-test", action="store_true",
                        help="确定性自测（等价于 self-test 子命令）")
    sub = parser.add_subparsers(dest="cmd")

    p1 = sub.add_parser("plan-frame", help="生成首帧执行锁单 flow_frame_plan.json")
    p1.add_argument("--ep-dir", required=True)
    p1.add_argument("--bible", required=True)
    p1.add_argument("--shot", default=None)
    p1.add_argument("--all", action="store_true")

    p2 = sub.add_parser("plan-video", help="生成 I2V 视频执行锁单 flow_video_plan.json")
    p2.add_argument("--ep-dir", required=True)
    p2.add_argument("--bible", required=True)

    p3 = sub.add_parser("verify-receipt", help="强校验实际产出与锁单一致")
    p3.add_argument("--plan", required=True)
    p3.add_argument("--receipt", required=True)

    p4 = sub.add_parser("self-test", help="确定性自测")

    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.cmd == "self-test":
        return self_test()

    if args.cmd is None:
        parser.print_help()
        return 1

    try:
        if args.cmd == "plan-frame":
            shot = args.shot if not args.all else None
            result = plan_frame(args.ep_dir, args.bible, shot)
        elif args.cmd == "plan-video":
            result = plan_video(args.ep_dir, args.bible)
        elif args.cmd == "verify-receipt":
            result = verify_receipt(args.plan, args.receipt)
        else:
            parser.print_help()
            return 1
    except CircuitBreakerHalt as e:
        print("CIRCUIT_BREAKER_HALT: " + e.reason, file=sys.stderr)
        if e.detail:
            print(json.dumps(e.detail, ensure_ascii=False, indent=2), file=sys.stderr)
        return CIRCUIT_BREAKER_HALT

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
