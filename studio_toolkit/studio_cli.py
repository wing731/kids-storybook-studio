#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
studio_cli.py —— AI儿童绘本动画专家团 · v6.0 Industrialized Studio Architecture 硬状态机
====================================================================================
全局强制入口（由 D:\\Buddy\\儿童汇报\\.rules 声明）。所有项目目录与阶段流转
必须经由本 CLI，严禁野生自创目录与绕过门禁的合成。

子命令：
  1. init-series      --series <id>                 Stage 0 项目初始化
  2. init-ep          --series <id> --ep <ep_id>    单集标准六目录锁
  3. check-workspace  --series <id> [--ep <ep_id>]  拦截野生自创目录 + 单集临时手写脚本
  4. verify-stage     --ep-dir <path> --stage <1..5> 阶段门禁 + 声画同步哈希锁
  5. guard-expert-pack [--pack <dir>]               防膨胀与零 IP 泄漏门禁（递归 + templates）
  6. check-compiled-prompts --ep-dir <path> --bible <path> 提示词账实一致校验
  7. verify-provenance --ep-dir <path> --bible <path> 全链路防伪账本验真（维度 10）

退出码：0=通过；1=阻断（含 STALE_ASSET_MISMATCH / STALE_AUDIO_MISMATCH 等）。
依赖：仅 Python 标准库。无第三方库、无 ffmpeg。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys

# 分级熔断退出码（CIRCUIT_BREAKER_HALT）：账实不符/防伪账本失配等硬阻断
CIRCUIT_BREAKER_HALT = 99

# --------------------------------------------------------------------------- #
# 路径常量
# --------------------------------------------------------------------------- #
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# 工作区根：优先取环境变量 STUDIO_WORKSPACE_ROOT（可移植，不写死绝对路径），
# 否则回退到「studio_toolkit 的上级目录」（即专家包所在工作区的根，如 <workspace>/）。
# 用法：set STUDIO_WORKSPACE_ROOT=D:\AI项目\dsh_project\kids-storybook-studio 后再跑 CLI，
# 或直接把专家包放在你要作为工作区根的目录下（series/ 会在该根下创建）。
WORKSPACE_ROOT = os.environ.get("STUDIO_WORKSPACE_ROOT") or os.path.dirname(SCRIPT_DIR)
SERIES_ROOT = os.path.join(WORKSPACE_ROOT, "series")
RULES_DIR = os.path.join(WORKSPACE_ROOT, ".rules")

# 专家包路径（回退默认，仅作参考；实际以 --pack 或当前工作区为准，不写死绝对路径）
DEFAULT_EXPERT_PACK = os.path.join(
    os.path.expanduser("~"),
    ".workbuddy", "plugins", "marketplaces", "my-experts",
    "plugins", "kids-storybook-studio",
)

# 单集标准六目录（锁死，严禁野生自创）
EP_STANDARD_DIRS = [
    "01_story", "02_assets", "03_animatic", "04_clips", "05_master",
    ".checkpoints",
]

# 成员文件行数上限（防膨胀门禁）
MEMBER_MAX_LINES = 125
LEAD_MAX_LINES = 150
LEAD_MAX_BYTES = 10752  # 团长文件总字节硬门禁（10.5KB）

# 零 IP 泄漏黑名单（通用专家包严禁命中具体项目角色名，含中英文）
IP_LEAK_BLACKLIST = [
    "阿布", "猫头鹰爷爷", "安心便利店",
    "小木桶", "晚安叶", "female-shaonv",
    "小狐狸阿布", "大小怪兽", "小怪兽", "大怪兽",
    "Char_Abu", "Char_Owl", "char_abu", "char_owl",
    "Loc_Meadow_Night", "Loc_Treehouse", "Prop_Bucket_FullMoon",
    "Prop_Lantern", "Root_Meadow_Bucket", "anchor_abu", "anchor_owl",
]

# 历史废止残骸（通用主干严禁出现）
HISTORY_RESIDUE_RE = re.compile(
    r"supersedes|##\s*【\s*v\d+\.|RULING-V\d+|not_superseded"
)

LEAD_AGENT_NAME = "kids-storybook-studio-team-lead"


# --------------------------------------------------------------------------- #
# 通用工具
# --------------------------------------------------------------------------- #
def _log(msg: str) -> None:
    print(msg)


def _die(msg: str, code: int = 1) -> None:
    print("BLOCK: " + msg, file=sys.stderr)
    raise SystemExit(code)


def _read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def _load_bible(series_id: str) -> dict:
    """读取 series/<id>/series_bible.json；不存在则报错。"""
    p = os.path.join(SERIES_ROOT, series_id, "series_bible.json")
    if not os.path.isfile(p):
        _die("series_bible.json 缺失：%s（请先 init-series）" % p)
    return _read_json(p)


