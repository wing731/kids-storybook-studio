# -*- coding: utf-8 -*-
"""破局铁律机检器（通用版 · v5.0 Universal Studio Architecture）。

定位：v37_continuity_guard.py 管视觉连续性四铁律（M1-M4），本脚本管
「九大破局铁律 + 三类纯净资产库 + 摄影机树补强 + 纯奇观镜判据语义」H 组判据，
两者并存、互不覆盖。

H 组判据（全系列通用）
----------------------
H1 零废话首秒直出（0.05s 音效 / 0.1s 台词 / 核心奇观 <=2.0s / 禁慢叹词）
H2 双拍制真动画物理奇观 + 双镜快切（首次视觉切镜 1.20~2.00s；shot02 正片结束 <=6.9s）
H3 统一原声 + pitch=0（禁 atempo 后处理）
H4 ASMR 点睛拟音 + 三轨电平（Track2 -12~-14dB / Track3 -18dB）
H5 series_vault 三类纯净资产库 + 乐高拼装法则
H6 flow_continue 能力边界（H3 0 积分阶段严禁调用）
H7 纯奇观镜语义（禁 Char_*，须挂 Loc_* + Prop_*）
H8 数据复盘纪律（N 秒留存≠完播率 / 跳出率不可相减 / 間>=1 镜）
H9 摄影机树补强（root basename 白名单+md5 双校验 / 不继承角色比例）

本通用版【不硬编码任何项目专属 IP】：
  - 语速基准 / 场景资产 / root basename / md5 / 音色，一律从
    `--bible <series_bible.json>` 动态加载（无则用 DEFAULT_BIBLE 通用占位符）；
  - self_test 使用通用占位符（Char_Lead / Char_Mentor / Loc_Home_Bed / Prop_KeyItem）。

CLI：python v39_continuity_guard.py --self-test [--bible <series_bible.json>]
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from v37_continuity_guard import _ck, _finish, _norm  # noqa: E402


DEFAULT_BIBLE = {
    "uniform_speed": 0.90,
    "total_duration_range": [28.0, 32.0],
    "spectacle_audio_sec_max": 2.0,
    "shot01_dur_range": [2.0, 3.4],
    "first_cut_window": [1.20, 2.00],
    "shot02_end_max": 6.9,
    "track2_db_range": [-14.0, -12.0],
    "track2_asmr_min": 4,
    "track3_db": -18.0,
    "track3_vocal_db": -21.0,
    "track3_ma_db": -14.0,
    "vault_categories": ["Characters", "Locations", "Props"],
    "scene06_assets": ["Loc_Home_Bed", "Prop_KeyItem"],
    "root_frame_basenames": ["first_frame_04.png", "root_camera_frame.png"],
    "root_frame_md5": None,
    "voice_count": 1,
    "retro_views_threshold": 200,
    "retro_ma_stillness_min": 1,
}

SLOW_FILLERS = ["嘘", "咦", "哎呀", "嗯", "啊", "哦", "唉", "唔", "那个", "就是"]
DYNAMIC_KEYWORDS = ["探入水中", "激起", "旋转", "水波纹", "波光流转", "凑近", "柔和运镜",
                    "push-in", "ripple", "splash", "drift"]
STATIC_LOCK_PHRASES = ["固定机位", "仅眼皮微动", "static locked-off camera, one continuous shot",
                       "only already-painted features move"]


def load_bible(path):
    cfg = dict(DEFAULT_BIBLE)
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


def _asset_ids(refs):
    out = []
    for r in refs or []:
        if isinstance(r, dict):
            out.append(str(r.get("asset_id") or r.get("char_id") or r.get("name") or ""))
        else:
            out.append(str(r))
    return out


def _shot_by_id(shots, sid):
    for s in shots or []:
        if s.get("shot_id") == sid:
            return s
    return {}


def validate_v39(payload, bible=None):
    cfg = bible or DEFAULT_BIBLE
    p = payload or {}
    shots = p.get("shots") or []
    am = p.get("audio_manifest") or {}
    vault = p.get("series_vault") or {}
    s4 = p.get("stage4_plan") or {}
    ct = p.get("camera_tree") or {}
    retro = p.get("data_retro") or {}
    checks = []

    # ---- H1 零废话首秒直出 ----
    s1 = _shot_by_id(shots, "shot_01")
    d1 = str(s1.get("dialogue_text") or "")
    fillers = [w for w in SLOW_FILLERS if w in d1[:6]]
    checks.append(_ck(
        "H1_NO_SLOW_FILLER", not fillers and len(d1) >= 4,
        "Shot01 首句严禁慢叹词/铺垫词，须直接蹦出核心主语与反常奇观。命中=%r 首句=%r"
        % (fillers, d1[:16])))
    checks.append(_ck(
        "H1_FIRST_SECOND_TIMING",
        float(s1.get("sfx_start_sec", 0)) <= 0.05
        and float(s1.get("dialogue_start_sec", 0)) <= 0.1
        and float(s1.get("spectacle_audio_sec", 0)) <= cfg["spectacle_audio_sec_max"],
        "0.05s 清脆开场音效 + 0.1s 台词直出，核心奇观 %.1fs 内进耳朵。"
        "sfx=%r dialogue=%r spectacle=%r"
        % (cfg["spectacle_audio_sec_max"], s1.get("sfx_start_sec"),
           s1.get("dialogue_start_sec"), s1.get("spectacle_audio_sec"))))

    # ---- H2 双拍制真动画物理奇观 + 双镜快切 ----
    s2 = _shot_by_id(shots, "shot_02")
    first_two = [s1, s2]
    static_hits = [s.get("shot_id") for s in first_two
                   if any(k in str(s.get("visual_motion_prompt") or "") for k in STATIC_LOCK_PHRASES)]
    dyn_ok = all(any(k in str(s.get("visual_motion_prompt") or "") for k in DYNAMIC_KEYWORDS)
                 for s in first_two if s)
    dur1 = float(s1.get("duration_sec", 0))
    checks.append(_ck(
        "H2_STATIC_LOCK_RELEASED", not static_hits,
        "解除前两镜「固定机位 / 仅眼皮微动」静止紧箍咒。命中镜=%r" % (static_hits,)))
    checks.append(_ck(
        "H2_TRUE_PHYSICAL_DYNAMICS", dyn_ok,
        "前两镜须写肉眼可见鲜活物理动态。"))
    split_hook = p.get("split_hook") or {}
    fvc_raw = s1.get("first_visual_cut_sec")
    if fvc_raw is None:
        fvc_raw = split_hook.get("cut_sec")
    fvc_missing = fvc_raw is None
    fvc = None
    if not fvc_missing:
        try:
            fvc = float(fvc_raw)
        except (TypeError, ValueError):
            fvc_missing = True
    shot02_end = float(s2.get("start_sec", 0)) + float(s2.get("duration_sec", 0))
    sfx_sum = int(s1.get("crisp_sfx_count", 0)) + int(s2.get("crisp_sfx_count", 0))
    lo, hi = cfg["shot01_dur_range"]
    fc_lo, fc_hi = cfg["first_cut_window"]
    fast_cut_ok = (lo <= dur1 <= hi
                   and (not fvc_missing) and fc_lo <= fvc <= fc_hi
                   and shot02_end <= cfg["shot02_end_max"]
                   and sfx_sum >= 2)
    h2_detail = ("Shot01 %.1f~%.1fs；首次视觉切镜落 %.2f–%.2fs；shot_02 正片结束 <=%.1fs；2 声清脆音效。"
                 "shot01_dur=%r first_visual_cut_sec=%r shot02_end=%r sfx=%r"
                 % (lo, hi, fc_lo, fc_hi, cfg["shot02_end_max"], dur1, fvc, shot02_end, sfx_sum))
    if fvc_missing:
        h2_detail += (" [H2_FIRST_VISUAL_CUT_MISSING] first_visual_cut_sec / split_hook.cut_sec "
                      "字段缺失或非法，硬 FAIL。")
    h2_fast_cut_ck = _ck("H2_DOUBLE_SHOT_FAST_CUT", fast_cut_ok, h2_detail)
    if fvc_missing:
        h2_fast_cut_ck["error_code"] = "H2_FIRST_VISUAL_CUT_MISSING"
    checks.append(h2_fast_cut_ck)

    # ---- H3 统一原声 + pitch=0 ----
    def spd(sid):
        return float(_shot_by_id(shots, sid).get("speed", 0))
    uniform = cfg["uniform_speed"]
    stage_ok = all(abs(spd("shot_%02d" % i) - uniform) < 1e-6 for i in range(1, 10))
    total = sum(float(s.get("duration_sec", 0)) for s in shots)
    checks.append(_ck(
        "H3_UNIFORM_SPEED", stage_ok,
        "全镜统一 %.2fx 原声（MiniMax T2A 原生 speed，严禁 atempo）。speeds=%r"
        % (uniform, [spd("shot_%02d" % i) for i in range(1, 10)],)))
    t_lo, t_hi = cfg["total_duration_range"]
    checks.append(_ck(
        "H3_TOTAL_DURATION", t_lo <= total <= t_hi,
        "全片 %.1f~%.1fs。实得 %.3fs" % (t_lo, t_hi, total)))
    voice_ok = (am.get("pitch") == 0 and am.get("vol") == 1
                and not am.get("emotion") and am.get("post_processing") is False
                and am.get("voice_count") == cfg.get("voice_count", 1))
    checks.append(_ck(
        "H3_NATIVE_VOICE_PRESERVED", voice_ok,
        "锁死 pitch=0 / vol=1 / 无 emotion / 无后处理。实得 %r"
        % ({k: am.get(k) for k in ("pitch", "vol", "emotion", "post_processing", "voice_count")},)))

    # ---- H4 ASMR 点睛拟音 + 三轨电平 ----
    t2 = float(am.get("track2_db", 0))
    markers = am.get("track2_asmr_markers") or []
    t2_lo, t2_hi = cfg["track2_db_range"]
    checks.append(_ck(
        "H4_TRACK2_ASMR", t2_lo <= t2 <= t2_hi and len(markers) >= cfg["track2_asmr_min"],
        "Track2 %.0f~%.0fdB 叠 >=%d 处 ASMR。track2_db=%r markers=%r"
        % (t2_lo, t2_hi, cfg["track2_asmr_min"], t2, len(markers))))
    checks.append(_ck(
        "H4_TRACK3_LULLABY",
        float(am.get("track3_db", 0)) == cfg["track3_db"]
        and float(am.get("track3_vocal_db", 0)) == cfg["track3_vocal_db"]
        and float(am.get("track3_ma_db", 0)) == cfg["track3_ma_db"],
        "Track3 伴奏 %.0fdB（人声区 %.0fdB、留白/高潮区 %.0fdB）。实得 base=%r vocal=%r ma=%r"
        % (cfg["track3_db"], cfg["track3_vocal_db"], cfg["track3_ma_db"],
           am.get("track3_db"), am.get("track3_vocal_db"), am.get("track3_ma_db"))))

    # ---- H5 三类纯净资产库 + 乐高拼装 ----
    cats = cfg["vault_categories"]
    checks.append(_ck(
        "H5_VAULT_THREE_CATEGORIES",
        all(isinstance(vault.get(c), (list, dict)) and len(vault.get(c)) > 0 for c in cats),
        "本地总库三类隔离：%s（Locations 须为不含任何角色主体的纯净空镜）。实得 %r"
        % (cats, {c: len(vault.get(c) or []) for c in cats})))
    lego_bad = []
    for s in shots:
        ids = _asset_ids(s.get("scene_references"))
        vis = s.get("vis_char_ids") or []
        chars = [a for a in ids if a.startswith("Char_")]
        if vis and len(chars) != len(vis):
            lego_bad.append({"shot": s.get("shot_id"), "reason": "char_assets_not_match_vis",
                             "chars": chars, "vis": vis})
        if not vis and chars:
            lego_bad.append({"shot": s.get("shot_id"), "reason": "pure_wonder_has_char_asset",
                             "chars": chars})
    checks.append(_ck(
        "H5_LEGO_ASSEMBLY", not lego_bad,
        "乐高拼装 scene_references = [在场角色 Char_*] + [当前场景空镜 Loc_*] + [核心道具 Prop_*]。违规=%r"
        % (lego_bad,)))
    checks.append(_ck(
        "H5_INCREMENTAL_ARCHIVE", bool(s4.get("gate2a_passed_archive_to_vault")),
        "Gate 2A 通过后本集合格新资产自动归档 series_vault/，严禁从零文生图。"))

    # ---- H6 flow_continue 能力边界 ----
    checks.append(_ck(
        "H6_NO_COST_TOOL_IN_H3",
        bool(s4.get("h3_phase")) and not s4.get("flow_continue_called")
        and not s4.get("flow_generate_called") and not s4.get("flow_new_project_called"),
        "H3 0 积分停靠阶段严禁 flow_continue / flow_generate / 无故 flow_new_project。实得 %r"
        % ({k: s4.get(k) for k in ("h3_phase", "flow_continue_called",
                                   "flow_generate_called", "flow_new_project_called")},)))
    checks.append(_ck(
        "H6_FLOW_CHARACTER_MODES",
        s4.get("flow_character_static_mode") == "image"
        and s4.get("flow_character_video_mode") == "describe",
        "静态首帧阶段 flow_character 用 image= 注册白底立绘；Stage 4 视频阶段须改 describe= 重注册。"))

    # ---- H7 纯奇观镜语义 ----
    s6 = _shot_by_id(shots, "shot_06")
    ids6 = _asset_ids(s6.get("scene_references"))
    scene06_assets = cfg["scene06_assets"]
    checks.append(_ck(
        "H7_SCENE06_NO_CHAR_HAS_LOC_PROP",
        (not s6.get("vis_char_ids"))
        and not any(a.startswith("Char_") for a in ids6)
        and all(a in ids6 for a in scene06_assets),
        "Shot06 纯奇观镜 vis_char_ids=[]、严禁 Char_*，须挂 %r。实得 %r"
        % (scene06_assets, ids6)))

    # ---- H8 数据复盘纪律 ----
    # 2026-11-24 修复：此前 views >= 阈值时该判据恒 false（把「不适用」实现成了「失败」，
    # 且不区分 declared_qualified），属误报。现：达到暖流阈值后该判据不适用 → PASS；
    # 仅在暖流量偏置区间（views < 阈值）内禁止 declared_qualified。
    checks.append(_ck(
        "H8_NO_FALSE_QUALIFIED",
        int(retro.get("views", 0)) >= cfg["retro_views_threshold"]
        or not retro.get("declared_qualified"),
        "播放 <%d 且暖流量偏置时，点赞/收藏/转粉率一律不得判「达标/优质」（views>=阈值时本判据不适用）。"
        "views=%r declared_qualified=%r"
        % (cfg["retro_views_threshold"], retro.get("views"), retro.get("declared_qualified"))))
    checks.append(_ck(
        "H8_RETRO_METRIC_DISCIPLINE",
        not retro.get("n_second_retention_confused")
        and not retro.get("bounce_rates_subtracted")
        and not retro.get("unmeasured_points_inferred"),
        "「N 秒留存」≠ 完播率；不同观测点跳出率不可相减；未采样点严禁倒推估算。"))
    checks.append(_ck(
        "H8_MA_STILLNESS_MIN_1", int(retro.get("ma_stillness_shots", 0)) >= cfg["retro_ma_stillness_min"],
        "吉卜力「間」留白律继续强制 >=%d 镜，严禁为压缩时长砍掉。"
        % cfg["retro_ma_stillness_min"]))

    # ---- H9 摄影机树补强 ----
    root_basenames = cfg["root_frame_basenames"]
    root_md5 = cfg["root_frame_md5"]
    h9_root_ok = (os.path.basename(_norm(ct.get("root_frame"))) in root_basenames
                  and ct.get("character_proportion_must_not_be_inherited") is True)
    if root_md5:
        h9_root_ok = h9_root_ok and ct.get("root_md5") == root_md5
    checks.append(_ck(
        "H9_CAMERA_TREE_ROOT", h9_root_ok,
        "root basename ∈ %r%s；character_proportion_must_not_be_inherited=True。实得 %r"
        % (root_basenames, (" 且 md5 == %s" % root_md5) if root_md5 else "",
           {k: ct.get(k) for k in ("root_frame", "root_md5",
                                   "character_proportion_must_not_be_inherited")})))
    checks.append(_ck(
        "H9_FULL_ROUND_MOON_NOT_CRESCENT",
        "crescent" in str(ct.get("crescent_forbidden_text") or "").lower()
        or (ct.get("moon_disc") == "Full Round Moon Disc"
            and ct.get("crescent_forbidden") is True),
        "同树镜环境道具 100%% 一致：核心道具形状 + 完整浑圆暖金满月（严禁 crescent）。实得 %r"
        % ({k: ct.get(k) for k in ("moon_disc", "crescent_forbidden")},)))

    result = _finish(checks)
    return result


# --------------------------------------------------------------------------- #
# self_test                                                                     #
# --------------------------------------------------------------------------- #
_FIXTURE_TAIL_DURS = [f / 24.0 for f in (92, 95, 68, 110, 87, 65, 84)]


def _compliant_payload():
    shots = []
    for i in range(1, 10):
        sid = "shot_%02d" % i
        vis = ["Lead"] if i not in (6,) else []
        if i == 7:
            vis = ["Lead", "Mentor"]
        refs = []
        for v in vis:
            refs.append({"asset_id": "Char_Lead" if v == "Lead" else "Char_Mentor"})
        if i == 6:
            refs = [{"asset_id": "Loc_Home_Bed"}, {"asset_id": "Prop_KeyItem"}]
        else:
            refs.append({"asset_id": "Loc_Home_Bed"})
            refs.append({"asset_id": "Prop_KeyItem"})
        speed = 0.90
        if i == 1:
            dur, start = 3.333333, 0.0
        elif i == 2:
            dur, start = 3.541667, 3.333333
        else:
            dur, start = _FIXTURE_TAIL_DURS[i - 3], 6.875 + sum(_FIXTURE_TAIL_DURS[:i - 3])
        s = {
            "shot_id": sid, "vis_char_ids": vis, "scene_references": refs,
            "speed": speed, "duration_sec": dur, "start_sec": start,
            "dialogue_text": "看，月亮掉进水里了！" if i == 1 else "暖金色的水波纹亮起来了",
            "visual_motion_prompt": ("小爪真正探入水中激起旋转闪烁金色水波纹，水面金月波光流转，"
                                     "灵动凑近，柔和运镜" if i <= 2 else "静态轻微呼吸"),
            "crisp_sfx_count": 1 if i <= 2 else 0,
            "sfx_start_sec": 0.05, "dialogue_start_sec": 0.1, "spectacle_audio_sec": 1.9,
        }
        if i == 1:
            s["first_visual_cut_sec"] = 1.458333
        shots.append(s)
    return {
        "shots": shots,
        "split_hook": {
            "enabled": True,
            "beat_1a": {"timeline_frames": [0, 35], "duration_sec": 1.458333,
                        "shot_size": "ECU", "source_shot": "shot_02"},
            "beat_1b": {"timeline_frames": [35, 80], "duration_sec": 1.875,
                        "shot_size": "CU", "source_shot": "shot_01"},
            "cut_frame": 35, "cut_sec": 1.458333, "cut_ms": 1458.333,
        },
        "audio_manifest": {
            "pitch": 0, "vol": 1, "emotion": None, "post_processing": False,
            "voice_count": 1, "track2_db": -13,
            "track2_asmr_markers": [0.05, 1.1, 2.6, 5.4],
            "track3_db": -18, "track3_vocal_db": -21, "track3_ma_db": -14,
        },
        "series_vault": {
            "Characters": ["Char_Lead", "Char_Mentor"],
            "Locations": ["Loc_Home_Bed", "Loc_Home_Doorstep", "Loc_Scenic"],
            "Props": ["Prop_KeyItem"],
        },
        "stage4_plan": {
            "h3_phase": True, "flow_continue_called": False,
            "flow_generate_called": False, "flow_new_project_called": False,
            "flow_new_project_justified": False,
            "flow_character_static_mode": "image",
            "flow_character_video_mode": "describe",
            "one_flow_generate_all_9": True,
            "gate2a_passed_archive_to_vault": True,
        },
        "camera_tree": {
            "root_frame": "vault/camera_tree/first_frame_04.png",
            "root_md5": "00000000000000000000000000000000",
            "character_proportion_must_not_be_inherited": True,
            "moon_disc": "Full Round Moon Disc", "crescent_forbidden": True,
        },
        "data_retro": {
            "views": 196, "declared_qualified": False,
            "n_second_retention_confused": False, "bounce_rates_subtracted": False,
            "unmeasured_points_inferred": False, "ma_stillness_shots": 1,
        },
    }


def _mutate(base, fn):
    import copy
    p = copy.deepcopy(base)
    fn(p)
    return p


def self_test(bible=None):
    cfg = bible or DEFAULT_BIBLE
    positives, negatives, failed = [], [], []
    base = _compliant_payload()

    r = validate_v39(base, cfg)
    positives.append({"case": "pos_v39_compliant", "pass": r["pass"],
                      "failing_checks": [c["id"] for c in r["checks"] if not c["pass"]],
                      "checks_total": len(r["checks"])})
    if not r["pass"]:
        failed.append("pos_v39_compliant")

    # 正例 2（2026-11-24）：views 达到暖流阈值时 H8_NO_FALSE_QUALIFIED 不适用，不得误报 FAIL
    r_warm = validate_v39(_mutate(base, lambda p: p["data_retro"].update(views=310)), cfg)
    h8_warm = next(c for c in r_warm["checks"] if c["id"] == "H8_NO_FALSE_QUALIFIED")
    positives.append({"case": "pos_h8_views_above_threshold_not_applicable",
                      "pass": h8_warm["pass"],
                      "failing_checks": [c["id"] for c in r_warm["checks"] if not c["pass"]]})
    if not h8_warm["pass"]:
        failed.append("pos_h8_views_above_threshold_not_applicable")

    neg_defs = [
        ("neg_shot01_slow_filler", lambda p: p["shots"][0].update(
            dialogue_text="嘘…小朋友，你听我说呀")),
        ("neg_mixed_speed_three_stage", lambda p: [
            s.update(speed=(0.99 if int(s["shot_id"][-2:]) <= 3
                            else (0.92 if int(s["shot_id"][-2:]) <= 6 else 0.88)))
            for s in p["shots"]]),
        ("neg_speed_off", lambda p: p["shots"][4].update(speed=0.88)),
        ("neg_pitch_minus2", lambda p: p["audio_manifest"].update(pitch=-2)),
        ("neg_scene06_has_char", lambda p: p["shots"][5].update(
            scene_references=[{"asset_id": "Char_Lead"}])),
        ("neg_flow_continue_in_h3", lambda p: p["stage4_plan"].update(
            flow_continue_called=True)),
        ("neg_declare_qualified", lambda p: p["data_retro"].update(
            declared_qualified=True)),
        ("neg_no_ma_stillness", lambda p: p["data_retro"].update(ma_stillness_shots=0)),
        ("neg_scene06_missing_prop", lambda p: p["shots"][5].update(
            scene_references=[{"asset_id": "Loc_Home_Bed"}])),
        ("neg_first_cut_too_late", lambda p: (
            p["shots"][0].update(first_visual_cut_sec=2.5),
            p["split_hook"].update(cut_sec=2.5))),
        ("neg_first_cut_missing", lambda p: (
            p["shots"][0].pop("first_visual_cut_sec", None),
            p.pop("split_hook", None))),
        ("neg_shot01_too_long", lambda p: p["shots"][0].update(duration_sec=4.0)),
    ]
    must_trigger = {
        "neg_first_cut_too_late": "H2_DOUBLE_SHOT_FAST_CUT",
        "neg_first_cut_missing": "H2_DOUBLE_SHOT_FAST_CUT",
        "neg_shot01_too_long": "H2_DOUBLE_SHOT_FAST_CUT",
    }
    for name, fn in neg_defs:
        rr = validate_v39(_mutate(base, fn), cfg)
        caught = rr["pass"] is False
        fail_ids = [c["id"] for c in rr["checks"] if not c["pass"]]
        row = {"case": name, "caught_FAIL": caught, "triggered_fail_ids": fail_ids}
        if name in must_trigger:
            row["must_trigger"] = must_trigger[name]
            row["must_trigger_hit"] = must_trigger[name] in fail_ids
            if name == "neg_first_cut_missing":
                row["error_code"] = next(
                    (c.get("error_code") for c in rr["checks"]
                     if c["id"] == "H2_DOUBLE_SHOT_FAST_CUT"), None)
            if not row["must_trigger_hit"]:
                caught = False
        negatives.append(row)
        if not caught:
            failed.append(name)

    report = {
        "self_test": "PASS" if not failed else "FAIL",
        "guard_version": "v39_continuity_guard.py (v5.0 universal · H group)",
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
    print("usage: python v39_continuity_guard.py --self-test [--bible <series_bible.json>]")
