#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""studio_toolkit / studio_compositor.py —— 唯一标准母带合成引擎（v6.0 工业化铁律）

================================================================================
【收缴现场写脚本权】本脚本是【唯一标准母带合成引擎】，整合原 silk_master_compositor.py
的全部策略与门禁。Agent 严禁在单集目录现场手写 build_stage5_*.py；一切母带合成必须走本脚本。

【内置固定三段式防 SIGTERM 合成链】（确定性，不可现场改参数，逐 Pass 独立 FFmpeg 落盘）：
  Pass 1  逐镜独立预处理，落盘临时目录（内存恒定、防 SIGTERM）：
          - 5_master：按 locked_frames(+8 前 N-1 镜) 裁切并规范 1080x1920@24fps yuv420p，
            调用 build_pass1a_vf()（generative 零后置推镜、第 0 帧满亮无 fade=in、仅尾镜 0.5s 淡出）；
          - 3_animatic：-loop 1 将首帧 PNG 转对应帧数视频。
  Pass 2  真 xfade 视频拼接 + 严格顺序对齐音轨：
          - 视频 N>=2：offset_k = in_frame_k / 24.0 分步 xfade=transition=fade:duration=0.333333；
          - 音频：每镜 adelay=head_pad_ms 后 apad,atrim=0:<locked_frames/24>,asetpts=N/SR/TB，
            再 concat=n=N:v=0:a=1 顺序拼接（彻底废除跨镜 amix），总时长与视频严格对齐。
  Pass 3  真实两遍 loudnorm（测量遍独立跑 -f null - 解析 json；应用遍带 measured_* 参数）+
          可选单次 ASS 字幕烧录 + 码率封顶，产出 final.mp4。
  码率封顶：-crf 18 -maxrate 14M -bufsize 28M（杜绝 >200MB 膨胀）。

【账实一致】合成后输出 05_master/build_provenance.json，记录实际喂入 FFmpeg 的
所有音视频文件的真实 MD5 与 final.mp4 的真实 MD5/体积，确保账实 100% 一致。

CLI：
  python studio_compositor.py --ep-dir <path> --bible <series_bible.json> --stage 3_animatic|5_master [--ass <sub.ass>]
  python studio_compositor.py --self-test
退出码：0=成功；1=结构/门禁错误；99=熔断（CIRCUIT_BREAKER_HALT）。
依赖：ffmpeg/ffprobe 二进制（合成执行期）；策略计算与 MD5 记账无需第三方 Python 库。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

CIRCUIT_BREAKER_HALT = 99

# ---- 复用 silk_master_compositor 的策略常量与断言（确定性铁律单一权威源）----
POLICY_VERSION = "3.2.0-clean"
FPS = 24
F_OVERLAP = 8                    # 真 xfade 交叉叠化重叠帧
XFADE_DUR = "0.333333"           # 真 xfade 时长（无黑场）
FADE_OUT_SEC = 0.50              # 仅片尾淡出
NIGHT = "0x121629"
# 帧预算不再硬编码某项目固定时间轴：locked_frames/in_frame/out_frame 一律由
# editorial_timeline.json / audio_manifest.json 动态读入（通用架构，见 build_pipeline_plan）。
# 原 v3.2 冻结的 10 镜固定帧预算（LOCKED/IN_FRAMES/ACC_TARGET 等）与某项目 44.79s 审片实测线
# 于 2026-11-24 移除，属项目专属常量，通用主干不得内嵌。
CRF = "18"
MAXRATE = "14M"
BUFSIZE = "28M"
CRF_CAP_VF = "-crf %s -maxrate %s -bufsize %s" % (CRF, MAXRATE, BUFSIZE)
FILE_SIZE_MIN_MB = 65.0
FILE_SIZE_MAX_MB = 85.0
FILE_SIZE_HARD_CAP_MB = 200.0
LOUDNORM_TARGET = -16.0
LOUDNORM_TOL = 1.5
TRUE_PEAK_DBTP = -1.0
FRAME0_YAVG_GATE_MIN = 80.0

# generative 母片严禁的后置推镜 token（反 2px 阶梯微抖动铁律）
POST_ZOOM_TOKENS = ("zoompan=", "scale=", "crop=", "perspective=", "remap=")
HEAD_FADE_TOKENS = ("fade=t=in", "fade=in", "fade=t=in:")
SOURCE_GENERATIVE = "generative"
SOURCE_STATIC_PNG = "static_png"

# ---- 三轨混音电平（audio_manifest.json#track_levels 可覆盖）----
TRACK2_FOLEY_DB = -13.0         # Track 2：Veo 原生 Foley/环境音增益
TRACK3_BGM_DB = -18.0           # Track 3：统一 BGM 增益
BGM_FADE_OUT_SEC = 0.50         # BGM 片尾音频淡出
MIX_SAMPLE_RATE = 48000         # 三轨合流与 loudnorm 统一采样率


