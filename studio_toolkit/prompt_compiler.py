#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""studio_toolkit / prompt_compiler.py —— 确定性提示词编译器（v6.0 M6.2）

================================================================================
【收缴现场写脚本权】本脚本是【唯一确定性提示词编译器】，把分镜的结构化创意槽位
（t0/t1 双态）确定性编译为可直接喂给模型的 prompt / payload。

【核心铁律】
  1. 强制 t0/t1 双态 Schema（Dimension 8）：每个镜头必须含且非空
     shot_id / scene_id / character_keys / voice_key / t0_first_frame_onset /
     t1_motion_trajectory / camera_move_enum / sfx_foley / dialogue_text；
     禁止再用单一模糊的 visual_prompt 同时喂给生图和生视频。
  2. 资产硬解析：编译器直接从 series_bible.json 硬读画风前缀/负向词/
     character_asset_ids/voice_bindings，绝不信任分镜手写的裸资产 ID 或音色 ID。
  3. 禁用词熔断：命中 templates/banned_tokens.json、枚举越界、引用未注册资产键，
     直接返回 EXIT_CODE 99（CIRCUIT_BREAKER_HALT），严禁静默删除词语强行通过。
  4. 防篡改溯源：输出 compiled_prompts.json 顶部记录 compiler_version /
     storyboard_md5 / bible_md5 / templates_md5。

CLI：
  python prompt_compiler.py --storyboard <01_story/storyboard.json> --bible <series_bible.json> --out <02_assets/compiled_prompts.json>
  python prompt_compiler.py --self-test
退出码：0=成功；1=参数错误；99=熔断（CIRCUIT_BREAKER_HALT）。
依赖：仅 Python 标准库（str.replace 模板渲染，无 Jinja2）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys

CIRCUIT_BREAKER_HALT = 99
COMPILER_VERSION = "m63/1.0.0"

# 受控摄像机运动枚举白名单
CAMERA_MOVE_ENUM = {
    "STATIC", "SLOW_PUSH_IN", "SLOW_PULL_OUT", "PAN_LEFT",
    "PAN_RIGHT", "TILT_UP", "TILT_DOWN", "GENTLE_DRIFT",
}

# 摄像机枚举 → 确定性英文指令（单一权威映射，严禁模型自由发挥）
CAMERA_MOVE_INSTRUCTION = {
    "STATIC": "locked-off static camera, no movement",
    "SLOW_PUSH_IN": "slow gentle push-in toward the subject",
    "SLOW_PULL_OUT": "slow gentle pull-out revealing the scene",
    "PAN_LEFT": "slow smooth pan to the left",
    "PAN_RIGHT": "slow smooth pan to the right",
    "TILT_UP": "slow tilt upward",
    "TILT_DOWN": "slow tilt downward",
    "GENTLE_DRIFT": "gentle floating drift with subtle parallax",
}

# 分镜双态必填字段（Dimension 8）
# 注：dialogue_text 允许空字符串（无台词留白镜 is_ma_moment），单独在 schema 校验中放行。
REQUIRED_SHOT_FIELDS = [
    "shot_id", "scene_id", "character_keys", "voice_key",
    "t0_first_frame_onset", "t1_motion_trajectory",
    "camera_move_enum", "sfx_foley", "dialogue_text",
]

# 允许空值的字段（空角色奇观镜 character_keys=[]；dialogue_text 仅当 is_ma_moment 为 True 时允许空）
EMPTY_ALLOWED_FIELDS = {"character_keys"}


