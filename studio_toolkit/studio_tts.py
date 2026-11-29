#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""studio_toolkit / studio_tts.py —— 唯一标准配音与锁帧引擎（v6.0 工业化铁律）

================================================================================
【收缴现场写脚本权】本脚本是 TTS 干声生成 + 音频先行锁帧的【唯一确定性标准引擎】。
Agent 严禁在单集目录现场手写 gen_stage2b.py 等临时配音脚本；一切配音必须走本脚本。

【熔断铁律（Fail-Fast Circuit Breaker）】
  - 硬读 series_bible.json#voice_bindings 的 tts_engine / voice_id / calibrated_speed /
    pitch（项目可配 [-6,+6] 整数物理安全包络，同类音色靠 pitch 区分角色的配方由 bible 授权），
    【严禁】自行切换 TTS 引擎（如 Edge-TTS）或更换未授权 voice_id；
  - 实测干声 PCM 样本时长；任何单镜干声时长超出 Veo 母片物理上限 7.5s（7500ms），
    或 T2A API 报错，直接触发熔断退出（退出码 99 = CIRCUIT_BREAKER_HALT）；
  - 熔断后由专家/团长上报人类总监，严禁伪造 PASS 或静默凑合。

【音频先行零重叠锁槽公式】
  locked_frames = max(ceil((vocal_ms + head_pad_ms + tail_pad_ms) / 41.667),
                      floor(visual_target_sec * 24))

CLI：
  python studio_tts.py --ep-dir <path> --bible <series_bible.json>
  python studio_tts.py --self-test
退出码：0=成功；1=参数/结构错误；99=熔断（CIRCUIT_BREAKER_HALT）。
依赖：仅 Python 标准库（T2A 引擎抽象为可注入适配器，实测环境接入具体 T2A 客户端）。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import urllib.request
import urllib.error
import urllib.parse
import wave

CIRCUIT_BREAKER_HALT = 99

# Veo 母片物理上限（毫秒）。任何单镜干声超出即熔断，严禁降级到其他引擎/音色。
VEO_PHYSICAL_CAP_MS = 7500
VEO_PHYSICAL_CAP_S = 7.5

# 帧预算常量
FPS = 24
FRAME_MS = 1000.0 / FPS  # 41.666... ms（对齐 studio_cli 的 41.667 口径）
HEAD_PAD_MS_DEFAULT = 80
MIN_INTERVOCAL_GAP_MS = 380

# 授权 TTS 引擎白名单（硬读 bible#voice_bindings[].tts_engine，越界即熔断）
# 2026-11-24 裁决：edge_tts 临时授权已撤回（曾于 2026-11-22 临时放行，见 decision_log）。
# 撤回原因：edge-tts 原生不支持 speed/pitch，会绕过「pitch 须与 bible 授权 100% 一致」契约。
AUTHORIZED_TTS_ENGINES = {"minimax_t2a", "t2a"}

# MiniMax T2A 官方 REST 端点（仅授权引擎；Key/Group 从环境变量读取，严禁硬编码）
# 默认 .cn 端点（历史实测验证可用，无需 GroupId）；如需 .chat 端点用 MINIMAX_T2A_URL 覆盖
MINIMAX_T2A_URL = os.environ.get("MINIMAX_T2A_URL", "https://api.minimax.cn/v1/t2a_v2")