class CircuitBreakerHalt(Exception):
    def __init__(self, reason: str, detail: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail or {}


class PolicyViolation(Exception):
    """合成策略铁律违规。"""


# --------------------------------------------------------------------------- #
# 通用工具
# --------------------------------------------------------------------------- #
def _read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def _md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _has_tool(name: str) -> bool:
    try:
        subprocess.run([name, "-version"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=10)
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# 策略断言（继承 silk_master_compositor v3.2 铁律）
# --------------------------------------------------------------------------- #
def has_post_zoom(vf: str) -> bool:
    return any(t in vf for t in POST_ZOOM_TOKENS)


def has_head_fade(vf: str) -> bool:
    return any(t in vf for t in HEAD_FADE_TOKENS)


def assert_no_post_zoom(vf: str, source_kind: str) -> None:
    if source_kind == SOURCE_GENERATIVE and any(t in vf for t in POST_ZOOM_TOKENS):
        raise PolicyViolation(
            "ANTI_PIXEL_STEPPING_VIOLATION: generative 母片滤镜链检出后置推镜 %r" % vf)


def assert_head_full_bright(vf: str, source_kind: str) -> None:
    if source_kind == SOURCE_GENERATIVE and any(t in vf for t in HEAD_FADE_TOKENS):
        raise PolicyViolation(
            "FRAME0_DARK_FADE_VIOLATION: 竖屏 generative 成片检出片头淡入，第 0 帧必须满亮直出")


def build_pass1a_vf(source_kind: str, shot_index: int, locked_frames: int,
                    shot_count: int, zoom_max: float = 0.04) -> str:
    """构造 Pass 1-A 单镜预裁切滤镜链（无推镜、无片头淡入、仅尾镜片尾淡出）。"""
    if source_kind not in (SOURCE_GENERATIVE, SOURCE_STATIC_PNG):
        raise PolicyViolation("UNKNOWN_SOURCE_KIND: %r" % source_kind)
    parts = []
    if source_kind == SOURCE_STATIC_PNG:
        parts.append("scale=4320:7680:flags=lanczos")
        zexpr = "1+%.2f*(0.5-0.5*cos(PI*min(on/%d,1)))" % (zoom_max, max(1, locked_frames - 1))
        parts.append(
            "zoompan=z='%s':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=1080x1920:fps=%d"
            % (zexpr, FPS))
    if shot_index == shot_count:
        st = locked_frames / float(FPS) - FADE_OUT_SEC
        parts.append("fade=t=out:st=%.6f:d=%.2f" % (st, FADE_OUT_SEC))
    parts += ["format=yuv420p", "setpts=PTS-STARTPTS", "settb=1/24"]
    vf = ",".join(parts)
    assert_no_post_zoom(vf, source_kind)
    assert_head_full_bright(vf, source_kind)
    return vf


def assert_gate4_frame0(frame0_yavg: float,
                        mid_cut_fade_count: int,
                        post_zoom_on_generative: bool) -> dict:
    """【v3.2 Gate 4 断言】第 0 帧满亮 + 中间无黑场 + 无后置推镜。"""
    checks = {
        "frame_0_yavg": round(float(frame0_yavg), 3),
        "frame_0_yavg_gate_min": FRAME0_YAVG_GATE_MIN,
        "frame_0_full_bright": bool(frame0_yavg >= FRAME0_YAVG_GATE_MIN),
        "mid_cut_fade_count": int(mid_cut_fade_count),
        "no_mid_cut_black_fade": bool(mid_cut_fade_count == 0),
        "post_zoom_on_generative": bool(post_zoom_on_generative),
        "anti_pixel_stepping_ok": bool(not post_zoom_on_generative),
    }
    checks["GATE4_V32_PASS"] = bool(
        checks["frame_0_full_bright"]
        and checks["no_mid_cut_black_fade"]
        and checks["anti_pixel_stepping_ok"]
    )
    if not checks["GATE4_V32_PASS"]:
        raise PolicyViolation("GATE4_V32_FAIL: %s" % checks)
    return checks


def assert_gate4_file_size(size_mb: float, duration_sec: float | None = None) -> dict:
    """【码率封顶断言】核验成片体积，杜绝 >200MB 膨胀。"""
    mb = float(size_mb)
    checks = {
        "file_size_mb": round(mb, 3),
        "crf": CRF,
        "maxrate": MAXRATE,
        "bufsize": BUFSIZE,
        "within_hard_cap": bool(mb <= FILE_SIZE_HARD_CAP_MB),
        "within_sane_range": bool(FILE_SIZE_MIN_MB <= mb <= FILE_SIZE_MAX_MB),
        "duration_sec": duration_sec,
    }
    checks["GATE4_SIZE_PASS"] = bool(checks["within_hard_cap"])
    if checks["GATE4_SIZE_PASS"] and not checks["within_sane_range"]:
        checks["size_warning"] = "体积 %s MB 偏离 40-50s 成片 65-85MB 合理区间" % checks["file_size_mb"]
    if not checks["GATE4_SIZE_PASS"]:
        raise PolicyViolation(
            "GATE4_SIZE_FAIL: 成片 %s MB > 硬上限 %s MB，判定体积膨胀，须用 %s 重压"
            % (checks["file_size_mb"], FILE_SIZE_HARD_CAP_MB, CRF_CAP_VF))
    return checks


# --------------------------------------------------------------------------- #
# 三段式合成链计划（确定性命令清单，供 QA/记账）
# --------------------------------------------------------------------------- #
def build_pipeline_plan(ep_dir: str, stage: str, shots: list) -> dict:
    """构造固定三段式合成链计划，返回可审计的确定性命令清单。"""
    n = len(shots)
    passes = {
        "pass1_preprocess": {
            "handles_frames": F_OVERLAP,
            "desc": "前 N-1 镜逐镜独立解码 +8帧 Handles，generative 零后置推镜",
            "shots": [],
        },
        "pass2_xfade": {
            "xfade_duration_sec": XFADE_DUR,
            "head_fade": "none",
            "tail_fade_sec": FADE_OUT_SEC,
            "audio_pts_rebuild": "asetpts=N/SR/TB,apad,atrim",
            "desc": "分步两两 0.333333s 真 xfade 交叉叠化（无黑场）",
        },
        "pass3_mix_subtitle": {
            "loudnorm": "I=-16:TP=-1:LRA=11:linear=true:print_format=json -threads 1 -vn",
            "target_lufs": LOUDNORM_TARGET,
            "tolerance_lufs": LOUDNORM_TOL,
            "true_peak_dbtp": TRUE_PEAK_DBTP,
            "subtitle_burn_count": 1,
            "desc": "两遍 loudnorm 锁 -16.0±1.5 LUFS + 单行无标点 ASS 仅烧录 1 次",
        },
        "rate_cap": CRF_CAP_VF,
    }
    for i, s in enumerate(shots, start=1):
        source_kind = SOURCE_GENERATIVE if s.get("route_type") == "generative" \
            else SOURCE_STATIC_PNG
        vf = build_pass1a_vf(source_kind, i, int(s.get("locked_frames") or 0), n)
        passes["pass1_preprocess"]["shots"].append({
            "shot_id": s.get("shot_id"),
            "source_kind": source_kind,
            "source_video": s.get("source_video"),
            "filter_chain": vf,
        })
    return passes


# --------------------------------------------------------------------------- #
# 账实一致：build_provenance.json（真实 MD5）
# --------------------------------------------------------------------------- #
def build_provenance(ep_dir: str, inputs: list) -> dict:
    """记录实际喂入 FFmpeg 的所有音视频文件真实 MD5，确保账实 100% 一致。"""
    files = []
    for p in inputs:
        if not p or not os.path.isfile(p):
            raise CircuitBreakerHalt("合成输入文件缺失：%s" % p)
        files.append({
            "path": os.path.relpath(p, ep_dir).replace("\\", "/"),
            "md5": _md5(p),
            "size_bytes": os.path.getsize(p),
        })
    return {"schema": "build_provenance/v1", "files": files,
            "file_count": len(files), "verified": True}


# --------------------------------------------------------------------------- #
# 输入采集：按 editorial_timeline shot 顺序，逐项真实核验磁盘非空
# --------------------------------------------------------------------------- #
def _assert_file_nonempty(path: str, label: str) -> None:
    if not os.path.isfile(path):
        raise CircuitBreakerHalt("%s 文件缺失：%s" % (label, path))
    if os.path.getsize(path) == 0:
        raise CircuitBreakerHalt("%s 文件为 0 字节：%s" % (label, path))


def _resolve_rel(ep_dir: str, rel: str) -> str:
    return rel if os.path.isabs(rel) else os.path.join(ep_dir, rel)


def _collect_video_inputs(ep_dir: str, stage: str, shots: list) -> list:
    """收集视频输入（按 editorial_timeline shot 顺序），磁盘缺失/0 字节即熔断。

    - 5_master：按 shot_id 关联 04_clips/clip_manifest.json 的 generated_video_path/clip_path；
    - 3_animatic：按 shot_id 关联 02_assets/style_lock.json 的 shot_visual_assets[].first_frame_path。
    """
    videos = []
    if stage == "5_master":
        cm_path = os.path.join(ep_dir, "04_clips", "clip_manifest.json")
        _assert_file_nonempty(cm_path, "clip_manifest.json")
        cm = _read_json(cm_path)
        clip_by_shot = {}
        for c in cm.get("clips") or []:
            sid = c.get("shot_id")
            cp = c.get("generated_video_path") or c.get("clip_path")
            if sid and cp:
                clip_by_shot[sid] = cp
        for s in shots:
            sid = s.get("shot_id")
            src = clip_by_shot.get(sid)
            if not src:
                raise CircuitBreakerHalt(
                    "shot %s 在 clip_manifest.json 中无 generated_video_path/clip_path" % sid)
            abs_src = _resolve_rel(ep_dir, src)
            _assert_file_nonempty(abs_src, "clip[%s] 视频" % sid)
            videos.append(abs_src)
    elif stage == "3_animatic":
        sl_path = os.path.join(ep_dir, "02_assets", "style_lock.json")
        _assert_file_nonempty(sl_path, "style_lock.json")
        sl = _read_json(sl_path)
        ff_by_shot = {}
        for va in (sl.get("shot_visual_assets") or []):
            sid = va.get("shot_id")
            ffp = va.get("first_frame_path")
            if sid and ffp:
                ff_by_shot[sid] = ffp
        for s in shots:
            sid = s.get("shot_id")
            ffp = ff_by_shot.get(sid)
            if not ffp:
                raise CircuitBreakerHalt("shot %s 在 style_lock.json 中无 first_frame_path" % sid)
            abs_ffp = _resolve_rel(ep_dir, ffp)
            _assert_file_nonempty(abs_ffp, "style_lock first_frame[%s]" % sid)
            videos.append(abs_ffp)
    else:
        raise CircuitBreakerHalt("未知 stage %r" % stage)
    return videos


def _read_clip_manifest_sfx(ep_dir: str, shots: list) -> dict:
    """从 04_clips/clip_manifest.json 读取每镜 has_clean_native_sfx（默认 true）。

    仅 5_master 阶段存在 clip_manifest.json；3_animatic 阶段无原生音轨概念，
    返回空映射（调用方按默认 true 处理，但 3_animatic 不触发 Track 2 提取）。
    """
    cm_path = os.path.join(ep_dir, "04_clips", "clip_manifest.json")
    if not os.path.isfile(cm_path):
        return {}
    cm = _read_json(cm_path)
    sfx_by_shot = {}
    for c in cm.get("clips") or []:
        sid = c.get("shot_id")
        if sid:
            sfx_by_shot[sid] = bool(c.get("has_clean_native_sfx", True))
    return sfx_by_shot


def _collect_audio_tracks(ep_dir: str, shots: list, sfx_by_shot: dict) -> list:
    """按 shot_id 关联 audio_manifest.json 的 vocal_file_path + head_pad_ms + locked_frames。

    has_clean_native_sfx 以 clip_manifest.json（sfx_by_shot）为准；若 clip_manifest 未提供
    （如 3_animatic），回退 audio_manifest.json#audio_tracks[].has_clean_native_sfx（缺省 true）。
    返回 [{"shot_id","vocal_file_path"(abs),"head_pad_ms","locked_frames","tail_pad_ms",
            "has_clean_native_sfx"}...]，缺失即熔断。
    """
    am_path = os.path.join(ep_dir, "02_assets", "audio_manifest.json")
    _assert_file_nonempty(am_path, "audio_manifest.json")
    am = _read_json(am_path)
    track_levels = am.get("track_levels") or {}
    tracks_by_shot = {}
    for t in am.get("audio_tracks") or []:
        sid = t.get("shot_id")
        if sid:
            tracks_by_shot[sid] = t
    out = []
    for s in shots:
        sid = s.get("shot_id")
        t = tracks_by_shot.get(sid)
        if t is None:
            raise CircuitBreakerHalt(
                "shot %s 在 audio_manifest.json 中无音频轨" % sid)
        vp = t.get("vocal_file_path")
        if not vp:
            raise CircuitBreakerHalt("shot %s 缺 vocal_file_path" % sid)
        abs_vp = _resolve_rel(ep_dir, vp)
        _assert_file_nonempty(abs_vp, "干声[%s]" % sid)
        # has_clean_native_sfx 判定优先级：clip_manifest.json > audio_manifest.json > 默认 true
        if sid in sfx_by_shot:
            has_clean_sfx = sfx_by_shot[sid]
        else:
            has_clean_sfx = bool(t.get("has_clean_native_sfx", True))
        out.append({
            "shot_id": sid,
            "vocal_file_path": abs_vp,
            "head_pad_ms": int(t.get("head_pad_ms") or 0),
            "tail_pad_ms": int(t.get("tail_pad_ms") or 0),
            "locked_frames": int(t.get("locked_frames") or s.get("locked_frames") or 0),
            "in_frame": int(s.get("in_frame") or 0),
            "has_clean_native_sfx": has_clean_sfx,
        })
    return out, track_levels


# --------------------------------------------------------------------------- #
# 主流程（真三段式：逐 Pass 独立 FFmpeg 落盘）
# --------------------------------------------------------------------------- #
def _escape_ffmpeg_filter_path(path: str) -> str:
    """对 FFmpeg 滤镜（如 ass/subtitles）中的路径做标准转义：
    Windows 盘符冒号与反斜杠 → 先 replace("\\\\", "/")，再转义冒号 `:` 为 `\\:`、
    单引号 `'` 为 `\\'`，供 `ass=filename='<escaped>'` 使用。"""
    p = path.replace("\\", "/")
    p = p.replace(":", "\\:")
    p = p.replace("'", "\\'")
    return p


def _run_ffmpeg(cmd: list, label: str) -> None:
    """执行 FFmpeg 命令，失败即熔断（带 label 定位）。"""
    try:
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, timeout=600)
    except subprocess.TimeoutExpired:
        raise CircuitBreakerHalt("FFmpeg %s 超时（600s）" % label)
    except Exception as e:
        raise CircuitBreakerHalt("FFmpeg %s 执行失败：%s" % (label, e))
    if proc.returncode != 0:
        raise CircuitBreakerHalt(
            "FFmpeg %s 退出码 %d：%s"
            % (label, proc.returncode, proc.stderr.decode("utf-8", "ignore")[-1200:]))


def _ffprobe_stream_duration_ms(path: str, stream_type: str) -> float:
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", stream_type,
             "-show_entries", "stream=duration", "-of",
             "default=noprint_wrappers=1:nokey=1", path],
            stderr=subprocess.DEVNULL, timeout=60)
        txt = out.decode().strip()
        if not txt:
            return 0.0
        return float(txt.split()[0]) * 1000.0
    except Exception as e:
        raise CircuitBreakerHalt("ffprobe 实测 %s 流时长失败：%s" % (stream_type, e))