# --------------------------------------------------------------------------- #
# 1. init-series
# --------------------------------------------------------------------------- #
def cmd_init_series(series_id: str) -> int:
    series_dir = os.path.join(SERIES_ROOT, series_id)
    bible_path = os.path.join(series_dir, "series_bible.json")
    vault = os.path.join(series_dir, "vault")

    if os.path.isfile(bible_path):
        _log("[init-series] 已存在 series_bible.json，跳过初始化：%s" % bible_path)
        return 0

    os.makedirs(vault, exist_ok=True)
    for sub in ("characters", "locations", "props", "sound_bank"):
        os.makedirs(os.path.join(vault, sub), exist_ok=True)
    os.makedirs(os.path.join(series_dir, "episodes"), exist_ok=True)

    default_bible = {
        "schema": "series_bible/v1",
        "series_id": series_id,
        "mode": "bedtime_story",
        "title": series_id,
        "opening_cut_mode": "smooth_chronological",
        "target_duration_range_sec": [40, 90],
        "flow_project": {"flow_project_id": None, "flow_project_url": None, "singleton_locked": True},
        "art_style": {
            "style_prefix_prompt": "",
            "color_palette": [],
            "negative_prompt": [],
        },
        "voice_bindings": {},
        "character_asset_ids": {},
        "characters": [],
        "locations": [],
        "location_anchor_paths": {},
        "props": [],
        "compliance_blacklist": [],
        "end_card_text": "",
    }
    with open(bible_path, "w", encoding="utf-8") as f:
        json.dump(default_bible, f, ensure_ascii=False, indent=2)

    _log("[init-series] OK 已创建：%s" % series_dir)
    _log("  series_bible.json + vault/{characters,locations,props,sound_bank} + episodes/")
    return 0


# --------------------------------------------------------------------------- #
# 2. init-ep
# --------------------------------------------------------------------------- #
def cmd_init_ep(series_id: str, ep_id: str) -> int:
    _load_bible(series_id)  # 前置：series 必须已初始化
    ep_dir = os.path.join(SERIES_ROOT, series_id, "episodes", ep_id)
    created = []
    for d in EP_STANDARD_DIRS:
        p = os.path.join(ep_dir, d)
        if not os.path.isdir(p):
            os.makedirs(p, exist_ok=True)
            created.append(d)
    if created:
        _log("[init-ep] OK 已创建 %d 个标准目录：%s" % (len(created), ep_dir))
        for d in created:
            _log("  + %s" % d)
    else:
        _log("[init-ep] 目录已齐备（无新增）：%s" % ep_dir)
    return 0


# --------------------------------------------------------------------------- #
# 3. check-workspace
# --------------------------------------------------------------------------- #
# 单集目录内严禁出现的临时手写脚本扩展名（收缴现场写脚本权）
AD_HOC_SCRIPT_EXTS = (".py", ".sh", ".js")


def _scan_ep_for_ad_hoc_scripts(ep_dir: str) -> list:
    """递归扫描单集目录下所有子目录，检出任何 .py/.sh/.js 临时脚本。"""
    hits = []
    for root, _dirs, files in os.walk(ep_dir):
        for f in files:
            if f.lower().endswith(AD_HOC_SCRIPT_EXTS):
                hits.append(os.path.join(root, f))
    return hits


def cmd_check_workspace(series_id: str, ep_id: str | None) -> int:
    _load_bible(series_id)
    ep_dir = os.path.join(SERIES_ROOT, series_id, "episodes", ep_id) if ep_id else None
    violations = []
    ad_hoc_scripts = []

    if ep_dir and os.path.isdir(ep_dir):
        for name in os.listdir(ep_dir):
            full = os.path.join(ep_dir, name)
            if os.path.isdir(full) and name not in EP_STANDARD_DIRS:
                violations.append(full)
        ad_hoc_scripts = _scan_ep_for_ad_hoc_scripts(ep_dir)
    else:
        # 未指定 ep：扫描整个 episodes 下的所有野生目录 + 临时脚本
        eps_root = os.path.join(SERIES_ROOT, series_id, "episodes")
        if os.path.isdir(eps_root):
            for ep in os.listdir(eps_root):
                ep_full = os.path.join(eps_root, ep)
                if not os.path.isdir(ep_full):
                    continue
                for name in os.listdir(ep_full):
                    full = os.path.join(ep_full, name)
                    if os.path.isdir(full) and name not in EP_STANDARD_DIRS:
                        violations.append(full)
                ad_hoc_scripts += _scan_ep_for_ad_hoc_scripts(ep_full)

    if violations:
        _die("发现野生自创目录（违反单集六目录锁）：\n  - " + "\n  - ".join(violations))
    if ad_hoc_scripts:
        _die("FAIL: AD_HOC_SCRIPT_FORBIDDEN —— 单集目录内检出临时手写脚本，"
             "配音/合成/封面必须走 studio_tts.py / studio_compositor.py / "
             "studio_publish_kit.py 标准引擎，严禁现场写脚本：\n  - "
             + "\n  - ".join(ad_hoc_scripts))
    _log("[check-workspace] OK 无野生自创目录、无单集临时手写脚本")
    return 0


# --------------------------------------------------------------------------- #
# 4. verify-stage
# --------------------------------------------------------------------------- #
def _shot_hash(text: str, t0: str, t1: str) -> str:
    """台词 + t0 首帧起始态 + t1 运动轨迹 联合哈希（声画同步锁，废弃旧 visual_motion_prompt）。"""
    h = hashlib.md5()
    h.update((text or "").encode("utf-8"))
    h.update(b"\x00")
    h.update((t0 or "").encode("utf-8"))
    h.update(b"\x00")
    h.update((t1 or "").encode("utf-8"))
    return h.hexdigest()


