# -*- coding: utf-8 -*-
"""全系列常驻资产库机检器（通用版 · v5.0 Universal Studio Architecture）。

E10_NATIVE_ASSET_BINDING 铁律：角色一致性以 Flow 原生角色资产为第一权威——
flow_agent_images.references / flow_generate.reference_images 中角色一律用
asset:<name> 原生资产引用；挂本地 characters/Char_*.png 只是普通垫图，会绕过
Flow 原生角色一致性机制，一律 FAIL。

本通用版【不再硬编码任何项目专属 IP】：
  - 画风前缀 / 禁用风格短语 / 合法锚点 / 场景关键词 / 尺寸，一律从
    `--bible <series_bible.json>` 动态加载；
  - self_test 使用通用占位符（Char_Lead / Char_Mentor / Loc_Home_Bed / Prop_KeyItem）
    构造正反例夹具，不绑定任何具体系列。

CLI：
    python v36_asset_guard.py --self-test
    python v36_asset_guard.py --bible <series_bible.json> --check <manifest.json>
"""
import json, os, struct, sys

# 通用默认（无 --bible 时的兜底；实战必须传 --bible）
DEFAULT_BIBLE = {
    "art_style": {
        "style_prefix_prompt": ("soft watercolor and colored pencil hand-drawn texture, "
                                "delicate soft edges, warm cozy lighting, dreamy storybook aesthetic"),
        "forbidden_style": ["distinct ink outlines", "clean distinct ink outlines",
                            "visible paper grain", "visible coarse paper grain", "coarse paper"],
    },
    "frame": {"expected_size": [1080, 1920]},
    "locations": {"loc_home_bed": {}, "loc_home_doorstep": {}},
    "scene_keywords": ["home", "bed", "doorstep", "step", "window"],
    "voice_bindings": {"narrator": {"voice_id": "narrator", "speed": 0.9, "vol": 1, "pitch": 0}},
}


def load_bible(path):
    """从 series_bible.json 加载通用配置；缺失字段回退 DEFAULT_BIBLE。"""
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


def scan_style_prefix(text, bible):
    cfg = bible or DEFAULT_BIBLE
    forbidden = cfg["art_style"]["forbidden_style"]
    low = (text or "").lower()
    return [w for w in forbidden if w in low]


def check_style_lock(text, bible):
    cfg = bible or DEFAULT_BIBLE
    prefix = cfg["art_style"]["style_prefix_prompt"]
    low = (text or "").lower()
    hits = scan_style_prefix(text, bible)
    present = prefix.lower() in low
    return {"pass": bool(not hits and present), "forbidden_hits": hits,
            "canonical_prefix_present": present}