def _ffprobe_has_audio(path: str) -> bool:
    """检测视频是否含音频流（用于 Track 2 提取 Veo 原生音效判定）。"""
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=index", "-of",
             "default=noprint_wrappers=1:nokey=1", path],
            stderr=subprocess.DEVNULL, timeout=60)
        return bool(out.decode().strip())
    except Exception:
        return False


def _loudnorm_measure(merged_audio: str, tmpdir: str) -> dict:
    """Pass 3a 测量遍：独立跑 loudnorm print_format=json，从 stderr 解析真实参数。"""
    probe_out = os.path.join(tmpdir, "loudnorm_probe.txt")
    with open(probe_out, "w", encoding="utf-8") as f:
        pass
    cmd = ["ffmpeg", "-i", merged_audio, "-af",
           "loudnorm=I=-16:TP=-1:LRA=11:print_format=json",
           "-threads", "1", "-vn", "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, timeout=120)
    except Exception as e:
        raise CircuitBreakerHalt("loudnorm 测量遍执行失败：%s" % e)
    if proc.returncode != 0:
        raise CircuitBreakerHalt(
            "loudnorm 测量遍退出码 %d：%s"
            % (proc.returncode, proc.stderr.decode("utf-8", "ignore")[-800:]))
    stderr_txt = proc.stderr.decode("utf-8", "ignore")
    # 从 stderr 提取 JSON 块（loudnorm print_format=json 输出到 stderr）
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr_txt, re.DOTALL)
    if not m:
        raise CircuitBreakerHalt(
            "loudnorm 测量遍未输出合法 JSON：%s" % stderr_txt[-400:])
    try:
        parsed = json.loads(m.group(0))
    except Exception as e:
        raise CircuitBreakerHalt("loudnorm 测量 JSON 解析失败：%s" % e)
    required = ["input_i", "input_tp", "input_lra", "input_thresh", "target_offset"]
    for k in required:
        if k not in parsed:
            raise CircuitBreakerHalt("loudnorm 测量 JSON 缺字段 %s" % k)
    return {
        "measured_I": float(parsed["input_i"]),
        "measured_TP": float(parsed["input_tp"]),
        "measured_LRA": float(parsed["input_lra"]),
        "measured_thresh": float(parsed["input_thresh"]),
        "offset": float(parsed["target_offset"]),
    }