def _find_stage_files(ep_dir: str, stage: int) -> tuple[list, str]:
    """定位阶段关键文件。返回 (shot 清单来源候选, stage 名)。"""
    story_dir = os.path.join(ep_dir, "01_story")
    assets_dir = os.path.join(ep_dir, "02_assets")
    animatic_dir = os.path.join(ep_dir, "03_animatic")
    clips_dir = os.path.join(ep_dir, "04_clips")
    master_dir = os.path.join(ep_dir, "05_master")

    stage_name = {
        1: "Stage 1 故事分镜", 2: "Stage 2 美术/音频", 3: "Stage 3 Animatic",
        4: "Stage 4 动画片段", 5: "Stage 5 成片母带",
    }[stage]

    # 优先找 storyboard.json / 各类 manifest / 成片
    candidates = [
        os.path.join(story_dir, "storyboard.json"),
        os.path.join(ep_dir, "storyboard.json"),
        os.path.join(master_dir, "final.mp4"),
    ]
    # 阶段产物存在性检查
    required = {
        1: [os.path.join(story_dir, "storyboard.json")],
        2: [os.path.join(assets_dir, "style_lock.json"), os.path.join(assets_dir, "audio_manifest.json")],
        3: [os.path.join(animatic_dir, "animatic_reel.mp4"), os.path.join(animatic_dir, "editorial_timeline.json")],
        4: [os.path.join(clips_dir, "clip_manifest.json")],
        5: [os.path.join(master_dir, "final.mp4"), os.path.join(master_dir, "qa_report.md")],
    }[stage]

    return required, stage_name, candidates


def cmd_verify_stage(ep_dir: str, stage: int, bible_path: str | None = None) -> int:
    if stage not in (1, 2, 3, 4, 5):
        _die("--stage 必须为 1..5")
    if not os.path.isdir(ep_dir):
        _die("ep-dir 不存在：%s" % ep_dir)

    required, stage_name, candidates = _find_stage_files(ep_dir, stage)

    # ---- 阶段产物存在性门禁 ----
    missing = [p for p in required if not os.path.isfile(p)]
    if missing:
        _die("[verify-stage %s] 阶段产物缺失：\n  - " % stage_name
             + "\n  - ".join(missing))

    # ---- 声画同步哈希锁 ----
    storyboard = next((p for p in [
        os.path.join(ep_dir, "01_story", "storyboard.json"),
        os.path.join(ep_dir, "storyboard.json"),
    ] if os.path.isfile(p)), None)

    hash_mismatch = []
    if storyboard:
        try:
            sb = _read_json(storyboard)
        except Exception as e:
            _die("storyboard.json 解析失败：%s" % e)
        shots = sb.get("shots") or []
        for s in shots:
            sid = s.get("shot_id", "?")
            text = s.get("dialogue_text", "")
            t0 = s.get("t0_first_frame_onset", "")
            t1 = s.get("t1_motion_trajectory", "")
            expect = _shot_hash(text, t0, t1)
            stored = s.get("shot_hash")
            if stored is None:
                # 无 hash 字段 → 提示需落盘（不阻断，但标注）
                hash_mismatch.append((sid, "缺失 shot_hash 字段"))
            elif stored != expect:
                hash_mismatch.append(
                    (sid, "STALE_ASSET_MISMATCH：shot_hash 与当前台词/t0/t1 不一致（改了台词或双态槽位未同步）"))

    if hash_mismatch:
        _die("[verify-stage %s] 声画同步哈希锁 FAIL：\n  - " % stage_name
             + "\n  - ".join("%s -> %s" % (a, b) for a, b in hash_mismatch))

    # ---- 通用机检器校验链（v36/v37/v39，支持 --bible 动态加载）----
    guard_failures = _run_stage_guards(stage, ep_dir, storyboard, bible_path)
    if guard_failures:
        _die("[verify-stage %s] 机检器校验链 FAIL：\n  - " % stage_name
             + "\n  - ".join(guard_failures))

    _log("[verify-stage %s] OK：阶段产物齐备，声画哈希一致，机检器校验通过" % stage_name)
    return 0