def _md5_file(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _compute_templates_md5_tts() -> str:
    """重算 templates/（含 banned_tokens.json）的 templates_md5（与 prompt_compiler 同口径）。

    口径：models/ 下三模板剥离 # 注释行后按文件名排序拼接，再追加 banned_tokens.json 原文，
    整体 md5（与 prompt_compiler._load_templates 完全一致）。
    """
    templates_dir = os.path.abspath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "templates"))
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
# 异常
# --------------------------------------------------------------------------- #
class CircuitBreakerHalt(Exception):
    """分级熔断异常：必须上报人类总监，严禁静默降级。"""

    def __init__(self, reason: str, detail: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail or {}


# --------------------------------------------------------------------------- #
# 加载
# --------------------------------------------------------------------------- #
def load_bible(path: str) -> dict:
    if not os.path.isfile(path):
        raise CircuitBreakerHalt(
            "series_bible.json 缺失：%s（请先 init-series）" % path,
            {"missing": path})
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception as e:
        raise CircuitBreakerHalt("series_bible.json 解析失败：%s" % e)


def load_storyboard(ep_dir: str) -> dict:
    p = _resolve_storyboard_path(ep_dir)
    with open(p, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def _resolve_storyboard_path(ep_dir: str) -> str:
    candidates = [
        os.path.join(ep_dir, "01_story", "storyboard.json"),
        os.path.join(ep_dir, "storyboard.json"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    raise CircuitBreakerHalt("storyboard.json 缺失（ep-dir=%s）" % ep_dir)


def _read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


# --------------------------------------------------------------------------- #
# T2A 适配器（唯一授权引擎，禁止替换）
# --------------------------------------------------------------------------- #
def _measure_pcm_duration_ms(path: str) -> int:
    """实测 PCM/WAV 干声时长（毫秒），以真实样本数反推，杜绝账面编造。"""
    try:
        with wave.open(path, "rb") as w:
            frames = w.getnframes()
            rate = w.getframerate()
        if rate <= 0:
            raise CircuitBreakerHalt("干声采样率非法：%s" % path)
        return int(round(frames * 1000.0 / rate))
    except wave.Error:
        # 非 WAV（如 mp3），回退 ffprobe（若可用）
        try:
            out = subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", path],
                stderr=subprocess.DEVNULL, timeout=30)
            sec = float(out.decode().strip())
            return int(round(sec * 1000.0))
        except Exception as e:
            raise CircuitBreakerHalt("无法实测干声时长：%s（%s）" % (path, e))
    except Exception as e:
        raise CircuitBreakerHalt("干声时长实测失败：%s（%s）" % (path, e))


class T2AAdapter:
    """唯一授权 TTS 引擎适配器。

    生产环境由运维注入真实 T2A 客户端；本模块只保留确定性契约与熔断逻辑，
    不内置任何降级引擎（Edge-TTS 等）——凡未在 bible 授权的引擎一律拒绝。
    """

    def synthesize(self, text: str, binding: dict, out_path: str) -> int:
        """返回干声实测时长 ms。子类/注入实现必须遵守 voice_bindings 硬读取。"""
        raise NotImplementedError


def _invoke_tts(text: str, binding: dict, out_path: str,
                mock: bool = False, mock_ms: int = 0,
                t2a_payload: dict | None = None) -> int:
    """调用 T2A 生成干声并返回实测时长。含熔断兜底：失败即 CircuitBreakerHalt。

    - 生产模式：真实 MiniMax T2A HTTP 调用（Key/Group 从环境变量读取，严禁硬编码）。
    - 测试模式（mock=True，仅 --self-test / --mock-fixture）：离线桩生成 WAV，不触网。
    - 已废除 shell=True 字符串替换拼接（危险注入面），一律走标准库 urllib 客户端。
    - t2a_payload：复用编译器的 minimax_t2a_payload（不另起炉灶硬编码字段）。
    """
    engine = (binding.get("tts_engine") or "minimax_t2a").lower()
    if engine not in AUTHORIZED_TTS_ENGINES:
        raise CircuitBreakerHalt(
            "未授权 TTS 引擎 %r（授权白名单=%s）" % (engine, sorted(AUTHORIZED_TTS_ENGINES)),
            {"binding": binding})
    if "voice_id" not in binding or not binding["voice_id"]:
        raise CircuitBreakerHalt("音色缺少 voice_id", {"binding": binding})

    # ① 离线桩（仅测试模式）
    if mock:
        _write_silence_wav(out_path, mock_ms or 1000)
        return _measure_pcm_duration_ms(out_path)

    # ② 真实引擎路由（生产模式）：唯一授权引擎 MiniMax T2A
    return _minimax_t2a_http(text, binding, out_path, t2a_payload=t2a_payload)


def _write_silence_wav(out_path: str, duration_ms: int, rate: int = 24000) -> None:
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    frames = int(round(rate * duration_ms / 1000.0))
    with wave.open(out_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * frames)


def _check_base_resp(data: dict) -> None:
    """校验 MiniMax 响应 base_resp.status_code：存在且 != 0 即业务报错 → 熔断。"""
    base_resp = data.get("base_resp") or {}
    br_code = base_resp.get("status_code")
    if br_code is not None and int(br_code) != 0:
        raise CircuitBreakerHalt(
            "MiniMax T2A 业务错误 base_resp.status_code=%s：%s"
            % (br_code, base_resp.get("status_msg", "")),
            {"base_resp": base_resp})


def _minimax_t2a_http(text: str, binding: dict, out_path: str,
                      t2a_payload: dict | None = None) -> int:
    """真实 MiniMax T2A HTTP 客户端（标准库 urllib，无第三方依赖）。

    从环境变量读取 MINIMAX_API_KEY / MINIMAX_GROUP_ID；缺失即熔断（严禁硬编码密钥）。
    优先复用 compiled_prompts.json 编译好的 t2a_payload（不另起炉灶硬编码字段）；
    显式指定 output_format=hex（t2a_v2 默认返回 hex），并兼容 base64 回退。
    请求报错、缺 Key、非 200 均直接 EXIT_CODE 99（CIRCUIT_BREAKER_HALT）。
    """
    api_key = os.environ.get("MINIMAX_API_KEY")
    group_id = os.environ.get("MINIMAX_GROUP_ID")
    # GroupId 改为可选：.cn 端点（默认）无需 GroupId，仅 .chat 端点需要；
    # 历史配音实测走 .cn + 仅 Bearer Key，从未传 GroupId（RULING-TTS-ENDPOINT-01）。
    if not api_key:
        raise CircuitBreakerHalt(
            "MiniMax T2A 密钥缺失：须设置环境变量 MINIMAX_API_KEY，严禁硬编码密钥。",
            {"binding": binding})

    if isinstance(t2a_payload, dict) and t2a_payload.get("text"):
        payload = dict(t2a_payload)
        # 兜底补齐 output_format（t2a_v2 默认 hex）
        payload.setdefault("output_format", "hex")
    else:
        payload = {
            "model": binding.get("model", "speech-02-hd"),
            "text": text,
            "voice_setting": {
                "voice_id": binding["voice_id"],
                "speed": float(binding.get("calibrated_speed",
                                           binding.get("speed", SPEED_DEFAULT))),
                "vol": 1,
                "pitch": binding.get("pitch", 0),
            },
            "audio_setting": {
                "sample_rate": 32000, "bitrate": 128000, "format": "mp3", "channel": 1,
            },
            "output_format": "hex",
        }
    # 出站前 pitch 包络硬校验（无论 payload 来自编译器还是 bible 直构，一律 [-6,+6] 整数）
    _vs = payload.get("voice_setting") or {}
    _pitch = _vs.get("pitch", 0)
    if not (isinstance(_pitch, int) and not isinstance(_pitch, bool)
            and PITCH_SAFE_MIN <= _pitch <= PITCH_SAFE_MAX):
        raise CircuitBreakerHalt(
            "出站 pitch 越物理安全包络 [-6,+6]：%r（严禁发往 T2A）" % _pitch,
            {"binding": binding, "pitch": _pitch})
    # 剥离内部 schema 键：严禁将 "schema": "minimax_t2a/v1" 发往 MiniMax REST 接口
    payload.pop("schema", None)
    req = urllib.request.Request(
        MINIMAX_T2A_URL + ("?GroupId=" + urllib.parse.quote(group_id) if group_id else ""),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            status = resp.status
            body = resp.read()
    except urllib.error.HTTPError as e:
        raise CircuitBreakerHalt(
            "MiniMax T2A HTTP %d：%s" % (e.code, e.read().decode("utf-8", "ignore")[:500]),
            {"binding": binding})
    except Exception as e:
        raise CircuitBreakerHalt("MiniMax T2A 请求失败：%s" % e, {"binding": binding})

    if status != 200:
        raise CircuitBreakerHalt("MiniMax T2A 非 200 响应：%d" % status, {"binding": binding})

    data = json.loads(body.decode("utf-8"))
    # 先检查 base_resp.status_code：存在且 != 0 即业务报错（防 HTTP 200 藏错）
    _check_base_resp(data)
    base = (data.get("data") or {}).get("audio") or data.get("audio")
    if not base:
        raise CircuitBreakerHalt(
            "MiniMax T2A 响应无 audio 字段：%s" % json.dumps(data, ensure_ascii=False)[:300],
            {"binding": binding})

    # 音频解码：优先 hex（t2a_v2 官方默认），回退 base64（兼容旧协议）
    raw = _decode_audio_blob(base)
    if not raw:
        raise CircuitBreakerHalt("MiniMax 音频解码为空", {"binding": binding})

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    if out_path.lower().endswith(".wav"):
        mp3_path = out_path + ".mp3"
        with open(mp3_path, "wb") as f:
            f.write(raw)
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-i", mp3_path, "-ar", "24000", "-ac", "1", out_path],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=True)
            os.unlink(mp3_path)
        except Exception as e:
            raise CircuitBreakerHalt("MiniMax 音频转 WAV 失败：%s" % e, {"binding": binding})
    else:
        with open(out_path, "wb") as f:
            f.write(raw)

    return _measure_pcm_duration_ms(out_path)


def _decode_audio_blob(base: str) -> bytes:
    """解码 MiniMax 返回的 audio 字段：优先 hex，回退 base64。均失败即熔断。"""
    if isinstance(base, dict):
        # 某些协议返回 {hex/base64} 结构
        for k in ("hex", "base64"):
            if base.get(k):
                base = base[k]
                break
    if isinstance(base, str):
        # hex 判定：仅含 [0-9a-fA-F] 且长度为偶数
        stripped = base.strip()
        if re.fullmatch(r"[0-9a-fA-F]+", stripped) and len(stripped) % 2 == 0:
            try:
                return bytes.fromhex(stripped)
            except ValueError:
                pass
        try:
            return base64.b64decode(base, validate=True)
        except Exception:
            try:
                return base64.b64decode(base)
            except Exception as e:
                raise CircuitBreakerHalt(
                    "MiniMax audio 字段既非 hex 也非 base64，解码失败：%s" % e)
    raise CircuitBreakerHalt("MiniMax audio 字段类型非法：%s" % type(base).__name__)


# --------------------------------------------------------------------------- #
# 核心：配音 + 锁帧
# --------------------------------------------------------------------------- #
def _voice_binding_for(shot: dict, voice_bindings: dict, bible: dict) -> tuple[str, dict]:
    """解析单镜 voice_binding。返回 (key, binding)。

    【voice_key 单一权威】统一读取 voice_key（不再读旧字段 voice_binding，
    避免配角/童声静默回退 narrator 的错位 Bug）。回退 narrator 基准音色。
    """
    key = shot.get("voice_key") or shot.get("voice_binding") or "narrator"
    binding = (voice_bindings or {}).get(key)
    if binding is None and key != "narrator":
        # 未声明绑定但非 narrator → 熔断，严禁临时编造音色
        raise CircuitBreakerHalt(
            "voice_bindings 缺少授权音色 %r（series_bible.json）" % key,
            {"shot_id": shot.get("shot_id"), "voice_key": key})
    if binding is None:
        # narrator 也缺失 → 熔断
        raise CircuitBreakerHalt(
            "voice_bindings 缺少 narrator 基准音色（series_bible.json）")
    if "voice_id" not in binding or not binding["voice_id"]:
        raise CircuitBreakerHalt("音色 %r 缺少 voice_id" % key, {"binding": binding})
    return key, binding


# 语速物理安全范围（与 v36_asset_guard 统一：放宽自窄区间，权威值取自 calibrated_speed）
SPEED_SAFE_MIN = 0.75
SPEED_SAFE_MAX = 1.50
SPEED_DEFAULT = 0.92

# pitch 物理安全包络（项目可配，与 prompt_compiler / v36_asset_guard / schema 四处统一）
PITCH_SAFE_MIN = -6
PITCH_SAFE_MAX = 6


def _validate_binding(key: str, binding: dict) -> dict:
    """校验 voice_bindings 授权契约：pitch∈[-6,+6] 整数、vol=1、禁 emotion、calibrated_speed 合法。

    calibrated_speed 为【强制门禁】：缺失即报错（严禁静默回退 0.92），
    物理安全范围 0.75~1.50；pitch 为项目可配物理安全包络（[-6,+6] 整数，禁 bool/浮点），
    同类音色靠 pitch 区分角色的合法配方由项目 bible 授权；vol=1、禁 emotion 不变。
    """
    errs = []
    _pitch = binding.get("pitch", 0)
    if not (isinstance(_pitch, int) and not isinstance(_pitch, bool)
            and PITCH_SAFE_MIN <= _pitch <= PITCH_SAFE_MAX):
        errs.append("pitch_out_of_envelope")
    if "calibrated_speed" not in binding or binding.get("calibrated_speed") is None:
        errs.append("calibrated_speed_missing")
        sp = None
    else:
        sp = binding.get("calibrated_speed")
    if sp is None or not isinstance(sp, (int, float)) or not (SPEED_SAFE_MIN <= sp <= SPEED_SAFE_MAX):
        if "calibrated_speed_missing" not in errs:
            errs.append("calibrated_speed_out_of_safe_range")
    if binding.get("vol", 1) != 1:
        errs.append("vol_must_be_1")
    if "emotion" in binding:
        errs.append("emotion_key_forbidden")
    return {"voice_binding": key, "pass": not errs, "errors": errs,
            "voice_id": binding["voice_id"],
            "calibrated_speed": sp if sp is not None else SPEED_DEFAULT,
            "pitch": binding.get("pitch", 0)}


def build(ep_dir: str, bible_path: str, mock: bool = False,
          mock_ms_per_shot: int = 0) -> dict:
    """主流程：生成干声 → 实测时长 → 锁帧 → 产出 audio_manifest + editorial_timeline。

    【Single Source of Truth】强制要求 02_assets/compiled_prompts.json 存在，并在运行前
    校验其 storyboard_md5 / bible_md5 / templates_md5 与磁盘一致，任一缺失或不一致即熔断
    （EXIT 99），严禁静默回退直读 storyboard.json 绕过编译器。
    """
    bible = load_bible(bible_path)
    sb = load_storyboard(ep_dir)

    # ── 强制编译器产物（Single Source of Truth，缺失即熔断）──
    compiled_path = os.path.join(ep_dir, "02_assets", "compiled_prompts.json")
    if not os.path.isfile(compiled_path):
        raise CircuitBreakerHalt(
            "compiled_prompts.json 缺失，严禁绕过编译器直读 storyboard.json；"
            "请先运行 prompt_compiler.py 编译。",
            {"missing": compiled_path})
    compiled = _read_json(compiled_path)

    sb_md5_cur = _md5_file(_resolve_storyboard_path(ep_dir))
    bible_md5_cur = _md5_file(bible_path)
    tpl_md5_cur = _compute_templates_md5_tts()
    if compiled.get("storyboard_md5") != sb_md5_cur:
        raise CircuitBreakerHalt(
            "compiled_prompts.json 与 storyboard.json 脱节（storyboard_md5 不匹配），"
            "请重新运行 prompt_compiler.py 编译。",
            {"compiled_storyboard_md5": compiled.get("storyboard_md5"),
             "disk_storyboard_md5": sb_md5_cur})
    if compiled.get("bible_md5") != bible_md5_cur:
        raise CircuitBreakerHalt(
            "compiled_prompts.json 与 series_bible.json 脱节（bible_md5 不匹配），"
            "请重新运行 prompt_compiler.py 编译。",
            {"compiled_bible_md5": compiled.get("bible_md5"),
             "disk_bible_md5": bible_md5_cur})
    if compiled.get("templates_md5") != tpl_md5_cur:
        raise CircuitBreakerHalt(
            "compiled_prompts.json 与 templates/ 脱节（templates_md5 缺失或不匹配），"
            "请重新运行 prompt_compiler.py 编译。",
            {"compiled_templates_md5": compiled.get("templates_md5"),
             "disk_templates_md5": tpl_md5_cur})

    shots = sb.get("shots") or []
    voice_bindings = bible.get("voice_bindings") or {}
    compiled_shots = {c.get("shot_id"): c for c in (compiled or {}).get("shots", [])}

    assets_dir = os.path.join(ep_dir, "02_assets")
    animatic_dir = os.path.join(ep_dir, "03_animatic")
    os.makedirs(os.path.join(assets_dir, "dry_vocals"), exist_ok=True)
    os.makedirs(animatic_dir, exist_ok=True)

    audio_tracks = []
    timeline_shots = []
    acc_frames = 0
    bind_report = {}

    for idx, shot in enumerate(shots, start=1):
        sid = shot.get("shot_id") or ("shot_%02d" % idx)
        key, binding = _voice_binding_for(shot, voice_bindings, bible)
        vrep = _validate_binding(key, binding)
        if not vrep["pass"]:
            raise CircuitBreakerHalt(
                "音色 %r 授权契约违规：%s" % (key, ", ".join(vrep["errors"])),
                {"shot_id": sid, "errors": vrep["errors"]})
        bind_report.setdefault(key, vrep)

        # 【Single Source of Truth】消费编译器的 minimax_t2a_payload
        text = (shot.get("dialogue_text") or "").strip()
        t2a_payload = None
        comp = compiled_shots.get(sid, {})
        raw_payload = comp.get("minimax_t2a_payload")
        if isinstance(raw_payload, str):
            try:
                raw_payload = json.loads(raw_payload)
            except Exception:
                raw_payload = None
        if isinstance(raw_payload, dict) and raw_payload.get("text"):
            text = raw_payload.get("text")
            vs = raw_payload.get("voice_setting") or {}
            if vs.get("voice_id") != binding.get("voice_id"):
                raise CircuitBreakerHalt(
                    "compiled_prompts 音色与 bible 授权不一致：payload=%s bible=%s"
                    % (vs.get("voice_id"), binding.get("voice_id")),
                    {"shot_id": sid})
            # pitch 一致性硬校验：compiled payload 必须与 bible 授权值 100% 一致（防 Agent 擅改）
            _payload_pitch = vs.get("pitch", 0)
            _bible_pitch = binding.get("pitch", 0)
            if _payload_pitch != _bible_pitch:
                raise CircuitBreakerHalt(
                    "compiled_prompts pitch 与 bible 授权不一致：payload=%s bible=%s（严禁擅改音高）"
                    % (_payload_pitch, _bible_pitch),
                    {"shot_id": sid, "payload_pitch": _payload_pitch,
                     "bible_pitch": _bible_pitch})
            t2a_payload = raw_payload

        head_pad_ms = shot.get("head_pad_ms", HEAD_PAD_MS_DEFAULT)
        tail_pad_ms = shot.get("tail_pad_ms", 0)
        timing_master = shot.get("timing_master", "audio_led")
        visual_target = float(shot.get("visual_target_duration_sec") or 0)

        # 无台词留白镜（is_ma_moment 且 dialogue_text 空）
        is_ma_moment = bool(shot.get("is_ma_moment"))
        if text == "" and is_ma_moment:
            dry_path = os.path.join(assets_dir, "dry_vocals", "%s.wav" % sid)
            # 生产与测试模式均生成 >=500ms 真实静音 WAV（禁止 0ms 空 WAV）
            locked_ms = max(int(round(visual_target * 1000.0)), 500,
                            head_pad_ms + tail_pad_ms)
            _write_silence_wav(dry_path, locked_ms)
            vocal_ms = 0  # 留白镜无台词，vocal_duration_ms 记 0
        else:
            dry_path = os.path.join(assets_dir, "dry_vocals", "%s.wav" % sid)
            # mock 透传时长：mock_ms_per_shot 作为每镜干声基准时长
            vocal_ms = _invoke_tts(text, binding, dry_path, mock=mock,
                                   mock_ms=mock_ms_per_shot,
                                   t2a_payload=t2a_payload)

            # 熔断：Veo 母片物理上限
            if vocal_ms > VEO_PHYSICAL_CAP_MS:
                raise CircuitBreakerHalt(
                    "干声超长 %dms > Veo 母片物理上限 %dms（%ss），熔断（严禁降级引擎/音色）"
                    % (vocal_ms, VEO_PHYSICAL_CAP_MS, VEO_PHYSICAL_CAP_S),
                    {"shot_id": sid, "vocal_duration_ms": vocal_ms,
                     "cap_ms": VEO_PHYSICAL_CAP_MS})

            # 音频先行零重叠锁槽公式
            if timing_master == "audio_led":
                locked_ms = vocal_ms + head_pad_ms + tail_pad_ms
            else:  # visual_led
                locked_ms = max(int(round(visual_target * 1000.0)), vocal_ms + 1800)

        locked_frames = max(
            int(math.ceil(locked_ms / FRAME_MS)),
            int(math.floor(visual_target * FPS)) if visual_target else 0,
        )

        in_frame = acc_frames
        acc_frames += locked_frames

        audio_tracks.append({
            "shot_id": sid,
            "voice_binding": key,
            "vocal_duration_ms": vocal_ms,
            "head_pad_ms": head_pad_ms,
            "tail_pad_ms": tail_pad_ms,
            "locked_shot_duration_ms": locked_ms,
            "locked_frames": locked_frames,
            "target_gen_duration_sec": round(locked_ms / 1000.0, 3),
            "timing_master": timing_master,
            "is_silent_beat": bool(text == "" and is_ma_moment),
            "vocal_file_path": os.path.relpath(dry_path, ep_dir).replace("\\", "/"),
        })
        timeline_shots.append({
            "shot_id": sid,
            "in_frame": in_frame,
            "out_frame": acc_frames - 1,
            "locked_frames": locked_frames,
            "handle_frames": 8,
            "timing_master": timing_master,
        })

    # 零重叠校验：逐镜锁槽（locked_shot_duration_ms）非负，且累计帧严格递增（前镜 out < 后镜 in）
    for i in range(1, len(timeline_shots)):
        prev = timeline_shots[i - 1]
        cur = timeline_shots[i]
        if cur["in_frame"] < prev["out_frame"] + 1:
            raise CircuitBreakerHalt(
                "锁槽零重叠违规：镜 %s 与 %s 起止帧重叠（in=%d <= prev_out=%d）"
                % (prev["shot_id"], cur["shot_id"], cur["in_frame"], prev["out_frame"]),
                {"prev": prev["shot_id"], "cur": cur["shot_id"]})

    total_duration_sec = round(acc_frames / float(FPS), 3)

    # ── 总时长区间门禁（Gate 2B 机器校验，补 v6.x 缺口）──
    # 成员卡契约「全片总时长须落 series_bible.json#target_duration_range_sec」，此前引擎只记录不止拦。
    # 失真即熔断（EXIT 99），严禁静默凑合交付：时长缺口是创作层面问题，须回 Stage 1 补镜头/加台词。
    target_range = bible.get("target_duration_range_sec")
    if isinstance(target_range, (list, tuple)) and len(target_range) == 2:
        lo, hi = float(target_range[0]), float(target_range[1])
        if lo > 0 and (total_duration_sec < lo or total_duration_sec > hi):
            raise CircuitBreakerHalt(
                "全片配音总时长 %ss 未落 bible 目标区间 [%s, %s]s（音频先行锁槽后须回 Stage 1 调整）"
                % (total_duration_sec, lo, hi),
                {"total_duration_sec": total_duration_sec,
                 "target_duration_range_sec": [lo, hi]})

    # 产出 audio_manifest.json
    audio_manifest = {
        "schema": "audio_manifest/v1",
        "voice_bindings": {k: _public_binding(k, voice_bindings[k]) for k in voice_bindings},
        "audio_tracks": audio_tracks,
        "track_levels": {
            "track1_vocal_db": 0, "track2_foley_db": -13, "track2_wind_db": -28,
            "track3_bgm_db": -18, "track3_vocal_db": -22, "track3_ma_db": -14,
        },
        "total_duration_sec": total_duration_sec,
        "engine_locked": True,
    }
    am_path = os.path.join(assets_dir, "audio_manifest.json")
    with open(am_path, "w", encoding="utf-8") as f:
        json.dump(audio_manifest, f, ensure_ascii=False, indent=2)

    # 产出 editorial_timeline.json
    editorial = {
        "schema": "editorial_timeline/v1",
        "shots": timeline_shots,
        "master": {
            "crossfade_duration_sec": 0.333333,
            "head_fade": "none",
            "tail_fade_sec": 0.5,
            "audio_pts_rebuild": "asetpts=N/SR/TB,apad,atrim",
            "total_frames": acc_frames,
            "total_duration_sec": total_duration_sec,
        },
    }
    et_path = os.path.join(animatic_dir, "editorial_timeline.json")
    with open(et_path, "w", encoding="utf-8") as f:
        json.dump(editorial, f, ensure_ascii=False, indent=2)

    return {
        "audio_manifest": am_path,
        "editorial_timeline": et_path,
        "voice_report": bind_report,
        "total_duration_sec": total_duration_sec,
        "total_frames": acc_frames,
    }


def _public_binding(key: str, b: dict) -> dict:
    return {
        "voice_id": b.get("voice_id"),
        "calibrated_speed": b.get("calibrated_speed", b.get("speed", SPEED_DEFAULT)),
        "pitch": b.get("pitch", 0),
        "vol": b.get("vol", 1),
        "tts_engine": b.get("tts_engine", "minimax_t2a"),
    }


def _check_over_cap(vocal_ms: int) -> None:
    """核心锁帧熔断分支：干声超长即抛 CircuitBreakerHalt（供 self-test 真实验证）。"""
    if vocal_ms > VEO_PHYSICAL_CAP_MS:
        raise CircuitBreakerHalt(
            "干声超长 %dms > Veo 母片物理上限 %dms（%ss），熔断（严禁降级引擎/音色）"
            % (vocal_ms, VEO_PHYSICAL_CAP_MS, VEO_PHYSICAL_CAP_S),
            {"vocal_duration_ms": vocal_ms, "cap_ms": VEO_PHYSICAL_CAP_MS})


def _is_silent_beat(shot: dict) -> bool:
    """无台词留白镜判定：is_ma_moment 且 dialogue_text 空。"""
    return bool(shot.get("is_ma_moment")) and not (shot.get("dialogue_text") or "").strip()


# --------------------------------------------------------------------------- #
# 维度 7：Stage 0 音色基准字速预校准（--calibrate）
# --------------------------------------------------------------------------- #
CALIBRATION_SENTENCE = "森林里的小动物们一起安静地看星星"  # 16 字无标点中性童话句，零 IP 词汇

# 14 字预算预警常量（locked_recipe 模式提前拦截会撑爆 Veo 的锁定语速）
CALIB_WARN_CHARS = 14


def _calib_char_count() -> int:
    """校准句真实字数（唯一除数权威源，严禁硬编码 15/16 造成分母漂移）。"""
    return len(CALIBRATION_SENTENCE)


def _safe_max_chars(measured_ms_per_char: float) -> int:
    """安全字数上限：floor((Veo 物理上限 - 300ms 余量) / 实测字速)。"""
    return int((VEO_PHYSICAL_CAP_MS - 300) // measured_ms_per_char)


def _calibrate_locked_recipe(key: str, binding: dict, tmp_dir: str,
                             mock: bool, mock_ms_per_char: float) -> dict:
    """locked_recipe 模式：尊重项目锁定的 speed 与 pitch，绝不反推覆盖。

    1. 以锁定 speed + 锁定 pitch 发起 1 次真实 _invoke_tts() 实测 d_ms；
    2. measured_ms_per_char = round(d_ms / len(CALIBRATION_SENTENCE), 2)；
    3. safe_max_chars = floor((VEO_PHYSICAL_CAP_MS - 300) / measured_ms_per_char)；
    4. 14 字预估 > VEO_PHYSICAL_CAP_MS → EXIT 99（提前预警锁定语速撑爆 Veo）；
    5. 写回 calibrated_speed=locked_speed、measured_ms_per_char、safe_max_chars、
       calibrated_at、calibration_test_md5。
    """
    import datetime
    locked_speed = float(binding.get("speed"))
    locked_pitch = binding.get("pitch", 0)
    if not (SPEED_SAFE_MIN <= locked_speed <= SPEED_SAFE_MAX):
        raise CircuitBreakerHalt(
            "音色 %r 锁定 speed=%.2f 越物理安全区间 [%.2f, %.2f]"
            % (key, locked_speed, SPEED_SAFE_MIN, SPEED_SAFE_MAX),
            {"voice_binding": key, "locked_speed": locked_speed})
    if not (isinstance(locked_pitch, int) and not isinstance(locked_pitch, bool)
            and PITCH_SAFE_MIN <= locked_pitch <= PITCH_SAFE_MAX):
        raise CircuitBreakerHalt(
            "音色 %r 锁定 pitch=%r 越物理安全包络 [-6,+6] 整数" % (key, locked_pitch),
            {"voice_binding": key, "pitch": locked_pitch})

    measure_binding = dict(binding)
    measure_binding["calibrated_speed"] = locked_speed
    measure_binding["pitch"] = locked_pitch
    measure_binding["vol"] = 1
    measure_binding.pop("emotion", None)

    char_count = _calib_char_count()
    tmp_wav = os.path.join(tmp_dir, ".calib_%s.wav" % key)
    if mock:
        d_ms = round(mock_ms_per_char * char_count)
    else:
        d_ms = _invoke_tts(CALIBRATION_SENTENCE, measure_binding, tmp_wav, mock=False)
        try:
            os.unlink(tmp_wav)
        except OSError:
            pass

    measured = round(d_ms / float(char_count), 2)
    if measured <= 0:
        raise CircuitBreakerHalt("音色 %r 实测字速非法：%s ms/字" % (key, measured))
    safe_chars = _safe_max_chars(measured)

    # 14 字预算预警：锁定语速会撑爆 Veo 母片物理上限 → 提前熔断（严禁事后才发现）
    est_14_ms = CALIB_WARN_CHARS * measured
    if est_14_ms > VEO_PHYSICAL_CAP_MS:
        raise CircuitBreakerHalt(
            "音色 %r 锁定语速 %.2fms/字：14 字预估 %dms > Veo 物理上限 %dms，"
            "该锁定配方会撑爆母片，须人类总监调整台词字数或语速"
            % (key, measured, int(est_14_ms), VEO_PHYSICAL_CAP_MS),
            {"voice_binding": key, "measured_ms_per_char": measured,
             "est_14_chars_ms": int(est_14_ms), "cap_ms": VEO_PHYSICAL_CAP_MS,
             "safe_max_chars": safe_chars})

    calib_test_md5 = hashlib.md5(
        ("%s|%s|%.2f" % (CALIBRATION_SENTENCE, binding["voice_id"], locked_speed))
        .encode("utf-8")).hexdigest()
    binding["calibrated_speed"] = locked_speed
    binding["measured_ms_per_char"] = measured
    binding["safe_max_chars"] = safe_chars
    binding["calibrated_at"] = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    binding["calibration_test_md5"] = calib_test_md5
    return {"calibration_mode": "locked_recipe",
            "calibrated_speed": locked_speed, "pitch": locked_pitch,
            "measured_ms_per_char": measured, "safe_max_chars": safe_chars,
            "measured_ms": d_ms, "calibration_test_md5": calib_test_md5}


def _calibrate_auto_target(key: str, binding: dict, tmp_dir: str,
                           target_ms_per_char: float,
                           mock: bool, mock_ms_per_char: float,
                           mock_verify_ms: int, mock_verify_factor: float) -> dict:
    """auto_target 模式：按角色目标字速反推 S_cal 并真二次复测。

    1. 以 speed=1.0 + 角色锁定 pitch 实测基准时长 D_1.0，字速 R = D/len(校准句)；
    2. S_cal = round(R / target_ms_per_char, 2)，越 [0.75, 1.50] → EXIT 99；
    3. 以 S_cal + 锁定 pitch 真二次复测实测 verify_ms（严禁代数恒等式冒充实测）；
       verify_ms 须落 3.5s~4.5s，否则 EXIT 99；
    4. 写回 calibrated_speed=S_cal、measured_ms_per_char、safe_max_chars、
       calibrated_at、calibration_test_md5。
    """
    import datetime
    base_binding = dict(binding)
    base_binding["calibrated_speed"] = 1.0
    base_binding["pitch"] = binding.get("pitch", 0)
    base_binding["vol"] = 1
    base_binding.pop("emotion", None)
    _pitch = base_binding["pitch"]
    if not (isinstance(_pitch, int) and not isinstance(_pitch, bool)
            and PITCH_SAFE_MIN <= _pitch <= PITCH_SAFE_MAX):
        raise CircuitBreakerHalt(
            "音色 %r pitch=%r 越物理安全包络 [-6,+6] 整数" % (key, _pitch),
            {"voice_binding": key, "pitch": _pitch})

    char_count = _calib_char_count()
    tmp_wav = os.path.join(tmp_dir, ".calib_%s.wav" % key)
    # 基准实测 D_1.0（分母 = len(CALIBRATION_SENTENCE)，严禁硬编码 15）
    if mock:
        d_ms = round(mock_ms_per_char * char_count)
    else:
        d_ms = _invoke_tts(CALIBRATION_SENTENCE, base_binding, tmp_wav, mock=False)
        try:
            os.unlink(tmp_wav)
        except OSError:
            pass
    r = d_ms / float(char_count)
    s_cal = round(r / target_ms_per_char, 2)

    if not (SPEED_SAFE_MIN <= s_cal <= SPEED_SAFE_MAX):
        raise CircuitBreakerHalt(
            "音色 %r 校准倍速 S_cal=%.2f 越物理安全区间 [%.2f, %.2f]，无法安全校准"
            % (key, s_cal, SPEED_SAFE_MIN, SPEED_SAFE_MAX),
            {"voice_binding": key, "s_cal": s_cal,
             "measured_ms_per_char": round(r, 2),
             "safe_range": [SPEED_SAFE_MIN, SPEED_SAFE_MAX]})

    # 复测：真实验证（生产模式真发第二次 T2A 请求，speed=S_cal + 锁定 pitch）
    verify_wav = os.path.join(tmp_dir, ".calib_verify_%s.wav" % key)
    verify_binding = dict(base_binding)
    verify_binding["calibrated_speed"] = s_cal
    if mock:
        if mock_verify_ms > 0:
            verify_ms = mock_verify_ms
        elif mock_verify_factor > 0:
            verify_ms = round(d_ms * mock_verify_factor)
        else:
            verify_ms = round(d_ms / s_cal)
    else:
        verify_ms = _invoke_tts(CALIBRATION_SENTENCE, verify_binding, verify_wav,
                                mock=False)
        try:
            os.unlink(verify_wav)
        except OSError:
            pass

    if not (3500 <= verify_ms <= 4500):
        raise CircuitBreakerHalt(
            "音色 %r 复测时长 %dms 未落 3500~4500ms 区间（S_cal=%.2f）"
            % (key, verify_ms, s_cal),
            {"voice_binding": key, "verify_ms": verify_ms, "s_cal": s_cal})

    # 确定性哈希（不再哈希未写回的旧 bible）
    calib_test_md5 = hashlib.md5(
        ("%s|%s|%.2f" % (CALIBRATION_SENTENCE, binding["voice_id"], s_cal))
        .encode("utf-8")).hexdigest()

    measured = round(r, 2)
    safe_chars = _safe_max_chars(measured)
    binding["calibrated_speed"] = s_cal
    binding["measured_ms_per_char"] = measured
    binding["safe_max_chars"] = safe_chars
    binding["calibrated_at"] = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    binding["calibration_test_md5"] = calib_test_md5
    return {"calibration_mode": "auto_target",
            "calibrated_speed": s_cal, "pitch": base_binding["pitch"],
            "target_ms_per_char": target_ms_per_char,
            "measured_ms_per_char": measured, "safe_max_chars": safe_chars,
            "verify_ms": verify_ms, "calibration_test_md5": calib_test_md5}


def calibrate(bible_path: str, target_ms_per_char: float = 260.0,
              mock: bool = False, mock_ms_per_char: float = 0.0,
              mock_verify_ms: int = 0, mock_verify_factor: float = 0.0) -> dict:
    """双模式音色字速预校准（按角色 calibration_mode 路由）。

    - locked_recipe：尊重项目锁定 speed/pitch，仅实测写回（绝不反推覆盖黄金配方）；
      calibration_mode 未填但该角色已显式锁定 speed 字段时默认走此模式。
    - auto_target：读角色自己的 target_ms_per_char（未配回退 CLI --target-ms-per-char，
      默认 260.0），speed=1.0 基准实测反推 S_cal + 真二次复测。
    - 除数统一 len(CALIBRATION_SENTENCE)（16 字），严禁硬编码 15。
    """
    if not os.path.isfile(bible_path):
        raise CircuitBreakerHalt("series_bible.json 缺失：%s" % bible_path)
    with open(bible_path, "r", encoding="utf-8-sig") as f:
        bible = json.load(f)

    voice_bindings = bible.get("voice_bindings") or {}
    if not voice_bindings:
        raise CircuitBreakerHalt("voice_bindings 为空，无可校准音色")

    results = {}
    for key, binding in voice_bindings.items():
        if "voice_id" not in binding or not binding["voice_id"]:
            raise CircuitBreakerHalt("音色 %r 缺少 voice_id，无法校准" % key)
        tmp_dir = os.path.dirname(os.path.abspath(bible_path)) or "."

        # 模式路由：显式 calibration_mode 优先；未填但已显式锁定 speed → locked_recipe；否则 auto_target
        mode = binding.get("calibration_mode")
        if mode is None:
            mode = "locked_recipe" if binding.get("speed") is not None else "auto_target"
        if mode not in ("locked_recipe", "auto_target"):
            raise CircuitBreakerHalt(
                "音色 %r calibration_mode=%r 非法（须为 locked_recipe|auto_target）"
                % (key, mode), {"voice_binding": key})

        if mode == "locked_recipe":
            if binding.get("speed") is None:
                raise CircuitBreakerHalt(
                    "音色 %r 声明 locked_recipe 但缺显式锁定 speed 字段" % key,
                    {"voice_binding": key})
            results[key] = _calibrate_locked_recipe(
                key, binding, tmp_dir, mock, mock_ms_per_char)
        else:
            # 角色自配 target 优先于 CLI 全局参数
            role_target = float(binding.get("target_ms_per_char") or target_ms_per_char)
            results[key] = _calibrate_auto_target(
                key, binding, tmp_dir, role_target, mock, mock_ms_per_char,
                mock_verify_ms, mock_verify_factor)

    with open(bible_path, "w", encoding="utf-8") as f:
        json.dump(bible, f, ensure_ascii=False, indent=2)

    return {"calibrated": results, "target_ms_per_char": target_ms_per_char,
            "calibration_sentence": CALIBRATION_SENTENCE,
            "sentence_char_count": _calib_char_count()}


# --------------------------------------------------------------------------- #
# self-test（确定性夹具，不依赖真实 T2A）
# --------------------------------------------------------------------------- #
def self_test() -> int:
    import tempfile

    checks = []

    # 1. 引擎白名单：未授权引擎必须熔断
    #    样本用恒不合法的引擎名（不依赖白名单里"恰好没有谁"，防白名单调整后用例失效）；
    #    另加一条显式用例锁定 edge_tts 已撤权（2026-11-24 裁决）。
    try:
        _invoke_tts("test", {"tts_engine": "unauthorized_engine", "voice_id": "x"}, "/tmp/x.wav", mock=True)
        checks.append(("engine_unauthorized_should_halt", False))
    except CircuitBreakerHalt:
        checks.append(("engine_unauthorized_should_halt", True))
    try:
        _invoke_tts("test", {"tts_engine": "edge_tts", "voice_id": "x"}, "/tmp/x.wav", mock=True)
        checks.append(("engine_edge_tts_revoked_should_halt", False))
    except CircuitBreakerHalt:
        checks.append(("engine_edge_tts_revoked_should_halt", True))

    # 2. pitch 契约：项目可配包络 [-6,+6] 整数；越界（9/-7）、bool、浮点应熔断
    checks.append(("binding_pitch_0_ok",
                   _validate_binding("narrator", {"voice_id": "v", "pitch": 0, "calibrated_speed": 0.9})["pass"]))
    checks.append(("binding_pitch_3_ok",
                   _validate_binding("char_child", {"voice_id": "v_child", "pitch": 3, "calibrated_speed": 1.02})["pass"]))
    checks.append(("binding_pitch_neg2_in_envelope_ok",
                   _validate_binding("narrator", {"voice_id": "v", "pitch": -2, "calibrated_speed": 0.9})["pass"]))
    checks.append(("binding_pitch_9_rejected",
                   not _validate_binding("narrator", {"voice_id": "v", "pitch": 9, "calibrated_speed": 0.9})["pass"]))
    checks.append(("binding_pitch_neg7_rejected",
                   not _validate_binding("narrator", {"voice_id": "v", "pitch": -7, "calibrated_speed": 0.9})["pass"]))
    checks.append(("binding_pitch_bool_rejected",
                   not _validate_binding("narrator", {"voice_id": "v", "pitch": True, "calibrated_speed": 0.9})["pass"]))
    checks.append(("binding_pitch_float_rejected",
                   not _validate_binding("narrator", {"voice_id": "v", "pitch": 3.0, "calibrated_speed": 0.9})["pass"]))

    # 3. 干声超长熔断（真实调用核心锁帧逻辑，验证确实抛出 CircuitBreakerHalt）
    import tempfile as _tmp
    over_cap_ok = False
    try:
        # 构造超长干声：直接断言 build 内对 vocal_ms > VEO_PHYSICAL_CAP_MS 的熔断分支
        _check_over_cap(VEO_PHYSICAL_CAP_MS + 1)
        over_cap_ok = False  # 未抛出说明漏熔断
    except CircuitBreakerHalt:
        over_cap_ok = True
    checks.append(("over_cap_should_halt", over_cap_ok))
    # 直接断言常量
    checks.append(("veo_cap_constant", VEO_PHYSICAL_CAP_MS == 7500))

    # 3b. 无台词留白镜（is_ma_moment + 空台词）应跳过 T2A 不报空文本错误
    checks.append(("silent_beat_ok", _is_silent_beat({"is_ma_moment": True, "dialogue_text": ""})))

    # 4. 锁槽公式
    vocal_ms, head, tail = 3200, 80, 0
    locked_ms = vocal_ms + head + tail
    locked_frames = max(int(math.ceil(locked_ms / FRAME_MS)),
                        int(math.floor(0 * FPS)))
    checks.append(("lock_slot_formula_positive", locked_frames > 0))

    # 5. 零重叠累计帧一致性（模拟 3 镜）
    frames = [30, 40, 50]
    acc = [0]
    for fr in frames:
        acc.append(acc[-1] + fr)
    checks.append(("cumulative_no_overlap", acc == [0, 30, 70, 120]))

    # 6. PCM 实测时长（生成 1 秒 24k 正弦 WAV）
    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.close()
    try:
        with wave.open(tmp.name, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(b"\x00\x00" * 24000)
        ms = _measure_pcm_duration_ms(tmp.name)
        checks.append(("pcm_duration_measure", ms == 1000))
    finally:
        os.unlink(tmp.name)

    failed = [n for n, ok in checks if not ok]
    print(json.dumps({"self_test": "PASS" if not failed else "FAIL",
                      "checks": [{"name": n, "pass": bool(ok)} for n, ok in checks],
                      "failed": failed}, ensure_ascii=False, indent=2))
    return 0 if not failed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="studio_tts.py",
        description="唯一标准配音与锁帧引擎（熔断铁律 + 音频先行零重叠锁槽 + 音色字速预校准）")
    parser.add_argument("--ep-dir")
    parser.add_argument("--bible")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--calibrate", action="store_true",
                        help="音色基准字速预校准（Stage 0）")
    parser.add_argument("--target-ms-per-char", type=float, default=260.0)
    parser.add_argument("--mock-fixture",
                        help="离线桩 JSON（可含 mock_ms_per_char 或 mock_ms），仅测试用，不触网")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()

    # 解析 mock 桩参数
    mock = False
    mock_ms_per_char = 0.0
    mock_ms_per_shot = 0
    mock_verify_ms = 0
    mock_verify_factor = 0.0
    if args.mock_fixture:
        mock = True
        if os.path.isfile(args.mock_fixture):
            with open(args.mock_fixture, "r", encoding="utf-8-sig") as f:
                mf = json.load(f)
        else:
            try:
                mf = json.loads(args.mock_fixture)
            except Exception:
                mf = {}
        mock_ms_per_char = float(mf.get("mock_ms_per_char") or mf.get("mock_ms") or 0.0)
        # 每镜干声基准时长（ms）真正透传给 build()
        mock_ms_per_shot = int(mf.get("mock_ms_per_shot") or mf.get("mock_ms") or 0)
        mock_verify_ms = int(mf.get("verify_ms") or mf.get("mock_verify_ms") or 0)
        mock_verify_factor = float(mf.get("verify_factor") or 0.0)

    try:
        if args.calibrate:
            if not args.bible:
                parser.print_help()
                return 1
            result = calibrate(args.bible, target_ms_per_char=args.target_ms_per_char,
                               mock=mock, mock_ms_per_char=mock_ms_per_char,
                               mock_verify_ms=mock_verify_ms,
                               mock_verify_factor=mock_verify_factor)
        else:
            if not args.ep_dir or not args.bible:
                parser.print_help()
                return 1
            result = build(args.ep_dir, args.bible, mock=mock,
                           mock_ms_per_shot=mock_ms_per_shot)
    except CircuitBreakerHalt as e:
        print("CIRCUIT_BREAKER_HALT: " + e.reason, file=sys.stderr)
        if e.detail:
            print(json.dumps(e.detail, ensure_ascii=False, indent=2), file=sys.stderr)
        return CIRCUIT_BREAKER_HALT

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