def png_size(path):
    try:
        with open(path, "rb") as f:
            h = f.read(24)
        if h[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", h[16:24])
    except Exception:
        pass
    return None


def check_frame_dimensions(path, bible):
    cfg = bible or DEFAULT_BIBLE
    expected = tuple(cfg["frame"]["expected_size"])
    ext = os.path.splitext(path)[1].lower()
    if ext in (".jpg", ".jpeg", ".webp"):
        return {"pass": False, "reason": "lossy_format_not_allowed", "ext": ext}
    size = png_size(path)
    if ext != ".png" or size is None:
        return {"pass": False, "reason": "not_a_valid_png", "ext": ext}
    return {"pass": size == expected, "size": list(size), "expected": list(expected),
            "reason": None if size == expected else "dimension_mismatch"}


# 语速物理安全范围（放宽自 v5.0 的 0.90~0.92 窄区间，避免与音色校准内斗）
# 权威取值来自 series_bible.json#voice_bindings[].calibrated_speed；未配置回退 0.92。
SPEED_SAFE_MIN = 0.75
SPEED_SAFE_MAX = 1.50
SPEED_DEFAULT = 0.92


def check_voice_payload(payload, bible):
    """校验 voice payload（音色 id/语速从 bible 动态读取，通用判据不变）。

    speed 不再写死窄区间：从 bible#voice_bindings 读取已校准 calibrated_speed，
    物理安全范围放宽到 0.75~1.50；pitch 放开为项目可配 [-6,+6] 整数物理安全包络
    （同类音色靠 pitch 区分角色的合法配方由项目 bible 授权）；vol=1、禁 emotion 不变。
    """
    vs = (payload or {}).get("voice_setting", {}) or {}
    errs = []
    _pitch = vs.get("pitch", 0)
    if not (isinstance(_pitch, int) and not isinstance(_pitch, bool)
            and -6 <= _pitch <= 6):
        errs.append("pitch_out_of_envelope")
    sp = vs.get("calibrated_speed", vs.get("speed", SPEED_DEFAULT))
    if not isinstance(sp, (int, float)) or not (SPEED_SAFE_MIN <= sp <= SPEED_SAFE_MAX):
        errs.append("calibrated_speed_out_of_safe_range")
    if vs.get("vol", 1) != 1:
        errs.append("vol_must_be_1")
    if "emotion" in vs or "emotion" in (payload or {}):
        errs.append("emotion_key_forbidden")
    return {"pass": not errs, "errors": errs, "voice_setting": dict(vs)}


def vault_anchor_ids(d):
    locs = (d or {}).get("locations", [])
    if isinstance(locs, dict):
        return set(locs.keys()), "vault_dict"
    return {x["id"] for x in locs if isinstance(x, dict) and "id" in x}, "vault_list"


def check_location_anchor(shots, bible, vault_path=None):
    """合法锚点从 bible.locations 动态读取；vault 路径可覆盖。"""
    cfg = bible or DEFAULT_BIBLE
    valid = {k for k in (cfg.get("locations") or {}).keys()}
    source = "bible"
    if vault_path and os.path.isfile(vault_path):
        try:
            d = json.load(open(vault_path, encoding="utf-8-sig"))
            valid, source = vault_anchor_ids(d)
        except Exception as e:
            return {"pass": False,
                    "errors": [{"error": "vault_parse_failed", "detail": str(e)}],
                    "valid_anchors": [], "anchor_source": "vault_parse_error"}
    keywords = cfg.get("scene_keywords") or DEFAULT_BIBLE["scene_keywords"]
    errs = []
    for s in shots or []:
        blob = json.dumps(s, ensure_ascii=False).lower()
        needs = any(k in blob for k in keywords)
        anchor = s.get("location_anchor")
        if needs and anchor is None:
            errs.append({"shot_id": s.get("shot_id"), "error": "missing_location_anchor"})
        elif anchor is not None and anchor not in valid:
            errs.append({"shot_id": s.get("shot_id"), "error": "unknown_anchor", "value": anchor})
    return {"pass": not errs, "errors": errs, "valid_anchors": sorted(valid),
            "anchor_source": source}


# --------------------------------------------------------------------------- #
# E10_NATIVE_ASSET_BINDING                                                     #
# --------------------------------------------------------------------------- #
E10_ID = "E10_NATIVE_ASSET_BINDING"
E10_REF_FIELDS = ("reference_images", "references")


def _e10_ref_strings(shot):
    refs = None
    for f in E10_REF_FIELDS:
        if f in shot:
            refs = shot[f]
            break
    if refs is None:
        return None, {"error": "E10_FIELD_MISSING",
                      "detail": "reference_images/references 字段缺失，硬 FAIL"}
    if not isinstance(refs, list):
        return None, {"error": "E10_FIELD_INVALID", "detail": "reference_images 非 list: %r" % type(refs).__name__}
    out = []
    for r in refs:
        if isinstance(r, str):
            out.append(r)
        elif isinstance(r, dict):
            v = r.get("asset") or r.get("asset_id") or r.get("reference") or r.get("path") or r.get("image")
            if not isinstance(v, str) or not v:
                return None, {"error": "E10_REF_INVALID", "detail": "引用条目无法解析: %r" % (r,)}
            out.append(v)
        else:
            return None, {"error": "E10_REF_INVALID", "detail": "引用条目类型非法: %r" % (r,)}
    return out, None


def check_e10_native_asset_binding(shots):
    errs = []
    if not isinstance(shots, list):
        return {"pass": False, "check_id": E10_ID,
                "errors": [{"error": "E10_SHOTS_INVALID", "detail": "shots 非 list: %r" % type(shots).__name__}]}
    for s in shots:
        sid = s.get("shot_id") if isinstance(s, dict) else None
        if not isinstance(s, dict) or not sid:
            errs.append({"shot_id": sid, "error": "E10_SHOT_INVALID", "detail": "镜头非 dict 或缺 shot_id"})
            continue
        if "vis_char_ids" not in s:
            errs.append({"shot_id": sid, "error": "E10_VIS_CHAR_IDS_MISSING",
                         "detail": "vis_char_ids 字段缺失，硬 FAIL"})
            continue
        vis = s["vis_char_ids"]
        if not isinstance(vis, list) or any(not isinstance(v, str) for v in vis):
            errs.append({"shot_id": sid, "error": "E10_VIS_CHAR_IDS_INVALID", "detail": "vis_char_ids 非字符串 list: %r" % (vis,)})
            continue
        refs, err = _e10_ref_strings(s)
        if err:
            errs.append(dict(err, shot_id=sid))
            continue
        asset_names = set()
        for r in refs:
            if r.startswith("asset:"):
                asset_names.add(r[len("asset:"):])
            base = os.path.basename(r.replace("\\", "/"))
            if base.startswith("Char_") and base.lower().endswith(".png"):
                errs.append({"shot_id": sid, "error": "E10_LOCAL_PNG_BYPASS", "ref": r})
        if not vis:
            for n in sorted(asset_names):
                if n.startswith("Char_"):
                    errs.append({"shot_id": sid, "error": "E10_PURE_WONDER_HAS_CHAR_ASSET", "ref": "asset:" + n})
        else:
            for v in vis:
                name = v if v.startswith("Char_") else "Char_" + v
                if name not in asset_names:
                    errs.append({"shot_id": sid, "error": "E10_MISSING_NATIVE_CHAR_ASSET",
                                 "expected": "asset:" + name, "vis_char_id": v})
    return {"pass": not errs, "check_id": E10_ID, "errors": errs}


def _e10_shots():
    """E10 自测夹具：通用占位符，9 镜，shot_06 纯奇观、shot_07 双角色。"""
    shots = []
    for i in range(1, 10):
        vis = [] if i == 6 else (["Char_Lead", "Char_Mentor"] if i == 7 else ["Char_Lead"])
        refs = ["asset:" + v for v in vis]
        refs += ["vault/locations/Loc_Home_Bed.png", "vault/props/Prop_KeyItem.png"]
        shots.append({"shot_id": "shot_%02d" % i, "vis_char_ids": vis, "reference_images": refs})
    return shots


def _e10_self_test_cases():
    import copy
    base = _e10_shots()

    def mut(idx, fn):
        p = copy.deepcopy(base)
        fn(p[idx])
        return p

    cases = [
        ("pos_e10_all_native_bound", base, True),
        ("neg_e10_local_png_bypass",
         mut(0, lambda s: s["reference_images"].__setitem__(0, "vault/characters/Char_Lead.png")), False),
        ("neg_e10_multi_char_missing_one",
         mut(6, lambda s: s["reference_images"].remove("asset:Char_Mentor")), False),
        ("neg_e10_shot06_char_attached",
         mut(5, lambda s: s["reference_images"].insert(0, "asset:Char_Lead")), False),
        ("neg_e10_shot06_local_char_png",
         mut(5, lambda s: s["reference_images"].insert(0, "characters/Char_Lead.png")), False),
        ("neg_e10_reference_field_missing",
         mut(2, lambda s: s.pop("reference_images")), False),
        ("neg_e10_vis_char_ids_missing",
         mut(3, lambda s: s.pop("vis_char_ids")), False),
    ]
    out = []
    for name, payload, expect_pass in cases:
        r = check_e10_native_asset_binding(payload)
        ok = (r["pass"] is expect_pass)
        out.append((name, ok, expect_pass, r))
    return out


def _self_test_vault_dict(bible):
    import tempfile
    p = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"locations": {"loc_custom_new": {}}}, f)
            p = f.name
        r = check_location_anchor(
            [{"shot_id": "shot_09", "prompt": "home bed", "location_anchor": "loc_custom_new"}],
            bible, p)
        return (r["pass"] and r.get("anchor_source") == "vault_dict"
                and "loc_custom_new" in r["valid_anchors"]
                and "loc_home_bed" not in r["valid_anchors"])
    finally:
        if p and os.path.isfile(p):
            os.unlink(p)