def _run_stage_guards(stage: int, ep_dir: str, storyboard: str | None, bible_path: str | None) -> list:
    """按 Stage 接入 v36/v37/v39 通用机检器。返回失败清单（空=全通过）。"""
    failures = []
    # 通用机检器权威源 = 本文件所在 studio_toolkit/（v5.0 已并入专家包，自包含）
    expert_toolkit = SCRIPT_DIR if os.path.isfile(os.path.join(SCRIPT_DIR, "v36_asset_guard.py")) \
        else os.path.join(DEFAULT_EXPERT_PACK, "studio_toolkit")
    if not os.path.isdir(expert_toolkit):
        _die("专家包 studio_toolkit 目录不存在：%s" % expert_toolkit)

    import importlib.util as _ilu
    def _load_mod(name):
        fp = os.path.join(expert_toolkit, name + ".py")
        spec = _ilu.spec_from_file_location(name, fp)
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    try:
        v36 = _load_mod("v36_asset_guard")
        v37 = _load_mod("v37_continuity_guard")
        v39 = _load_mod("v39_continuity_guard")
    except Exception as e:
        _die("通用机检器导入失败：%s" % e)

    # 各机检器各自 load_bible（各自 DEFAULT_BIBLE 字段集不同，不能混用）
    bible36 = v36.load_bible(bible_path) if bible_path else None
    bible37 = v37.load_bible(bible_path) if bible_path else None
    bible39 = v39.load_bible(bible_path) if bible_path else None

    # ---- Stage 1：故事分镜 → v39 H1/H2 结构判据 ----
    # 2026-11-24 修复：此前未按前缀过滤，H3_*/H4_*/H5_* 等后置阶段判据（混音电平、
    # 归档标志、音色 pitch）在 Stage 1 结构性不可能满足，导致合规分镜必 REJECT。
    # 现与 Stage 3 分支同口径：只收本阶段语义适用的判据前缀。
    STAGE1_V39_PREFIXES = ("H1_", "H2_")
    if stage == 1 and storyboard:
        try:
            sb = _read_json(storyboard)
        except Exception:
            sb = {}
        payload = {"shots": sb.get("shots") or [],
                   "split_hook": sb.get("split_hook") or {},
                   "audio_manifest": sb.get("audio_manifest") or {},
                   "series_vault": sb.get("series_vault") or {},
                   "stage4_plan": sb.get("stage4_plan") or {},
                   "camera_tree": sb.get("camera_tree") or {},
                   "data_retro": sb.get("data_retro") or {}}
        r = v39.validate_v39(payload, bible39)
        if not r["pass"]:
            for e in r["errors"]:
                if e["id"].startswith(STAGE1_V39_PREFIXES):
                    failures.append("[v39 Stage1] %s: %s" % (e["id"], e["detail"][:80]))

    # ---- Stage 2：美术/音频 → v36 style/voice + v37 视觉连续性 ----
    if stage == 2:
        style_lock = os.path.join(ep_dir, "02_assets", "style_lock.json")
        audio_manifest = os.path.join(ep_dir, "02_assets", "audio_manifest.json")
        if os.path.isfile(style_lock):
            try:
                sl = _read_json(style_lock)
                # style 前缀校验
                r = v36.check_style_lock(sl.get("style_prefix_prompt", ""), bible36 or v36.DEFAULT_BIBLE)
                if not r["pass"]:
                    failures.append("[v36 Stage2] style_lock 画风前缀违规：%r" % r["forbidden_hits"])
            except Exception as e:
                failures.append("[v36 Stage2] style_lock 解析失败：%s" % e)
        if os.path.isfile(audio_manifest):
            try:
                am = _read_json(audio_manifest)
                vb = am.get("voice_bindings") or {}
                for role, vp in vb.items():
                    r = v36.check_voice_payload({"voice_setting": vp}, bible36 or v36.DEFAULT_BIBLE)
                    if not r["pass"]:
                        failures.append("[v36 Stage2] 音色 %s 违规：%s" % (role, ", ".join(r["errors"])))
            except Exception as e:
                failures.append("[v36 Stage2] audio_manifest 解析失败：%s" % e)

    # ---- Stage 3：Animatic → v39 H3/H4（语速/电平）----
    if stage == 3 and storyboard:
        try:
            sb = _read_json(storyboard)
        except Exception:
            sb = {}
        editorial = os.path.join(ep_dir, "03_animatic", "editorial_timeline.json")
        audio_manifest = os.path.join(ep_dir, "02_assets", "audio_manifest.json")
        am = {}
        if os.path.isfile(audio_manifest):
            try:
                am = _read_json(audio_manifest)
            except Exception:
                am = {}
        payload = {"shots": sb.get("shots") or [],
                   "split_hook": sb.get("split_hook") or {},
                   "audio_manifest": am,
                   "series_vault": sb.get("series_vault") or {},
                   "stage4_plan": sb.get("stage4_plan") or {},
                   "camera_tree": sb.get("camera_tree") or {},
                   "data_retro": sb.get("data_retro") or {}}
        r = v39.validate_v39(payload, bible39)
        if not r["pass"]:
            for e in r["errors"]:
                if e["id"].startswith(("H3_", "H4_")):
                    failures.append("[v39 Stage3] %s: %s" % (e["id"], e["detail"][:80]))

    return failures


# --------------------------------------------------------------------------- #
# 5. guard-expert-pack
# --------------------------------------------------------------------------- #
# agent md 单行字节上限（杜绝通过超长单行规避行数红线）
MAX_LINE_BYTES = 600

# ---- agent-sop / RFC 2119 阶段模板静态校验契约（M7.1） ----
# 每个 stage_prompts/*.tmpl 必须齐备的四段 SOP 标题（缺失任一即 FAIL）
SOP_REQUIRED_HEADINGS = ("## Overview", "## Parameters", "## Steps", "## Troubleshooting")
# 必须出现的 RFC 2119 强制约束词（强约束与禁令双轨，缺任一即 FAIL）
SOP_REQUIRED_KEYWORDS = ("MUST", "MUST NOT")


def _strip_frontmatter(text: str) -> str:
    """剥离 YAML frontmatter（开头 --- ... --- 块），返回正文。

    目的：MAX_LINE_BYTES 单行字节红线针对正文（防超长单行规避行数红线）；
    frontmatter 的 description 是元数据，受 darwin ≤1024 字符规范约束，
    不应受正文 600 字节红线误伤。IP 泄漏/历史残骸检查仍用全文（含 frontmatter）。
    """
    if not text.lstrip().startswith("---"):
        return text
    lines = text.split("\n")
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[i + 1:])
    return text  # 未闭合 frontmatter，按原文处理


def _strip_fenced_blocks(text: str) -> str:
    """剥离 ``` 围栏代码块与单 # 注释行，仅保留正文用于 SOP 标题判定。

    目的：防止模板在代码块或单 # 注释里「挂名」标题/约束词而未真正约束 Agent。
    注意：Markdown 标题（## / ### 起首）属于正文结构，必须保留，不得剥离。
    """
    out = []
    in_fence = False
    for ln in text.split("\n"):
        if ln.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        # 仅剥离单 # 注释行（# 后跟空格），保留 ## / ### Markdown 标题
        if re.match(r"^\s*#\s", ln):
            continue
        out.append(ln)
    return "\n".join(out)