def compose(ep_dir: str, bible_path: str, stage: str, dry_run: bool = False,
            ass_path: str | None = None, bgm_path: str | None = None) -> dict:
    if stage not in ("3_animatic", "5_master"):
        raise CircuitBreakerHalt("--stage 必须为 3_animatic | 5_master，收到 %r" % stage)
    if not os.path.isfile(bible_path):
        raise CircuitBreakerHalt("series_bible.json 缺失：%s" % bible_path)

    # 显式传入 --ass / --bgm 但磁盘不存在 → 立即熔断（严禁静默跳过）
    if ass_path and not os.path.isfile(ass_path):
        raise CircuitBreakerHalt("--ass 指定的字幕文件不存在：%s" % ass_path)
    if bgm_path and not os.path.isfile(bgm_path):
        raise CircuitBreakerHalt("--bgm 指定的 BGM 文件不存在：%s" % bgm_path)

    editorial_path = os.path.join(ep_dir, "03_animatic", "editorial_timeline.json")
    if not os.path.isfile(editorial_path):
        raise CircuitBreakerHalt("editorial_timeline.json 缺失，请先运行 studio_tts.py 锁帧")
    editorial = _read_json(editorial_path)
    shots = editorial.get("shots") or []
    if not shots:
        raise CircuitBreakerHalt("editorial_timeline.json 无 shots")

    video_inputs = _collect_video_inputs(ep_dir, stage, shots)
    sfx_by_shot = _read_clip_manifest_sfx(ep_dir, shots) if stage == "5_master" else {}
    audio_tracks, track_levels = _collect_audio_tracks(ep_dir, shots, sfx_by_shot)
    inputs = video_inputs + [t["vocal_file_path"] for t in audio_tracks]
    if bgm_path:
        inputs.append(bgm_path)

    # 三轨电平：audio_manifest.json#track_levels 覆盖默认值
    foley_db = float(track_levels.get("track2_foley_db", TRACK2_FOLEY_DB))
    bgm_db = float(track_levels.get("track3_bgm_db", TRACK3_BGM_DB))

    plan = build_pipeline_plan(ep_dir, stage, shots)

    out_dir = os.path.join(ep_dir, "03_animatic" if stage == "3_animatic" else "05_master")
    os.makedirs(out_dir, exist_ok=True)
    out_file = os.path.join(
        out_dir, "animatic_reel.mp4" if stage == "3_animatic" else "final.mp4")

    if not _has_tool("ffmpeg"):
        raise CircuitBreakerHalt(
            "ffmpeg 未安装或不可调用；母带合成必须用 ffmpeg，严禁降级到其他合成器")

    if dry_run:
        provenance = build_provenance(ep_dir, inputs)
        return {
            "stage": stage, "dry_run": True,
            "output": os.path.relpath(out_file, ep_dir).replace("\\", "/"),
            "pipeline_plan": plan,
            "provenance": provenance,
            "video_input_count": len(video_inputs),
            "audio_input_count": len(audio_tracks),
            "input_count": len(inputs),
            "policy": _policy_summary(),
        }

    provenance = build_provenance(ep_dir, inputs)

    # ---- 临时工作目录 ----
    tmpdir = tempfile.mkdtemp(prefix="compositor_")
    try:
        # ===== Pass 1：逐镜独立预处理落盘 =====
        pre_paths = []
        n = len(video_inputs)
        for i in range(n):
            sid = shots[i].get("shot_id")
            locked_frames = audio_tracks[i]["locked_frames"] or 120
            route = shots[i].get("route_type") or "generative"
            source_kind = SOURCE_GENERATIVE if route == "generative" else SOURCE_STATIC_PNG
            pre_path = os.path.join(tmpdir, "pre_%02d.mp4" % i)
            if stage == "3_animatic":
                # 静态 PNG：-loop 1 转对应帧数视频。前 N-1 镜保留 +F_OVERLAP 帧
                # Handles（与 5_master 对齐，保证 Pass2 xfade 有真实 8 帧叠化），
                # 尾镜 locked_frames 帧。
                frames = (locked_frames + F_OVERLAP) if i < n - 1 else locked_frames
                dur = frames / float(FPS)
                cmd = ["ffmpeg", "-y", "-loop", "1", "-i", video_inputs[i],
                       "-t", "%.6f" % dur,
                       "-vf", "scale=1080:1920:flags=lanczos,format=yuv420p",
                       "-r", str(FPS), "-c:v", "libx264", "-pix_fmt", "yuv420p", pre_path]
                _run_ffmpeg(cmd, "Pass1(animatic shot_%s)" % sid)
            else:
                # 5_master：前 N-1 镜 locked_frames+8，尾镜 locked_frames；generative 零推镜
                frames = (locked_frames + F_OVERLAP) if i < n - 1 else locked_frames
                vf = build_pass1a_vf(source_kind, i + 1, locked_frames, n)
                cmd = ["ffmpeg", "-y", "-i", video_inputs[i],
                       "-frames:v", str(frames), "-vf", vf,
                       "-r", str(FPS), "-c:v", "libx264", "-pix_fmt", "yuv420p", pre_path]
                _run_ffmpeg(cmd, "Pass1(master shot_%s)" % sid)
            if not os.path.isfile(pre_path) or os.path.getsize(pre_path) == 0:
                raise CircuitBreakerHalt("Pass1 未产出合法预处理视频：%s" % sid)
            pre_paths.append(pre_path)

        # ===== Pass 2：视频 xfade 拼接 =====
        if n == 1:
            merged_video = pre_paths[0]
        else:
            merged_video = os.path.join(tmpdir, "video_merged.mp4")
            cur = pre_paths[0]
            for k in range(1, n):
                offset = shots[k].get("in_frame", 0) / float(FPS)
                nxt = os.path.join(tmpdir, "video_x%d.mp4" % k) if k < n - 1 else merged_video
                cmd = ["ffmpeg", "-y", "-i", cur, "-i", pre_paths[k],
                       "-filter_complex",
                       "[0:v][1:v]xfade=transition=fade:duration=%s:offset=%.6f[v]"
                       % (XFADE_DUR, offset),
                       "-map", "[v]", "-r", str(FPS),
                       "-c:v", "libx264", "-pix_fmt", "yuv420p", nxt]
                _run_ffmpeg(cmd, "Pass2(xfade k=%d)" % k)
                if k < n - 1:
                    cur = nxt
                else:
                    cur = merged_video

        # ===== Pass 2：音频顺序拼接（彻底废除 amix）—— Track 1 人声 =====
        vocal_merged = os.path.join(tmpdir, "vocal_merged.wav")
        audio_filter_parts = []
        for i in range(n):
            t = audio_tracks[i]
            lf = t["locked_frames"] or 120
            seg_sec = lf / float(FPS)
            head = t["head_pad_ms"]
            # 每镜：adelay=head -> apad,atrim=0:seg_sec,asetpts=N/SR/TB（对齐锁槽时长）
            audio_filter_parts.append(
                "[%d:a]aresample=24000,asetpts=PTS-STARTPTS,adelay=%d|%d,"
                "apad,atrim=0:%.6f,asetpts=N/SR/TB[a%d]" % (i, head, head, seg_sec, i))
        concat_labels = "".join("[a%d]" % i for i in range(n))
        filter_complex = ";".join(audio_filter_parts) + \
            ";%sconcat=n=%d:v=0:a=1[aout]" % (concat_labels, n)
        cmd = ["ffmpeg", "-y"]
        for t in audio_tracks:
            cmd += ["-i", t["vocal_file_path"]]
        cmd += ["-filter_complex", filter_complex,
                "-map", "[aout]", "-ar", str(MIX_SAMPLE_RATE), "-ac", "2", vocal_merged]
        _run_ffmpeg(cmd, "Pass2(audio concat)")

        # 主干声总时长（用于 Track 2/3 对齐）
        total_sec = sum((t["locked_frames"] or 120) / float(FPS) for t in audio_tracks)

        # ===== Track 2：提取并保留 Veo 原生 Foley/环境音 =====
        sfx_merged = os.path.join(tmpdir, "sfx_merged.wav")
        sfx_has_audio = False
        sfx_filter_parts = []
        for i in range(n):
            t = audio_tracks[i]
            lf = t["locked_frames"] or 120
            seg_sec = lf / float(FPS)
            src = video_inputs[i]
            # 判定是否提取原生音效：has_clean_native_sfx 且源视频含音频流
            has_clean = t.get("has_clean_native_sfx", True)
            has_audio = _ffprobe_has_audio(src)
            if stage == "5_master" and has_clean and has_audio:
                # 提取该镜音频，按 locked_frames/24 裁切/补齐，施加 track2_foley_db
                sfx_has_audio = True
                sfx_filter_parts.append(
                    "[%d:a]aresample=48000,asetpts=PTS-STARTPTS,"
                    "apad,atrim=0:%.6f,asetpts=N/SR/TB,"
                    "volume=%.2fdB[s%d]" % (i, seg_sec, foley_db, i))
            else:
                # 有脏人声需静音 / 无音轨 / 非 5_master：生成等长静音段占位
                sfx_filter_parts.append(
                    "anullsrc=r=48000:cl=stereo,atrim=0:%.6f,asetpts=N/SR/TB[s%d]"
                    % (seg_sec, i))
        # 拼接 Track 2（与 Track 1 时长 100% 对齐）
        sfx_concat_labels = "".join("[s%d]" % i for i in range(n))
        sfx_filter_complex = ";".join(sfx_filter_parts) + \
            ";%sconcat=n=%d:v=0:a=1[sout]" % (sfx_concat_labels, n)
        cmd = ["ffmpeg", "-y"]
        for i in range(n):
            cmd += ["-i", video_inputs[i]]
        cmd += ["-filter_complex", sfx_filter_complex,
                "-map", "[sout]", "-ar", str(MIX_SAMPLE_RATE), "-ac", "2", sfx_merged]
        _run_ffmpeg(cmd, "Pass2(track2 sfx concat)")

        # ===== Track 3：可选贯穿全片统一 BGM 轨 =====
        bgm_bed = os.path.join(tmpdir, "bgm_bed.wav")
        bgm_md5 = None
        if bgm_path:
            # 循环/裁切至主干声总时长，施加 track3_bgm_db + 片尾 0.5s 淡出
            bgm_md5 = _md5(bgm_path)
            cmd = ["ffmpeg", "-y", "-i", bgm_path,
                   "-filter_complex",
                   "aloop=loop=-1:size=2e9,atrim=0:%.6f,"
                   "volume=%.2fdB,afade=t=out:st=%.6f:d=%.2f,"
                   "asetpts=N/SR/TB[aout]"
                   % (total_sec, bgm_db, max(0.0, total_sec - BGM_FADE_OUT_SEC),
                      BGM_FADE_OUT_SEC),
                   "-map", "[aout]", "-ar", str(MIX_SAMPLE_RATE), "-ac", "2", bgm_bed]
            _run_ffmpeg(cmd, "Pass2(track3 bgm)")

        # ===== 三轨无衰减合流（amix normalize=0，严禁默认除以 N 压塌人声）=====
        mix_pre_norm = os.path.join(tmpdir, "mix_pre_norm.wav")
        mix_inputs = ["-i", vocal_merged]
        mix_labels = "[0:a]"
        mix_filter_parts = []
        idx = 1
        if sfx_has_audio:
            mix_inputs += ["-i", sfx_merged]
            mix_filter_parts.append("[%d:a]aresample=48000,asetpts=PTS-STARTPTS[s%da]" % (idx, idx))
            idx += 1
        if bgm_path:
            mix_inputs += ["-i", bgm_bed]
            mix_filter_parts.append("[%d:a]aresample=48000,asetpts=PTS-STARTPTS[s%da]" % (idx, idx))
            idx += 1
        # Track 1 也统一重建 PTS（作为 [0:a] 引用）
        mix_filter_parts.insert(0, "[0:a]aresample=48000,asetpts=PTS-STARTPTS[s0a]")
        k = idx  # 实际参与混音的轨数
        mix_labels = "".join("[s%da]" % j for j in range(k))
        mix_filter_complex = ";".join(mix_filter_parts) + \
            ";%samix=inputs=%d:duration=first:normalize=0[aout]" % (mix_labels, k)
        cmd = ["ffmpeg", "-y"] + mix_inputs + \
            ["-filter_complex", mix_filter_complex,
             "-map", "[aout]", "-ar", str(MIX_SAMPLE_RATE), "-ac", "2", mix_pre_norm]
        _run_ffmpeg(cmd, "Pass2(3-track amix normalize=0)")

        # ===== Pass 3a：loudnorm 测量遍（作用于三轨合流）=====
        loud_params = _loudnorm_measure(mix_pre_norm, tmpdir)

        # ===== Pass 3b：应用遍 + 字幕烧录（仅 1 次）+ 码率封顶 =====
        apply_filter = ("loudnorm=I=-16:TP=-1:LRA=11:measured_I=%.6f:measured_TP=%.6f:"
                        "measured_LRA=%.6f:measured_thresh=%.6f:offset=%.6f:linear=true"
                        % (loud_params["measured_I"], loud_params["measured_TP"],
                           loud_params["measured_LRA"], loud_params["measured_thresh"],
                           loud_params["offset"]))
        cmd = ["ffmpeg", "-y", "-i", merged_video, "-i", mix_pre_norm]
        if ass_path and os.path.isfile(ass_path):
            # 字幕仅烧录 1 次：对 Windows 盘符冒号/反斜杠做标准滤镜转义，
            # 拼为 ass=filename='<escaped>' 形式。
            cmd += ["-vf", "ass=filename='%s'" % _escape_ffmpeg_filter_path(ass_path)]
        cmd += ["-af", apply_filter,
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "libx264", "-pix_fmt", "yuv420p"]
        cmd += CRF_CAP_VF.split()
        cmd += ["-c:a", "aac", "-b:a", "128k", "-ar", str(MIX_SAMPLE_RATE),
                "-movflags", "+faststart", "-shortest", out_file]
        _run_ffmpeg(cmd, "Pass3b(apply+encode)")

        if not os.path.isfile(out_file) or os.path.getsize(out_file) == 0:
            raise CircuitBreakerHalt("FFmpeg 未产出合法成片：%s" % out_file, {"stage": stage})

        # 音画同步核验：|v - a| <= 41.7ms（1 帧）
        v_ms = _ffprobe_stream_duration_ms(out_file, "v")
        a_ms = _ffprobe_stream_duration_ms(out_file, "a")
        delta = abs(v_ms - a_ms)
        if delta > 41.7:
            raise CircuitBreakerHalt(
                "音画不同步：视频 %.1fms vs 音频 %.1fms，Δt=%.1fms > 41.7ms（1 帧）"
                % (v_ms, a_ms, delta),
                {"video_ms": v_ms, "audio_ms": a_ms, "delta_ms": delta})
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    # 账实闭环
    provenance["output_md5"] = _md5(out_file)
    provenance["output_size_bytes"] = os.path.getsize(out_file)
    provenance["video_duration_ms"] = round(v_ms, 2)
    provenance["audio_duration_ms"] = round(a_ms, 2)
    if bgm_path:
        provenance["bgm_md5"] = bgm_md5
        provenance["bgm_path"] = os.path.relpath(bgm_path, ep_dir).replace("\\", "/")
    provenance["audio_tracks_mix"] = {
        "track1_vocal": True,
        "track2_foley": bool(sfx_has_audio),
        "track3_bgm": bool(bgm_path),
        "foley_db": foley_db,
        "bgm_db": bgm_db,
    }
    prov_path = os.path.join(out_dir, "build_provenance.json")
    with open(prov_path, "w", encoding="utf-8") as f:
        json.dump(provenance, f, ensure_ascii=False, indent=2)

    return {
        "stage": stage,
        "output": os.path.relpath(out_file, ep_dir).replace("\\", "/"),
        "build_provenance": os.path.relpath(prov_path, ep_dir).replace("\\", "/"),
        "pipeline_plan": plan,
        "provenance": provenance,
        "video_input_count": len(video_inputs),
        "audio_input_count": len(audio_tracks),
        "input_count": len(inputs),
        "loudnorm_measured": loud_params,
        "video_duration_ms": round(v_ms, 2),
        "audio_duration_ms": round(a_ms, 2),
        "policy": _policy_summary(),
    }