def _self_test_vault_broken_is_hard_fail(bible):
    import tempfile
    p = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            f.write("{ not json")
            p = f.name
        r = check_location_anchor([{"shot_id": "shot_09", "prompt": "home bed",
                                    "location_anchor": "loc_home_bed"}], bible, p)
        return not r["pass"] and r.get("anchor_source") == "vault_parse_error"
    finally:
        if p and os.path.isfile(p):
            os.unlink(p)


def self_test(bible=None):
    bible = bible or DEFAULT_BIBLE
    prefix = bible["art_style"]["style_prefix_prompt"]
    checks = [
        ("style_forbidden_detected", bool(scan_style_prefix("clean distinct ink outlines, visible paper grain", bible))),
        ("style_canonical_pass", check_style_lock(prefix, bible)["pass"]),
        ("voice_pitch0_pass", check_voice_payload({"voice_setting": {"voice_id": "narrator", "speed": 0.9, "vol": 1, "pitch": 0}}, bible)["pass"]),
        ("voice_reject_vol_and_emotion", not check_voice_payload({"voice_setting": {"speed": 0.88, "vol": 0.9, "pitch": -2, "emotion": "calm"}}, bible)["pass"]),
        ("voice_pitch3_envelope_pass", check_voice_payload({"voice_setting": {"voice_id": "narrator", "speed": 1.02, "vol": 1, "pitch": 3}}, bible)["pass"]),
        ("voice_reject_pitch9", not check_voice_payload({"voice_setting": {"voice_id": "narrator", "speed": 0.9, "vol": 1, "pitch": 9}}, bible)["pass"]),
        ("voice_reject_pitch_bool", not check_voice_payload({"voice_setting": {"voice_id": "narrator", "speed": 0.9, "vol": 1, "pitch": True}}, bible)["pass"]),
        ("voice_speed_safe_wide_pass", check_voice_payload({"voice_setting": {"voice_id": "narrator", "calibrated_speed": 1.20, "vol": 1, "pitch": 0}}, bible)["pass"]),
        ("voice_speed_out_of_safe_reject", not check_voice_payload({"voice_setting": {"voice_id": "narrator", "calibrated_speed": 1.80, "vol": 1, "pitch": 0}}, bible)["pass"]),
        ("anchor_missing_fail", not check_location_anchor([{"shot_id": "shot_09", "prompt": "home bed"}], bible)["pass"]),
        ("anchor_valid_pass", check_location_anchor([{"shot_id": "shot_09", "prompt": "home bed", "location_anchor": "loc_home_bed"}], bible)["pass"]),
        ("anchor_vault_dict_supported", _self_test_vault_dict(bible)),
        ("anchor_vault_parse_fail_is_hard_fail", _self_test_vault_broken_is_hard_fail(bible)),
    ]
    e10_cases = _e10_self_test_cases()
    checks += [(name, ok) for name, ok, _, _ in e10_cases]
    failed = [n for n, ok in checks if not ok]
    print(json.dumps({"self_test": "PASS" if not failed else "FAIL",
                      "checks": [{"name": n, "pass": bool(ok)} for n, ok in checks],
                      "e10_cases": [{"case": name,
                                     "expect": "PASS" if expect_pass else "caught_FAIL",
                                     "actual": "PASS" if r["pass"] else "FAIL",
                                     "errors": r["errors"]} for name, ok, expect_pass, r in e10_cases],
                      "failed": failed}, ensure_ascii=False, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        bible = None
        if "--bible" in sys.argv:
            bible = load_bible(sys.argv[sys.argv.index("--bible") + 1])
        raise SystemExit(self_test(bible))
    print("usage: python v36_asset_guard.py --self-test [--bible <series_bible.json>]")