def _check_sop_structure(pack_dir: str) -> tuple:
    """对 stage_prompts/*.tmpl 逐一做 SOP 结构静态校验。

    返回 (errors, report)。校验项：
      1. 必须同时包含 Overview / Parameters / Steps / Troubleshooting 四个二级标题；
      2. 必须包含 RFC 2119 强制约束词 MUST 与 MUST NOT；
      3. '## Steps' 下必须含编号步骤（### 1. 起始），杜绝空壳步骤段。
    """
    errors = []
    report = []
    stage_dir = os.path.join(pack_dir, "templates", "stage_prompts")
    if not os.path.isdir(stage_dir):
        errors.append("templates/stage_prompts/ 目录缺失（SOP 模板规范无法校验）")
        return errors, report

    tmpls = sorted(os.path.join(stage_dir, f) for f in os.listdir(stage_dir)
                   if f.endswith(".tmpl"))
    if not tmpls:
        errors.append("templates/stage_prompts/ 下无 .tmpl 文件（SOP 模板缺失）")
        return errors, report

    for tp in tmpls:
        name = os.path.relpath(tp, pack_dir).replace("\\", "/")
        with open(tp, "r", encoding="utf-8-sig") as f:
            body = _strip_fenced_blocks(f.read())
        missing_heads = [h for h in SOP_REQUIRED_HEADINGS if h not in body]
        missing_kw = [k for k in SOP_REQUIRED_KEYWORDS
                      if not re.search(r"\b" + k.replace(" ", r"\s+") + r"\b", body)]
        has_numbered_steps = re.search(r"(?m)^###\s+\d+\.", body) is not None
        item_errors = []
        if missing_heads:
            item_errors.append("缺 SOP 标题 %s" % ", ".join(missing_heads))
        if missing_kw:
            item_errors.append("缺 RFC 2119 约束词 %s" % ", ".join(missing_kw))
        if not has_numbered_steps:
            item_errors.append("## Steps 下无编号步骤（### 1. 形式）")
        if item_errors:
            errors.append("%s: %s" % (name, "；".join(item_errors)))
        report.append({"file": name, "sop_ok": not item_errors,
                       "missing_headings": missing_heads,
                       "missing_keywords": missing_kw,
                       "numbered_steps": has_numbered_steps})
    return errors, report


def _count_lines(path: str) -> int:
    with open(path, "r", encoding="utf-8-sig") as f:
        return sum(1 for _ in f)


def _collect_py_files_recursive(root: str, exclude_names: tuple = ()) -> list:
    """递归收集 root 下所有 .py（含子目录，如 vfx_sprites/），排除指定文件名。"""
    out = []
    if not os.path.isdir(root):
        return out
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            if f.endswith(".py") and f not in exclude_names:
                out.append(os.path.join(dirpath, f))
    return sorted(out)