class CircuitBreakerHalt(Exception):
    def __init__(self, reason: str, detail: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail or {}


# --------------------------------------------------------------------------- #
# 加载与工具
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


def _md5_bytes(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def _strip_comment_lines(text: str) -> str:
    """剥离 # 开头的注释行（防止模板注释污染编译结果）。"""
    lines = [ln for ln in text.split("\n") if not ln.lstrip().startswith("#")]
    return "\n".join(lines)


def _load_templates(templates_dir: str) -> dict:
    """加载 models/ 下三个模板与 banned_tokens.json，渲染前剥离 # 注释行。

    templates_md5 同时纳入 banned_tokens.json（防禁词库被篡改而不被发现）。
    """
    models_dir = os.path.join(templates_dir, "models")
    out = {"templates_md5": "", "raw": {}}
    for name in ("nano_banana_frame.tmpl", "veo_i2v.tmpl", "minimax_t2a.template.json"):
        p = os.path.join(models_dir, name)
        if not os.path.isfile(p):
            raise CircuitBreakerHalt("模板缺失：%s" % p)
        with open(p, "r", encoding="utf-8-sig") as f:
            out["raw"][name] = _strip_comment_lines(f.read())
    banned_path = os.path.join(templates_dir, "banned_tokens.json")
    banned_raw = ""
    if os.path.isfile(banned_path):
        with open(banned_path, "r", encoding="utf-8-sig") as f:
            banned_raw = f.read()
        out["banned"] = json.loads(banned_raw)
    else:
        out["banned"] = {"t0_forbidden_tokens": {"tokens": []},
                         "t1_forbidden_tokens": {"tokens": []}}
        banned_raw = json.dumps(out["banned"], ensure_ascii=False)
    # 计算 templates_md5（拼接全部模板内容 + banned_tokens.json）
    blob = "".join(out["raw"][n] for n in sorted(out["raw"])) + banned_raw
    out["templates_md5"] = _md5_bytes(blob.encode("utf-8"))
    return out


def _render(template: str, kv: dict) -> str:
    """纯 str.replace 模板渲染（无 Jinja2），逐键替换 {{key}}。"""
    out = template
    for k, v in kv.items():
        out = out.replace("{{" + k + "}}", str(v))
    return out


# 残余未替换占位符检测（{{...}}），一旦残余即熔断
_RESIDUAL_PLACEHOLDER_RE = re.compile(r"\{\{[^}]+\}\}")


def _assert_no_residual_placeholders(rendered: str, shot_id: str) -> None:
    m = _RESIDUAL_PLACEHOLDER_RE.search(rendered)
    if m:
        raise CircuitBreakerHalt(
            "模板渲染残余未替换占位符 %r（shot_id=%s），严禁带占位符进入模型"
            % (m.group(0), shot_id),
            {"shot_id": shot_id, "residual_placeholder": m.group(0)})


def _token_regex(tok: str) -> "re.Pattern":
    """构造禁词匹配正则：英文/短语用大小写不敏感单词边界 \\b...\\b（防 cut 误杀 cute）；
    含中文的 token 用精确子串匹配（中文无单词边界概念）。"""
    if re.search(r"[\u4e00-\u9fff]", tok):
        return re.compile(re.escape(tok))
    # 英文 token：整体单词边界；若 token 内含空格，边界锚定首尾单词
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(tok) + r"(?![A-Za-z0-9])",
                      re.IGNORECASE)


# --------------------------------------------------------------------------- #
# 双态 Schema 校验（Dimension 8）
# --------------------------------------------------------------------------- #
def _registered_character_keys(bible: dict) -> set:
    """从 bible 提取合法角色逻辑键，兼容 characters 为 dict 或 list[{char_id}]。"""
    keys = set((bible.get("character_asset_ids") or {}).keys())
    chars = bible.get("characters") or {}
    if isinstance(chars, dict):
        keys |= set(chars.keys())
    elif isinstance(chars, list):
        for c in chars:
            if isinstance(c, dict):
                for k in ("char_id", "id", "key", "name"):
                    if c.get(k):
                        keys.add(c[k])
                        break
    return keys


def _check_shot_schema(shot: dict, idx: int, bible: dict) -> list:
    """校验单个镜头双态必填字段，返回错误清单（空=通过）。"""
    errs = []
    sid = shot.get("shot_id") or ("shot_%02d" % (idx + 1))
    for f in REQUIRED_SHOT_FIELDS:
        if f not in shot or shot[f] is None:
            errs.append({"shot_id": sid, "error": "missing_required_field", "field": f})
            continue
        if f == "dialogue_text":
            # dialogue_text 单独判定：仅当 is_ma_moment is True 时允许空台词（无台词留白镜），
            # 否则记 empty_dialogue_not_ma_moment（不重复报 missing_required_field）。
            if shot[f] == "" and shot.get("is_ma_moment") is True:
                continue
            if shot[f] == "":
                errs.append({"shot_id": sid, "error": "empty_dialogue_not_ma_moment",
                             "field": "dialogue_text"})
            continue
        if f in EMPTY_ALLOWED_FIELDS:
            # 允许空列表（空角色奇观镜 character_keys=[]）
            continue
        if shot[f] == "" or shot[f] == []:
            errs.append({"shot_id": sid, "error": "missing_required_field", "field": f})
    # character_keys 必须是已注册逻辑键（允许空角色奇观镜 = []）
    ckeys = shot.get("character_keys") or []
    if not isinstance(ckeys, list):
        errs.append({"shot_id": sid, "error": "character_keys_not_list"})
    else:
        valid_char = _registered_character_keys(bible)
        for ck in ckeys:
            if ck not in valid_char:
                errs.append({"shot_id": sid, "error": "unregistered_character_key",
                             "key": ck})
    # voice_key 必须是已注册逻辑键
    vk = shot.get("voice_key")
    valid_voice = set((bible.get("voice_bindings") or {}).keys())
    if vk is not None and vk != "" and vk not in valid_voice:
        errs.append({"shot_id": sid, "error": "unregistered_voice_key", "key": vk})
    # camera_move_enum 枚举白名单
    cam = shot.get("camera_move_enum")
    if cam is not None and cam != "" and cam not in CAMERA_MOVE_ENUM:
        errs.append({"shot_id": sid, "error": "camera_enum_out_of_whitelist", "value": cam})
    return errs


# --------------------------------------------------------------------------- #
# 禁用词扫描
# --------------------------------------------------------------------------- #
def _scan_banned_tokens(shot: dict, banned: dict) -> list:
    """扫描 t0/t1 槽位禁用词，命中返回精确到 shot_id+field+token 的报告。

    英文词/短语用大小写不敏感单词边界正则（\\b...\\b 语义），杜绝裸 in 子串误杀
    （如 cut 不得误杀 cute）；中文禁词精确匹配。
    """
    hits = []
    sid = shot.get("shot_id") or "?"
    t0 = shot.get("t0_first_frame_onset") or ""
    t1 = shot.get("t1_motion_trajectory") or ""
    for tok in banned.get("t0_forbidden_tokens", {}).get("tokens", []):
        if _token_regex(tok).search(t0):
            hits.append({"shot_id": sid, "field": "t0_first_frame_onset",
                         "matched_token": tok})
    for tok in banned.get("t1_forbidden_tokens", {}).get("tokens", []):
        if _token_regex(tok).search(t1):
            hits.append({"shot_id": sid, "field": "t1_motion_trajectory",
                         "matched_token": tok})
    return hits


# --------------------------------------------------------------------------- #
# 确定性编译
# --------------------------------------------------------------------------- #
def _compile_shot(shot: dict, bible: dict, tpl: dict) -> dict:
    """编译单个镜头的 nano_banana_prompt / veo_i2v_prompt / minimax_t2a_payload。"""
    sid = shot.get("shot_id") or "?"
    art_style = bible.get("art_style", {})
    style_prefix = art_style.get("style_prefix_prompt", "")
    negative = art_style.get("negative_prompt", [])
    neg_guard = ", ".join(negative) if isinstance(negative, list) else str(negative)

    # 场景环境（从 bible locations 硬解析；分镜手写不信任）
    scene_id = shot.get("scene_id", "")
    locs = bible.get("locations") or {}
    scene_env = ""
    if isinstance(locs, dict) and scene_id in locs:
        scene_env = locs[scene_id].get("empty_plate_prompt", "") or scene_id
    elif isinstance(locs, list):
        for l in locs:
            if isinstance(l, dict) and l.get("loc_id") == scene_id:
                scene_env = l.get("empty_plate_prompt", "") or scene_id
                break
    if not scene_env:
        scene_env = scene_id

    # 角色视觉锚点（硬解析 character_asset_ids，禁止裸写 asset ID；消除 asset:asset: 双前缀）
    ckeys = shot.get("character_keys") or []
    char_ids = bible.get("character_asset_ids") or {}

    def _asset_tag(c):
        raw = str(char_ids.get(c, c))
        return raw if raw.startswith("asset:") else "asset:" + raw

    char_anchor = ", ".join(_asset_tag(c) for c in ckeys) or "no character"

    camera = shot.get("camera_move_enum") or "STATIC"
    cam_instr = CAMERA_MOVE_INSTRUCTION.get(camera, CAMERA_MOVE_INSTRUCTION["STATIC"])

    # 确定性渲染 nano_banana
    nano = _render(tpl["raw"]["nano_banana_frame.tmpl"], {
        "art_style_prefix": style_prefix,
        "scene_environment_lighting": scene_env,
        "character_visual_anchor": char_anchor,
        "t0_first_frame_onset": shot.get("t0_first_frame_onset", ""),
        "composition_aspect_ratio": shot.get("composition_aspect_ratio", "9:16 1080x1920"),
        "fixed_negative_guard": neg_guard,
    })

    # 确定性渲染 veo_i2v
    subtle_physics = shot.get("subtle_environmental_physics") or \
        "gentle natural breathing motion and soft atmospheric depth"
    # ambient_soundscape 选填，缺省回退柔和自然氛围；audio_policy.bgm_mode 决定是否追加禁 BGM
    ambient_soundscape = shot.get("ambient_soundscape") or \
        "soft gentle natural ambient atmosphere"
    bgm_mode = ((bible.get("audio_policy") or {}).get("bgm_mode")
                or "veo_ambient")
    bgm_negative_guard = ", no background music" if bgm_mode == "global_bgm" else ""
    veo = _render(tpl["raw"]["veo_i2v.tmpl"], {
        "camera_move_instruction": cam_instr,
        "t1_motion_trajectory": shot.get("t1_motion_trajectory", ""),
        "subtle_environmental_physics": subtle_physics,
        "foley_ambient_audio_cue": shot.get("sfx_foley", ""),
        "ambient_soundscape": ambient_soundscape,
        "bgm_negative_guard": bgm_negative_guard,
        "anti_artifact_stability_constraints":
            "single continuous shot, no cut, no scene change, preserve first-frame "
            "character identity and proportions, no text, no watermark, no extra limbs, "
            "no morphing",
    })

    # 确定性渲染 minimax_t2a：解析 JSON 模板为 dict 注入（合法 JSON 对象，非字符串）
    vk = shot.get("voice_key") or "narrator"
    vb = (bible.get("voice_bindings") or {}).get(vk, {})
    speed = vb.get("calibrated_speed", vb.get("speed", 0.92))
    # pitch 项目可配：硬读 bible 授权值（缺省 0），包络 [-6,+6] 整数在 payload 校验处熔断
    pitch = vb.get("pitch", 0)
    t2a = _build_t2a_payload(tpl["raw"]["minimax_t2a.template.json"], {
        "model": vb.get("model", "speech-02-hd"),
        "text": shot.get("dialogue_text", ""),
        "voice_id": vb.get("voice_id", ""),
        "calibrated_speed": speed,
        "pitch": pitch,
    }, sid)

    # 强制断言：任何渲染结果残余未替换占位符 {{...}} 即熔断
    _assert_no_residual_placeholders(nano, sid)
    _assert_no_residual_placeholders(veo, sid)

    return {
        "shot_id": sid,
        "nano_banana_prompt": nano,
        "veo_i2v_prompt": veo,
        "minimax_t2a_payload": t2a,
    }


def _build_t2a_payload(template_json: str, kv: dict, shot_id: str) -> dict:
    """解析 minimax_t2a.template.json 为 Python dict 后注入字段，强校验白名单。

    - 模板是 JSON 骨架（含 {{model}}/{{text}}/{{voice_id}}/{{calibrated_speed}} 占位符），
      因数值型占位符（如 {{calibrated_speed}}）无法直接 json.loads，
      先用 str.replace 渲染占位符，再 parse 为 dict，产出合法 JSON 对象（非字符串）。
    - 强校验：pitch∈[-6,+6] 整数（项目可配）、vol=1、禁 emotion；speed 注入 calibrated_speed。
    """
    rendered = template_json
    # text/model/voice_id 是「字符串占位符」（模板中带引号），须 JSON 转义以正确处理内部引号；
    # calibrated_speed 是「数值占位符」（不带引号），直接字符串替换。
    str_keys = {"model", "text", "voice_id"}
    for k, v in kv.items():
        if k in str_keys:
            escaped = json.dumps(str(v), ensure_ascii=False)[1:-1]
            rendered = rendered.replace("{{" + k + "}}", escaped)
        else:
            rendered = rendered.replace("{{" + k + "}}", str(v))
    # 残余占位符检测
    _assert_no_residual_placeholders(rendered, shot_id)
    try:
        payload = json.loads(rendered)
    except Exception as e:
        raise CircuitBreakerHalt("minimax_t2a.template.json 渲染后解析失败：%s" % e,
                                 {"shot_id": shot_id})
    if not isinstance(payload, dict):
        raise CircuitBreakerHalt("minimax_t2a_payload 非 dict", {"shot_id": shot_id})

    # 强校验白名单：pitch 为 [-6,+6] 整数（项目可配物理安全包络，禁 bool/浮点）、vol=1、禁 emotion
    vs = payload.get("voice_setting") or {}
    _pitch = vs.get("pitch", 0)
    if not (isinstance(_pitch, int) and not isinstance(_pitch, bool)
            and -6 <= _pitch <= 6):
        raise CircuitBreakerHalt(
            "t2a payload 违规：pitch 必须为 [-6,+6] 整数（项目 bible 授权包络）",
            {"shot_id": shot_id, "pitch": _pitch})
    if vs.get("vol", 1) != 1:
        raise CircuitBreakerHalt("t2a payload 违规：vol 必须为 1", {"shot_id": shot_id})
    if "emotion" in vs or "emotion" in payload:
        raise CircuitBreakerHalt("t2a payload 违规：emotion 键禁止", {"shot_id": shot_id})
    return payload


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def compile_storyboard(storyboard_path: str, bible_path: str,
                       out_path: str, templates_dir: str) -> dict:
    storyboard = _read_json(storyboard_path)
    bible = _read_json(bible_path)
    tpl = _load_templates(templates_dir)

    shots = storyboard.get("shots") or []
    if not shots:
        raise CircuitBreakerHalt("storyboard.json 无 shots")

    all_errors = []
    all_hits = []

    # ① 先完成全部镜头的 schema 校验与禁词扫描（不编译），有错统一汇总
    for idx, shot in enumerate(shots):
        schema_errs = _check_shot_schema(shot, idx, bible)
        all_errors.extend(schema_errs)
        hits = _scan_banned_tokens(shot, tpl["banned"])
        all_hits.extend(hits)

    # 熔断判定：任何 schema 错误或禁用词命中 → EXIT 99（先于编译，严禁带错编译）
    if all_errors or all_hits:
        raise CircuitBreakerHalt(
            "提示词编译熔断：双态 Schema 违规或禁用词命中，严禁静默修复后强行通过",
            {"schema_errors": all_errors, "banned_token_hits": all_hits})

    # ② 确认零错误后再执行 _compile_shot（逐镜确定性编译）
    compiled = []
    for shot in shots:
        compiled.append(_compile_shot(shot, bible, tpl))

    out = {
        "compiler_version": COMPILER_VERSION,
        "storyboard_md5": _md5_file(storyboard_path),
        "bible_md5": _md5_file(bible_path),
        "templates_md5": tpl["templates_md5"],
        "camera_move_enum": sorted(CAMERA_MOVE_ENUM),
        "shots": compiled,
    }
    out_dir = os.path.dirname(out_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    return out


# --------------------------------------------------------------------------- #
# self-test
# --------------------------------------------------------------------------- #
def _make_fixture(tmpdir: str, *, valid: bool = True) -> tuple:
    """构造 2 镜 bible + storyboard 夹具。返回 (bible_path, storyboard_path)。"""
    bible = {
        "series_id": "test_s1",
        "art_style": {
            "style_prefix_prompt": "soft watercolor and colored pencil",
            "negative_prompt": ["no text", "no watermark"],
        },
        "character_asset_ids": {"char_lead": "Char_Lead", "char_mentor": "Char_Mentor"},
        "locations": {"loc_home": {"empty_plate_prompt": "cozy home interior at night"}},
        "voice_bindings": {
            "narrator": {"voice_id": "v_narrator", "calibrated_speed": 0.92},
        },
    }
    shots = [
        {
            "shot_id": "shot_01", "scene_id": "loc_home",
            "character_keys": ["char_lead"], "voice_key": "narrator",
            "t0_first_frame_onset": "little one reaching toward the window, hand not yet touching",
            "t1_motion_trajectory": "hand smoothly moves to open the curtain revealing the night sky",
            "camera_move_enum": "SLOW_PUSH_IN", "sfx_foley": "soft fabric rustle",
            "dialogue_text": "星星藏到哪里去了呀",
        },
        {
            "shot_id": "shot_02", "scene_id": "loc_home",
            "character_keys": ["char_lead"], "voice_key": "narrator",
            "t0_first_frame_onset": "little one looking up with wonder, mouth slightly open",
            "t1_motion_trajectory": "gaze slowly rises toward the glowing window",
            "camera_move_enum": "STATIC", "sfx_foley": "gentle night wind",
            "dialogue_text": "原来是萤火虫呀",
        },
    ]
    if not valid:
        # 反例：删除 t0_first_frame_onset
        del shots[0]["t0_first_frame_onset"]
    bpath = os.path.join(tmpdir, "series_bible.json")
    spath = os.path.join(tmpdir, "storyboard.json")
    with open(bpath, "w", encoding="utf-8") as f:
        json.dump(bible, f, ensure_ascii=False, indent=2)
    with open(spath, "w", encoding="utf-8") as f:
        json.dump({"shots": shots}, f, ensure_ascii=False, indent=2)
    return bpath, spath


def self_test() -> int:
    import tempfile
    templates_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "..", "templates")
    templates_dir = os.path.abspath(templates_dir)
    checks = []
    tmp = tempfile.mkdtemp()

    # 1. 摄像机枚举完整性
    checks.append(("camera_enum_count", len(CAMERA_MOVE_ENUM) == 8))

    # 2. 正例编译通过
    b, s = _make_fixture(tmp, valid=True)
    try:
        out = compile_storyboard(s, b, os.path.join(tmp, "ok", "compiled_prompts.json"),
                                 templates_dir)
        checks.append(("positive_compile_ok", len(out["shots"]) == 2))
        checks.append(("positive_has_md5", "storyboard_md5" in out and "bible_md5" in out))
    except CircuitBreakerHalt as e:
        checks.append(("positive_compile_ok", False))

    # 3. 反例1：缺 t0 字段应熔断
    b2, s2 = _make_fixture(tmp, valid=False)
    try:
        compile_storyboard(s2, b2, os.path.join(tmp, "neg1", "out.json"), templates_dir)
        checks.append(("negative_missing_t0_should_halt", False))
    except CircuitBreakerHalt as e:
        checks.append(("negative_missing_t0_should_halt", True))

    # 4. 反例2：禁用词注入应熔断并指明 shot_id/token
    b3, s3 = _make_fixture(tmp, valid=True)
    sb3 = _read_json(s3)
    sb3["shots"][0]["t0_first_frame_onset"] = "releases a shower of sparks"
    with open(s3, "w", encoding="utf-8") as f:
        json.dump(sb3, f, ensure_ascii=False, indent=2)
    try:
        compile_storyboard(s3, b3, os.path.join(tmp, "neg2", "out.json"), templates_dir)
        checks.append(("negative_banned_token_should_halt", False))
    except CircuitBreakerHalt as e:
        detail = e.detail or {}
        hits = detail.get("banned_token_hits") or []
        ok = any(h.get("matched_token") == "releases a shower" for h in hits)
        checks.append(("negative_banned_token_should_halt", ok))

    # 5. 摄像机枚举越界应熔断
    b4, s4 = _make_fixture(tmp, valid=True)
    sb4 = _read_json(s4)
    sb4["shots"][0]["camera_move_enum"] = "CRAZY_ZOOM"
    with open(s4, "w", encoding="utf-8") as f:
        json.dump(sb4, f, ensure_ascii=False, indent=2)
    try:
        compile_storyboard(s4, b4, os.path.join(tmp, "neg3", "out.json"), templates_dir)
        checks.append(("negative_camera_enum_should_halt", False))
    except CircuitBreakerHalt:
        checks.append(("negative_camera_enum_should_halt", True))

    failed = [n for n, ok in checks if not ok]
    print(json.dumps({"self_test": "PASS" if not failed else "FAIL",
                      "checks": [{"name": n, "pass": bool(ok)} for n, ok in checks],
                      "failed": failed}, ensure_ascii=False, indent=2))
    return 0 if not failed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="prompt_compiler.py",
        description="确定性提示词编译器（t0/t1 双态 + 禁用词熔断 + 防篡改溯源）")
    parser.add_argument("--storyboard")
    parser.add_argument("--bible")
    parser.add_argument("--out")
    parser.add_argument("--templates", help="templates 目录（缺省 = 专家包 templates/）")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()
    if not args.storyboard or not args.bible or not args.out:
        parser.print_help()
        return 1
    templates_dir = args.templates or os.path.abspath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "templates"))
    try:
        result = compile_storyboard(args.storyboard, args.bible, args.out, templates_dir)
    except CircuitBreakerHalt as e:
        print("CIRCUIT_BREAKER_HALT: " + e.reason, file=sys.stderr)
        print(json.dumps(e.detail, ensure_ascii=False, indent=2), file=sys.stderr)
        return CIRCUIT_BREAKER_HALT
    print(json.dumps({"compiled": True, "out": args.out,
                      "shots": len(result["shots"]),
                      "storyboard_md5": result["storyboard_md5"],
                      "bible_md5": result["bible_md5"],
                      "templates_md5": result["templates_md5"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