def _policy_summary() -> dict:
    return {
        "policy_version": POLICY_VERSION,
        "xfade": XFADE_DUR,
        "head_fade": "none",
        "tail_fade_sec": FADE_OUT_SEC,
        "rate_cap": CRF_CAP_VF,
        "loudnorm_target": LOUDNORM_TARGET,
        "subtitle_burn_count": 1,
    }


# --------------------------------------------------------------------------- #
# self-test
# --------------------------------------------------------------------------- #
def self_test() -> int:
    checks = []

    # 1. generative 后置推镜必须被拦截
    try:
        build_pass1a_vf(SOURCE_GENERATIVE, 1, 120, 10)
        checks.append(("generative_no_post_zoom_ok", True))
    except PolicyViolation:
        checks.append(("generative_no_post_zoom_ok", False))

    # 2. static_png 允许超采样推镜
    vf = build_pass1a_vf(SOURCE_STATIC_PNG, 1, 120, 10)
    checks.append(("static_png_oversample", "scale=4320:7680" in vf))

    # 3. 尾镜片尾淡出存在，首镜无片头淡入
    head = build_pass1a_vf(SOURCE_GENERATIVE, 1, 120, 10)
    tail = build_pass1a_vf(SOURCE_GENERATIVE, 10, 125, 10)
    checks.append(("head_no_fade_in", "fade=t=in" not in head))
    checks.append(("tail_fade_out", "fade=t=out" in tail))

    # 4. 常量契约
    checks.append(("xfade_duration", XFADE_DUR == "0.333333"))
    checks.append(("rate_cap", CRF_CAP_VF == "-crf 18 -maxrate 14M -bufsize 28M"))
    checks.append(("hard_cap_mb", FILE_SIZE_HARD_CAP_MB == 200.0))

    # 5. MD5 记账
    import tempfile
    tmp = tempfile.NamedTemporaryFile(delete=False)
    tmp.write(b"hello compositor")
    tmp.close()
    prov = build_provenance(os.path.dirname(tmp.name), [tmp.name])
    checks.append(("provenance_md5", prov["files"][0]["md5"] == _md5(tmp.name)))
    checks.append(("provenance_verified", prov["verified"] is True))
    os.unlink(tmp.name)

    failed = [n for n, ok in checks if not ok]
    print(json.dumps({"self_test": "PASS" if not failed else "FAIL",
                      "checks": [{"name": n, "pass": bool(ok)} for n, ok in checks],
                      "failed": failed}, ensure_ascii=False, indent=2))
    return 0 if not failed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="studio_compositor.py",
        description="唯一标准母带合成引擎（真三段式防 SIGTERM + 码率封顶 + MD5 记账）")
    parser.add_argument("--ep-dir")
    parser.add_argument("--bible")
    parser.add_argument("--stage", choices=["3_animatic", "5_master"])
    parser.add_argument("--ass", help="可选字幕 .ass 路径（仅烧录 1 次）")
    parser.add_argument("--bgm", help="可选统一 BGM 音轨路径（贯穿全片，避免逐镜断层）")
    parser.add_argument("--dry-run", action="store_true",
                        help="仅打印确定性合成计划，不真实执行 FFmpeg")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()
    if not args.ep_dir or not args.bible or not args.stage:
        parser.print_help()
        return 1
    try:
        result = compose(args.ep_dir, args.bible, args.stage,
                         dry_run=args.dry_run, ass_path=args.ass, bgm_path=args.bgm)
    except CircuitBreakerHalt as e:
        print("CIRCUIT_BREAKER_HALT: " + e.reason, file=sys.stderr)
        if e.detail:
            print(json.dumps(e.detail, ensure_ascii=False, indent=2), file=sys.stderr)
        return CIRCUIT_BREAKER_HALT
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