def cmd_guard_expert_pack(pack_dir: str) -> int:
    # agent md 目录：兼容 WorkBuddy 版 `agents/` 与 DSH 移植版 `references/members/`
    # （2026-11-24 修复：DSH 版无 agents/ 目录时该门禁此前必然 BLOCK，防膨胀守门空转）
    agents_dir = os.path.join(pack_dir, "agents")
    if not os.path.isdir(agents_dir):
        dsh_members = os.path.join(pack_dir, "references", "members")
        if os.path.isdir(dsh_members):
            agents_dir = dsh_members
    toolkit_dir = os.path.join(pack_dir, "studio_toolkit")
    templates_dir = os.path.join(pack_dir, "templates")
    if not os.path.isdir(agents_dir):
        _die("agents 目录不存在：%s" % agents_dir)

    md_files = sorted(
        os.path.join(agents_dir, f) for f in os.listdir(agents_dir) if f.endswith(".md")
    )
    # DSH 版团长入口 SKILL.md 在根目录（非 agents/ 内），纳入扫描，
    # 否则 LEAD_MAX_LINES / LEAD_MAX_BYTES 团长门禁空转（2026-11-24 修复）。
    lead_skill = os.path.join(pack_dir, "SKILL.md")
    if os.path.isfile(lead_skill):
        md_files = [lead_skill] + md_files
    # 递归扫描 studio_toolkit/**/*.py（含 vfx_sprites/ 子目录）
    # 排除 studio_cli.py 自身（它是 guard 宿主，含 IP 黑名单与正则定义，非被检对象）
    py_files = _collect_py_files_recursive(toolkit_dir, exclude_names=("studio_cli.py",))

    # templates/ 纳入零 IP 泄漏扫描（含 .tmpl / .json / .template.json）
    tpl_files = []
    if os.path.isdir(templates_dir):
        tpl_files = sorted(
            os.path.join(dirpath, f)
            for dirpath, _dirs, files in os.walk(templates_dir)
            for f in files
        )

    if not md_files:
        _die("agents 目录下无 .md 文件")

    errors = []
    report = []

    # ① agent md：行数 + 单行字节 + IP + 历史残骸
    for mf in md_files:
        name = os.path.basename(mf)
        lines = _count_lines(mf)
        with open(mf, "r", encoding="utf-8-sig") as f:
            raw = f.read()
        content = raw

        is_lead = (name == "SKILL.md") or name.startswith(LEAD_AGENT_NAME)
        limit = LEAD_MAX_LINES if is_lead else MEMBER_MAX_LINES

        if lines > limit:
            errors.append("%s: %d 行 > 上限 %d（防膨胀）" % (name, lines, limit))
        if is_lead:
            lead_bytes = len(raw.encode("utf-8"))
            if lead_bytes > LEAD_MAX_BYTES:
                errors.append("%s: 总字节 %d > 硬门禁 %d（10.5KB）" % (name, lead_bytes, LEAD_MAX_BYTES))
        # 单行字节过长检查（杜绝超长单行规避行数红线）
        # 只查正文：frontmatter 的 description 是元数据，受 darwin ≤1024 字符规范约束，不在此红线内
        body = _strip_frontmatter(raw)
        max_line_bytes = max((len(l.encode("utf-8")) for l in body.split("\n")), default=0)
        if max_line_bytes > MAX_LINE_BYTES:
            errors.append("%s: 存在单行 %d 字节 > 上限 %d（疑似超长单行规避行数红线）"
                          % (name, max_line_bytes, MAX_LINE_BYTES))
        for ip in IP_LEAK_BLACKLIST:
            if ip in content:
                errors.append("%s: 命中项目专属角色名/IP「%s」（零泄漏）" % (name, ip))
        for m in HISTORY_RESIDUE_RE.finditer(content):
            errors.append("%s: 命中历史废止残骸「%s」（第 %d 行）"
                          % (name, m.group(0), content[:m.start()].count("\n") + 1))
        report.append({"file": name, "lines": lines, "max_line_bytes": max_line_bytes,
                       "role": "lead" if is_lead else "member"})

    # ② 机检器 py（递归）：IP 泄漏 + 历史残骸
    py_report = []
    for pf in py_files:
        name = os.path.relpath(pf, toolkit_dir).replace("\\", "/")
        with open(pf, "r", encoding="utf-8-sig") as f:
            content = f.read()
        hits = []
        for ip in IP_LEAK_BLACKLIST:
            if ip in content:
                hits.append(ip)
        for m in HISTORY_RESIDUE_RE.finditer(content):
            hits.append("历史残骸「%s」" % m.group(0))
        if hits:
            errors.append("%s: 命中项目专属/历史残骸 %s（零泄漏）" % (name, ", ".join(hits)))
        py_report.append({"file": name, "hits": hits})

    # ③ templates：零 IP 泄漏
    tpl_report = []
    for tf in tpl_files:
        name = os.path.relpath(tf, pack_dir).replace("\\", "/")
        with open(tf, "r", encoding="utf-8-sig") as f:
            content = f.read()
        hits = []
        for ip in IP_LEAK_BLACKLIST:
            if ip in content:
                hits.append(ip)
        if hits:
            errors.append("%s: 命中项目专属 IP %s（零泄漏）" % (name, ", ".join(hits)))
        tpl_report.append({"file": name, "hits": hits})

    # ④ stage_prompts/*.tmpl：agent-sop / RFC 2119 结构静态校验（M7.1）
    sop_errors, sop_report = _check_sop_structure(pack_dir)
    errors.extend(sop_errors)

    # 打印报告
    _log("[guard-expert-pack] 扫描 %d 个 agent md + %d 个机检器 py（递归）+ %d 个模板文件："
         % (len(md_files), len(py_files), len(tpl_files)))
    for r in report:
        status = "OK" if not any(r["file"] in e for e in errors) else "FAIL"
        _log("  - %-40s %4d 行 最大单行%5dB [%s] %s"
             % (r["file"], r["lines"], r["max_line_bytes"], r["role"], status))
    for r in py_report:
        status = "OK" if not r["hits"] else "FAIL"
        _log("  - %-40s [py]  %s" % (r["file"], status))
    for r in tpl_report:
        status = "OK" if not r["hits"] else "FAIL"
        _log("  - %-40s [tpl] %s" % (r["file"], status))
    for r in sop_report:
        status = "OK" if r["sop_ok"] else "FAIL"
        _log("  - %-40s [sop] %s（四段标题 %d/4，编号步骤 %s）"
             % (r["file"], status,
                4 - len(r["missing_headings"]),
                "有" if r["numbered_steps"] else "无"))

    if errors:
        _die("guard-expert-pack FAIL：\n  - " + "\n  - ".join(errors))

    _log("[guard-expert-pack] PASS：行数合规、单行字节合规、零 IP 泄漏、零历史残骸、"
         "SOP 四段结构与 RFC 2119 约束词齐备")
    return 0


# --------------------------------------------------------------------------- #
# 6. check-compiled-prompts
# --------------------------------------------------------------------------- #
def cmd_check_compiled_prompts(ep_dir: str, bible_path: str) -> int:
    """校验 compiled_prompts.json 存在且其记录的 storyboard_md5/bible_md5 与磁盘一致。

    防止改了 storyboard 或 bible 却忘了重新编译（篡改脱节）。
    """
    compiled_path = os.path.join(ep_dir, "02_assets", "compiled_prompts.json")
    if not os.path.isfile(compiled_path):
        _die("[check-compiled-prompts] FAIL: compiled_prompts.json 缺失：%s（请先运行 prompt_compiler.py）"
             % compiled_path)

    compiled = _read_json(compiled_path)
    storyboard_path = os.path.join(ep_dir, "01_story", "storyboard.json")
    alt_storyboard = os.path.join(ep_dir, "storyboard.json")
    if os.path.isfile(storyboard_path):
        sb_path = storyboard_path
    elif os.path.isfile(alt_storyboard):
        sb_path = alt_storyboard
    else:
        _die("[check-compiled-prompts] FAIL: storyboard.json 缺失")

    def _md5(path):
        h = hashlib.md5()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    cur_sb_md5 = _md5(sb_path)
    cur_bible_md5 = _md5(bible_path)
    cur_templates_md5 = _compute_templates_md5()

    problems = []
    if compiled.get("storyboard_md5") != cur_sb_md5:
        problems.append("storyboard_md5 脱节：compiled=%s 磁盘=%s（改了分镜未重新编译）"
                        % (compiled.get("storyboard_md5"), cur_sb_md5))
    if compiled.get("bible_md5") != cur_bible_md5:
        problems.append("bible_md5 脱节：compiled=%s 磁盘=%s（改了 bible 未重新编译）"
                        % (compiled.get("bible_md5"), cur_bible_md5))
    if compiled.get("templates_md5") != cur_templates_md5:
        problems.append("templates_md5 脱节：compiled=%s 磁盘=%s（改了模板/禁词表未重新编译）"
                        % (compiled.get("templates_md5"), cur_templates_md5))

    if problems:
        _die("[check-compiled-prompts] FAIL:\n  - " + "\n  - ".join(problems))

    _log("[check-compiled-prompts] OK：compiled_prompts.json 账实一致（storyboard/bible/templates md5 匹配）")
    return 0


def _compute_templates_md5() -> str:
    """重算当前 templates/（含 banned_tokens.json）的 templates_md5，与 prompt_compiler 同口径。

    口径：models/ 下三模板剥离 # 注释行后按文件名排序拼接，再追加 banned_tokens.json 原文。
    路径：优先相对本脚本定位（SCRIPT_DIR/../templates），不存在时回退 DEFAULT_EXPERT_PACK。
    """
    templates_dir = os.path.abspath(os.path.join(SCRIPT_DIR, "..", "templates"))
    if not os.path.isdir(templates_dir):
        templates_dir = os.path.join(DEFAULT_EXPERT_PACK, "templates")
    models_dir = os.path.join(templates_dir, "models")
    raw = {}
    for name in ("nano_banana_frame.tmpl", "veo_i2v.tmpl", "minimax_t2a.template.json"):
        p = os.path.join(models_dir, name)
        if not os.path.isfile(p):
            continue
        with open(p, "r", encoding="utf-8-sig") as f:
            txt = f.read()
        lines = [ln for ln in txt.split("\n") if not ln.lstrip().startswith("#")]
        raw[name] = "\n".join(lines)
    banned_raw = ""
    banned_path = os.path.join(templates_dir, "banned_tokens.json")
    if os.path.isfile(banned_path):
        with open(banned_path, "r", encoding="utf-8-sig") as f:
            banned_raw = f.read()
    blob = "".join(raw[n] for n in sorted(raw)) + banned_raw
    return hashlib.md5(blob.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# 7. verify-provenance（全链路防伪账本验真，维度 10）
# --------------------------------------------------------------------------- #
def cmd_verify_provenance(ep_dir: str, bible_path: str) -> int:
    """串起整条哈希信任链交叉比对，账实不符即 EXIT 99（严格 Fail-Closed）。

    四条哈希链：
      1. series_bible + storyboard + templates 真实 MD5 == compiled_prompts.json 记录值；
      2. audio_manifest 各干声 MD5 == build_provenance 音频 MD5；
      3. clip_manifest 各片段 MD5 == build_provenance 视频 MD5；
      4. final.mp4 真实 MD5 == build_provenance 记录成品 MD5。

    七项关键文件（series_bible / storyboard / compiled_prompts / audio_manifest /
    clip_manifest / build_provenance / final.mp4）任一缺失，或 prov["output_md5"] 缺失，
    一律记入 problems 并返回 EXIT 99（严禁 Fail-Open 放行）。
    """
    def _md5(path):
        h = hashlib.md5()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    problems = []

    storyboard_path = os.path.join(ep_dir, "01_story", "storyboard.json")
    compiled_path = os.path.join(ep_dir, "02_assets", "compiled_prompts.json")
    am_path = os.path.join(ep_dir, "02_assets", "audio_manifest.json")
    cm_path = os.path.join(ep_dir, "04_clips", "clip_manifest.json")
    prov_path = os.path.join(ep_dir, "05_master", "build_provenance.json")
    final_path = os.path.join(ep_dir, "05_master", "final.mp4")

    # ---- Fail-Closed：七项关键文件存在性硬门禁 ----
    required_files = {
        "series_bible.json": bible_path,
        "storyboard.json": storyboard_path,
        "compiled_prompts.json": compiled_path,
        "audio_manifest.json": am_path,
        "clip_manifest.json": cm_path,
        "build_provenance.json": prov_path,
        "final.mp4": final_path,
    }
    for label, p in required_files.items():
        if not os.path.isfile(p):
            problems.append({"chain": 0, "file": label, "error": "文件缺失（Fail-Closed）"})
        elif os.path.getsize(p) == 0:
            problems.append({"chain": 0, "file": label, "error": "文件 0 字节（Fail-Closed）"})

    # 链 1：compiled_prompts 账实（storyboard / bible / templates）
    if os.path.isfile(compiled_path):
        compiled = _read_json(compiled_path)
        if os.path.isfile(storyboard_path):
            if compiled.get("storyboard_md5") != _md5(storyboard_path):
                problems.append({"chain": 1, "file": "storyboard.json",
                                 "expect": compiled.get("storyboard_md5"),
                                 "actual": _md5(storyboard_path)})
        if os.path.isfile(bible_path):
            if compiled.get("bible_md5") != _md5(bible_path):
                problems.append({"chain": 1, "file": "series_bible.json",
                                 "expect": compiled.get("bible_md5"),
                                 "actual": _md5(bible_path)})
        cur_tpl_md5 = _compute_templates_md5()
        if compiled.get("templates_md5") != cur_tpl_md5:
            problems.append({"chain": 1, "file": "templates/ (含 banned_tokens.json)",
                             "expect": compiled.get("templates_md5"),
                             "actual": cur_tpl_md5,
                             "error": "模板/禁词表被篡改未重新编译"})

    # 读 build_provenance
    prov = None
    if os.path.isfile(prov_path):
        prov = _read_json(prov_path)

    if prov is None:
        # 已在存在性门禁记问题，此处不再重复，但直接判定失败（fail-closed）
        problems.append({"chain": 0, "file": "build_provenance.json", "error": "无法读取"})
    else:
        # output_md5 缺失即熔断（P0-3 明确要求）
        if not prov.get("output_md5"):
            problems.append({"chain": 4, "file": "build_provenance.json",
                             "error": "prov[\"output_md5\"] 缺失"})
        prov_files = {f.get("path"): f.get("md5") for f in prov.get("files", [])}

        # 链 2：audio_manifest 干声 MD5
        if os.path.isfile(am_path):
            am = _read_json(am_path)
            for t in am.get("audio_tracks") or []:
                vp = t.get("vocal_file_path")
                if not vp:
                    problems.append({"chain": 2, "file": "audio_manifest.json",
                                     "error": "audio_track 缺 vocal_file_path"})
                    continue
                abs_vp = vp if os.path.isabs(vp) else os.path.join(ep_dir, vp)
                if not os.path.isfile(abs_vp):
                    problems.append({"chain": 2, "file": vp, "error": "文件缺失"})
                    continue
                rel = os.path.relpath(abs_vp, ep_dir).replace("\\", "/")
                if prov_files.get(rel) != _md5(abs_vp):
                    problems.append({"chain": 2, "file": vp,
                                     "expect": prov_files.get(rel),
                                     "actual": _md5(abs_vp)})

        # 链 3：clip_manifest 片段 MD5
        if os.path.isfile(cm_path):
            cm = _read_json(cm_path)
            for c in cm.get("clips") or []:
                cp = c.get("clip_path") or c.get("generated_video_path")
                if not cp:
                    problems.append({"chain": 3, "file": "clip_manifest.json",
                                     "error": "clip 缺 clip_path/generated_video_path"})
                    continue
                abs_cp = cp if os.path.isabs(cp) else os.path.join(ep_dir, cp)
                if not os.path.isfile(abs_cp):
                    problems.append({"chain": 3, "file": cp, "error": "文件缺失"})
                    continue
                rel = os.path.relpath(abs_cp, ep_dir).replace("\\", "/")
                if prov_files.get(rel) != _md5(abs_cp):
                    problems.append({"chain": 3, "file": cp,
                                     "expect": prov_files.get(rel),
                                     "actual": _md5(abs_cp)})

        # 链 4：final.mp4 真实 MD5 == build_provenance 记录成品 MD5
        if os.path.isfile(final_path):
            if prov.get("output_md5") and prov.get("output_md5") != _md5(final_path):
                problems.append({"chain": 4, "file": "final.mp4",
                                 "expect": prov.get("output_md5"),
                                 "actual": _md5(final_path)})

    if problems:
        print(json.dumps({"verify_provenance": "FAIL", "problems": problems},
                         ensure_ascii=False, indent=2), file=sys.stderr)
        return CIRCUIT_BREAKER_HALT

    _log("[verify-provenance] OK：全链路哈希信任链账实一致")
    return 0


# --------------------------------------------------------------------------- #
# CLI 入口
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="studio_cli.py",
        description="AI儿童绘本动画专家团 v6.0 硬状态机（目录锁 + 阶段门禁 + 防膨胀门禁）",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("init-series", help="Stage 0 项目初始化")
    p1.add_argument("--series", required=True)

    p2 = sub.add_parser("init-ep", help="单集标准六目录锁")
    p2.add_argument("--series", required=True)
    p2.add_argument("--ep", required=True)

    p3 = sub.add_parser("check-workspace", help="拦截野生自创目录")
    p3.add_argument("--series", required=True)
    p3.add_argument("--ep", required=False)

    p4 = sub.add_parser("verify-stage", help="阶段门禁 + 声画同步哈希锁 + 通用机检器校验链")
    p4.add_argument("--ep-dir", required=True)
    p4.add_argument("--stage", type=int, required=True)
    p4.add_argument("--bible", required=False, help="series_bible.json 路径（供 v36/v37/v39 动态加载）")

    p5 = sub.add_parser("guard-expert-pack", help="防膨胀与零 IP 泄漏门禁（递归扫描 studio_toolkit/** + templates/）")
    p5.add_argument("--pack", default=DEFAULT_EXPERT_PACK)

    p6 = sub.add_parser("check-compiled-prompts", help="校验 compiled_prompts.json 账实一致（storyboard/bible md5）")
    p6.add_argument("--ep-dir", required=True)
    p6.add_argument("--bible", required=True, help="series_bible.json 路径")

    p7 = sub.add_parser("verify-provenance", help="全链路防伪账本验真（哈希信任链交叉比对）")
    p7.add_argument("--ep-dir", required=True)
    p7.add_argument("--bible", required=True, help="series_bible.json 路径")

    args = parser.parse_args(argv)

    if args.cmd == "init-series":
        return cmd_init_series(args.series)
    if args.cmd == "init-ep":
        return cmd_init_ep(args.series, args.ep)
    if args.cmd == "check-workspace":
        return cmd_check_workspace(args.series, args.ep)
    if args.cmd == "verify-stage":
        return cmd_verify_stage(args.ep_dir, args.stage, args.bible)
    if args.cmd == "guard-expert-pack":
        return cmd_guard_expert_pack(args.pack)
    if args.cmd == "check-compiled-prompts":
        return cmd_check_compiled_prompts(args.ep_dir, args.bible)
    if args.cmd == "verify-provenance":
        return cmd_verify_provenance(args.ep_dir, args.bible)

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
